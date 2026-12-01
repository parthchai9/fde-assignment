"""Run every workflow pack's eval set and report tool selection, figures and grounding.

Usage: uv run python bench/evals.py
Uses the scripted LLM (key-free): this proves the harness and journeys, not model accuracy.
A real model plugs in through the same LLM interface once its adapter exists.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from servicing.packs.evals import run_evals
from servicing.packs.loader import load_default_packs
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.settings import Settings


async def main() -> int:
    logging.basicConfig(level=logging.ERROR)
    llm = ScriptedLLM(ttft_s=0)
    results = await run_evals(llm, load_default_packs(Settings(_env_file=None).packs_dir))
    for r in results:
        mark = "ok  " if r.ok else "FAIL"
        print(f"{mark} {r.pack}/{r.case.id}: tools={','.join(r.tools) or '-'}")
        if not r.tools_ok:
            print(f"       expected tools {','.join(r.case.expect_tools)}")
        for f in r.missing_figures:
            print(f"       missing figure {f}")
        for v in r.violations:
            print(f"       grounding violation: {v}")
    n = len(results)
    tools_ok = sum(r.tools_ok for r in results)
    figures_ok = sum(not r.missing_figures for r in results)
    violations = sum(len(r.violations) for r in results)
    print(
        f"\nllm={llm.label} cases={n} tool_selection={tools_ok}/{n} figures={figures_ok}/{n} "
        f"grounding_violations={violations}"
    )
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
