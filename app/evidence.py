"""Checks that every sentence of a draft has evidence, and decides which records a question needs.

These are word and number comparisons, not understanding: they catch claims that no source mentions
and figures in the wrong role, but not every wrong conclusion. See "Known limits" in README.md.
"""

import json
import re
from collections.abc import Collection
from decimal import Decimal
from typing import Any

from langchain_core.messages import ToolMessage

from app.guardrails import EMAIL, LINK, is_clarifying_question, normalise, numbers, write_halves
from app.rag import Excerpt

LABEL = r"[A-Z]{2}-\d{2} §\d+"
CITATION = re.compile(rf"\[({LABEL})\]")
SHARED_BRACKET = re.compile(rf"\[({LABEL}(?:(?:,|;| and| &)? ?{LABEL})+)\]")

# --- Which records does a question need? ---

TOOL_FOR = {
    "profile": "find_employee",
    "leave_balance": "get_leave_balance",
    "leave_requests": "get_leave_requests",
    "equipment": "get_it_assets",
}
_LEAVE = r"(?:leave|holidays?|vacation|sick days?|days off|time off|pto)"
_DEVICE = r"(?:laptops?|monitors?|screens?|devices?|equipment|computers?|phones?|keyboards?|headsets?|hardware)"
# Questions about the user's own records. The classifier finds more; these never depend on it.
OWN_RECORDS = [
    (records, re.compile(pattern, re.I))
    for records, pattern in (
        ({"leave_balance", "leave_requests"}, rf"\bmy (?:\w+ ){{0,3}}{_LEAVE}\b"),
        ({"leave_balance"}, rf"\b{_LEAVE}\b.{{0,40}}\b(?:do|have|did|can) I\b.{{0,20}}\b(?:have|got|left|used|taken|remaining)\b"),
        ({"leave_balance"}, rf"\bI(?:'ve| have)?\b.{{0,20}}\b(?:have|used|taken|got)\b.{{0,30}}\b{_LEAVE}\b"),
        ({"leave_balance"}, r"\b(?:can|could|may) I\b.{0,20}\btake\b.{0,30}\b(?:days?|weeks?)\b"),
        ({"equipment"}, rf"\bmy (?:\w+ ){{0,3}}{_DEVICE}\b"),
        ({"equipment"}, rf"\b(?:which|what|how many) (?:\w+ ){{0,2}}{_DEVICE}\b.{{0,20}}\b(?:I|me)\b"),
        ({"equipment"}, rf"\b{_DEVICE}\b.{{0,20}}\b(?:assigned|issued|given) to me\b"),
        ({"profile"}, r"\bmy (?:\w+ )?(?:job title|title|role|position|manager|boss|department|team|office|"
                      r"location|hire date|start date|employee id|profile)\b"),
        ({"profile"}, r"\b(?:was|did|have|am) I (?:been )?(?:hired|join(?:ed)?|start(?:ed)?|work(?:ed|ing)?|employed)\b"),
        ({"profile"}, r"\b(?:who|whom) do I report to\b|\b(?:which|what) (?:department|team|office) (?:am|do) I\b"),
    )
]  # fmt: skip
TICKET_REQUEST = re.compile(r"\b(?:open|raise|create|file|log|submit)\b.{0,30}\bticket\b", re.I)
OWN = re.compile(r"\b(?:I|I'm|I've|me|my|mine|myself)\b", re.I)


def own_records(question: str) -> set[str]:
    """The user's own records that the question is about."""
    if TICKET_REQUEST.search(question):  # "my screen is cracked, open a ticket"
        return set()
    return {record for records, pattern in OWN_RECORDS if pattern.search(question) for record in records}


# --- What does a sentence claim? ---

_WHOSE = r"\b(?:your|his|her|their|\w+'s)"
# A statement about a person's record, and the lookup it needs. A policy cannot prove it.
RECORD_CLAIMS = {
    tool: re.compile(pattern, re.I)
    for tool, pattern in {
        "get_leave_balance": r"\b(?:have|has|'ve)\b.*\bdays?\b.*\b(?:left|remain\w*|available)\b"
        r"|\b(?:have|has|'ve) (?:already )?(?:used|taken)\b"
        rf"|{_WHOSE} (?:\w+ ){{0,3}}(?:balance|leave|days) (?:is|are) \d",
        "get_leave_requests": r"\b(?:requests?|leave|holiday|vacation|time off|absence)\b.*?"
        r"\b(?:is|was|are|were|been|got)\b (?:\w+ )?(?:approved|pending|rejected|declined|denied|granted|confirmed)\b"
        r"|\b(?:have|has) (?:a|an|no|one|two|\d+) (?:\w+ ){0,3}requests?\b",
        "get_it_assets": rf"{_WHOSE} (?:\w+ ){{0,2}}{_DEVICE}\b.*?\b(?:is|was)\b"
        r"(?! (?:\w+ )?(?:lost|stolen|damaged|broken|faulty|replaced)\b)"
        rf"|\byou have (?:been assigned )?(?:a|an|no|one|two|\d+) (?:\w+ ){{0,3}}{_DEVICE}\b",
        "find_employee": r"\byou (?:were|are) (?:hired|employed)\b|\byou (?:joined|started|work (?:in|as|at)|report to)\b"
        rf"|{_WHOSE} (?:manager|boss|job title|title|role|department|team|hire date|start date|location|office) is "
        r"(?-i:[A-Z\d]|an? |the )",
    }.items()
}
# "You have no leave left" is a claim as well, and not what missing data means.
NOTHING_LEFT = re.compile(r"\b(?:have|has) no\b.*\b(?:leave|days)\b|\ball (?:of )?(?:your|his|her|their)\b.*\b(?:leave|days)\b", re.I)
CONDITION = re.compile(r"\b(?:if|once|when|after|until|unless|before|whether)\b", re.I)

# Words that belong to a tool's results without appearing in them.
TOOL_WORDS = {
    "find_employee": "hired joined start date works manager reports department job title role location office employee",
    "get_leave_balance": "annual sick leave days left remaining used taken entitled balance year holiday unused available",
    "get_leave_requests": "leave request holiday approved pending rejected start end status booked next upcoming time off",
    "get_it_assets": "laptop monitor equipment device assigned asset tag model months old company",
    "create_ticket": "ticket open opened created category priority summary status number",
}

# Sentences without a fact: what the assistant cannot do, what the sources leave out, and a closing line.
NO_FACT = re.compile(
    r"(?:(?:sorry|unfortunately),? )?(?:but )?(?:"
    r"I (?:can't|cannot|can not|don't|do not|couldn't|could not|am unable to|am not able to)\b(?! (?:believe|help but))"
    r"|(?:the |these |your )?(?:policy |policies |company )*(?:excerpts?|polic(?:y|ies)|sources?) (?:do|does)(?: not|n't) "
    r"(?:cover|mention|say|state|include|specify|address)\b"
    r")(?:(?!\b(?:because|since|but|although|though|however|as)\b)[^.!?;:])*[.!]?"
    # "Contact HR for details", but not "Contact HR to claim your free gym membership".
    r"|(?:please )?(?:contact|ask|check with|speak to|talk to|consult) (?:HR|IT(?: security)?|your manager|"
    r"the (?:HR|IT) (?:team|department|helpdesk))"
    r"(?: (?:for|about) (?:more |further |the )?(?:details|information|help|guidance|it|this))?[.!]?",
    re.I,
)
CLOSING = re.compile(
    r"(?:is there )?anything else(?: (?:that )?(?:I can|you need|you would like).*)?\?"
    r"|(?:can|may|how can) I help (?:you )?with anything else\?",
    re.I,
)
STOP = set(
    "the and are was were has have had for from with that this these those there their them they you your yours our "
    "his her him she its not but can cannot may must will would should could does did done been being into onto than "
    "then also only just any all some each per about under according policy states stated says said yes please sure "
    "make need needs let know see get gets got when what which who whom how why where while since because however "
    "enough sufficient above below therefore other more most less very own out off over yet still already currently reach contact take takes give "
    "gives use uses using based within after before between during one two three four five six seven eight nine ten "
    "january february march april june july august september october november december"
    " monday tuesday wednesday thursday friday saturday sunday".split()
)
LIMIT = re.compile(r"\b(?:not|no|cannot|only|exceeds?|more than|less than|at most|maximum|limit)\b|n't\b", re.I)


def _words(text: str) -> set[str]:
    """The words that carry the meaning, cut so that "carried" equals "carry"."""
    found = set()
    for word in re.findall(r"[a-z]{3,}", LINK.sub(" ", EMAIL.sub(" ", text)).lower()):
        if word not in STOP:
            found.add(re.sub(r"(?:ies|ied|y)$", "i", word)[:5].removesuffix("s"))
    return found


def _overlap(words: set[str], text: str) -> float:
    return len(words & _words(text)) / len(words) if words else 1.0


def _tokens(text: str) -> str:
    return f" {' '.join(re.findall(r'[a-z0-9]+', text.lower()))} "


def _rows(message: ToolMessage, field: str) -> list[dict[str, Any]]:
    try:
        rows = json.loads(message.text).get(field, [])
    except (ValueError, AttributeError):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _balances(lookups: list[ToolMessage]) -> list[dict[str, Any]]:
    return [b for m in lookups if m.name == "get_leave_balance" for b in _rows(m, "balances")]


def missing_balance(lookups: list[ToolMessage]) -> str | None:
    """The note of mcp_server/server.py that there is no balance for this year."""
    if _balances(lookups):
        return None
    notes = (re.search(r"No leave balance is recorded for \d{4}\.", m.text) for m in lookups)
    return next((note[0] for note in notes if note), None)


# --- Numbers that are right without being written in a source ---

LIST_NUMBER = re.compile(r"^([ \t]*)(\d+)[.)][ \t]+", re.M)
_COUNT = r"\b(\d+|two|three|four|five|six|seven|eight|nine|ten)"
COUNTS = re.compile(
    rf"{_COUNT} (?:(?:other|company|assigned|different) )?"
    r"(?P<kind>laptop|monitor|phone|tablet|headset|keyboard|device|item|asset|piece)s?\b(?: of equipment)?"
    rf"|{_COUNT} (?:(?P<status>pending|approved|rejected) )?(?:annual |sick )?(?:leave |time off )?requests?\b",
    re.I,
)


def without_list_numbers(text: str) -> str:
    """Without the "1." and "2." of a numbered list, if they really count from one."""
    found = [int(number) for _, number in LIST_NUMBER.findall(text)]
    return LIST_NUMBER.sub(r"\1", text) if len(found) > 1 and found == [*range(1, len(found) + 1)] else text


def without_right_counts(text: str, lookups: list[ToolMessage]) -> str:
    """Without the counts that match a lookup: "2 devices" for a result with two of them."""

    def check(match: re.Match) -> str:
        count = next(iter(numbers(match[0])))
        if kind := (match["kind"] or "").lower():
            for message in (m for m in lookups if m.name == "get_it_assets"):
                rows = _rows(message, "assets")
                if kind not in ("device", "item", "asset", "piece"):
                    rows = [row for row in rows if row.get("asset_type") == kind]
                if len(rows) == count:
                    return kind
        else:
            for message in (m for m in lookups if m.name == "get_leave_requests"):
                status = (match["status"] or "").lower()
                rows = [r for r in _rows(message, "requests") if status in ("", r.get("status"))]
                if len(rows) == count:
                    return f"{status} request"
        return match[0]

    return COUNTS.sub(check, text)


def known_numbers(text: str) -> set[Decimal | str]:
    """The numbers of a source. "15:00" also proves "until 15"."""
    found = set(numbers(text))
    return found | {Decimal(n.split(":")[0]) for n in found if isinstance(n, str) and ":" in n}


_N = r"(?P<n>\d+(?:\.\d+)?)"
NUMBER_WORDS = "zero one two three four five six seven eight nine ten".split()
ROLES = {
    "remaining_days": (
        re.compile(rf"(?<!up to )(?<![\d.]){_N} (?:\w+ ){{0,4}}(?:left|remain\w*|available)\b", re.I),
        re.compile(rf"\b(?:remaining|left|available)\b(?: \w+){{0,4}} (?:is|are) {_N}", re.I),
    ),
    "used_days": (
        re.compile(rf"(?<![\d.]){_N} (?:\w+ ){{0,3}}(?:used|taken)\b", re.I),
        re.compile(rf"\b(?:used|taken) (?:up )?{_N}", re.I),
    ),
}


def _wrong_role(sentence: str, balances: list[dict[str, Any]]) -> bool:
    """True if the days used are given as the days left, or sick days as annual leave."""
    for number, word in enumerate(NUMBER_WORDS):
        sentence = re.sub(rf"\b{word}\b", str(number), sentence, flags=re.I)
    for field, patterns in ROLES.items():
        for match in (m for p in patterns for m in p.finditer(sentence)):
            kinds = [k for k in ("annual", "sick") if k in match[0].lower()]
            right = [b.get(field) for b in balances if len(kinds) != 1 or b.get("leave_type") == kinds[0]]
            if balances and float(match["n"]) not in right:
                return True
    return False


_M = r"(?P<m>\d+(?:\.\d+)?)[- ]?(?P<unit_m>day|week|month|year|hour)?"
COMPARISON = re.compile(
    rf"(?<![\d.$]){_N}[- ]?(?P<unit_n>day|week|month|year|hour)?[^\d.;]{{0,60}}?\b(?:is|are) (?P<no>not )?(?:still |also )?"
    r"(?P<how>(?:below|less than|under|within|above|more than|over|sufficient for|enough for)) "
    rf"(?:[a-z]+ ){{0,3}}{_M}",
    re.I,
)


def _wrong_comparison(sentence: str) -> bool:
    """True for "8.5 days, which is enough for a 9-day trip". Different units are not compared."""
    for match in COMPARISON.finditer(sentence):
        n, m, how = float(match["n"]), float(match["m"]), match["how"].lower()
        if match["unit_n"] and match["unit_m"] and match["unit_n"].lower() != match["unit_m"].lower():
            continue
        if how in ("below", "less than", "under"):
            right = n < m
        elif how == "within":
            right = n <= m
        elif how in ("above", "more than", "over"):
            right = n > m
        else:
            right = n >= m
        if right == bool(match["no"]):
            return True
    return False


# --- Checking a draft ---


def _split(draft: str) -> list[str]:
    """Sentences, each with the space that follows it, so that joining them gives the draft again."""
    # "... per year. [HR-01 §1]" cites the sentence before it.
    draft = re.sub(rf"([.!?])((?:\s*\[{LABEL}\])+)\.?(?=\s*$|\s+[A-Z\d])", r"\2\1", draft)
    draft = re.sub(rf"(?<=\S)(?<!\s)(\[{LABEL}\])", r" \1", draft)
    parts = re.split(r"((?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)\s+(?=[A-Z\d\[\"“(])|\s*\n+\s*)", draft)
    sentences, open_part = [], ""
    for text, space in zip(parts[::2], [*parts[1::2], ""]):
        open_part += text + space
        # "No." and "To do this:" belong to what follows.
        if text and not re.fullmatch(r"(?:yes|no|sorry|sure|certainly|of course)[.!,]|\s*\d+[.)]|.*:", text, re.I | re.S):
            sentences.append(open_part)
            open_part = ""
    return sentences + ([open_part] if open_part else [])


def _cite(sentence: str, label: str) -> str:
    body = sentence.rstrip()
    end = body[-1] if body[-1:] in ".!" else ""
    return f"{body.removesuffix(end) if end else body} [{label}]{end}{sentence[len(body):]}"


def uncite(text: str, keep: Collection[str] = ()) -> str:
    """Without the citations, except those to keep, and without words such as "according to" before them."""
    label = "".join(rf"(?!{re.escape(k)}\])" for k in keep) + LABEL
    source = r"(?:according to|under|per|as (?:per|stated in|described in))"
    text = re.sub(
        rf"\b(?=[A-Z])(?i:{source})(?:\s*\[{label}\])+(?!\s*\[),?\s+(\w)", lambda m: m[1].upper(), text
    )
    text = re.sub(rf",?\s*\b(?i:{source})(?:\s*\[{label}\])+(?!\s*\[)", "", text)
    return re.sub(rf"\s*\[{label}\]", "", text)


def prove(
    draft: str, excerpts: list[Excerpt], lookups: list[ToolMessage], question: str, leave_out: bool = False
) -> tuple[str, int]:
    """Returns the draft with corrected citations, and how many of its sentences have no evidence.
    `lookups` are the successful ones of this turn. With `leave_out`, sentences without evidence are
    dropped, unless the answer starts with one: then the rest may not make sense."""
    texts = {e.label: f"{e.title}\n{e.text}" for e in excerpts}
    records = "\n".join(f"{TOOL_WORDS.get(m.name, '')}\n{m.text}" for m in lookups)
    recorded = known_numbers("\n".join(m.text for m in lookups))
    asked = known_numbers(question)
    is_list = without_list_numbers(draft) != draft
    balances, succeeded = _balances(lookups), {m.name for m in lookups}
    no_balance = missing_balance(lookups)
    everything = _tokens("\n".join([*texts.values(), records]))

    def has_numbers(sentence: str, *labels: str) -> bool:
        used = set(numbers(without_right_counts(sentence, lookups)))
        known = recorded.union(*(known_numbers(texts[label]) for label in labels))
        if used <= known:
            return True
        # A number that only the user mentioned may be repeated to compare it, but not to agree with it.
        compared = bool(used & known) or LIMIT.search(sentence)
        return used <= known | asked and bool(compared)

    def check(sentence: str) -> str | None:
        cited = [label for label in CITATION.findall(sentence) if label in texts]
        plain = normalise(write_halves(uncite(sentence)))
        if is_list:
            plain = LIST_NUMBER.sub("", plain)
        # "You have 2 laptops" is wrong for one laptop, even if a 2 occurs somewhere else.
        if "get_it_assets" in succeeded and RECORD_CLAIMS["get_it_assets"].search(plain):
            if any(m["kind"] for m in COUNTS.finditer(without_right_counts(plain, lookups))):
                return None
        words = _words(plain)
        if plain.endswith("?"):
            return sentence if CLOSING.fullmatch(plain) or is_clarifying_question(plain) else None
        if NO_FACT.fullmatch(plain) and not numbers(plain):
            return sentence
        about_record = False
        for tool, claim in RECORD_CLAIMS.items():
            match = claim.search(plain)
            if match and tool in succeeded:
                about_record = True
            elif match and not CONDITION.search(plain[: match.end()]):
                return None
        if _wrong_role(plain, balances) or _wrong_comparison(plain):
            return None
        if no_balance and (RECORD_CLAIMS["get_leave_balance"].search(plain) or NOTHING_LEFT.search(plain)):
            return None
        if RECORD_CLAIMS["find_employee"].search(plain):
            names = re.findall(r"(?<=\s)[A-Z][a-z]+", plain)
            if not all(_tokens(name) in _tokens(records) or name.lower() in STOP for name in names):
                return None
        # The user does not get to write the answer.
        copied = _tokens(plain)
        if len(copied.split()) >= 3 and copied in _tokens(question) and copied not in everything:
            return None

        bare = uncite(sentence)
        from_records = bool(lookups) and has_numbers(plain) and _overlap(words, records) >= 0.5
        if about_record and from_records:
            return bare  # a policy is no source for a person's record
        own = "\n".join(texts[label] for label in cited)
        if cited and has_numbers(plain, *cited):
            if _overlap(words, own) >= 0.5:
                return sentence
            if lookups and _overlap(words, own) >= 0.25 and _overlap(words, own + records) >= 0.5:
                return sentence
        if from_records or (lookups and has_numbers(plain) and len(words) <= 1):
            return bare
        # Evidence that the LLM did not cite, or cited wrongly.
        best = max(texts, key=lambda label: _overlap(words, texts[label]), default=None)
        if best and words and has_numbers(plain, best):
            share = _overlap(words, texts[best])
            if share >= 0.6 or (lookups and share > 0 and _overlap(words, texts[best] + records) >= 0.5):
                return _cite(bare, best)
        return None

    checked = [(sentence, check(sentence)) for sentence in _split(draft)]
    if leave_out and checked and checked[0][1]:
        checked = [(sentence, proven) for sentence, proven in checked if proven]
    unproven = sum(proven is None for _, proven in checked)
    return "".join(proven or sentence for sentence, proven in checked).strip(), unproven
