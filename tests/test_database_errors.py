"""Problems with the database stay out of the model's sight, and many calls at once do not cause them."""

import asyncio
import json
from collections import Counter

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from app.auth import mcp_headers

GENERIC = "The employee database is not available right now. Please try again later."
CALLS = {
    "find_employee": {"name_or_id": "E102"},
    "get_leave_balance": {"employee_id": "E102"},
    "get_leave_requests": {"employee_id": "E102"},
    "get_it_assets": {"employee_id": "E102"},
    "create_ticket": {"category": "IT", "summary": "database error test"},
}


async def call(client, backend, tool, caller="E102"):
    message = {"name": tool, "arguments": CALLS[tool]}
    response = await client.post(
        backend.mcp_url,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": message},
        headers={"Accept": "application/json, text/event-stream"} | mcp_headers(caller),
    )
    data = next(line[5:] for line in response.text.splitlines() if line.startswith("data:"))
    result = json.loads(data)["result"]
    return result["isError"], result["content"][0]["text"]


def call_all(backend, tools):
    async def run():
        limits = httpx.Limits(max_connections=len(tools))
        async with httpx.AsyncClient(timeout=60, limits=limits) as client:
            return await asyncio.gather(*(call(client, backend, tool) for tool in tools))

    return asyncio.run(run())


def check_hidden(backend, results, detail, already_logged):
    server = conninfo_to_dict(backend.role_url)
    for is_error, text in results:
        assert is_error and text.endswith(GENERIC)
        for secret in (server["host"], server["port"], server["user"], "FATAL", "SQL", detail):
            assert secret not in text
    assert detail in backend.mcp_log.read_text()[already_logged:]  # for whoever runs the server


def test_a_failed_connection_is_logged_but_not_shown(backend):
    logged = len(backend.mcp_log.read_text())
    with psycopg.connect(backend.admin_url, autocommit=True) as admin:
        admin.execute("ALTER ROLE helpdesk NOLOGIN")
        try:
            results = call_all(backend, list(CALLS))
        finally:
            admin.execute("ALTER ROLE helpdesk LOGIN")
    check_hidden(backend, results, "not permitted to log in", logged)


def test_a_failed_query_is_logged_but_not_shown(backend):
    logged = len(backend.mcp_log.read_text())
    with psycopg.connect(backend.admin_url, autocommit=True) as admin:
        admin.execute("ALTER TABLE access_log RENAME TO access_log_away")
        try:
            results = call_all(backend, list(CALLS))
        finally:
            admin.execute("ALTER TABLE access_log_away RENAME TO access_log")
        # A lookup that cannot be logged is undone, and so is a ticket.
        tickets = admin.execute("SELECT count(*) FROM tickets WHERE summary = 'database error test'")
        assert tickets.fetchone()[0] == 0
    check_hidden(backend, results, "access_log", logged)


def test_not_allowed_is_still_told_apart_from_a_problem(backend):
    async def run():
        async with httpx.AsyncClient() as client:
            return await call(client, backend, "get_leave_balance", caller="E104")

    is_error, text = asyncio.run(run())
    assert is_error and "No such employee" in text and GENERIC not in text


@pytest.mark.parametrize("count", [300])
def test_many_calls_at_once_all_succeed_on_few_connections(backend, count):
    async def run():
        most = 0
        limits = httpx.Limits(max_connections=count)
        async with (
            httpx.AsyncClient(timeout=60, limits=limits) as client,
            await psycopg.AsyncConnection.connect(backend.admin_url, autocommit=True) as admin,
        ):
            calls = asyncio.gather(*(call(client, backend, "get_leave_balance") for _ in range(count)))
            while not calls.done():
                used = await admin.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = 'helpdesk'")
                most = max(most, (await used.fetchone())[0])
                await asyncio.sleep(0.005)
            return calls.result(), most

    results, most = asyncio.run(run())
    assert Counter(is_error for is_error, _ in results) == {False: count}
    assert all(json.loads(text)["employee_id"] == "E102" for _, text in results)
    assert 1 <= most <= 25  # 20 calls, and connections that are just closing
