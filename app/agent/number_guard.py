"""Check that every number in the model's summary was given to it.

The summary may quote figures; it may not produce one. This finds numbers in the
text that appear in none of the source lines, so the caller can retry or fall back.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"(?<![\w.])[-+\u2212]?\$?\d[\d,]*(?:\.\d+)?%?")
SMALL_COUNT = 12  # "3 filings", "the 10-year": bare small whole numbers are not figures


def _canonical(token: str) -> Decimal | None:
    digits = token.strip("+-\u2212$%").replace(",", "").lstrip("$")
    try:
        return Decimal(digits).normalize()
    except InvalidOperation:
        return None


def _numbers(text: str) -> list[tuple[str, Decimal]]:
    found = []
    for match in _NUMBER.finditer(text):
        token = match.group().rstrip(",")
        after = text[match.start() + len(token) : match.start() + len(token) + 1]
        if after.isalpha() and after.isupper():
            continue  # an identifier such as 13D or 10Y, not a quantity
        value = _canonical(token)
        if value is not None:
            found.append((token, value))
    return found


def _is_small_count(token: str, value: Decimal) -> bool:
    plain = token.lstrip("+-\u2212")
    return plain.isdigit() and value <= SMALL_COUNT


def unsupported_numbers(text: str, sources: list[str], allowed: set[int] | None = None) -> list[str]:
    """Numbers in `text` that appear in none of `sources`, as written.

    Signs, commas, currency and percent marks and trailing zeros are ignored when
    matching, so "-0.40" supports "0.4". Small whole counts, four-digit years and
    anything in `allowed` (today's date, say) pass.
    """
    known = {value for source in sources for _, value in _numbers(source)}
    known |= {Decimal(n) for n in (allowed or set())}
    bad: list[str] = []
    for token, value in _numbers(text):
        if value in known or _is_small_count(token, value):
            continue
        if token.isdigit() and len(token) == 4 and token[:2] in ("19", "20"):
            continue
        if token not in bad:
            bad.append(token)
    return bad
