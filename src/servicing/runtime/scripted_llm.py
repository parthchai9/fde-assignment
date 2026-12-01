"""Key-free stand-in for Claude (ADR-0002): keyword routing, same tool protocol as the real model.

It exists so tests, the bench and no-key demos exercise the real engine loop, tools, gateway
and mocks. It does not understand language; anything it says is composed from tool results.
Every measurement taken with it is labelled "scripted-mock".
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import date

from servicing.finance import format_inr
from servicing.runtime.llm import LLMEvent, TextDelta, ToolCallsRequested
from servicing.runtime.messages import Message, ToolCall, ToolResultMsg, UserMsg
from servicing.tools.base import ToolSpec, ToolStatus

_WORD_AMOUNTS = {
    "ten": 10_000,
    "twenty": 20_000,
    "twenty five": 25_000,
    "thirty": 30_000,
    "forty": 40_000,
    "fifty": 50_000,
    "seventy five": 75_000,
}


def parse_amount(text: str) -> float | None:
    """Rupee amounts as typed or transcribed: 50000, 50,000, ₹50,000, 1.5 lakh, fifty thousand, a lakh."""
    t = text.lower().replace("₹", " ").replace("rs.", " ").replace("rs ", " ")
    if m := re.search(r"(\d+(?:\.\d+)?)\s*(lakh|lac)\b", t):
        return float(m.group(1)) * 100_000
    if re.search(r"\b(a|one)\s+(lakh|lac)\b", t):
        return 100_000.0
    if m := re.search(r"\d[\d,]*(?:\.\d+)?", t):
        value = float(m.group(0).replace(",", ""))
        return value if value >= 1000 else None  # small numbers are months or percentages, not amounts
    for words, value in sorted(_WORD_AMOUNTS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{words}\s+thousand\b", t):
            return float(value)
    return None


def _wants_lower_emi(t: str) -> bool:
    if re.search(r"keep(ing)?\s+(my\s+|the\s+)?emi", t):
        return False
    return bool(re.search(r"(reduc|lower|smaller|less|decreas)\w*\s+(my\s+|the\s+)?emi|emi\s+instead", t))


def _long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%B %Y')}"


class ScriptedLLM:
    label = "scripted-mock"

    def __init__(self, ttft_s: float = 0.35, token_gap_s: float = 0.02):
        self._ttft_s = ttft_s
        self._token_gap_s = token_gap_s if ttft_s > 0 else 0.0

    async def stream(
        self, system: str, history: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> AsyncIterator[LLMEvent]:
        turn_start = max(i for i, m in enumerate(history) if isinstance(m, UserMsg))
        user_text = history[turn_start].text.lower()
        done = {m.name: m for m in history[turn_start + 1 :] if isinstance(m, ToolResultMsg)}
        available = {t.name for t in tools}

        plan, ask = self._plan(user_text, history[:turn_start])
        plan = [(name, args) for name, args in plan if name in available]
        missing = [(name, args) for name, args in plan if name not in done]
        if missing:
            yield ToolCallsRequested([ToolCall(id=uuid.uuid4().hex[:12], name=n, args=a) for n, a in missing])
            return

        reply = (
            ask
            or " ".join(self._compose(name, done[name]) for name, _ in plan)
            or (
                "I can explain changes to your EMI, show your loan details, or simulate a prepayment. "
                "What would you like to do?"
            )
        )
        await asyncio.sleep(self._ttft_s)
        for i, word in enumerate(reply.split(" ")):
            yield TextDelta(word if i == 0 else " " + word)
            if self._token_gap_s:
                await asyncio.sleep(self._token_gap_s)

    def _plan(self, t: str, earlier: Sequence[Message]) -> tuple[list[tuple[str, dict]], str | None]:
        plan: list[tuple[str, dict]] = []
        if re.search(r"\bwhy\b|went up|increase|higher|gone up|changed", t):
            plan.append(("get_rate_history", {}))

        previous = next(
            (m.args for m in reversed(earlier) if isinstance(m, ToolResultMsg) and m.name == "simulate_prepayment"),
            None,
        )
        amount = parse_amount(t)
        prepay = re.search(r"pre-?pay|part[- ]payment|pay (an )?extra|lump ?sum", t)
        follow_up = previous is not None and re.search(r"instead|what about|what if", t)
        if prepay or follow_up or (amount and not plan):
            amount = amount or (previous or {}).get("amount")
            if amount is None:
                return plan, "How much would you like to prepay?"
            mode = "reduce_emi" if _wants_lower_emi(t) else "reduce_tenure"
            plan.append(("simulate_prepayment", {"amount": amount, "mode": mode}))

        if not plan and re.search(r"\bemi\b|loan|outstanding|balance|due|tenure|interest rate", t):
            plan.append(("get_loan_summary", {}))
        return plan, None

    @staticmethod
    def _compose(name: str, msg: ToolResultMsg) -> str:
        r = msg.result
        if r.status is ToolStatus.UNAVAILABLE:
            what = {
                "get_rate_history": "your rate history",
                "get_loan_summary": "your loan details",
                "simulate_prepayment": "that prepayment simulation",
            }.get(name, "that information")
            return f"I couldn't get {what} just now."
        reply = ScriptedLLM._compose_ok(name, r.data)
        if r.status is ToolStatus.DEGRADED and any(src.stale for src in r.sources):
            reply += " The policy details are from a recent saved copy, as the policy system is unavailable right now."
        return reply

    @staticmethod
    def _compose_ok(name: str, d: dict) -> str:
        if name == "get_rate_history":
            latest, prev = d["latest_change"], d["previous"]
            if prev is None:
                return f"Your rate hasn't changed since sanction; it is {latest['annual_rate_pct']:.2f}%."
            reply = (
                f"Your EMI changed from {format_inr(prev['emi'])} to {format_inr(latest['emi'])} because "
                f"your floating rate was reset from {prev['annual_rate_pct']:.2f}% to "
                f"{latest['annual_rate_pct']:.2f}% on {_long_date(latest['effective'])}."
            )
            if d["policy"]:
                reply += f" Under clause {d['policy']['clause_id']}, the EMI is recalculated at each benchmark reset."
            return reply
        if name == "simulate_prepayment":
            if not d["allowed"]:
                return (
                    f"The minimum part-prepayment is {format_inr(d['min_amount'])} (clause {d['clause_id']}), "
                    f"so I can't simulate {format_inr(d['amount'])}."
                )
            if d["mode"] == "reduce_tenure":
                reply = (
                    f"If you prepay {format_inr(d['amount'])} today and keep your EMI at "
                    f"{format_inr(d['current_emi'])}, your loan finishes {d['months_saved']} months sooner "
                    f"and you save about {format_inr(d['interest_saved'])} in interest."
                )
            else:
                reply = (
                    f"If you prepay {format_inr(d['amount'])} today and keep the same tenure, your EMI drops "
                    f"from {format_inr(d['current_emi'])} to {format_inr(d['new_emi'])} and you save about "
                    f"{format_inr(d['interest_saved'])} in interest."
                )
            if d["charge"] is None:
                return reply + " I couldn't confirm the prepayment charge just now, so treat that as unconfirmed."
            if d["charge"] == 0:
                return reply + f" There's no prepayment charge on your loan (clause {d['clause_id']})."
            return reply + f" A prepayment charge of {format_inr(d['charge'])} applies (clause {d['clause_id']})."
        if name == "get_loan_summary":
            return (
                f"Your loan {d['loan_id']} has {format_inr(d['outstanding_principal'])} outstanding at "
                f"{d['annual_rate_pct']:.2f}%. Your EMI is {format_inr(d['current_emi'])}, next due on "
                f"{_long_date(d['next_emi_date'])}."
            )
        return ""
