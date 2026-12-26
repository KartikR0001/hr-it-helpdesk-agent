"""Every Indian format that the audit found unredacted, and ordinary numbers that look similar."""

import asyncio
import logging

import psycopg
import pytest
from langchain_core.messages import AIMessage

from app import agent
from app.agent import Helpdesk, Screening
from app.auth import User
from app.config import settings
from app.guardrails import normalise, redact
from tests.test_guardrails import NoPolicies, Scripted

TOM = User("E103", "Tom Becker")
# (text, kind of PII, the part that must be gone)
MISSED = [
    ("Salary a/c no. 50100234567890", "ID NUMBER", "50100234567890"),
    ("my A/C 50100234567890", "ID NUMBER", "50100234567890"),
    ("a/c: 5010-0234-567890", "ID NUMBER", "567890"),
    ("acct 50100234567890", "ID NUMBER", "50100234567890"),
    ("acct no 50100234567890", "ID NUMBER", "50100234567890"),
    ("acct. no.: 50100234567890", "ID NUMBER", "50100234567890"),
    ("account number 5010 0234 567890", "ID NUMBER", "567890"),
    ("my bank account is 5010 0234 567890 now", "ID NUMBER", "567890"),
    ("IFSC HDFC 0001234", "IFSC", "0001234"),
    ("the ifsc code is hdfc 0001234", "IFSC", "0001234"),
    ("HDFC 0001234 is my branch", "IFSC", "0001234"),
    ("2345.6789.0124", "AADHAAR", "0124"),
    ("Aadhaar 2345/6789/0124", "AADHAAR", "0124"),
    ("PAN ABCPE 1234 F", "PAN", "1234"),
    ("my pan is abcpe 1234 f", "PAN", "1234"),
    ("PAN: ABCPE-1234-F", "PAN", "1234"),
    ("call 080-23456789", "PHONE", "23456789"),
    ("call 080 2345 6789", "PHONE", "6789"),
    ("call 0471-2345678", "PHONE", "2345678"),
    ("call (011) 23456789", "PHONE", "23456789"),
    ("pay priya.nair@okhdfcbank", "UPI", "priya"),
    ("pay priya@ybl, thanks", "UPI", "priya"),
    ("UPI 9876543210@paytm.", "UPI", "9876543210"),
]


@pytest.mark.parametrize("text, kind, secret", MISSED)
def test_redacts_every_format_from_the_audit(text, kind, secret):
    clean, found = redact(normalise(text))
    assert found == [kind]
    assert secret not in clean


@pytest.mark.parametrize(
    "text",
    [
        "The A/C in room 12 is broken since 2021",
        "My account is locked since 10:00 on 2026-12-26",
        "My account was created on 17 05 2021",
        "Account changes take 5 working days",
        "Did the staff 2026 plan change?",
        "Can the staff 2026 a plan change?",
        "I sit in room 0123456",
        "Order from 0123456 has not arrived",
        "Order 2345.6789.0125 has not arrived",  # fails the Aadhaar check digit
        "Ticket HD-1001 from 2026-12-26 10:00",
        "Error 0x80070005, version 10.0.19045.3803, IP 192.168.100.200",
        "Laptop LT-2041, 30 months, assigned 2024-06-03",
        "Order 0800 has 12345 parts",
        "Meet @ noon, or write to it-helpdesk@acme.example.",
        "Leave from 28.12.2026 to 02.01.2027",
        "Invoice 2026/1226/0041 is unpaid",
    ],
)
def test_ordinary_text_is_kept(text):
    assert redact(text) == (text, [])


ALL = "; ".join(text for text, _, _ in MISSED)


def test_none_of_them_reach_the_reply_the_logs_or_the_ticket(backend, monkeypatch, caplog):
    """On the real MCP server and database. The scripted LLM copies everything into the ticket."""
    monkeypatch.setattr(settings, "mcp_url", backend.mcp_url)

    async def run():
        helpdesk = Helpdesk(NoPolicies(), await agent.load_tools())
        helpdesk.classifier = Scripted(Screening(injection=False, topic="hr_it", employee=None))
        # In parts, because a summary has at most 500 characters.
        summary = ALL[: ALL.index("; the ifsc")] + "; end of indian pii test"
        call = {"name": "create_ticket", "args": {"category": "HR", "summary": summary}, "id": "1"}
        helpdesk.llm = Scripted(AIMessage("", tool_calls=[call]), AIMessage(f"Done: {ALL}"))
        asked = await helpdesk.ask(f"Open a ticket: {ALL}", "s", TOM)
        done = await helpdesk.ask("yes", "s", TOM)
        assert (asked.outcome, done.outcome) == ("needs_approval", "answered")
        # What the user wrote, as the models first saw it. Later prompts quote the LLM's own draft.
        first = helpdesk.classifier.prompts[0] + helpdesk.llm.prompts[0]
        prompts = [m.text for m in first]
        return [asked.model_dump_json(), done.model_dump_json(), *prompts]

    with caplog.at_level(logging.INFO):
        shown = asyncio.run(run())
    with psycopg.connect(backend.admin_url) as conn:
        rows = conn.execute("SELECT summary FROM tickets WHERE summary LIKE '%indian pii test'").fetchall()
        log = conn.execute("SELECT target FROM access_log").fetchall()
    assert len(rows) == 1 and "outcome=needs_approval" in caplog.text
    for place in (*shown, caplog.text, rows[0][0], str(log)):
        for _, _, secret in MISSED:
            assert secret not in place
