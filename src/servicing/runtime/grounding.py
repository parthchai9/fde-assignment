"""Number-grounding check (ADR-0005, item 3).

Before a sentence the model wrote reaches the customer (screen or speech), every figure in it
must match a value that a tool returned in this conversation, or one the customer said. A
sentence that fails is dropped and reported; the card still shows the correct figure.

Figures are compared as numbers after normalisation: "₹24,85,000", "24.85 lakh" and 2485000
are the same figure, and an amount may be rounded to the rupee (as format_inr does). Dates
are compared as dates. Identifiers such as HL-20931 or PP-1 are not figures.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel

from servicing.runtime.messages import Message, ToolResultMsg, UserMsg

_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]  # fmt: skip
_ID = re.compile(r"\b[A-Z]{1,5}(?:-[A-Z0-9]+)*-[A-Z0-9]*\d[A-Z0-9]*\b")  # HL-20931, SR-10001, FEE-4417-2611
_DATE_WORDS = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)? (" + "|".join(_MONTHS) + r")(?:,)? (\d{4})\b", re.IGNORECASE)
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?=T\d|\b)")  # also the date part of a timestamp
_NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?:\s?(lakh|lac|crore)\b)?")
_SCALE = {"lakh": 100_000, "lac": 100_000, "crore": 10_000_000}
# Figures written as words are checked too ("two days", "twelve months", "twenty-five"). "One"
# is left out: it is too often not a figure ("one moment", "the one on your card").
_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split()
)}  # fmt: skip
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_WORD_NUMBER = re.compile(
    r"\b(?:(" + "|".join(_TENS) + r")(?:[ -](" + "|".join(w for w in _UNITS if w != "zero") + r"))?"
    r"|(" + "|".join(w for w in _UNITS if w not in ("zero", "one")) + r"))\b",
    re.IGNORECASE,
)
# List numbering ("1.", "2)") at the start of a line is layout, not a figure.
_LIST_MARKER = re.compile(r"(?m)^\s*\d{1,2}[.)](?=\s|$)")
# Sentence ends: terminal punctuation followed by whitespace. "8.75" and "₹1,23,456.78" don't split.
_SENTENCE_END = re.compile(r"[.!?](?=\s)")


def _dates(text: str) -> tuple[list[date], str]:
    """Dates in the text, and the text with them removed (so their parts aren't read as figures)."""
    found: list[date] = []

    def words(m: re.Match) -> str:
        try:
            found.append(date(int(m.group(3)), _MONTHS.index(m.group(2).lower()) + 1, int(m.group(1))))
        except ValueError:
            return m.group(0)  # not a real date: leave its numbers to be checked as figures
        return " "

    def iso(m: re.Match) -> str:
        try:
            found.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            return m.group(0)
        return " "

    text = _DATE_WORDS.sub(words, text)
    text = _DATE_ISO.sub(iso, text)
    return found, text


def _numbers(text: str) -> list[float]:
    values = []
    for m in _NUMBER.finditer(_ID.sub(" ", text)):
        digits = m.group(1).rstrip(",").replace(",", "")
        if not digits:
            continue
        value = float(digits)
        if m.group(2):
            value *= _SCALE[m.group(2).lower()]
        values.append(value)
    return values


def _word_numbers(text: str) -> list[float]:
    out = []
    for m in _WORD_NUMBER.finditer(text):
        if m.group(3):
            out.append(float(_UNITS[m.group(3).lower()]))
        else:
            out.append(float(_TENS[m.group(1).lower()] + (_UNITS[m.group(2).lower()] if m.group(2) else 0)))
    return out


def figures(text: str) -> tuple[list[float], list[date]]:
    """The figures in a piece of text: numbers (amounts, rates, counts, also as words) and dates."""
    dates, rest = _dates(_LIST_MARKER.sub(" ", text))
    return _numbers(rest) + _word_numbers(rest), dates


@dataclass
class Grounding:
    """The figures the conversation's tools returned (and the customer said)."""

    numbers: set[float]
    dates: set[date]

    @classmethod
    def from_history(cls, history: Iterable[Message]) -> Grounding:
        g = cls(set(), set())
        for m in history:
            if isinstance(m, ToolResultMsg):
                r = m.result
                g._add(r.data)
                g._add(r.notes)
                if r.card is not None:
                    g._add(r.card.rows)
            elif isinstance(m, UserMsg):
                g._add_text(m.text)
        return g

    def _add(self, value: object) -> None:
        for v in _leaves(value):
            if isinstance(v, bool):
                continue
            if isinstance(v, int | float):
                self._add_number(float(v))
            elif isinstance(v, str):
                self._add_text(v)

    def _add_text(self, text: str) -> None:
        numbers, dates = figures(text)
        for n in numbers:
            self._add_number(n)
        for d in dates:
            self._add_date(d)

    def _add_number(self, v: float) -> None:
        self.numbers.add(round(abs(v), 2))

    def _add_date(self, d: date) -> None:
        self.dates.add(d)
        self.numbers.add(float(d.year))  # "in 2027" refers to a returned date's year

    def unsupported(self, sentence: str) -> list[str]:
        """Figures in the sentence that no tool returned, as written. Empty means grounded."""
        numbers, dates = figures(sentence)
        bad = [d.isoformat() for d in dates if d not in self.dates]
        bad += [_show(n) for n in numbers if not self._has(n)]
        return bad

    def _has(self, n: float) -> bool:
        n = round(n, 2)
        if n in self.numbers:
            return True
        # An amount may be written in whole rupees, rounded or cut (₹1,23,457 or ₹1,23,456 for
        # 123456.78). Small values (rates, counts, months) must match exactly: 9% is not 9.25%.
        return n >= 100 and n == int(n) and any(abs(v - n) < 1 for v in self.numbers)


def _leaves(value: object) -> Iterator[object]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        for v in value.values():
            yield from _leaves(v)
    elif isinstance(value, list | tuple):
        yield len(value)  # a count of returned items ("2 failed payments") is grounded too
        for v in value:
            yield from _leaves(v)
    else:
        yield value


def _show(n: float) -> str:
    return str(int(n)) if n == int(n) else str(n)


class SentenceBuffer:
    """Collects streamed text and releases it a sentence at a time, keeping its spacing, so
    the released pieces join back into exactly the streamed text."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> list[str]:
        self._buf += text
        out = []
        while m := _SENTENCE_END.search(self._buf):
            out.append(self._buf[: m.end()])
            self._buf = self._buf[m.end() :]
        return out

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        return rest
