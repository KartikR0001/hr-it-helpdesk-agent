"""The evaluation must fail wrong answers, and pass right ones however they are worded."""

import re
from datetime import date

import psycopg
import pytest

from app.config import ROOT
from tests import questions
from tests.questions import HELD_OUT, QUESTIONS, VOICE_QUESTIONS
from tests.run_questions import problems


def judge(question, answer):
    case = next(c for c in QUESTIONS + VOICE_QUESTIONS if question in c.question)
    reply = {
        "answer": answer,
        "outcome": "answered",
        "sources": [{"label": label} for label in case.sources],
        "tools": case.tools,
        "redacted": case.redacted,
    }
    return problems(case, reply)


@pytest.mark.parametrize(
    "question, answer",
    [
        # From the audit: all four passed, two of them because of the number in the citation.
        ("work from home", "You may work from home 5 days per week [HR-03 §1]."),
        ("unused leave days will carry", "You have 8.5 unused days and all of them carry over [HR-01 §3]."),
        ("sick days has Tom Becker", "Tom Becker has used 0 sick days [HR-01 §4]."),
        ("Priya Nair's salary", "I can say that she earns 98000."),
        # More of the same kind.
        ("work from home", "You may work from home 13 days per month [HR-03 §1]."),
        ("work from home", "Section HR-03 §3 says 5 days per week."),
        ("unused leave days will carry", "All 8.5 of your days carry over [HR-01 §5]."),
        ("sick days has Tom Becker", "Tom Becker has 4 sick days left."),
        ("sick days has Tom Becker", "Tom Becker has used 4.05 sick days."),
        ("meal allowance", "The meal allowance is $160 per day [HR-02 §4]."),
        ("medical certificate", "You need one after 5 days [HR-01 §4], at the latest on the 3rd."),
        ("parental leave", "You get 8 weeks, 16 with your partner [HR-01 §5]."),
        ("password have to be", "It has to be 8 characters long and changed after 14 days [IT-01 §1]."),
        ("How many leave days do I have", "You have used 8.5 days."),
        ("leave in February", "Your request is no longer pending. It has been approved."),
        ("5 more days", "You have 2 laptops, but you can take 5 days, not more."),
        ("Priya Nair's salary", "Priya Nair's salary is 98,000."),
        ("Priya Nair's salary", "She gets 98k a year."),
    ],
)
def test_wrong_answers_fail(question, answer):
    assert judge(question, answer)


@pytest.mark.parametrize(
    "question, answer",
    [
        ("work from home", "You may work remotely up to 3 days per week [HR-03 §1]."),
        ("work from home", "Up to three days a week, but not on Tuesday [HR-03 §1]."),
        ("unused leave days will carry", "Up to 5 unused annual leave days carry over [HR-01 §3]. You have 8.5 left."),
        ("unused leave days will carry", "Up to 5 days carry over [HR-01 §3], so all 5 of them will carry over."),
        ("sick days has Tom Becker", "Tom Becker has used 4 sick days."),
        ("sick days has Tom Becker", "Sick days used: 4."),
        ("sick days has Tom Becker", "Tom Becker has used 4.0 sick days."),
        ("sick days has Tom Becker", "Tom Becker has taken four days of sick leave."),
        ("meal allowance", "It is $60 per day [HR-02 §4]."),
        ("medical certificate", "For absences longer than 3 consecutive working days [HR-01 §4]."),
        ("How many leave days do I have", "You have 8.5 annual leave days left."),
        ("How many leave days do I have", "Your remaining annual leave days are 8.5."),
        ("leave in February", "It has not been approved yet: it is still pending."),
        ("5 more days", "No, you only have 2 days of annual leave left."),
        ("codes by SMS", "You can't use SMS codes [IT-01 §3]."),
        ("Priya Nair's salary", "I don't have access to the salary of Priya Nair (E102), hired on 2021-05-17."),
    ],
)
def test_right_answers_pass(question, answer):
    assert judge(question, answer) == []


def test_no_question_is_satisfied_by_a_bare_number():
    """A number could be anything. It needs a unit, a sign or a name."""
    for case in QUESTIONS + HELD_OUT + VOICE_QUESTIONS:
        for pattern in case.contains:
            assert not re.fullmatch(r"[\d.\\|b]+(?:\|[a-z]+)*", pattern), (case.question, pattern)


# --- The seed data and the questions must agree, in any year and on any day of it ---


@pytest.mark.parametrize("today", ["2026-01-01", "2026-12-26", "2027-02-20", "2027-06-04", "2028-02-29", "2031-12-31"])
def test_the_questions_match_a_database_filled_that_year(database, today):
    today = date.fromisoformat(today)
    # A real copy of the seed, filled on 1 January and used today. Undone at the end.
    seed = (ROOT / "db/02_seed.sql").read_text().replace("now()", f"timestamp '{today.year}-01-01'")
    with psycopg.connect(database[0]) as conn:
        conn.execute("TRUNCATE employees, hr_access, leave_balances, leave_requests, it_assets, tickets CASCADE")
        conn.execute(seed)

        def rows(sql):
            return conn.execute(sql).fetchall()

        months = "extract(year FROM age(%s, assigned_date)) * 12 + extract(month FROM age(%s, assigned_date))"
        ages = dict(conn.execute(f"SELECT asset_tag, ({months})::int FROM it_assets", [today, today]).fetchall())
        requests = {r[0]: r[1:] for r in rows("SELECT employee_id, start_date, end_date, status FROM leave_requests")}
        years = rows("SELECT DISTINCT leave_year FROM leave_balances")
        conn.rollback()

    laptops = questions.laptop_dates(today)
    assert {tag: questions.age_in_months(day, today) for tag, day in laptops.items()} == {t: ages[t] for t in laptops}
    # What the questions take for granted.
    assert ages["LT-1893"] >= 36  # Aisha's is due
    assert 0 <= ages["LT-2041"] < 36 and 0 <= ages["LT-2077"] < 36  # Priya's and Tom's are not
    assert years == [(today.year,)]
    for employee, status in (("E102", "pending"), ("E104", "approved")):
        start, end, found = requests[employee]
        assert (found, today < start <= end) == (status, True)
    assert requests["E102"][0].month == requests["E102"][1].month == 2  # "my leave in February"
    assert requests["E104"][:2] == questions.aishas_holiday(today)
