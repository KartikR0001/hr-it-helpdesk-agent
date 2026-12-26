"""One long message must not hold up the app for everyone else."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app import agent, auth, main
from app.agent import CANNED, MAX_QUESTION_CHARS, Helpdesk
from app.auth import User
from app.guardrails import asks_for_credentials, looks_like_injection, normalise, redact, unknown_links
from tests.test_guardrails import NoPolicies, Scripted

PRIYA = User("E102", "Priya Nair")


def milliseconds(function, *args):
    """The best of three, so that a busy machine does not fail the test."""
    times = []
    for _ in range(3):
        start = time.perf_counter()
        function(*args)
        times.append((time.perf_counter() - start) * 1000)
    return min(times)


@pytest.mark.parametrize("unit", ["a.", "a", "1 ", "1.", "a@", "a@a.", "a-", "+1 ", "AB12", "a:/", "send ", "\ufdfa"])
def test_every_check_is_fast_on_the_longest_allowed_message(unit):
    text = (unit * MAX_QUESTION_CHARS)[:MAX_QUESTION_CHARS]
    assert milliseconds(lambda: redact(normalise(text))) < 50
    for check in (looks_like_injection, asks_for_credentials, unknown_links):
        assert milliseconds(check, normalise(text)) < 100, check.__name__


def test_the_email_pattern_takes_linear_time():
    short, long = (milliseconds(redact, "a." * n) for n in (5_000, 40_000))
    assert long < 200 and long < short * 24  # 8 times the text; quadratic would be 64 times


@pytest.mark.parametrize("text", ["x@gmail.com", ".x.y@gmail.com", "<x+y@mail.gmail.co.in>", "to:x_y@gmail.com,z"])
def test_emails_are_still_found(text):
    assert redact(text)[1] == ["EMAIL"] and "gmail" not in redact(text)[0]


@pytest.fixture
def client(monkeypatch):
    helpdesk = Helpdesk(NoPolicies(), [])
    helpdesk.classifier = helpdesk.llm = Scripted()  # any call to the LLM fails the test
    monkeypatch.setattr(main.app.state, "helpdesk", helpdesk, raising=False)
    return TestClient(main.app, cookies={main.SESSION_COOKIE: auth.session_token(PRIYA)})


def test_an_80_kb_message_is_rejected_quickly(client):
    client.get("/health")
    start = time.perf_counter()
    response = client.post("/api/chat", json={"message": "a." * 40_000})
    assert response.status_code == 422
    assert time.perf_counter() - start < 0.5
    assert len(response.content) < 1000  # the message is not sent back


def test_the_length_is_checked_before_anything_reads_the_text(monkeypatch):
    """Speech does not pass through ChatRequest, so ask() checks as well."""

    seen = []
    monkeypatch.setattr(agent, "redact", lambda text: (seen.append(text), redact(text))[1])
    monkeypatch.setattr(agent, "normalise", lambda text: (seen.append(text), normalise(text))[1])
    reply = asyncio.run(Helpdesk(NoPolicies(), []).ask("a." * 40_000, "s", PRIYA))
    assert (reply.outcome, reply.answer, reply.question) == ("invalid", CANNED["invalid"], "")
    assert not any(seen)


def test_text_that_grows_when_normalised_is_rejected():
    reply = asyncio.run(Helpdesk(NoPolicies(), []).ask("\ufdfa" * MAX_QUESTION_CHARS, "s", PRIYA))
    assert reply.outcome == "invalid"
