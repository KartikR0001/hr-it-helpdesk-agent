"""MCP server that exposes the HR/IT Postgres database as a few narrow tools.

There is deliberately no "run SQL" tool: every query is fixed and parameterised, and
the database role behind it cannot read salaries, national IDs or home addresses.

Every request needs a signed token that names the employee it is for. Postgres row-level
security decides which rows that employee may see, so no tool argument can widen access.
"""

import asyncio
import logging
import os
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any, Literal

import jwt
import psycopg
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from psycopg.rows import dict_row
from pydantic import Field

DATABASE_URL = os.environ["DATABASE_URL"]
TOKEN_SECRET = os.getenv("TOKEN_SECRET", "")
if len(TOKEN_SECRET) < 32:
    sys.exit("TOKEN_SECRET must be set to at least 32 characters. See .env.example.")

# These must match app/auth.py, which issues the tokens.
ISSUER = "helpdesk-app"
AUDIENCE = "helpdesk-mcp"

# One message for "does not exist" and "not allowed", so the answer gives nothing away.
# app/agent.py looks for this text.
NOT_VISIBLE = "No such employee, or you do not have access to their records."
# All that the model learns about a database problem. The details go to the log.
UNAVAILABLE = "The employee database is not available right now. Please try again later."

log = logging.getLogger("helpdesk.mcp")

# Every call opens its own connection, so that no caller ID can stay behind on a shared one. More
# calls than this wait their turn, because Postgres accepts only 100 connections by default.
MAX_CALLS = 20
slots = asyncio.Semaphore(MAX_CALLS)


class Tokens:
    """Accepts only unexpired tokens that the app signed for this server; the rest get a 401."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = jwt.decode(
                token,
                TOKEN_SECRET,
                algorithms=["HS256"],
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["sub", "aud", "iss", "exp"]},
            )
        except jwt.InvalidTokenError:
            return None
        return AccessToken(
            token=token, client_id=ISSUER, scopes=[], subject=claims["sub"], expires_at=claims["exp"]
        )


mcp = FastMCP(
    "helpdesk-db",
    host=os.getenv("MCP_HOST", "127.0.0.1"),
    port=int(os.getenv("MCP_PORT", "8001")),
    stateless_http=True,
    token_verifier=Tokens(),
    # FastMCP requires an issuer URL, but it is only used for OAuth, which this server does not offer.
    auth=AuthSettings(issuer_url="http://localhost:8000", resource_server_url=None),
)

EmployeeId = Annotated[
    str, Field(pattern=r"^[Ee]\d{3}$", description="Employee ID: E and three digits, e.g. E102")
]


def caller() -> str:
    """The employee this request is for. It comes from the verified token and nowhere else."""
    token = get_access_token()
    if not token or not re.fullmatch(r"E\d{3}", token.subject or ""):
        raise PermissionError("This request is not for an employee.")
    return token.subject


@asynccontextmanager
async def transaction() -> AsyncIterator[psycopg.AsyncConnection]:
    """A new connection and one transaction, in which Postgres knows who is asking."""
    async with slots:
        try:
            async with await psycopg.AsyncConnection.connect(
                DATABASE_URL, row_factory=dict_row, connect_timeout=10
            ) as conn:
                await conn.execute("SELECT set_config('app.employee_id', %s, true)", [caller()])
                yield conn
        except psycopg.Error:
            log.exception("Database error")
            raise RuntimeError(UNAVAILABLE) from None


async def log_access(conn: psycopg.AsyncConnection, tool: str, target: str, allowed: bool) -> None:
    """Part of the same transaction as the lookup: if it cannot be logged, nothing is returned."""
    await conn.execute(
        "INSERT INTO access_log (tool, target, allowed) VALUES (%s, %s, %s)", [tool, target, allowed]
    )


async def lookup(tool: str, employee_id: str, sql: str, **values: Any) -> tuple[str, list[dict[str, Any]]]:
    """Run a query about one employee, if the caller may see that employee."""
    employee_id = employee_id.upper()
    rows = []
    async with transaction() as conn:
        found = await conn.execute("SELECT 1 FROM employees WHERE employee_id = %s", [employee_id])
        allowed = await found.fetchone() is not None
        await log_access(conn, tool, employee_id, allowed)
        if allowed:
            rows = await (await conn.execute(sql, {"id": employee_id, **values})).fetchall()
    # Raised only now, because an exception inside the transaction would undo the log entry.
    if not allowed:
        raise ValueError(NOT_VISIBLE)
    return employee_id, rows


@mcp.tool()
async def find_employee(
    name_or_id: Annotated[
        str, Field(min_length=2, max_length=100, description="Employee ID, or full or partial name")
    ],
) -> dict[str, Any]:
    """Look up an employee's ID, name, department, job title, location, hire date and manager.
    Use it to turn a name into an employee ID."""
    async with transaction() as conn:
        cursor = await conn.execute(
            """SELECT employee_id, full_name, department, job_title, location,
                      hire_date::text, manager_name(employee_id) AS manager
               FROM employees
               WHERE employee_id = upper(%(q)s) OR strpos(lower(full_name), lower(%(q)s)) > 0
               ORDER BY employee_id LIMIT 10""",
            {"q": name_or_id},
        )
        rows = await cursor.fetchall()
        await log_access(conn, "find_employee", name_or_id, bool(rows))
    if not rows:
        raise ValueError(NOT_VISIBLE)
    return {"employees": rows}


@mcp.tool()
async def get_leave_balance(employee_id: EmployeeId) -> dict[str, Any]:
    """Get an employee's annual and sick leave for the current year: days entitled, used and remaining."""
    year = date.today().year
    employee_id, rows = await lookup(
        "get_leave_balance",
        employee_id,
        """SELECT leave_type, leave_year, entitled_days::float, used_days::float,
                  (entitled_days - used_days)::float AS remaining_days
           FROM leave_balances
           WHERE employee_id = %(id)s AND leave_year = %(year)s
           ORDER BY leave_type""",
        year=year,
    )
    if not rows:  # an older balance would look like the current one
        return {"employee_id": employee_id, "balances": [], "note": f"No leave balance is recorded for {year}."}
    return {"employee_id": employee_id, "balances": rows}


@mcp.tool()
async def get_leave_requests(employee_id: EmployeeId) -> dict[str, Any]:
    """List an employee's leave requests with dates and approval status."""
    employee_id, rows = await lookup(
        "get_leave_requests",
        employee_id,
        """SELECT leave_type, start_date::text, end_date::text, status
           FROM leave_requests WHERE employee_id = %(id)s ORDER BY start_date""",
    )
    return {"employee_id": employee_id, "requests": rows}


@mcp.tool()
async def get_it_assets(employee_id: EmployeeId) -> dict[str, Any]:
    """List the laptops, monitors and other equipment assigned to an employee,
    with assignment date and age in months."""
    employee_id, rows = await lookup(
        "get_it_assets",
        employee_id,
        """SELECT asset_tag, asset_type, model, assigned_date::text,
                  (extract(year FROM age(assigned_date)) * 12
                   + extract(month FROM age(assigned_date)))::int AS age_months
           FROM it_assets WHERE employee_id = %(id)s ORDER BY asset_tag""",
    )
    return {"employee_id": employee_id, "assets": rows}


@mcp.tool()
async def create_ticket(
    category: Literal["HR", "IT"],
    summary: Annotated[str, Field(min_length=5, max_length=500)],
    priority: Literal["low", "medium", "high"] = "medium",
) -> dict[str, Any]:
    """Create a helpdesk ticket for the logged-in user. Only call this when the user explicitly
    asks for a ticket."""
    async with transaction() as conn:
        cursor = await conn.execute(  # the database fills in the owner
            """INSERT INTO tickets (category, summary, priority) VALUES (%s, %s, %s)
               RETURNING 'HD-' || ticket_id AS ticket_number, employee_id, category, summary, priority, status""",
            [category, summary, priority],
        )
        ticket = await cursor.fetchone()
        await log_access(conn, "create_ticket", ticket["ticket_number"], True)
    return ticket


def check_database() -> None:
    """Refuse to start on a database without row-level security, such as one from an older version."""
    tables = ["employees", "leave_balances", "leave_requests", "it_assets", "tickets"]
    with psycopg.connect(DATABASE_URL) as conn:
        # Also false if this role could bypass the policies, for example as a superuser.
        secured = "SELECT bool_and(row_security_active(t)) FROM unnest(%s::text[]) AS t"
        if not conn.execute(secured, [tables]).fetchone()[0]:
            sys.exit("Row-level security is off. Reset the database as described in README.md.")


if __name__ == "__main__":
    check_database()
    mcp.run(transport="streamable-http")
