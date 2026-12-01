"""The action flow: proposed -> confirmed -> OTP if required -> executed -> audited (ADR-0008).

The model can only propose (tools named propose_*); nothing here is reachable from it. Code
recognises the customer's yes or no, checks the one-time code, sends the request once with an
idempotency key, and records the outcome. A request that has been sent is never cancelled by
barge-in: the turn waits for it and records it before giving way (ADR-0003, ADR-0006).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from opentelemetry import trace

from servicing.gateway.adapters.serviceops import ServiceRequest, Submission
from servicing.runtime.audit import AuditLog, AuditRecord, Outcome
from servicing.runtime.messages import AssistantMsg, UserMsg
from servicing.runtime.session import PendingAction, Session
from servicing.telemetry import tracer
from servicing.tools.base import Proposal, ToolDeps

log = logging.getLogger("servicing.actions")

Emit = Callable[[dict[str, Any]], None]
Decision = Literal["confirm", "cancel", "otp"]

OTP_LENGTH = 6
EXPIRED = "That request expired, so nothing was done. Ask again if you still want it."

# A reply counts as yes (or no) only if every word is in the allowed set and at least one is a
# core word. "do it" and "yes please go ahead" are yes; "yes, but what about the EMI?" is not.
_YES_CORE = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "go", "proceed", "submit",
             "do", "fine", "correct", "right", "absolutely"}  # fmt: skip
_YES = _YES_CORE | {"ahead", "please", "it", "that's", "thats", "of", "course", "that", "is"}
_NO_CORE = {"no", "nope", "nah", "cancel", "don't", "dont", "not", "stop", "never"}
_NO = _NO_CORE | {"do", "it", "please", "thanks", "now", "mind", "that"}


def classify_reply(text: str) -> Literal["yes", "no"] | None:
    """A short, unambiguous yes or no, or None. Anything else goes to the model as a normal turn."""
    words = re.findall(r"[a-z']+", text.lower())
    if not words or len(words) > 5 or re.search(r"\d", text):
        return None
    if set(words) <= _NO and _NO_CORE & set(words):
        return "no"
    if set(words) <= _YES and _YES_CORE & set(words):
        return "yes"
    return None


def extract_otp(text: str) -> str | None:
    """Exactly one six-digit code, typed or transcribed with spaces ("4 8 2 1 9 0")."""
    digits = re.sub(r"[\s.,-]", "", text)
    return digits if re.fullmatch(rf"\d{{{OTP_LENGTH}}}", digits) else None


def _tries(n: int) -> str:
    return f"{n} {'try' if n == 1 else 'tries'} left"


@dataclass(frozen=True)
class ActionSpec:
    name: str
    noun: str  # "dispute", "part-prepayment request": used in templated replies
    submit: Callable[[Proposal, ToolDeps, str], Awaitable[Submission]]
    done_text: Callable[[Proposal, ServiceRequest], str]


class ActionFlow:
    def __init__(
        self,
        specs: dict[str, ActionSpec],
        audit: AuditLog,
        *,
        ttl_s: float = 300.0,
        max_otp_attempts: int = 3,
        clock: Callable[[], float] = time.time,
        new_otp: Callable[[], str] | None = None,
    ):
        self._specs = specs
        self._audit = audit
        self._ttl_s = ttl_s
        self._max_otp_attempts = max_otp_attempts
        self._clock = clock
        self._new_otp = new_otp or (lambda: f"{secrets.randbelow(10**OTP_LENGTH):0{OTP_LENGTH}d}")

    def propose(self, session: Session, proposal: Proposal) -> PendingAction:
        """Hold a proposal for approval. A new proposal replaces any pending one."""
        if proposal.action not in self._specs:
            raise ValueError(f"unknown action {proposal.action!r}")
        pending = PendingAction(id=uuid.uuid4().hex[:12], proposal=proposal, created_at=self._clock())
        session.pending_action = pending
        return pending

    async def on_utterance(self, session: Session, text: str, deps: ToolDeps, emit: Emit) -> str | None:
        """A customer turn while an action is pending. Returns the reply if the turn answered the
        pending action, or None to let the model handle it as a normal question."""
        pending = session.pending_action
        if pending is None:
            return None
        reply = classify_reply(text)
        code = extract_otp(text) if pending.stage == "otp" else None
        if reply is None and code is None:
            return None
        session.history.append(UserMsg(text=text))
        if self._expired(pending):
            return self._close(session, pending, "expired", emit, EXPIRED)
        if reply == "no":
            return self._cancel(session, pending, emit, via="utterance", utterance=text)
        if pending.stage == "confirm":
            return await self._confirm(session, pending, deps, emit, via="utterance", utterance=text)
        if code is not None:
            return await self._check_otp(session, pending, code, deps, emit)
        return self._say(session, self._code_reminder(pending) + " Or say cancel.")

    async def on_decision(
        self, session: Session, proposal_id: str, decision: Decision, otp: str | None, deps: ToolDeps, emit: Emit
    ) -> str:
        """A button press or a code entered in the UI."""
        shown = {"confirm": "Confirm", "cancel": "Cancel", "otp": "[entered the code]"}[decision]
        session.history.append(UserMsg(text=shown))
        pending = session.pending_action
        if pending is None or pending.id != proposal_id:
            emit({"type": "action_update", "proposal_id": proposal_id, "stage": "stale"})
            return self._say(session, "That request is no longer pending, so nothing was done.")
        if self._expired(pending):
            return self._close(session, pending, "expired", emit, EXPIRED)
        if decision == "cancel":
            return self._cancel(session, pending, emit, via="button")
        if decision == "confirm" and pending.stage == "confirm":
            return await self._confirm(session, pending, deps, emit, via="button")
        if decision == "otp" and pending.stage == "otp":
            code = extract_otp(otp or "")
            if code is None:
                return self._say(session, f"The code is {OTP_LENGTH} digits. Please try again.")
            return await self._check_otp(session, pending, code, deps, emit)
        return self._say(session, self._code_reminder(pending))

    def discard(self, session: Session, reason: str, emit: Emit) -> None:
        """Drop a pending action without the customer's answer (e.g. they switched product)."""
        pending = session.pending_action
        if pending is None:
            return
        self._audit.append(self._record(session, pending, "cancelled", reason=reason))
        session.pending_action = None
        emit(
            {
                "type": "action_update",
                "proposal_id": pending.id,
                "stage": "cancelled",
                "message": f"Cancelled ({reason}). Nothing was submitted.",
            }
        )

    # --- steps ---

    async def _confirm(self, session: Session, pending: PendingAction, deps, emit, *, via, utterance=None) -> str:
        pending.confirmed_via = via
        pending.utterance = utterance
        # Created once, at confirmation: every send of this request, and any lookup after a lost
        # reply, uses the same key, so Service Operations can never create it twice.
        pending.idempotency_key = uuid.uuid4().hex
        # Whether a code is needed was fixed by the pack when the action was proposed (ADR-0007).
        if not pending.proposal.requires_otp:
            return await self._execute(session, pending, deps, emit, otp="not_required")
        pending.stage = "otp"
        pending.otp = self._new_otp()
        log.info("stub OTP issued for proposal %s (shown in the dev panel, not sent by SMS)", pending.id)
        emit({"type": "action_update", "proposal_id": pending.id, "stage": "otp", "otp_to": pending.proposal.otp_to})
        return self._say(
            session,
            f"I've sent a {OTP_LENGTH}-digit code to your mobile ending {pending.proposal.otp_to}. "
            "Please enter it in the app to finish.",
        )

    async def _check_otp(self, session: Session, pending: PendingAction, code: str, deps, emit) -> str:
        if hmac.compare_digest(code, pending.otp or ""):
            return await self._execute(session, pending, deps, emit, otp="passed")
        pending.otp_attempts += 1
        left = self._max_otp_attempts - pending.otp_attempts
        if left <= 0:
            text = "That code didn't match, so I've cancelled the request. Nothing was submitted."
            return self._close(session, pending, "otp_failed", emit, text, otp="failed")
        emit(
            {
                "type": "action_update",
                "proposal_id": pending.id,
                "stage": "otp",
                "otp_to": pending.proposal.otp_to,
                "error": f"Incorrect code, {_tries(left)}",
            }
        )
        return self._say(session, f"That code didn't match. You have {_tries(left)}.")

    async def _execute(self, session: Session, pending: PendingAction, deps, emit, *, otp) -> str:
        spec = self._specs[pending.proposal.action]
        session.pending_action = None  # cleared before sending: a second confirmation finds nothing to run
        emit({"type": "action_update", "proposal_id": pending.id, "stage": "submitting"})
        span = tracer.start_span("action", attributes={"action.name": spec.name, "action.otp": otp})
        with trace.use_span(span, end_on_exit=False):
            # The send becomes its own task (so barge-in can't cancel it); it copies the
            # current context here, so its backend calls nest under this span.
            task = asyncio.ensure_future(spec.submit(pending.proposal, deps, pending.idempotency_key))
        interrupted = False
        while True:
            try:
                submission = await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                interrupted = True  # barge-in: the request is already on its way; finish and record it
            except Exception:
                log.exception("action %s raised", spec.name)
                submission = Submission(status="unknown", reason="internal error")
                break

        span.set_attributes(
            {
                "action.outcome": submission.status,
                "action.reconciled": submission.reconciled,
                "action.barge_in": interrupted,
            }
        )
        span.end()
        request = submission.request
        if submission.status == "done" and request is not None:
            text = spec.done_text(pending.proposal, request)
        elif submission.status == "failed":
            text = (
                f"I couldn't submit your {spec.noun}: {_customer_reason(submission.reason)}. "
                "Nothing was submitted, so you can try again."
            )
        else:
            text = (
                f"I couldn't confirm whether your {spec.noun} went through, because Service Operations isn't "
                "responding. I won't send it again; ask me to check your requests in a minute."
            )
        request_id = request.request_id if request else None
        self._audit.append(
            self._record(
                session,
                pending,
                submission.status,
                otp=otp,
                request_id=request_id,
                reconciled=submission.reconciled,
                reason=submission.reason,
            )
        )
        emit(
            {
                "type": "action_update",
                "proposal_id": pending.id,
                "stage": submission.status,
                "message": text,
                "request_id": request_id,
            }
        )
        reply = self._say(session, text)
        if interrupted:
            raise asyncio.CancelledError
        return reply

    def _cancel(self, session: Session, pending: PendingAction, emit, *, via, utterance=None) -> str:
        self._audit.append(
            self._record(session, pending, "cancelled", reason=f"cancelled by {via}", utterance=utterance)
        )
        session.pending_action = None
        message = "Cancelled. Nothing was submitted."
        emit({"type": "action_update", "proposal_id": pending.id, "stage": "cancelled", "message": message})
        return self._say(session, "Okay, I've cancelled that. Nothing was submitted.")

    def _close(self, session: Session, pending: PendingAction, outcome: Outcome, emit, text: str, *, otp=None) -> str:
        self._audit.append(self._record(session, pending, outcome, otp=otp))
        session.pending_action = None
        emit({"type": "action_update", "proposal_id": pending.id, "stage": outcome, "message": text})
        return self._say(session, text)

    # --- helpers ---

    def _expired(self, pending: PendingAction) -> bool:
        return self._clock() - pending.created_at > self._ttl_s

    @staticmethod
    def _code_reminder(pending: PendingAction) -> str:
        return f"Please enter the code sent to your mobile ending {pending.proposal.otp_to}."

    @staticmethod
    def _say(session: Session, text: str) -> str:
        session.history.append(AssistantMsg(text=text))
        return text

    @staticmethod
    def _record(session: Session, pending: PendingAction, outcome: Outcome, **fields: Any) -> AuditRecord:
        p = pending.proposal
        utterance = fields.pop("utterance", None) or pending.utterance
        return AuditRecord(
            session_id=session.id,
            customer_id=session.customer_id,
            proposal_id=pending.id,
            action=p.action,
            account_id=p.account_id,
            params=p.params,
            outcome=outcome,
            idempotency_key=pending.idempotency_key,
            confirmed_via=pending.confirmed_via,
            utterance=utterance,
            **fields,
        )


def _customer_reason(reason: str | None) -> str:
    """Backend reasons are for logs and the audit; the customer gets the gist."""
    if reason and "already open" in reason:
        return reason.split(": ", 1)[-1]  # e.g. "dispute SR-10001 is already open for this item"
    return "Service Operations isn't available right now"
