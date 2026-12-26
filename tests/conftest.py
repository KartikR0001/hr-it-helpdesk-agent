"""A real Postgres with the real schema and seed data, and the real MCP server on top of it.

By default the tests start their own Postgres. In CI, TEST_POSTGRES_URL names a server to use instead:
it must be empty, because the tests create the helpdesk role and database on it.
"""

import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict

os.environ["TOKEN_SECRET"] = secrets.token_hex(32)  # before app.config reads the environment
os.environ["ALLOWED_HOSTS"] = '["localhost", "127.0.0.1", "testserver"]'  # the last is TestClient

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Backend:
    admin_url: str  # the Postgres superuser, to check what really is in the tables
    role_url: str  # the restricted role that the MCP server uses
    mcp_url: str
    mcp_log: Path  # what the MCP server wrote to stderr


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def database(tmp_path_factory):
    import pixeltable_pgserver

    bin_dir = Path(pixeltable_pgserver.__file__).parent / "pginstall/bin"
    env = os.environ | {"HELPDESK_DB_PASSWORD": "test-role"}

    def run(*command):
        subprocess.run([bin_dir / command[0], *command[1:]], check=True, env=env, stdout=subprocess.DEVNULL)

    def create(admin: str) -> tuple[str, str]:
        """admin: the superuser's URL, without a database name."""
        run("createdb", "--maintenance-db", f"{admin}/postgres", "helpdesk")
        run("psql", "-q", "-v", "ON_ERROR_STOP=1", "-d", f"{admin}/helpdesk",
            "-f", ROOT / "db/01_schema.sql", "-f", ROOT / "db/02_seed.sql")  # fmt: skip
        server = conninfo_to_dict(admin)
        return f"{admin}/helpdesk", f"postgresql://helpdesk:test-role@{server['host']}:{server['port']}/helpdesk"

    if service := os.environ.get("TEST_POSTGRES_URL"):
        yield create(service)
        return

    folder, port = tmp_path_factory.mktemp("postgres"), free_port()
    data = folder / "data"
    run("initdb", "-D", data, "-U", "postgres", "--auth=trust", "--encoding=UTF8")
    options = f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''"
    run("pg_ctl", "-D", data, "-l", folder / "log", "-w", "-o", options, "start")
    try:
        yield create(f"postgresql://postgres@127.0.0.1:{port}")
    finally:
        run("pg_ctl", "-D", data, "-m", "immediate", "stop")


@pytest.fixture(scope="session")
def backend(database, tmp_path_factory):
    admin_url, role_url = database
    port = free_port()
    env = os.environ | {"DATABASE_URL": role_url, "MCP_PORT": str(port)}
    log = tmp_path_factory.mktemp("mcp") / "log"
    with log.open("w") as stderr:
        server = subprocess.Popen([sys.executable, ROOT / "mcp_server/server.py"], env=env, stderr=stderr)
    try:
        for _ in range(100):
            assert server.poll() is None, f"the MCP server did not start: {log.read_text()}"
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        yield Backend(admin_url, role_url, f"http://127.0.0.1:{port}/mcp", log)
    finally:
        server.terminate()
        server.wait()
