"""SPIKE (throwaway): scripted stand-in for the LLM, used when no Anthropic key is available.

It matches keywords instead of understanding speech, but calls the same fake tools
with the same latencies and streams text token-by-token, so the voice path
(filler, barge-in, per-stage timing) is exercised realistically. Every timing it
produces is MOCKED for the LLM stage and must be labelled as such.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from typing import AsyncIterator

from engine import TOOLS, Event, Filler, Text, ToolTiming

FAKE_TTFT_S = float(os.getenv("SPIKE_FAKE_TTFT", "0.35"))  # simulated time to first token
FAKE_TOKEN_S = 0.02  # simulated inter-token gap

WORD_NUMBERS = {"ten": 10_000, "twenty": 20_000, "thirty": 30_000, "forty": 40_000, "fifty": 50_000,
                "one lakh": 100_000, "a lakh": 100_000}


def parse_amount(text: str) -> float | None:
    t = text.lower()
    m = re.search(r"(\d[\d,]*)", t)
    if m:
        return float(m.group(1).replace(",", ""))
    for words, value in WORD_NUMBERS.items():
        if re.search(rf"\b{words}( thousand)?\b", t):
            return float(value)
    return None


def rupees(x: float) -> str:
    return f"{round(x):,} rupees"


class ScriptedEngine:
    def __init__(self) -> None:
        self._last_amount: float | None = None

    async def respond(self, user_text: str) -> AsyncIterator[Event]:
        t = user_text.lower()
        if any(k in t for k in ("prepay", "pre-pay", "extra", "pay off", "part payment")) or parse_amount(t):
            amount = parse_amount(t) or self._last_amount or 50_000
            self._last_amount = amount
            mode = "reduce_emi" if re.search(r"(reduce|lower|smaller).{0,12}emi", t) else "reduce_tenure"
            sim, timing = await self._call("simulate_prepayment", amount=amount, mode=mode)
            yield timing
            if mode == "reduce_tenure":
                reply = (f"If you prepay {rupees(amount)} and keep your EMI the same, your loan finishes "
                         f"about {sim['months_saved']} months earlier and you save roughly {rupees(sim['interest_saved'])} in interest. "
                         f"There's no prepayment charge on your floating-rate loan.")
            else:
                reply = (f"If you prepay {rupees(amount)} and lower your EMI instead, it drops to {rupees(sim['new_emi'])} "
                         f"and you save about {rupees(sim['interest_saved'])} in interest.")
        elif "payment" in t or "paid" in t:
            pay, timing = await self._call("get_recent_payments")
            yield timing
            last = pay["payments"][0]
            reply = f"Your last payment of {rupees(last['amount'])} on November fifth went through successfully."
        elif any(k in t for k in ("why", "went up", "increase", "higher", "different")):
            yield Filler(TOOLS["get_rate_history"].filler)
            (hist, t1), (loan, t2) = await asyncio.gather(self._call("get_rate_history"), self._call("get_loan_summary"))
            yield t1
            yield t2
            reply = (f"Your loan is on a floating rate, and the benchmark reset on November first raised it from 8.5 to 9.25 percent. "
                     f"That moved your EMI from {rupees(hist['emi_before_reset'])} to {rupees(loan['current_emi'])}.")
        elif "next" in t or "emi" in t:
            loan, timing = await self._call("get_loan_summary")
            yield timing
            reply = f"Your next EMI of {rupees(loan['current_emi'])} is due on December fifth."
        else:
            reply = "I can help with your EMI, your payments, or a prepayment. What would you like to know?"

        await asyncio.sleep(FAKE_TTFT_S)
        for word in reply.split(" "):
            yield Text(word + " ")
            await asyncio.sleep(FAKE_TOKEN_S)

    async def _call(self, name: str, **kwargs):
        start = time.perf_counter()
        out = await TOOLS[name].fn(**kwargs)
        return out, ToolTiming(name, time.perf_counter() - start)


def make_engine():
    """Real Claude engine when a key is present (or forced), scripted mock otherwise.

    Returns (engine, label); the label goes into every results row so mocked
    numbers can never be mistaken for real ones.
    """
    from engine import MODEL, Engine

    choice = os.getenv("SPIKE_ENGINE") or ("claude" if os.getenv("ANTHROPIC_API_KEY") else "scripted")
    if choice == "claude":
        return Engine(), MODEL
    return ScriptedEngine(), "scripted-mock"
