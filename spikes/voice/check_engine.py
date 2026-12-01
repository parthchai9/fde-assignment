"""SPIKE (throwaway): text-only check of the J1 engine, no audio. Needs ANTHROPIC_API_KEY.

Prints per-turn time to first text and total time for the A§2 B script.
"""

import asyncio
import time

from dotenv import load_dotenv

load_dotenv(override=True)

from engine import Filler, Text, ToolTiming  # noqa: E402
from scripted_engine import make_engine  # noqa: E402

SCRIPT = [
    "My EMI went up this month. Why?",
    "Actually, check my last payment first.",
    "Okay, if I prepay fifty thousand rupees and keep the EMI the same, how much interest do I save?",
]


async def main():
    engine, label = make_engine()
    print(f"llm={label}")
    for q in SCRIPT:
        print(f"\nUSER: {q}\nBOT: ", end="", flush=True)
        start = time.perf_counter()
        first = None
        async for ev in engine.respond(q):
            now = time.perf_counter() - start
            if isinstance(ev, Filler):
                print(f"[filler@{now:.2f}s: {ev.text}] ", end="", flush=True)
            elif isinstance(ev, ToolTiming):
                print(f"[tool {ev.name} {ev.seconds:.2f}s] ", end="", flush=True)
            elif isinstance(ev, Text):
                first = first or now
                print(ev.delta, end="", flush=True)
        print(f"\n  -> first text {first:.2f}s, total {time.perf_counter() - start:.2f}s")


asyncio.run(main())
