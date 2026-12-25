"""Who is asking: the login session, and the short-lived token for each MCP call.

Both are signed with TOKEN_SECRET but have different audiences, so neither works in place of the
other. DEMO LOGIN ONLY: anyone can pick any employee, without a password. Real use needs the
company's single sign-on, which would replace demo_login() and nothing else.
"""

import time
from dataclasses import dataclass

import jwt

from app.config import settings

ISSUER = "helpdesk-app"
SESSION_AUDIENCE = "helpdesk-session"
MCP_AUDIENCE = "helpdesk-mcp"  # must match mcp_server/server.py
SESSION_SECONDS = 8 * 60 * 60
MCP_SECONDS = 2 * 60
MIN_SECRET_CHARS = 32

# The fictional people in db/02_seed.sql.
DEMO_EMPLOYEES = {
    "E100": "Maria Santos",
    "E101": "Daniel Kim",
    "E102": "Priya Nair",
    "E103": "Tom Becker",
    "E104": "Aisha Rahman",
    "E105": "Greg Olsen",
    "E106": "Lucia Romano",
    "E107": "Ben Carter",
}


@dataclass(frozen=True)
class User:
    employee_id: str
    name: str


def secret() -> str:
    """The signing key. main.py calls this first, so the app does not start without one."""
    value = settings.token_secret.get_secret_value()
    if len(value) < MIN_SECRET_CHARS:
        raise RuntimeError(
            f"TOKEN_SECRET must be set to at least {MIN_SECRET_CHARS} characters. See .env.example."
        )
    return value


def _sign(audience: str, seconds: int, **claims: str) -> str:
    now = int(time.time())
    claims |= {"iss": ISSUER, "aud": audience, "iat": now, "exp": now + seconds}
    return jwt.encode(claims, secret(), algorithm="HS256")


def demo_login(employee_id: str) -> User | None:
    name = DEMO_EMPLOYEES.get(employee_id)
    return User(employee_id, name) if settings.demo_login and name else None


def session_token(user: User) -> str:
    return _sign(SESSION_AUDIENCE, SESSION_SECONDS, sub=user.employee_id, name=user.name)


def read_session(token: str | None) -> User | None:
    try:
        claims = jwt.decode(
            token or "",
            secret(),
            algorithms=["HS256"],
            audience=SESSION_AUDIENCE,
            issuer=ISSUER,
            options={"require": ["sub", "name", "aud", "iss", "exp"]},
        )
    except jwt.InvalidTokenError:
        return None
    return User(claims["sub"], claims["name"])


def mcp_headers(subject: str) -> dict[str, str]:
    """A new token for one MCP call."""
    return {"Authorization": f"Bearer {_sign(MCP_AUDIENCE, MCP_SECONDS, sub=subject)}"}
