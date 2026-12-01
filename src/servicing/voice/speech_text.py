"""Rewrite display text for speech, just before TTS.

The engine writes figures as digits ("₹1,44,174", "9.25%") so the grounding check and the
cards can match them exactly (ADR-0005). TTS engines read Indian digit grouping badly, so
amounts are spoken in lakh/crore form: ₹1,44,174 -> "1 lakh 44 thousand 174 rupees".
"""

from __future__ import annotations

import re

_RUPEES = re.compile(r"₹\s?(\d[\d,]*)(?:\.\d+)?")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?%")


def spoken_rupees(amount: int) -> str:
    if amount == 0:
        return "zero rupees"
    parts = []
    for size, name in ((10_000_000, "crore"), (100_000, "lakh"), (1_000, "thousand")):
        if amount >= size:
            parts.append(f"{amount // size} {name}")
            amount %= size
    if amount:
        parts.append(str(amount))
    return " ".join(parts) + " rupees"


def _percent(match: re.Match[str]) -> str:
    number = match.group(1)
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return f"{number} percent"


def to_speech(text: str) -> str:
    text = _RUPEES.sub(lambda m: spoken_rupees(int(m.group(1).replace(",", ""))), text)
    text = _PERCENT.sub(_percent, text)
    return text.replace("→", " to ")


async def speech_transform(text: str, _text_type: object) -> str:
    """Pipecat TTS text transform (registered for all text types)."""
    return to_speech(text)
