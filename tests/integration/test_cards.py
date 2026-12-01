"""The cards workflow end to end, on the shared runtime: bill explanation, fee waiver rule,
fee reversal through the same action flow, partial answers, and switching packs."""

import pytest

from servicing.mocks.faults import FaultProfile
from servicing.runtime.turns import UnknownPack
from servicing.tools.cards import FeeArgs, propose_fee_reversal
from servicing.voice.echo_guard import RecentBotSpeech, echo_score
from servicing.voice.speech_text import to_speech
from tests.conftest import Harness, proposal_of


@pytest.fixture
async def h(backends):
    harness = Harness(backends)
    await harness.start(pack="cards")
    return harness


async def test_bill_explained_from_cards_and_payments(h):
    reply, events = await h.say("Why is my credit card bill higher this month?")
    assert reply.startswith("Your bill of 15 November 2026 is ₹30,542, ₹8,858 more than the previous ₹21,684.")
    assert "paid on 6 November 2026" in reply
    card = next(e for e in events if e["type"] == "tool_finished")
    assert card["card"]["rows"][-1] == [
        "Previous bill paid",
        "due 4 November 2026",
        "paid 6 November 2026",
        "2 days late",
    ]
    assert {s["system"] for s in card["sources"]} == {"cards", "calculator", "payments"}


async def test_fee_reversal_confirmed_by_saying_yes(h):
    reply, events = await h.say("Can you waive the late fee?")
    assert "₹885 in all" in reply and reply.endswith("Shall I submit it?")
    proposal = proposal_of(events)
    assert proposal["requires_otp"] is False  # set by the cards pack: a credit needs no code

    reply, events = await h.say("Yes please")
    assert (
        reply
        == "Done. Reversal SR-10001 is approved: ₹885 will be credited to your card ending 4417 by 4 December 2026."
    )
    [record] = h.audit.recent(5)
    assert (record.action, record.account_id, record.outcome) == ("fee_reversal", "CC-4417", "done")

    # Asking again: refused, and no second reversal is proposed.
    reply, events = await h.say("Can you waive the late fee?")
    assert reply == "I can't request that reversal: reversal SR-10001 was already requested for that fee."
    assert not any(e.get("proposal") for e in events if e["type"] == "tool_finished")


async def test_waiver_refused_once_a_year(backends):
    h = Harness(backends)
    await h.start("C002", pack="cards")
    reply, events = await h.say("Can you waive the late fee?")
    assert "can't be waived under clause LF-1: a fee was already waived on 20 June 2026" in reply
    assert not any(e.get("proposal") for e in events if e["type"] == "tool_finished")


async def test_cannot_reverse_another_customers_fee(backends):
    result = await propose_fee_reversal(FeeArgs(fee_id="FEE-4417-2611"), backends.deps("C002", pack="cards"))
    assert result.proposal is None and "no fee FEE-4417-2611" in result.data["reason"]


async def test_payments_down_gives_a_partial_bill_explanation(h):
    h.backends.faults.set("payments", FaultProfile.DOWN)
    reply, events = await h.say("Why is my bill higher?")
    assert reply.startswith("Your bill of 15 November 2026 is ₹30,542")
    card = next(e for e in events if e["type"] == "tool_finished")
    assert card["status"] == "degraded" and "payment dates not checked" in card["notes"][0]


async def test_cards_down_says_so(h):
    h.backends.faults.set("cards", FaultProfile.DOWN)
    reply, _ = await h.say("Why is my bill higher?")
    assert reply == "I couldn't get your card statements just now."


async def test_each_pack_only_offers_its_own_tools(h):
    reply, events = await h.say("Did any of my EMI payments fail?")
    assert not any(e["type"] == "tool_started" for e in events)
    assert reply.startswith("I can explain why your bill changed")


async def test_switching_pack_keeps_history_and_cancels_a_pending_action(backends):
    h = Harness(backends)
    sid = await h.start("C001", pack="loans")
    session = await h.store.get(sid)
    await h.store.save(session.model_copy(update={"pack_ids": ["loans", "cards"]}))
    proposal = proposal_of((await h.say("Go ahead with a prepayment of 50,000"))[1])

    await h.runner.switch_pack(sid, "cards")
    events = h._drain()  # noqa: SLF001
    assert {"type": "pack_switched", "pack_id": "cards"} in events
    update = next(e for e in events if e["type"] == "action_update")
    assert (update["proposal_id"], update["stage"]) == (proposal["id"], "cancelled")
    session = await h.session()
    assert session.pack_id == "cards" and session.pending_action is None and session.history

    reply, _ = await h.say("yes")  # nothing pending any more: an ordinary turn in the cards pack
    assert "Done" not in reply and await h.requests() == []


async def test_cannot_switch_to_a_product_the_customer_doesnt_hold(h):
    with pytest.raises(UnknownPack):
        await h.runner.switch_pack(h.sid, "loans")  # this session was only given the cards pack


async def test_fees_list_shows_a_requested_reversal(h):
    proposal = proposal_of((await h.say("Can you waive the late fee?"))[1])
    await h.press(proposal["id"], "confirm")
    reply, events = await h.say("What fees have I been charged?")
    assert "already has reversal SR-10001 requested" in reply
    card = next(e for e in events if e["type"] == "tool_finished")
    assert card["card"]["rows"][0][-1] == "Reversal requested (SR-10001)"


async def test_spoken_reversal_prompt_doesnt_swallow_the_customers_reply(h):
    """Same echo-guard constraint as the loan actions (see test_actions)."""
    prompt, _ = await h.say("Can you waive the late fee?")
    recent = RecentBotSpeech()
    recent.add(to_speech(prompt))
    for answer in ["yes", "no", "yes please", "go ahead", "sure", "okay", "cancel", "no thanks"]:
        assert echo_score(answer, recent.words()) < 0.6, answer
