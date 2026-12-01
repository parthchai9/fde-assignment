"""The action flow end to end (ADR-0008): proposal, confirmation by voice/text or button, one-time
code, idempotent submission, audit, and the cases where nothing must be submitted."""

import asyncio
import dataclasses

import pytest

from servicing.mocks.faults import FaultProfile
from servicing.packs.model import ActionConfig
from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.turns import TurnRunner
from servicing.tools.base import PackPolicy
from servicing.tools.payments import DisputeArgs, propose_payment_dispute
from servicing.voice.echo_guard import RecentBotSpeech, echo_score
from servicing.voice.speech_text import to_speech
from tests.conftest import PACKS, Harness, make_backends, make_flow, proposal_of


async def propose_dispute(h: Harness) -> dict:
    await h.say("Did any of my payments fail?")
    reply, events = await h.say("Please dispute that charge")
    assert reply.startswith("I'll raise a dispute to reverse the ₹590 bounce charge")
    return proposal_of(events)


async def propose_prepayment(h: Harness) -> dict:
    reply, events = await h.say("Go ahead with a prepayment of 50,000")
    assert "Shall I submit it?" in reply and "mobile ending 4821" in reply
    return proposal_of(events)


@pytest.fixture
async def h(backends):
    harness = Harness(backends)
    await harness.start()
    return harness


async def test_dispute_confirmed_by_saying_yes(h):
    proposal = await propose_dispute(h)
    assert proposal["requires_otp"] is False
    assert await h.requests() == []  # proposing submits nothing

    reply, events = await h.say("Yes, go ahead", channel="voice")

    assert reply.startswith("Done. I've raised dispute SR-10001") and "reply by 10 December 2026" in reply
    stages = [e["stage"] for e in events if e["type"] == "action_update"]
    assert stages == ["submitting", "done"]
    assert not any(e["type"] == "tool_started" for e in events)  # handled by code, not the model
    [record] = h.audit.recent(5)
    assert (record.outcome, record.action, record.request_id) == ("done", "payment_dispute", "SR-10001")
    assert (record.confirmed_via, record.utterance, record.otp) == ("utterance", "Yes, go ahead", "not_required")
    assert record.idempotency_key and record.params["payment_id"] == "PMT-7402"
    session = await h.session()
    assert session.pending_action is None and session.history[-1].text == reply


async def test_confirming_twice_submits_once(h):
    proposal = await propose_dispute(h)
    await h.press(proposal["id"], "confirm")
    reply, events = await h.press(proposal["id"], "confirm")
    assert reply == "That request is no longer pending, so nothing was done."
    assert [e["stage"] for e in events if e["type"] == "action_update"] == ["stale"]
    assert len(await h.requests()) == 1 and len(h.audit.recent(5)) == 1


async def test_asking_again_after_a_dispute_is_raised_is_refused(h):
    proposal = await propose_dispute(h)
    await h.press(proposal["id"], "confirm")
    reply, events = await h.say("Please dispute that charge")
    assert reply == "I can't raise that dispute: dispute SR-10001 is already open for that payment."
    assert not any(e.get("proposal") for e in events if e["type"] == "tool_finished")


async def test_saying_no_cancels_and_submits_nothing(h):
    await propose_dispute(h)
    reply, _ = await h.say("no thanks")
    assert reply == "Okay, I've cancelled that. Nothing was submitted."
    assert await h.requests() == []
    assert [r.outcome for r in h.audit.recent(5)] == ["cancelled"]


async def test_a_question_while_pending_goes_to_the_model_and_the_proposal_waits(h):
    proposal = await propose_dispute(h)
    reply, events = await h.say("When is my next EMI due?")
    assert "next due on 5 December 2026" in reply
    assert (await h.session()).pending_action.id == proposal["id"]
    reply, _ = await h.say("yes")
    assert reply.startswith("Done.")


async def test_prepayment_needs_the_one_time_code(h):
    proposal = await propose_prepayment(h)
    assert proposal == {"id": proposal["id"], "requires_otp": True, "otp_to": "4821"}

    reply, events = await h.press(proposal["id"], "confirm")
    assert reply.startswith("I've sent a 6-digit code to your mobile ending 4821")
    assert [e["stage"] for e in events if e["type"] == "action_update"] == ["otp"]
    assert await h.requests() == []

    reply, events = await h.press(proposal["id"], "otp", "999999")
    assert reply == "That code didn't match. You have 2 tries left."
    reply, _ = await h.press(proposal["id"], "otp", "123456")

    assert reply.startswith("Done. Part-prepayment request SR-10001 is booked: ₹50,000")
    assert "account ending 3310 on 3 December 2026" in reply
    [record] = h.audit.recent(5)
    assert (record.outcome, record.otp, record.confirmed_via) == ("done", "passed", "button")
    assert record.params == {
        "amount": 50000.0,
        "mode": "reduce_tenure",
        "charge": 0.0,
        "clause_id": "PP-1",
        "account_last4": "3310",
    }


async def test_code_can_be_typed_or_spoken_in_the_conversation(h):
    await propose_prepayment(h)
    await h.say("yes")
    reply, _ = await h.say("1 2 3 4 5 6", channel="voice")
    assert reply.startswith("Done.")


async def test_three_wrong_codes_cancel_the_request(h):
    proposal = await propose_prepayment(h)
    await h.press(proposal["id"], "confirm")
    for _ in range(2):
        await h.press(proposal["id"], "otp", "000000")
    reply, _ = await h.press(proposal["id"], "otp", "000000")
    assert reply == "That code didn't match, so I've cancelled the request. Nothing was submitted."
    assert await h.requests() == []
    [record] = h.audit.recent(5)
    assert (record.outcome, record.otp) == ("otp_failed", "failed")


async def test_expired_proposal_is_not_executed(backends):
    now = [1000.0]
    h = Harness(backends, ttl_s=300, clock=lambda: now[0])
    await h.start()
    await propose_dispute(h)
    now[0] += 301
    reply, _ = await h.say("yes")
    assert reply.startswith("That request expired")
    assert await h.requests() == []
    assert [r.outcome for r in h.audit.recent(5)] == ["expired"]


async def test_lost_reply_is_reported_done_after_reconciling():
    backends, clients = await make_backends(latency_scale=0.25, call_timeout_s=0.3)
    h = Harness(backends)
    await h.start()
    proposal = await propose_dispute(h)
    backends.faults.set("serviceops", FaultProfile.SLOW)

    reply, _ = await h.press(proposal["id"], "confirm")

    assert reply.startswith("Done. I've raised dispute SR-10001")
    [record] = h.audit.recent(5)
    assert record.reconciled and record.outcome == "done"
    backends.faults.reset()
    assert len(await h.requests()) == 1
    for client in clients.values():
        await client.aclose()


async def test_service_ops_down_fails_cleanly(h):
    proposal = await propose_dispute(h)
    h.backends.faults.set("serviceops", FaultProfile.DOWN)
    reply, events = await h.press(proposal["id"], "confirm")
    assert reply == (
        "I couldn't submit your dispute: Service Operations isn't available right now. "
        "Nothing was submitted, so you can try again."
    )
    assert [e["stage"] for e in events if e["type"] == "action_update"] == ["submitting", "failed"]
    assert h.audit.recent(5)[0].outcome == "failed"


async def test_barge_in_does_not_cancel_a_submitted_action():
    backends, clients = await make_backends(latency_scale=1.0, call_timeout_s=5.0)  # the write takes 0.6 s
    h = Harness(backends)
    await h.start()
    await propose_dispute(h)
    watch = h.events.subscribe(h.sid)

    async def confirm():
        async for _ in h.runner.run(h.sid, "yes", "voice"):
            pass

    task = asyncio.create_task(confirm())
    while (await watch.get()).get("stage") != "submitting":
        pass
    task.cancel()  # the customer starts talking while the request is in flight
    with pytest.raises(asyncio.CancelledError):
        await task

    assert [r.outcome for r in h.audit.recent(5)] == ["done"]  # finished and recorded anyway
    session = await h.session()
    assert session.pending_action is None and session.history[-1].text.startswith("Done.")
    assert len(await h.requests()) == 1
    for client in clients.values():
        await client.aclose()


async def test_policy_down_means_no_dispute_proposal(h):
    await h.say("Did any of my payments fail?")
    h.backends.faults.set("policy", FaultProfile.DOWN)
    h.backends.gateway._last_good.clear()  # noqa: SLF001 - and no cached copy of the clause to fall back on
    reply, events = await h.say("Please dispute that charge")
    assert reply == "I couldn't get what I need to raise that dispute just now."
    assert (await h.session()).pending_action is None


async def test_cannot_dispute_another_customers_payment(backends):
    result = await propose_payment_dispute(DisputeArgs(payment_id="PMT-7402"), backends.deps("C002"))
    assert result.proposal is None and "no failed payment PMT-7402" in result.data["reason"]


async def test_spoken_prompts_dont_swallow_the_customers_reply(h):
    """The voice echo guard drops speech that matches what the bot just said. A confirmation
    question containing "yes" or "go ahead" would make the customer's answer look like echo."""
    dispute = (await h.say("Please dispute that charge"))[0]
    await h.say("no")
    prepay = (await h.say("Go ahead with a prepayment of 50,000"))[0]
    for prompt in (dispute, prepay):
        recent = RecentBotSpeech()
        recent.add(to_speech(prompt))
        for answer in ["yes", "no", "yes please", "go ahead", "yes go ahead", "sure", "okay", "cancel", "no thanks"]:
            assert echo_score(answer, recent.words()) < 0.6, (answer, prompt)


async def test_requiring_a_code_for_disputes_is_config_only(backends):
    """Turning `otp: true` on for an action in pack.yaml is enough: the question mentions the code,
    the card says where it goes, and the dispute isn't submitted until the code is entered."""
    loans = PACKS["loans"]
    strict = dataclasses.replace(
        loans,
        config=loans.config.model_copy(
            update={"actions": {**loans.config.actions, "payment_dispute": ActionConfig(otp=True)}}
        ),
        policy=PackPolicy(loans.policy.clauses, loans.policy.otp_actions | {"payment_dispute"}),
    )
    h = Harness(backends)
    flow = make_flow(audit=h.audit)
    h.runner = TurnRunner(
        h.store, {"loans": Engine(ScriptedLLM(ttft_s=0), strict, actions=flow)}, backends.deps_for(), h.events, flow
    )
    await h.start()
    await h.say("Did any of my payments fail?")
    reply, events = await h.say("Please dispute that charge")
    assert reply.endswith("Shall I submit it? I'll then send a code to your mobile ending 4821.")
    proposal = proposal_of(events)
    assert proposal["requires_otp"] and proposal["otp_to"] == "4821"

    await h.say("yes")
    assert await h.requests() == []  # nothing submitted before the code
    reply, _ = await h.say("123456")
    assert reply.startswith("Done. I've raised dispute SR-10001")
