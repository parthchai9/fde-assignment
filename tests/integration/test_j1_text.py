"""J1 through the real engine, tools, gateway and HTTP mock (in-process), with the scripted LLM."""

import httpx

from servicing import finance
from servicing.finance import format_inr
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.core import Gateway, NotFound
from servicing.mocks import loans as loans_mock
from servicing.runtime.engine import TextOut, ToolFinished
from servicing.runtime.session import Session
from servicing.tools.base import ToolDeps, ToolStatus

ASHA_LOAN = dict(principal=2_485_000, rate=9.25, months=180)  # synthetic record HL-20931 in the mock


async def run_turn(engine, session, text, deps):
    events = [ev async for ev in engine.respond(session, text, deps)]
    reply = "".join(e.text for e in events if isinstance(e, TextOut))
    tools = {e.name: e for e in events if isinstance(e, ToolFinished)}
    return reply, tools


async def test_compound_question_explains_and_simulates(engine, loans):
    session = Session(id="s1", customer_id="C001")
    deps = ToolDeps(customer_id="C001", loans=loans)
    reply, tools = await run_turn(
        engine,
        session,
        "My EMI increased this month. Why? And if I prepay ₹50,000 today, how much interest would I save?",
        deps,
    )

    assert set(tools) == {"get_rate_history", "simulate_prepayment"}
    assert all(t.status is ToolStatus.OK for t in tools.values())
    old = finance.emi(ASHA_LOAN["principal"], 8.50, ASHA_LOAN["months"])
    new = finance.emi(ASHA_LOAN["principal"], 9.25, ASHA_LOAN["months"])
    sim = finance.simulate_prepayment(*ASHA_LOAN.values(), 50_000, "reduce_tenure")
    # Every figure in the reply is the calculator's figure.
    for figure in (format_inr(old), format_inr(new), format_inr(sim.interest_saved)):
        assert figure in reply
    assert {s.system for s in tools["simulate_prepayment"].sources} == {"loans", "calculator"}


async def test_follow_up_reuses_amount_from_earlier_turn(engine, loans):
    session = Session(id="s2", customer_id="C001")
    deps = ToolDeps(customer_id="C001", loans=loans)
    await run_turn(engine, session, "If I prepay 50,000 how much do I save?", deps)
    reply, tools = await run_turn(engine, session, "What about reducing the EMI instead?", deps)

    sim = finance.simulate_prepayment(*ASHA_LOAN.values(), 50_000, "reduce_emi")
    assert tools["simulate_prepayment"].status is ToolStatus.OK
    assert format_inr(sim.new_emi) in reply
    assert format_inr(sim.interest_saved) in reply


async def test_tools_only_see_the_session_customer(engine, loans):
    session = Session(id="s3", customer_id="C002")
    reply, tools = await run_turn(
        engine, session, "When is my next EMI due?", ToolDeps(customer_id="C002", loans=loans)
    )
    assert tools["get_loan_summary"].card.title == "Loan HL-31877"
    assert "HL-20931" not in reply


async def test_mock_hides_other_customers_records(loans):
    try:
        await loans.rate_history("C002", "HL-20931")
    except NotFound:
        pass
    else:
        raise AssertionError("C002 must not read C001's loan")


async def test_backend_timeout_gives_partial_answer_not_a_crash(engine):
    slow = httpx.ASGITransport(app=loans_mock.create_app(latency_scale=1.0))  # real mock latency
    async with httpx.AsyncClient(transport=slow, base_url="http://loans") as client:
        deps = ToolDeps(customer_id="C001", loans=LoansAdapter(Gateway({"loans": client}, timeout_s=0.05)))
        reply, tools = await run_turn(
            engine, Session(id="s4", customer_id="C001"), "Why did my EMI go up?", deps
        )
    assert tools["get_rate_history"].status is ToolStatus.UNAVAILABLE
    assert "timed out" in tools["get_rate_history"].error
    assert "couldn't get your rate history" in reply
