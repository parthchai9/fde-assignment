"""Key-free stand-in for Claude (ADR-0002): keyword routing, same tool protocol as the real model.

It exists so tests, the bench and no-key demos exercise the real engine loop, tools, gateway
and mocks. It does not understand language; anything it says is composed from tool results.
Every measurement taken with it is labelled "scripted-mock".
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Iterable, Sequence

from servicing.finance import format_date, format_inr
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


def _disputable_payment(messages: Iterable[Message]) -> str | None:
    """The most recent failed payment whose charge get_failed_payments judged reversible."""
    for m in reversed(list(messages)):
        if (
            isinstance(m, ToolResultMsg)
            and m.name == "get_failed_payments"
            and m.result.status != ToolStatus.UNAVAILABLE
        ):
            return next((f["payment_id"] for f in m.result.data["failed"] if f["verdict"] == "reversible"), None)
    return None


def _waivable_fee(messages: Iterable[Message]) -> str | None:
    """The most recent fee that get_card_fees judged waivable and not yet requested."""
    for m in reversed(list(messages)):
        if isinstance(m, ToolResultMsg) and m.name == "get_card_fees" and m.result.status != ToolStatus.UNAVAILABLE:
            return next(
                (
                    f["fee_id"]
                    for f in m.result.data["fees"]
                    if f["verdict"] == "waivable" and not f["reversal_requested"]
                ),
                None,
            )
    return None


def _last_args(messages: Sequence[Message], tool: str) -> dict | None:
    return next((m.args for m in reversed(messages) if isinstance(m, ToolResultMsg) and m.name == tool), None)


_UNAVAILABLE = {
    "get_rate_history": "your rate history",
    "get_loan_summary": "your loan details",
    "simulate_prepayment": "that prepayment simulation",
    "get_failed_payments": "your payment history",
    "get_prepayment_options": "your prepayment options",
    "get_service_requests": "your service requests",
    "propose_payment_dispute": "what I need to raise that dispute",
    "propose_part_prepayment": "what I need to set up that prepayment",
    "explain_card_bill": "your card statements",
    "get_card_fees": "your card fees",
    "propose_fee_reversal": "what I need to request that reversal",
}
_STATUS = re.compile(r"\bstatus\b|go(ne)? through|my requests?\b|\btrack|\bticket")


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

        # Like a real model, it can only use the tools offered: the session's pack decides which.
        planner = self._plan_cards if "explain_card_bill" in available else self._plan
        plan, ask = planner(user_text, history[:turn_start], done)
        plan = [(name, args) for name, args in plan if name in available]
        missing = [(name, args) for name, args in plan if name not in done]
        if missing:
            yield ToolCallsRequested([ToolCall(id=uuid.uuid4().hex[:12], name=n, args=a) for n, a in missing])
            return

        reply = (
            ask
            or " ".join(self._compose(name, done[name]) for name, _ in plan)
            or (
                "I can explain why your bill changed, check your card fees and request a waiver, or check your "
                "requests. What would you like to do?"
                if planner == self._plan_cards
                else "I can explain changes to your EMI, simulate or make a prepayment, check failed payments "
                "and dispute charges, or go through your options to close the loan. What would you like to do?"
            )
        )
        await asyncio.sleep(self._ttft_s)
        for i, word in enumerate(reply.split(" ")):
            yield TextDelta(word if i == 0 else " " + word)
            if self._token_gap_s:
                await asyncio.sleep(self._token_gap_s)

    def _plan(
        self, t: str, earlier: Sequence[Message], done: dict[str, ToolResultMsg]
    ) -> tuple[list[tuple[str, dict]], str | None]:
        """Called again after each round of tool results, so a step can depend on an earlier one."""
        plan: list[tuple[str, dict]] = []
        payments = re.search(r"\bfail|bounce|missed (an |my |a )?(emi|payment)|declined", t)
        dispute = re.search(r"disput|revers|refund|waive", t)
        options = re.search(
            r"option|forecl|pre-?clos|close (my |the )?loan|pay (it |the loan |my loan )?off|without (a |any )?penalty",
            t,
        )
        status = _STATUS.search(t)
        request = re.search(
            r"\b(go ahead|proceed|submit|place|book|start|make|raise)\b[^.?!]{0,40}pre-?pay"
            r"|pre-?pay\w*[^.?!]{0,20}\brequest\b",
            t,
        )

        if status:
            plan.append(("get_service_requests", {}))
        if dispute:
            payment_id = _disputable_payment(earlier)
            if payment_id is None:  # look the payments up first; the dispute follows in the next round
                plan.append(("get_failed_payments", {}))
                payment_id = _disputable_payment(done.values())
            if payment_id:
                plan.append(("propose_payment_dispute", {"payment_id": payment_id}))
        elif payments:
            plan.append(("get_failed_payments", {}))
        if options:
            plan.append(("get_prepayment_options", {}))
        if request:
            previous = _last_args(earlier, "simulate_prepayment") or {}
            amount = parse_amount(t) or previous.get("amount")
            if amount is None:
                return plan, "How much would you like to prepay?"
            mode = "reduce_emi" if _wants_lower_emi(t) else previous.get("mode", "reduce_tenure")
            plan.append(("propose_part_prepayment", {"amount": amount, "mode": mode}))
        if plan:
            return plan, None

        if re.search(r"\bwhy\b|went up|increase|higher|gone up|changed", t):
            plan.append(("get_rate_history", {}))
        previous = _last_args(earlier, "simulate_prepayment")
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

    def _plan_cards(
        self, t: str, earlier: Sequence[Message], done: dict[str, ToolResultMsg]
    ) -> tuple[list[tuple[str, dict]], str | None]:
        plan: list[tuple[str, dict]] = []
        if _STATUS.search(t):
            plan.append(("get_service_requests", {}))
        if re.search(r"waive|revers|refund|remove|disput|take off", t):
            fee_id = _waivable_fee(earlier)
            if fee_id is None:  # check the fees first; the reversal follows in the next round
                plan.append(("get_card_fees", {}))
                fee_id = _waivable_fee(done.values())
            if fee_id:
                plan.append(("propose_fee_reversal", {"fee_id": fee_id}))
        elif re.search(r"\bfees?\b|charges", t):
            plan.append(("get_card_fees", {}))
        if not plan and re.search(r"bill|statement|higher|more|increase|went up|why", t):
            plan.append(("explain_card_bill", {}))
        return plan, None

    @staticmethod
    def _compose(name: str, msg: ToolResultMsg) -> str:
        r = msg.result
        if r.status is ToolStatus.UNAVAILABLE:
            return f"I couldn't get {_UNAVAILABLE.get(name, 'that information')} just now."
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
                f"{latest['annual_rate_pct']:.2f}% on {format_date(latest['effective'])}."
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
        if name == "get_failed_payments":
            return _compose_failed_payments(d)
        if name == "get_prepayment_options":
            return _compose_options(d)
        if name == "get_service_requests":
            labels = {
                "payment_dispute": "a charge dispute",
                "part_prepayment": "a part-prepayment",
                "fee_reversal": "a fee reversal",
            }
            if not d["requests"]:
                return "You have no service requests yet."
            items = [f"{r['request_id']}, {labels.get(r['type'], r['type'])}, is {r['status']}" for r in d["requests"]]
            return "Your requests: " + "; ".join(items) + "."
        if name in ("propose_payment_dispute", "propose_part_prepayment", "propose_fee_reversal"):
            # Reached only when nothing was proposed: an approved proposal ends the turn with its own question.
            what = {
                "propose_payment_dispute": "raise that dispute",
                "propose_part_prepayment": "place that prepayment",
                "propose_fee_reversal": "request that reversal",
            }[name]
            reply = f"I can't {what}: {d['reason']}."
            if d.get("eligible_again"):
                reply += f" You can ask again from {format_date(d['eligible_again'])}."
            return reply
        if name == "explain_card_bill":
            return _compose_bill(d)
        if name == "get_card_fees":
            return _compose_fees(d)
        if name == "get_loan_summary":
            return (
                f"Your loan {d['loan_id']} has {format_inr(d['outstanding_principal'])} outstanding at "
                f"{d['annual_rate_pct']:.2f}%. Your EMI is {format_inr(d['current_emi'])}, next due on "
                f"{format_date(d['next_emi_date'])}."
            )
        return ""


def _compose_failed_payments(d: dict) -> str:
    failed = d["failed"]
    since = format_date(d["since"])
    if not failed:
        return f"You've had no failed EMI payments since {since}."
    parts = [f"You had {len(failed)} failed EMI payment{'s' if len(failed) > 1 else ''} since {since}."]
    for f in failed:
        charge = format_inr(f["charge"])
        sentence = f"The EMI due on {format_date(f['due_date'])} failed: {f['reason'].lower()}"
        if f["recovered_on"]:
            sentence += f", and was collected on {format_date(f['recovered_on'])}"
        verdict = f["verdict"]
        if verdict == "applies":
            sentence += f". The {charge} bounce charge applies under clause {d['clause_id']}."
        elif verdict == "reversible":
            sentence += (
                f". That was an error at our end, so under clause {d['clause_id']} the {charge} bounce charge "
                "shouldn't apply, and I can raise a dispute to reverse it."
            )
        elif verdict == "not_reversible":
            sentence += f". The {charge} charge can't be reversed now: {f['verdict_reason']}."
        elif verdict == "no_charge":
            sentence += "."
        else:
            sentence += f". I couldn't check its {charge} charge against policy just now."
        parts.append(sentence)
    return " ".join(parts)


def _compose_options(d: dict) -> str:
    parts = []
    pp, fc = d["part_prepayment"], d["foreclosure"]
    if pp:
        cost = "free of charge" if pp["charge_pct"] == 0 else f"with a {pp['charge_pct']:g}% charge"
        parts.append(
            f"You can part-prepay any amount from {format_inr(pp['min_amount'])} {cost} (clause {pp['clause_id']})."
        )
    if fc is None:
        parts.append("I couldn't check the foreclosure rules just now.")
        return " ".join(parts)
    if not fc["allowed"]:
        parts.append(
            f"Foreclosure isn't possible until {format_date(fc['eligible_from'])}, when the lock-in period ends "
            f"(clause {fc['clause_id']})."
        )
        return " ".join(parts)
    charge = (
        "there's no foreclosure charge on your loan"
        if fc["charge"] == 0
        else f"a foreclosure charge of {format_inr(fc['charge'])} applies"
    )
    parts.append(
        f"You can also foreclose: the lock-in ended on {format_date(fc['eligible_from'])}, and {charge} "
        f"(clause {fc['clause_id']})."
    )
    if fc["total"] is None:
        parts.append("I couldn't check your unpaid charges just now, so I can't give the full foreclosure amount.")
        return " ".join(parts)
    pieces = [
        f"{format_inr(fc['principal'])} principal",
        f"{format_inr(fc['interest_accrued'])} interest since your last EMI",
    ]
    if fc["unpaid_charges"]:
        pieces.append(f"{format_inr(fc['unpaid_charges'])} of unpaid charges")
    if fc["charge"]:
        pieces.append(f"the {format_inr(fc['charge'])} foreclosure charge")
    parts.append(
        f"Paying it off today would take {format_inr(fc['total'])}: {', '.join(pieces[:-1])} and {pieces[-1]}. "
        f"That quote is valid until {format_date(fc['valid_until'])}."
    )
    return " ".join(parts)


_CHARGE_NAMES = {"fees": "a {} late payment fee", "interest": "{} of finance charges", "taxes": "{} GST on them"}


def _compose_bill(d: dict) -> str:
    cur, prev, change = d["current"], d["previous"], d["change"]
    total, before = format_inr(cur["total"]), format_inr(prev["total"])
    if change > 0:
        parts = [f"Your bill of {format_date(cur['statement_date'])} is {total}, {format_inr(change)} more than the "
                 f"previous {before}."]  # fmt: skip
    else:
        parts = [f"Your bill of {format_date(cur['statement_date'])} is {total}, {format_inr(-change)} less than the "
                 f"previous {before}."]  # fmt: skip
    purchases = next(c for c in d["categories"] if c["category"] == "purchases")
    direction = "up" if purchases["change"] > 0 else "down"
    parts.append(
        f"Purchases are {direction} {format_inr(abs(purchases['change']))}, at {format_inr(purchases['current'])}."
    )
    charges = [_CHARGE_NAMES[c["category"]].format(format_inr(c["amount"])) for c in d["new_charges"]]
    if charges:
        listed = ", ".join(charges[:-1]) + (" and " if len(charges) > 1 else "") + charges[-1]
        late = d["previous_bill_late"]
        if late:
            parts.append(
                f"There are also new charges because your previous bill, due {format_date(late['due_date'])}, was "
                f"paid on {format_date(late['paid_on'])}: {listed}."
            )
        else:
            parts.append(f"There are also new charges: {listed}.")
        parts.append("I can check whether the late payment fee can be waived.")
    return " ".join(parts)


def _compose_fees(d: dict) -> str:
    fees = d["fees"]
    if not fees:
        return "You have no card fees in the last year."
    parts = []
    for f in fees:
        what = f"The {format_inr(f['amount'])} {f['description'].lower()} charged on {format_date(f['charged_on'])}"
        if f["reversal_requested"]:
            parts.append(f"{what} already has reversal {f['reversal_requested']} requested.")
        elif f["verdict"] == "waivable":
            parts.append(
                f"{what} can be waived under clause {d['clause_id']}: {f['verdict_reason']}. I can request the "
                f"reversal of it and the {format_inr(f['gst'])} GST."
            )
        elif f["verdict"] == "already_waived":
            parts.append(f"{what} was already reversed.")
        elif f["verdict"] is None:
            parts.append(f"{what}: I couldn't check it against the waiver policy just now.")
        else:
            reply = f"{what} can't be waived under clause {d['clause_id']}: {f['verdict_reason']}."
            if f["eligible_again"]:
                reply += f" A waiver is possible again from {format_date(f['eligible_again'])}."
            parts.append(reply)
    return " ".join(parts)
