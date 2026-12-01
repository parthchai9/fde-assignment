"""J1 through the real engine, tools, gateway and HTTP mocks (in-process), with the scripted LLM."""

import pytest

from servicing import finance
from servicing.finance import format_inr
from servicing.gateway.core import CallContext, NotFound
from servicing.mocks.faults import FaultProfile
from servicing.runtime.engine import TextOut, ToolFinished
from servicing.runtime.session import Session
from servicing.tools.base import ToolStatus
from tests.conftest import make_backends

ASHA_LOAN = dict(principal=2_485_000, rate=9.25, months=180)  # synthetic record HL-20931 in the mock


async def run_turn(engine, session, text, deps):
    events = [ev async for ev in engine.respond(session, text, deps)]
    reply = "".join(e.text for e in events if isinstance(e, TextOut))
    tools = {e.name: e for e in events if isinstance(e, ToolFinished)}
    return reply, tools


async def test_compound_question_explains_and_simulates(engine, backends):
    reply, tools = await run_turn(
        engine,
        Session(id="s1", customer_id="C001", pack_id="loans", pack_ids=["loans"]),
        "My EMI increased this month. Why? And if I prepay ₹50,000 today, how much interest would I save?",
        backends.deps(),
    )

    assert set(tools) == {"get_rate_history", "simulate_prepayment"}
    assert all(t.status is ToolStatus.OK for t in tools.values())
    old = finance.emi(ASHA_LOAN["principal"], 8.50, ASHA_LOAN["months"])
    new = finance.emi(ASHA_LOAN["principal"], 9.25, ASHA_LOAN["months"])
    sim = finance.simulate_prepayment(*ASHA_LOAN.values(), 50_000, "reduce_tenure")
    # Every figure in the reply is the calculator's figure.
    for figure in (format_inr(old), format_inr(new), format_inr(sim.interest_saved)):
        assert figure in reply
    # Policy is cited: rate reset (FR-2) and no prepayment charge for a floating individual loan (PP-1).
    assert "clause FR-2" in reply and "no prepayment charge" in reply and "clause PP-1" in reply
    assert {s.system for s in tools["simulate_prepayment"].sources} == {"loans", "policy", "calculator"}


async def test_follow_up_reuses_amount_from_earlier_turn(engine, backends):
    session = Session(id="s2", customer_id="C001", pack_id="loans", pack_ids=["loans"])
    await run_turn(engine, session, "If I prepay 50,000 how much do I save?", backends.deps())
    reply, tools = await run_turn(engine, session, "What about reducing the EMI instead?", backends.deps())

    sim = finance.simulate_prepayment(*ASHA_LOAN.values(), 50_000, "reduce_emi")
    assert tools["simulate_prepayment"].status is ToolStatus.OK
    assert format_inr(sim.new_emi) in reply
    assert format_inr(sim.interest_saved) in reply


async def test_prepayment_below_policy_minimum_is_refused_with_the_rule(engine, backends):
    reply, tools = await run_turn(
        engine,
        Session(id="s5", customer_id="C001", pack_id="loans", pack_ids=["loans"]),
        "What if I prepay 5,000?",
        backends.deps(),
    )
    assert tools["simulate_prepayment"].status is ToolStatus.OK
    assert "minimum part-prepayment is ₹10,000 (clause PP-1)" in reply


async def test_tools_only_see_the_session_customer(engine, backends):
    reply, tools = await run_turn(
        engine,
        Session(id="s3", customer_id="C002", pack_id="loans", pack_ids=["loans"]),
        "When is my next EMI due?",
        backends.deps("C002"),
    )
    assert tools["get_loan_summary"].card.title == "Loan HL-31877"
    assert "HL-20931" not in reply


async def test_mock_hides_other_customers_records(backends):
    with pytest.raises(NotFound):
        await backends.loans.rate_history(CallContext.with_budget("C002", 5), "HL-20931")


async def test_policy_down_gives_partial_answer_with_the_loan_figures(engine, backends):
    backends.faults.set("policy", FaultProfile.DOWN)
    reply, tools = await run_turn(
        engine,
        Session(id="s6", customer_id="C001", pack_id="loans", pack_ids=["loans"]),
        "What if I prepay 50,000?",
        backends.deps(),
    )
    result = tools["simulate_prepayment"]
    assert result.status is ToolStatus.DEGRADED
    sim = finance.simulate_prepayment(*ASHA_LOAN.values(), 50_000, "reduce_tenure")
    assert format_inr(sim.interest_saved) in reply
    assert "couldn't confirm the prepayment charge" in reply
    assert ["Prepayment charge", "Not confirmed: policy system unavailable"] in result.card.rows


async def test_loans_timeout_gives_an_honest_answer_not_a_crash(engine):
    backends, clients = await make_backends(latency_scale=1.0, call_timeout_s=0.05)  # real mock latency
    try:
        reply, tools = await run_turn(
            engine,
            Session(id="s4", customer_id="C001", pack_id="loans", pack_ids=["loans"]),
            "Why did my EMI go up?",
            backends.deps(),
        )
    finally:
        for client in clients.values():
            await client.aclose()
    assert tools["get_rate_history"].status is ToolStatus.UNAVAILABLE
    assert "timed out" in tools["get_rate_history"].error
    assert "couldn't get your rate history" in reply
