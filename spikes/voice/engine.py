"""SPIKE (throwaway): minimal J1 engine — Claude tool loop over fake loan data.

Exists only to prove the voice path (ADR-0003 gate). Not the real query engine;
the real one is designed in plan.md decision 5. All data and policy values are
synthetic.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable

import anthropic

MODEL = os.getenv("SPIKE_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("SPIKE_EFFORT", "low")
# Server-side refusal fallback: supported on Opus 5.5 / Sonnet 5.5, not Haiku.
USE_FALLBACKS = not MODEL.startswith("claude-haiku")
SLOW_TOOL_THRESHOLD_S = 0.7  # above this expected latency we speak a filler first

SYSTEM = """You are a voice assistant for a lending company, speaking to an authenticated customer \
about their home loan. Answers are spoken aloud: keep them to two or three short sentences, \
no lists or markdown, and say amounts naturally in rupees (e.g. "twenty-two thousand rupees"). \
Never compute loan figures yourself: use the tools, and only state numbers the tools return. \
If the customer changes topic, follow the new request."""


# --- fake backends (synthetic data, simulated latency) ---------------------

LOAN = {
    "loan_id": "HL-20931",
    "product": "home loan, floating rate",
    "outstanding_principal": 2_485_000,
    "annual_rate_pct": 9.25,
    "remaining_months": 180,
    "next_emi_date": "2026-12-05",
}
RATE_HISTORY = [
    {"effective": "2025-06-01", "annual_rate_pct": 8.50, "reason": "sanction rate"},
    {"effective": "2026-11-01", "annual_rate_pct": 9.25, "reason": "benchmark reset (+0.75%)"},
]
PAYMENTS = [
    {"date": "2026-11-05", "amount": None, "status": "success"},  # amount filled from EMI calc
    {"date": "2026-10-05", "amount": None, "status": "success"},
    {"date": "2026-09-05", "amount": None, "status": "failed", "reason": "insufficient funds"},
]


def emi(principal: float, annual_rate_pct: float, months: int) -> float:
    r = annual_rate_pct / 1200
    return principal * r * (1 + r) ** months / ((1 + r) ** months - 1)


async def get_loan_summary() -> dict:
    await asyncio.sleep(0.3)
    return {**LOAN, "current_emi": round(emi(LOAN["outstanding_principal"], LOAN["annual_rate_pct"], LOAN["remaining_months"]))}


async def get_rate_history() -> dict:
    await asyncio.sleep(1.5)  # deliberately slow: exercises the filler path
    prev = emi(LOAN["outstanding_principal"], RATE_HISTORY[0]["annual_rate_pct"], LOAN["remaining_months"])
    return {"changes": RATE_HISTORY, "emi_before_reset": round(prev), "policy": "Floating-rate EMI is recalculated on each benchmark reset (synthetic policy FR-2)."}


async def get_recent_payments() -> dict:
    await asyncio.sleep(0.4)
    old = round(emi(LOAN["outstanding_principal"], 8.50, LOAN["remaining_months"]))
    new = round(emi(LOAN["outstanding_principal"], 9.25, LOAN["remaining_months"]))
    amounts = [new, old, old]
    return {"payments": [{**p, "amount": a} for p, a in zip(PAYMENTS, amounts)]}


async def simulate_prepayment(amount: float, mode: str) -> dict:
    """Deterministic: interest saved by a part-prepayment, reducing tenure or EMI."""
    p, n, rate = LOAN["outstanding_principal"], LOAN["remaining_months"], LOAN["annual_rate_pct"]
    r = rate / 1200
    cur = emi(p, rate, n)
    new_p = p - amount
    if mode == "reduce_tenure":
        new_n = -math.log(1 - new_p * r / cur) / math.log(1 + r)
        saved = cur * (n - new_n) - amount
        return {"mode": mode, "new_emi": round(cur), "months_saved": round(n - new_n), "interest_saved": round(saved),
                "charges": 0, "policy": "No part-prepayment charge on floating-rate individual loans (synthetic policy PP-1)."}
    new_emi = emi(new_p, rate, n)
    saved = (cur - new_emi) * n - amount
    return {"mode": mode, "new_emi": round(new_emi), "months_saved": 0, "interest_saved": round(saved),
            "charges": 0, "policy": "No part-prepayment charge on floating-rate individual loans (synthetic policy PP-1)."}


@dataclass(frozen=True)
class Tool:
    fn: Callable[..., Awaitable[dict]]
    schema: dict
    expected_latency_s: float
    filler: str


def _schema(name: str, desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"name": name, "description": desc, "strict": True,
            "input_schema": {"type": "object", "properties": props or {}, "required": required or [], "additionalProperties": False}}


TOOLS: dict[str, Tool] = {
    "get_loan_summary": Tool(get_loan_summary, _schema("get_loan_summary", "Current loan: outstanding, rate, EMI, remaining tenure, next EMI date."), 0.3, "Let me pull up your loan."),
    "get_rate_history": Tool(get_rate_history, _schema("get_rate_history", "Interest rate changes on the loan and the EMI before the latest reset."), 1.5, "Let me check your rate history."),
    "get_recent_payments": Tool(get_recent_payments, _schema("get_recent_payments", "Last three EMI payments with status."), 0.4, "Let me check your payments."),
    "simulate_prepayment": Tool(simulate_prepayment, _schema(
        "simulate_prepayment", "Exact interest saved by a part-prepayment.",
        {"amount": {"type": "number", "description": "Prepayment in rupees"},
         "mode": {"type": "string", "enum": ["reduce_tenure", "reduce_emi"]}},
        ["amount", "mode"]), 0.05, ""),
}


# --- engine ------------------------------------------------------------------

@dataclass
class Text:
    delta: str


@dataclass
class Filler:
    text: str


@dataclass
class ToolTiming:
    name: str
    seconds: float


Event = Text | Filler | ToolTiming


class Engine:
    """One conversation. History is committed only when a turn finishes or is interrupted."""

    def __init__(self) -> None:
        self._client = anthropic.AsyncAnthropic()
        self._history: list[dict] = []

    async def respond(self, user_text: str) -> AsyncIterator[Event]:
        turn = [*self._history, {"role": "user", "content": user_text}]
        spoken: list[str] = []
        try:
            while True:
                kwargs = dict(model=MODEL, max_tokens=2048, system=SYSTEM,
                              tools=[t.schema for t in TOOLS.values()], messages=turn,
                              output_config={"effort": EFFORT})
                stream_cm = (self._client.beta.messages.stream(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
                             if USE_FALLBACKS else self._client.messages.stream(**kwargs))
                async with stream_cm as stream:
                    async for event in stream:
                        if event.type == "text":
                            spoken.append(event.text)
                            yield Text(event.text)
                    msg = await stream.get_final_message()

                turn.append({"role": "assistant", "content": msg.content})
                uses = [b for b in msg.content if b.type == "tool_use"]
                if msg.stop_reason != "tool_use" or not uses:
                    break

                fillers = [TOOLS[u.name].filler for u in uses if u.name in TOOLS and TOOLS[u.name].expected_latency_s > SLOW_TOOL_THRESHOLD_S]
                if fillers:
                    yield Filler(fillers[0])
                results = await asyncio.gather(*(self._run_tool(u) for u in uses))
                for _, timing in results:
                    yield timing
                turn.append({"role": "user", "content": [r for r, _ in results]})
            self._history = turn
        except asyncio.CancelledError:
            # Barge-in: keep the user's words and what was actually said, drop any
            # half-finished tool exchange so the next request is well-formed.
            said = "".join(spoken).strip()
            self._history = [*self._history, {"role": "user", "content": user_text},
                             {"role": "assistant", "content": (said + " …" if said else "") + "[interrupted by the customer]"}]
            raise

    async def _run_tool(self, use) -> tuple[dict, ToolTiming]:
        start = time.perf_counter()
        tool = TOOLS.get(use.name)
        try:
            if tool is None:
                raise KeyError(f"unknown tool {use.name}")
            out = await tool.fn(**(use.input or {}))
            result = {"type": "tool_result", "tool_use_id": use.id, "content": json.dumps(out)}
        except Exception as e:  # spike: surface tool errors to the model instead of crashing the turn
            result = {"type": "tool_result", "tool_use_id": use.id, "is_error": True, "content": f"{type(e).__name__}: {e}"}
        return result, ToolTiming(use.name, time.perf_counter() - start)
