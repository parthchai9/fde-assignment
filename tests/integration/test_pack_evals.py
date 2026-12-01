"""Every workflow pack's evals.yaml, against the scripted LLM: each case calls the expected
tools, its reply contains the expected figures, and nothing fails the grounding check."""

import pytest

from servicing.packs.evals import run_evals
from servicing.runtime.scripted_llm import ScriptedLLM
from tests.conftest import PACKS

CASES = [(pack_id, case.id) for pack_id, pack in PACKS.items() for case in pack.evals]


@pytest.mark.parametrize(("pack", "case"), CASES, ids=[f"{p}/{c}" for p, c in CASES])
async def test_eval_case(pack, case):
    [r] = await run_evals(ScriptedLLM(ttft_s=0), PACKS, only=(pack, case))
    assert r.tools_ok, f"called {r.tools}, expected {r.case.expect_tools}"
    assert not r.missing_figures, f"{r.missing_figures} not in: {r.reply}"
    assert not r.violations
