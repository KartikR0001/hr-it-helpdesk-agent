"""A leave balance is only ever the one of the current year."""

import json
from datetime import date

import psycopg
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent import Helpdesk
from tests.test_permissions import call

YEAR = date.today().year
MISSING = f"No leave balance is recorded for {YEAR}."


@pytest.fixture
def move_balances(backend):
    """Changes the year of Ben's balances, as in a database that was filled last year."""

    def move(years):
        with psycopg.connect(backend.admin_url) as conn:
            conn.execute("UPDATE leave_balances SET leave_year = leave_year + %s WHERE employee_id = 'E107'", [years])

    moved = []
    yield lambda years: (move(years), moved.append(years))
    for years in moved:
        move(-years)


def balance(backend, caller="E107"):
    return call(backend, caller, "get_leave_balance", employee_id="E107").structuredContent


def test_the_current_year_is_returned(backend):
    result = balance(backend)
    assert [(b["leave_type"], b["leave_year"], b["remaining_days"]) for b in result["balances"]] == [
        ("annual", YEAR, 6.0), ("sick", YEAR, 9.0),
    ]  # fmt: skip
    assert "note" not in result


@pytest.mark.parametrize("years", [-1, 1])
def test_another_year_is_not_passed_off_as_this_one(backend, move_balances, years):
    move_balances(years)
    result = balance(backend)
    assert (result["balances"], result["note"]) == ([], MISSING)


def test_a_missing_balance_is_no_way_around_the_permissions(backend, move_balances):
    move_balances(-1)
    assert call(backend, "E102", "get_leave_balance", employee_id="E107").isError


@pytest.mark.parametrize(
    "draft",
    [
        "NO_ANSWER",
        "You have no leave left.",  # not the same as no data
        "You have 0 days left.",
        "You have 6 days left.",
        "You have used all your annual leave.",
        MISSING,
    ],
)
def test_the_user_is_told_that_there_is_no_data(draft):
    data = {"employee_id": "E107", "balances": [], "note": MISSING}
    lookup = ToolMessage(json.dumps(data), name="get_leave_balance", tool_call_id="1")
    state = {"messages": [HumanMessage("question"), lookup, AIMessage(draft)], "excerpts": [], "needs_lookup": True}
    outcome, answer, sources = Helpdesk.check_answer(draft, state)
    assert (outcome, [s.title for s in sources]) == ("answered", ["get_leave_balance"])
    assert answer.startswith(MISSING)
