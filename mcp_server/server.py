"""MCP server that exposes the HR/IT Postgres database as a few narrow tools.

There is deliberately no "run SQL" tool: every query is fixed and parameterised, and
the database role behind it cannot read salaries, national IDs or home addresses.
"""

import os
from typing import Annotated, Any, Literal

import psycopg
from mcp.server.fastmcp import FastMCP
from psycopg.rows import dict_row
from pydantic import Field

DATABASE_URL = os.environ["DATABASE_URL"]

mcp = FastMCP(
    "helpdesk-db",
    host=os.getenv("MCP_HOST", "127.0.0.1"),
    port=int(os.getenv("MCP_PORT", "8001")),
    stateless_http=True,
)

EmployeeId = Annotated[
    str, Field(pattern=r"^[Ee]\d{3}$", description="Employee ID: E and three digits, e.g. E102")
]

PROFILE = """
    SELECT e.employee_id, e.full_name, e.department, e.job_title, e.location,
           e.hire_date::text, m.full_name AS manager
    FROM employees e LEFT JOIN employees m ON m.employee_id = e.manager_id
"""


async def query(sql: str, *params: Any) -> list[dict[str, Any]]:
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
        cursor = await conn.execute(sql, params)
        return await cursor.fetchall()


async def require_employee(employee_id: str) -> str:
    employee_id = employee_id.upper()
    if not await query("SELECT 1 FROM employees WHERE employee_id = %s", employee_id):
        raise ValueError(f"No employee with ID {employee_id} exists.")
    return employee_id


@mcp.tool()
async def find_employee(
    name_or_id: Annotated[str, Field(min_length=2, description="Employee ID, or full or partial name")],
) -> dict[str, Any]:
    """Look up an employee's ID, name, department, job title, location, hire date and manager.
    Use it to turn a name into an employee ID."""
    rows = await query(
        PROFILE + " WHERE e.employee_id = upper(%s) OR strpos(lower(e.full_name), lower(%s)) > 0"
        " ORDER BY e.employee_id LIMIT 10",
        name_or_id,
        name_or_id,
    )
    return {"employees": rows}


@mcp.tool()
async def get_leave_balance(employee_id: EmployeeId) -> dict[str, Any]:
    """Get an employee's annual and sick leave for the current year: days entitled, used and remaining."""
    employee_id = await require_employee(employee_id)
    rows = await query(
        """SELECT leave_type, leave_year, entitled_days::float, used_days::float,
                  (entitled_days - used_days)::float AS remaining_days
           FROM leave_balances
           WHERE employee_id = %s
             AND leave_year = (SELECT max(leave_year) FROM leave_balances WHERE employee_id = %s)
           ORDER BY leave_type""",
        employee_id,
        employee_id,
    )
    return {"employee_id": employee_id, "balances": rows}


@mcp.tool()
async def get_leave_requests(employee_id: EmployeeId) -> dict[str, Any]:
    """List an employee's leave requests with dates and approval status."""
    employee_id = await require_employee(employee_id)
    rows = await query(
        """SELECT leave_type, start_date::text, end_date::text, status
           FROM leave_requests WHERE employee_id = %s ORDER BY start_date""",
        employee_id,
    )
    return {"employee_id": employee_id, "requests": rows}


@mcp.tool()
async def get_it_assets(employee_id: EmployeeId) -> dict[str, Any]:
    """List the laptops, monitors and other equipment assigned to an employee,
    with assignment date and age in months."""
    employee_id = await require_employee(employee_id)
    rows = await query(
        """SELECT asset_tag, asset_type, model, assigned_date::text,
                  (extract(year FROM age(assigned_date)) * 12
                   + extract(month FROM age(assigned_date)))::int AS age_months
           FROM it_assets WHERE employee_id = %s ORDER BY asset_tag""",
        employee_id,
    )
    return {"employee_id": employee_id, "assets": rows}


@mcp.tool()
async def create_ticket(
    employee_id: EmployeeId,
    category: Literal["HR", "IT"],
    summary: Annotated[str, Field(min_length=5, max_length=500)],
    priority: Literal["low", "medium", "high"] = "medium",
) -> dict[str, Any]:
    """Create a helpdesk ticket. Only call this when the user explicitly asks for a ticket."""
    employee_id = await require_employee(employee_id)
    rows = await query(
        """INSERT INTO tickets (employee_id, category, summary, priority)
           VALUES (%s, %s, %s, %s)
           RETURNING 'HD-' || ticket_id AS ticket_number, employee_id, category, summary, priority, status""",
        employee_id,
        category,
        summary,
        priority,
    )
    return rows[0]


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
