"""Deterministic checks on a reply draft. They run on model output and on human edits alike.

Every amount, deadline, number and link in the reply must also occur in one of the cited
knowledge base files. This proves the value exists there, not that it is used correctly.
"""

import re
import unicodedata

from app import kb

MAX_REPLY = 4000

_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
          "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
          "eighteen", "nineteen"]  # fmt: skip
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_WORDS = {w: n for n, w in enumerate(_UNITS)} | {w: (n + 2) * 10 for n, w in enumerate(_TENS)}
_WORDS["hundred"] = 100

_NUM = r"\d+(?:[.,]\d+)*"
_CUR = {"€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
        "$": "USD", "usd": "USD", "dollar": "USD", "dollars": "USD",
        "£": "GBP", "gbp": "GBP", "pound": "GBP", "pounds": "GBP",
        "zł": "PLN", "pln": "PLN", "chf": "CHF", "bucks": "USD"}  # fmt: skip
_CUR_RE = r"(?:€|\$|£|zł|(?<![a-z])(?:eur|euros?|usd|dollars?|bucks|gbp|pounds?|pln|chf)(?![a-z]))"
_TIME_UNIT = r"(?:(?:business|working|calendar)[\s-]+)?(?:minute|min|hour|hr|day|week|month|year)s?"
_MONTH = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
)
_TLD = r"(?:com|net|org|io|co|pl|eu|info|biz|app|dev|ly|me|xyz|ai|de|uk|us|example|test)"


def _number(raw: str) -> str:
    raw = re.sub(r",(?=\d{3}\b)", "", raw).replace(",", ".")
    return raw.rstrip("0").rstrip(".") if "." in raw else raw


def _money(m: re.Match) -> str:
    scale = {"k": "000", "m": "000000"}.get(m["scale"] or "", "")
    return f"{_CUR[m['c']]} {_number(m['n'])}{scale}"


def _duration(m: re.Match) -> str:
    unit = re.sub(r"[\s-]+", " ", m["u"]).removesuffix("s")
    unit = re.sub(r"\bmin$", "minute", re.sub(r"\bhr$", "hour", unit))
    return f"{_number(m['n'])} {unit.replace('working', 'business')}"


# Order matters: each match is removed before the next pattern runs.
_PATTERNS = [
    ("link", r"(?:https?://|www\.|mailto:)[^\s<>()\[\]\"']+", None),
    ("link", r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", None),
    ("link", rf"\b(?:[a-z0-9-]+\.)+{_TLD}\b(?:/[^\s<>()\[\]\"']*)?", None),
    ("date", r"\b\d{4}-\d\d-\d\d\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", None),
    ("date", rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b", None),
    ("date", rf"\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b", None),
    ("time", r"\b\d{1,2}(?::\d\d)?\s?[ap]\.?m\b|\b\d{1,2}:\d\d\b", None),
    ("amount", rf"(?P<c>{_CUR_RE})\s?(?P<n>{_NUM})(?P<scale>[km]\b)?", _money),
    ("amount", rf"(?P<n>{_NUM})(?P<scale>[km])?\s?(?P<c>{_CUR_RE})", _money),
    ("amount", rf"(?P<n>{_NUM})\s?(?:%|percent\b|per cent\b)", lambda m: _number(m["n"]) + "%"),
    (
        "amount",
        r"\bfree of charge\b|\bfor free\b|\bfree forever\b|\bat no (?:extra )?(?:cost|charge)\b"
        r"|\bhalf[\s-](?:price|off)\b|\bcomplimentary\b|\bwaived?\b|\bgratis\b|\bno charge\b"
        r"|\bfree (?:of cost|forever|account|plan|month|year|setup|now)\b"
        r"|\b(?:is|are|it's|get|gets) free\b",
        None,
    ),
    # A price written without a currency ("5 per month").
    ("amount", rf"{_NUM}\s*(?:per\b|a\b|/)\s*(?:user|seat|month|year)\b", None),
    ("deadline", rf"(?P<n>{_NUM})[\s-]*(?P<u>{_TIME_UNIT})\b", _duration),
    (
        "deadline",
        r"\b(?:today|tonight|tomorrow|immediately|right away|asap|same[\s-]day|end of (?:the )?"
        r"(?:day|week|month)|(?:this|next) (?:business |working )?(?:day|week|month|year)|"
        r"within the (?:hour|day|week|month)|noon|midnight|weekend|"
        r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b",
        None,
    ),
    ("number", _NUM, lambda m: _number(m[0])),
]


def _normalise(text: str) -> str:
    # NFKC folds look-alike digits; format characters (zero-width etc.) are dropped.
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf").lower()
    # Spelled-out numbers count only in front of a unit, so "one of our engineers" is not a value.
    word = "|".join(sorted(_WORDS, key=len, reverse=True))
    follower = rf"(?=[\s-]+(?:{_TIME_UNIT}|percent|per cent|%|{_CUR_RE}))"

    def digits(m: re.Match) -> str:
        parts = [_WORDS[p] for p in re.split(r"[\s-]+", m[0])]
        total = 0
        for value in parts:
            total = (total or 1) * 100 if value == 100 else total + value
        return str(total)

    text = re.sub(rf"\b(?:{word})(?:[\s-]+(?:{word}))*\b{follower}", digits, text)
    return re.sub(
        r"\b(within|in|after) an? (?=(?:business )?(?:hour|day|week|month))", r"\1 1 ", text
    )


def extract(text: str) -> set[tuple[str, str]]:
    text = _normalise(text)
    found: set[tuple[str, str]] = set()
    for kind, pattern, canonical in _PATTERNS:

        def take(m: re.Match, kind=kind, canonical=canonical) -> str:
            value = canonical(m) if canonical else " ".join(m[0].split())
            found.add((kind, value.rstrip(".,;:!?/")))
            return " | "

        text = re.sub(pattern, take, text)
    return found


def check(reply: str, cited: list[str], retrieved: list[str]) -> list[str]:
    """Reasons to block the reply. An empty list means it may be offered for approval."""
    if not reply.strip():
        return ["The reply is empty."]
    if len(reply) > MAX_REPLY:
        return [f"The reply is longer than {MAX_REPLY} characters."]
    docs = kb.documents()
    problems = [
        f"Cited source was not part of the search results: {name}"
        for name in cited
        if name not in retrieved or name not in docs
    ]
    sources = "\n".join(docs[n] for n in cited if n in retrieved and n in docs)
    # Typed comparison: "5" from "5 users" does not make "EUR 5" or "5%" acceptable, and the
    # reverse holds too: a bare "10" is not covered by "10%".
    for kind, value in sorted(extract(reply) - extract(sources)):
        problems.append(f"{kind.capitalize()} not found in the cited sources: {value}")
    return problems
