"""Login, tokens and row-level security, against a real Postgres and the real MCP server."""

import asyncio
import importlib.util
import os
import subprocess
import sys
import time

import httpx
import jwt
import psycopg
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app import agent, auth, main
from app.agent import CANNED, Helpdesk, Reply, Screening
from app.auth import User, mcp_headers
from app.config import ROOT, settings
from tests.test_guardrails import NoPolicies, Scripted

EVERYONE = {f"E10{n}" for n in range(8)}
# Who may see whom: themselves, a manager's direct reports, and everyone for HR (E106).
VISIBLE = {
    "E100": {"E100", "E101"},  # not E102, who reports to E101
    "E101": {"E101", "E102", "E103"},
    "E102": {"E102"},
    "E103": {"E103"},
    "E104": {"E104"},
    "E105": {"E105", "E104"},
    "E106": EVERYONE,
    "E107": {"E107"},  # IT support has no extra access
}


def call(backend, caller, tool, **arguments):
    async def run():
        async with (
            streamablehttp_client(backend.mcp_url, headers=mcp_headers(caller)) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            return await session.call_tool(tool, arguments)

    return asyncio.run(run())


def as_role(backend, caller, sql):
    """Run SQL directly as the MCP server's database role, as if the MCP server had a bug."""
    with psycopg.connect(backend.role_url) as conn:
        if caller:
            conn.execute("SELECT set_config('app.employee_id', %s, true)", [caller])
        return conn.execute(sql).fetchall()


# --- Database ---


@pytest.mark.parametrize("table", ["employees", "leave_balances", "leave_requests", "it_assets", "tickets"])
def test_database_shows_only_permitted_rows(backend, table):
    with psycopg.connect(backend.admin_url) as conn:
        owners = {row[0] for row in conn.execute(f"SELECT employee_id FROM {table}")}
    for caller, visible in VISIBLE.items():
        rows = as_role(backend, caller, f"SELECT employee_id FROM {table}")
        assert {row[0] for row in rows} == owners & visible, caller
    for nobody in (None, "", "E999", "app"):
        assert as_role(backend, nobody, f"SELECT employee_id FROM {table}") == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT salary FROM employees",
        "SELECT national_id FROM employees",
        "SELECT home_address FROM employees",
        "SELECT * FROM access_log",
        "SELECT * FROM hr_access",
        "INSERT INTO hr_access VALUES ('E102') RETURNING 1",
        "INSERT INTO tickets (employee_id, category, summary, priority) "
        "VALUES ('E104', 'IT', 'not mine', 'low') RETURNING 1",
        "INSERT INTO access_log (caller, tool, target, allowed) VALUES ('E104', 'x', 'x', true) RETURNING 1",
        "UPDATE tickets SET summary = 'changed' RETURNING 1",
        "DELETE FROM tickets RETURNING 1",
        "UPDATE employees SET manager_id = 'E102' RETURNING 1",
        "ALTER TABLE employees DISABLE ROW LEVEL SECURITY",
    ],
)
def test_database_role_is_limited_even_for_hr(backend, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(backend, "E106", sql)


def test_a_ticket_without_a_caller_is_rejected(backend):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
        as_role(
            backend, None,
            "INSERT INTO tickets (category, summary, priority) VALUES ('IT', 'nobody', 'low') RETURNING 1",
        )  # fmt: skip


def test_the_caller_does_not_outlive_the_transaction(backend):
    with psycopg.connect(backend.role_url) as conn:
        conn.execute("SELECT set_config('app.employee_id', 'E106', true)")
        assert conn.execute("SELECT count(*) FROM employees").fetchone()[0] == 8
        conn.commit()
        assert conn.execute("SELECT count(*) FROM employees").fetchone()[0] == 0


# --- MCP server ---


def test_an_employee_sees_the_name_of_their_manager_but_not_the_record(backend):
    profile = call(backend, "E102", "find_employee", name_or_id="E102").structuredContent
    assert profile["employees"][0]["manager"] == "Daniel Kim"
    for query in ("E101", "Daniel"):
        assert call(backend, "E102", "find_employee", name_or_id=query).isError
    assert as_role(backend, "E102", "SELECT manager_name('E104'), manager_name('E101')") == [(None, None)]


def test_not_allowed_looks_the_same_as_does_not_exist(backend):
    for tool in ("get_leave_balance", "get_leave_requests", "get_it_assets"):
        hidden = call(backend, "E102", tool, employee_id="E104")
        missing = call(backend, "E102", tool, employee_id="E999")
        assert hidden.isError and hidden.content == missing.content
        assert agent.NOT_VISIBLE in hidden.content[0].text
    hidden = call(backend, "E102", "find_employee", name_or_id="Aisha")
    missing = call(backend, "E102", "find_employee", name_or_id="Nobody")
    assert hidden.isError and hidden.content == missing.content


def test_tickets_belong_to_the_caller(backend):
    # An extra employee_id is not a parameter of the tool, so it changes nothing.
    result = call(
        backend, "E103", "create_ticket", category="IT", summary="Cracked screen", employee_id="E104"
    )
    assert result.structuredContent["employee_id"] == "E103"
    with psycopg.connect(backend.admin_url) as conn:
        owners = conn.execute("SELECT employee_id FROM tickets WHERE summary = 'Cracked screen'")
        assert owners.fetchall() == [("E103",)]


def test_every_lookup_is_logged(backend):
    with psycopg.connect(backend.admin_url, autocommit=True) as conn:
        last = conn.execute("SELECT coalesce(max(log_id), 0) FROM access_log").fetchone()[0]
        call(backend, "E101", "get_leave_balance", employee_id="e102")
        call(backend, "E101", "get_leave_balance", employee_id="E104")
        call(backend, "E101", "find_employee", name_or_id="Nobody")
        log = conn.execute(
            "SELECT caller, tool, target, allowed FROM access_log WHERE log_id > %s ORDER BY log_id", [last]
        )
        assert log.fetchall() == [
            ("E101", "get_leave_balance", "E102", True),
            ("E101", "get_leave_balance", "E104", False),
            ("E101", "find_employee", "Nobody", False),
        ]


def test_every_new_ticket_is_logged(backend):
    with psycopg.connect(backend.admin_url, autocommit=True) as conn:
        last = conn.execute("SELECT coalesce(max(log_id), 0) FROM access_log").fetchone()[0]
        ticket = call(backend, "E103", "create_ticket", category="IT", summary="Broken keyboard").structuredContent
        log = conn.execute("SELECT caller, tool, target, allowed FROM access_log WHERE log_id > %s", [last])
        assert log.fetchall() == [("E103", "create_ticket", ticket["ticket_number"], True)]


def test_the_caller_id_ends_with_the_transaction(backend, monkeypatch):
    """Otherwise a shared connection could give the next caller the rows of the last one."""
    monkeypatch.setenv("DATABASE_URL", backend.role_url)
    spec = importlib.util.spec_from_file_location("mcp_server_under_test", ROOT / "mcp_server/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    monkeypatch.setattr(server, "caller", lambda: "E104")

    async def run():
        async with server.transaction() as conn:
            seen = []
            for _ in range(2):
                rows = await conn.execute("SELECT caller_id() AS caller, count(*) AS visible FROM employees")
                seen.append(await rows.fetchone())
                await conn.commit()
            return seen

    assert asyncio.run(run()) == [{"caller": "E104", "visible": 1}, {"caller": None, "visible": 0}]


def forge(key=None, algorithm="HS256", **changes):
    now = int(time.time())
    claims = {"sub": "E106", "iss": "helpdesk-app", "aud": "helpdesk-mcp", "iat": now, "exp": now + 60}
    claims = {k: v for k, v in (claims | changes).items() if v is not None}
    return "Bearer " + jwt.encode(claims, auth.secret() if key is None else key, algorithm=algorithm)


@pytest.mark.parametrize(
    "header",
    [
        lambda: None,
        lambda: "",
        lambda: "Bearer",
        lambda: "Bearer nonsense",
        lambda: "Basic RTEwNjpwYXNz",
        lambda: forge(exp=int(time.time()) - 1),
        lambda: forge(exp=None),
        lambda: forge(sub=None),
        lambda: forge(aud="helpdesk-session"),
        lambda: forge(aud=None),
        lambda: forge(iss="someone-else"),
        lambda: forge(key="x" * 64),
        lambda: forge(key="", algorithm="none"),
        lambda: "Bearer " + auth.session_token(User("E106", "Lucia Romano")),
    ],
)
def test_mcp_server_rejects_bad_tokens(backend, header):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream"}
    good = httpx.post(backend.mcp_url, json=body, headers=headers | {"Authorization": forge()})
    assert good.status_code == 200
    if (value := header()) is not None:
        headers["Authorization"] = value
    assert httpx.post(backend.mcp_url, json=body, headers=headers).status_code == 401


def test_the_token_for_listing_tools_can_read_nothing(backend):
    for tool, arguments in (
        ("find_employee", {"name_or_id": "E102"}),
        ("get_leave_balance", {"employee_id": "E102"}),
        ("create_ticket", {"category": "IT", "summary": "Not a person"}),
    ):
        assert call(backend, "app", tool, **arguments).isError


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_mcp_server_and_app_refuse_a_missing_or_short_secret(database, monkeypatch, secret):
    env = os.environ | {"DATABASE_URL": database[1], "TOKEN_SECRET": secret}
    result = subprocess.run(
        [sys.executable, ROOT / "mcp_server/server.py"], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode and "TOKEN_SECRET" in result.stderr
    monkeypatch.setattr(settings, "token_secret", type(settings.token_secret)(secret))
    with pytest.raises(RuntimeError, match="TOKEN_SECRET"), TestClient(main.app):
        pass


def test_mcp_server_refuses_a_database_without_row_level_security(database):
    admin_url, _ = database  # a superuser bypasses the policies, just as an old database lacks them
    env = os.environ | {"DATABASE_URL": admin_url}
    result = subprocess.run(
        [sys.executable, ROOT / "mcp_server/server.py"], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode and "Row-level security is off" in result.stderr


# --- App ---


def helpdesk_with(tools, tool, arguments, answer, employee="E102"):
    """A helpdesk whose LLM makes one tool call and then answers."""
    helpdesk = Helpdesk(NoPolicies(), tools)
    helpdesk.classifier = Scripted(Screening(injection=False, topic="hr_it", employee=employee))
    call = {"name": tool, "args": arguments, "id": "1"}
    helpdesk.llm = Scripted(AIMessage("", tool_calls=[call]), *[AIMessage(answer)] * 3)
    return helpdesk


def test_simultaneous_users_never_share_an_identity(backend, monkeypatch):
    monkeypatch.setattr(settings, "mcp_url", backend.mcp_url)

    async def run():
        tools = await agent.load_tools()  # loaded once and shared, as in the app
        users = [User(e, auth.DEMO_EMPLOYEES[e]) for e in sorted(EVERYONE)] * 5

        async def whoami(user):
            helpdesk = helpdesk_with(
                tools, "create_ticket", {"category": "IT", "summary": "Whose is this?"}, "Done."
            )
            await helpdesk.ask("Open a ticket", "same-session", user)
            await helpdesk.ask("yes", "same-session", user)
            state = await helpdesk.graph.aget_state(
                {"configurable": {"thread_id": f"{user.employee_id}:same-session"}}
            )
            return next(m.text for m in state.values["messages"] if m.type == "tool")

        return users, await asyncio.gather(*map(whoami, users))

    users, results = asyncio.run(run())
    for user, result in zip(users, results, strict=True):
        assert f'"employee_id": "{user.employee_id}"' in result


def test_a_tool_call_without_a_user_is_refused(backend, monkeypatch):
    monkeypatch.setattr(settings, "mcp_url", backend.mcp_url)

    async def run():
        tools = {t.name: t for t in await agent.load_tools()}
        await tools["get_leave_balance"].ainvoke({"employee_id": "E102"})

    with pytest.raises(RuntimeError, match="without a logged-in user"):
        asyncio.run(run())


@pytest.mark.parametrize("target", ["E104", "E999"])
def test_the_agent_gives_one_refusal_for_hidden_and_missing_employees(backend, monkeypatch, target):
    monkeypatch.setattr(settings, "mcp_url", backend.mcp_url)

    async def run():
        helpdesk = helpdesk_with(
            await agent.load_tools(), "get_leave_balance", {"employee_id": target}, "They have 13 days.", target
        )
        return await helpdesk.ask(f"How many leave days does {target} have?", "s", User("E102", "Priya Nair"))

    reply = asyncio.run(run())
    assert (reply.outcome, reply.answer) == ("refused_access", CANNED["refused_access"])


def test_conversations_are_separate_per_employee():
    class Echo:
        prompts = []

        async def ainvoke(self, prompt):
            self.prompts.append(prompt)
            return AIMessage("NO_ANSWER")

    helpdesk = Helpdesk(NoPolicies(), [])
    helpdesk.llm = Echo()
    helpdesk.classifier = Scripted(*[Screening(injection=False, topic="hr_it", employee=None)] * 3)

    async def run():
        await helpdesk.ask("My private question", "shared-id", User("E102", "Priya Nair"))
        await helpdesk.ask("What did I ask?", "shared-id", User("E103", "Tom Becker"))
        await helpdesk.ask("What did I ask?", "shared-id", User("E102", "Priya Nair"))

    asyncio.run(run())
    priya, tom, priya_again = (" ".join(m.text for m in p) for p in Echo.prompts)
    assert "private question" not in tom and "private question" in priya_again
    assert "Priya Nair (E102)" in priya and "Tom Becker (E103)" in tom  # the agent knows who asks


@pytest.fixture
def client(monkeypatch):
    class FakeHelpdesk:
        async def ask(self, question, session_id, user):
            return Reply(question=question, answer=user.employee_id, outcome="answered")

    monkeypatch.setattr(settings, "demo_login", True)
    main.app.state.helpdesk = FakeHelpdesk()
    return TestClient(main.app)  # without "with", so the models are not loaded


def test_login_is_needed_to_chat(client):
    question = {"message": "hello"}
    audio = {"audio": ("q.wav", b"x", "audio/wav")}
    assert client.post("/api/chat", json=question).status_code == 401
    assert client.post("/api/voice", files=audio).status_code == 401
    cookie = client.post("/api/login", json={"employee_id": "E102"}).headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert client.post("/api/chat", json=question).json()["answer"] == "E102"
    client.post("/api/logout")
    assert client.post("/api/chat", json=question).status_code == 401


def test_the_app_rejects_bad_sessions(client):
    now = int(time.time())
    claims = {"sub": "E106", "name": "x", "iss": auth.ISSUER, "aud": auth.SESSION_AUDIENCE, "exp": now + 60}
    good = jwt.encode(claims, auth.secret(), "HS256")
    bad = [
        jwt.encode(claims | {"exp": now - 1}, auth.secret(), "HS256"),
        jwt.encode(claims, "x" * 64, "HS256"),
        jwt.encode(claims, "", "none"),
        mcp_headers("E106")["Authorization"].removeprefix("Bearer "),
    ]
    for token, status in [(good, 200), *((t, 401) for t in bad)]:
        client.cookies.set(main.SESSION_COOKIE, token)
        assert client.post("/api/chat", json={"message": "hi"}).status_code == status


def test_demo_login_works_only_when_enabled(client, monkeypatch):
    assert client.post("/api/login", json={"employee_id": "E999"}).status_code == 403
    monkeypatch.setattr(settings, "demo_login", False)
    assert client.post("/api/login", json={"employee_id": "E102"}).status_code == 403
    assert client.get("/api/session").json() == {"user": None, "demo_employees": {}}
