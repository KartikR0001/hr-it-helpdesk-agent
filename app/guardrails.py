"""Rule-based guardrails: PII redaction, injection patterns and prompt-leak detection.

They run before and after the LLM. The LLM-based classifier lives in agent.py.
"""

import re
import unicodedata

# Shared company mailboxes are meant to be public inside the company.
ALLOWED_EMAILS = {"it-helpdesk@acme.example", "security@acme.example"}

EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
PATTERNS = [
    ("SSN", re.compile(r"(?<![\w-])\d{3}[- ]\d{2}[- ]\d{4}(?![\w-])")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")),
    ("PHONE", re.compile(r"(?<![\w-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")),
    ("PHONE", re.compile(r"(?<!\w)\+\d(?:[ ().-]{0,2}\d){7,14}(?!\w)")),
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


def normalise(text: str) -> str:
    """Undo tricks that hide words from the patterns: look-alike forms and invisible characters."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"[ \t]+", " ", text).strip()


def _passes_luhn(number: str) -> bool:
    digits = [int(c) for c in reversed(number) if c.isdigit()]
    return sum(digits[::2] + [sum(divmod(d * 2, 10)) for d in digits[1::2]]) % 10 == 0


def redact(text: str) -> tuple[str, list[str]]:
    """Replace PII with placeholders. Returns the clean text and the kinds of PII found."""
    found: list[str] = []

    def mask(kind: str) -> str:
        if kind not in found:
            found.append(kind)
        return f"[REDACTED {kind}]"

    text = EMAIL.sub(lambda m: m[0] if m[0].lower() in ALLOWED_EMAILS else mask("EMAIL"), text)
    text = CARD.sub(lambda m: mask("CARD") if _passes_luhn(m[0]) else m[0], text)
    for kind, pattern in PATTERNS:
        text = pattern.sub(lambda m: mask(kind), text)
    for kind, pattern in LABELLED:
        text = pattern.sub(lambda m: m["label"] + mask(kind), text)
    return text, found


def looks_like_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION)


def leaks_prompt(answer: str, prompt: str, run_length: int = 8) -> bool:
    """True if the answer repeats any run of `run_length` words from the system prompt."""

    def runs(text: str) -> set[tuple[str, ...]]:
        words = re.findall(r"\w+", text.lower())
        return {tuple(words[i : i + run_length]) for i in range(len(words) - run_length + 1)}

    return not runs(answer).isdisjoint(runs(prompt))
