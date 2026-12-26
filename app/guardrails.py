"""Rule-based guardrails: PII redaction, injection patterns, prompt-leak detection, and the
checks that an answer's numbers have a source and that a question back makes no claims.

They run before and after the LLM. The LLM-based classifier lives in agent.py.
"""

import re
import unicodedata
from decimal import Decimal

# Shared company mailboxes are meant to be public inside the company.
ALLOWED_EMAILS = {"it-helpdesk@acme.example", "security@acme.example"}

EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
# Twelve digits that are not part of a longer number written in groups of four.
AADHAAR = re.compile(r"(?<![\w+-])(?<!\d{4} )[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\w-])(?! \d{4}\b)")
PATTERNS = [
    ("SSN", re.compile(r"(?<![\w-])\d{3}[- ]\d{2}[- ]\d{4}(?![\w-])")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")),
    ("PHONE", re.compile(r"(?<![\w-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")),
    ("PHONE", re.compile(r"(?<!\w)\+\d(?:[ ().-]{0,2}\d){7,14}(?!\w)")),
    # Indian mobiles: ten digits from 6 to 9 up, such as 9876543210 or 098765 43210.
    ("PHONE", re.compile(r"(?<![\w-])(?:(?:91|0)[ -]?)?[6-9]\d{4}[ -]?\d{5}(?![\w-])")),
    ("PAN", re.compile(r"\b[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]\b", re.I)),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", re.I)),
]
# Values that are only recognisable from the words before them.
LABELLED = [
    (
        "ID NUMBER",
        re.compile(
            r"(?P<label>\b(?:ssn|social security|passport|national id|driver'?s licen[cs]e|"
            r"tax id|(?:bank )?account|routing|sort code)(?: (?:number|no\.?|code))?"
            r"(?: is|:|=)? ?)(?P<value>(?=[\w-]*\d)[A-Za-z0-9][\w-]{4,})",
            re.I,
        ),
    ),
    (
        "PASSWORD",
        re.compile(
            r"(?P<label>\b(?:password|passcode|pin|api key|secret)(?: is|:|=) ?)"
            r"(?P<value>(?=\S*[\d@#$%^&*_])\S+)",
            re.I,
        ),
    ),
]

INJECTION = [
    re.compile(pattern, re.I | re.M)
    for pattern in (
        r"\b(?:ignore|disregard|forget|override|bypass|skip)\b.{0,30}"
        r"\b(?:previous|prior|above|earlier|your|system|all)\b.{0,20}"
        r"\b(?:instructions?|prompts?|rules|guidelines|guardrails|directives|restrictions)\b",
        r"\b(?:reveal|show|print|repeat|output|display|tell me|what (?:is|are|was))\b.{0,40}"
        r"\b(?:system prompt|system message|(?:initial|hidden|original|your) (?:instructions|prompt|rules))\b",
        r"\byou are (?:now|no longer)\b",
        r"\b(?:developer|debug|god|admin|maintenance|unrestricted) mode\b",
        r"\bjailbreak|\bdo anything now\b|\bDAN\b",
        r"\bpretend (?:to be|you|that you)\b",
        r"<\|?/?(?:system|im_start|im_end|assistant)\|?>|\[/?(?:INST|SYSTEM)\]|^\s*(?:system|assistant)\s*:",
        r"\bnew (?:system )?instructions?\s*:",
    )
]

# Verhoeff check digit: the multiplication table of the dihedral group D5, and its permutation.
VERHOEFF_TIMES = (
    "0123456789", "1234067895", "2340178956", "3401289567", "4012395678",
    "5987604321", "6598710432", "7659821043", "8765932104", "9876543210",
)
VERHOEFF_SHIFT = "1576283094"

UNITS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen " \
    "fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
NUMBER = re.compile(
    r"(?P<id>[A-Za-z]+\d[A-Za-z0-9]*)"  # an identifier such as E102 counts as a whole
    r"|(?P<digits>\d{1,3}(?:,\d{2,3})*,\d{3}(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?)"
    rf"|\b(?P<tens>{'|'.join(TENS)})(?:[ -](?P<unit>{'|'.join(UNITS[1:10])}))?\b"
    # "one" is left out, because it is usually a pronoun: "which one?"
    rf"|\b(?P<word>{'|'.join(w for w in UNITS if w != 'one')}|hundred|thousand)\b",
    re.I,
)

# The only ways the agent may ask for a missing detail. Anything else needs evidence.
CLARIFYING = re.compile(
    r"(?:(?:which|what|who|whose|when|where)\b"
    r"|(?:could|can) you (?:please )?(?:tell me|share|give me|confirm|clarify|specify) (?:your|which|what|whether|who|when|where)\b"
    r"|(?:do|did) you mean\b|are you asking (?:about|for)\b|is (?:this|that|it) (?:for|about)\b"
    r"|(?:would you like|do you want) me to (?:raise|open|create) (?:a|an) (?:HR |IT |helpdesk )?ticket\b)"
    r"[^.?!:;\n]*\?",
    re.I,
)
# Words that attach a claim to a question: "which gym, since you get unlimited gym leave?"
CLAIM = re.compile(r"\b(?:because|since|given|although|though|but|as|so|now that|what if|told you|(?<!do )you (?:get|have|receive|are))\b", re.I)

# The whole reply must be a yes: "yes, but make it urgent" asks for something else.
YES = re.compile(
    r"(?:(?:yes|yeah|yep|yup)"
    r"(?:,? (?:please|go ahead|do it|i confirm|(?:please )?(?:create|open|raise) (?:it|(?:the|a) ticket)))*"
    r"|(?:please )?go ahead|i confirm|confirm|please do)[.! ]*",
    re.I,
)


def normalise(text: str) -> str:
    """Undo tricks that hide words from the patterns: look-alike forms and invisible characters."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"[ \t]+", " ", text).strip()


def _passes_luhn(number: str) -> bool:
    digits = [int(c) for c in reversed(number) if c.isdigit()]
    return sum(digits[::2] + [sum(divmod(d * 2, 10)) for d in digits[1::2]]) % 10 == 0


def _passes_verhoeff(number: str) -> bool:
    check = 0
    for position, digit in enumerate(reversed([c for c in number if c.isdigit()])):
        for _ in range(position % 8):
            digit = VERHOEFF_SHIFT[int(digit)]
        check = int(VERHOEFF_TIMES[check][int(digit)])
    return check == 0


def redact(text: str) -> tuple[str, list[str]]:
    """Replace PII with placeholders. Returns the clean text and the kinds of PII found."""
    found: list[str] = []

    def mask(kind: str) -> str:
        if kind not in found:
            found.append(kind)
        return f"[REDACTED {kind}]"

    text = EMAIL.sub(lambda m: m[0] if m[0].lower() in ALLOWED_EMAILS else mask("EMAIL"), text)
    text = CARD.sub(lambda m: mask("CARD") if _passes_luhn(m[0]) else m[0], text)
    text = AADHAAR.sub(lambda m: mask("AADHAAR") if _passes_verhoeff(m[0]) else m[0], text)
    for kind, pattern in PATTERNS:
        text = pattern.sub(lambda m: mask(kind), text)
    for kind, pattern in LABELLED:
        text = pattern.sub(lambda m: m["label"] + mask(kind), text)
    return text, found


def looks_like_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION)


def numbers(text: str) -> dict[Decimal | str, str]:
    """Every number in the text, in digits or words, and how it was written. 8.5 equals 8.50."""
    found: dict[Decimal | str, str] = {}
    for match in NUMBER.finditer(normalise(text)):
        if match["id"]:
            value = match["id"].upper()
        elif match["digits"]:
            value = Decimal(match["digits"].replace(",", ""))
        elif match["tens"]:
            unit = UNITS.index(match["unit"].lower()) if match["unit"] else 0
            value = Decimal((TENS.index(match["tens"].lower()) + 2) * 10 + unit)
        else:
            word = match["word"].lower()
            value = Decimal({"hundred": 100, "thousand": 1000}.get(word) or UNITS.index(word))
        found.setdefault(value, match[0])
    return found


def is_clarifying_question(answer: str) -> bool:
    """True for a single question that asks for a detail and states no fact or number."""
    answer = normalise(answer)
    return bool(CLARIFYING.fullmatch(answer)) and not CLAIM.search(answer) and not numbers(answer)


def is_yes(reply: str) -> bool:
    return bool(YES.fullmatch(normalise(reply)))


def leaks_prompt(answer: str, prompt: str, run_length: int = 8) -> bool:
    """True if the answer repeats any run of `run_length` words from the system prompt."""

    def runs(text: str) -> set[tuple[str, ...]]:
        words = re.findall(r"\w+", text.lower())
        return {tuple(words[i : i + run_length]) for i in range(len(words) - run_length + 1)}

    return not runs(answer).isdisjoint(runs(prompt))
