"""The app answers only to its own host names, so a website cannot reach it by DNS rebinding."""

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import Settings, settings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "demo_login", True)
    return TestClient(main.app)


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.evil.example", ""]
)
def test_an_unknown_host_is_refused(client, host):
    for request in (
        lambda: client.get("/", headers={"Host": host}),
        lambda: client.get("/api/session", headers={"Host": host}),
        lambda: client.post("/api/login", json={"employee_id": "E106"}, headers={"Host": host}),
    ):
        response = request()
        assert response.status_code == 400
        assert not response.cookies


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "localhost"])
def test_the_apps_own_hosts_are_accepted(client, host):
    response = client.post("/api/login", json={"employee_id": "E106"}, headers={"Host": host})
    assert response.status_code == 200


def test_only_this_machine_is_allowed_by_default(monkeypatch):
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)  # the tests add their own host
    assert Settings().allowed_hosts == ["localhost", "127.0.0.1"]


def test_the_hosts_come_from_the_config(monkeypatch):
    monkeypatch.setenv("ALLOWED_HOSTS", '["helpdesk.acme.example"]')
    assert Settings().allowed_hosts == ["helpdesk.acme.example"]
