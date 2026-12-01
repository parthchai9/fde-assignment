"""Generates docs/latency.md from the newest result file of each kind in bench/results/.

Every number in the document comes from a result file; nothing is typed by hand (ADR-0010).
Usage: uv run python bench/report.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness import RESULTS, ROOT

DOC = ROOT / "docs" / "latency.md"


def latest(kind: str) -> tuple[Path, dict[str, Any]] | None:
    files = sorted(RESULTS.glob(f"{kind}-*.json"))
    return (files[-1], json.loads(files[-1].read_text())) if files else None


def ms(v: float | None) -> str:
    return "–" if v is None else f"{v:,.0f}" if v >= 100 else f"{v:,.1f}"


def pct(p: dict, keys=("p50", "p95", "p99")) -> str:
    return " / ".join(ms(p.get(k)) for k in keys)


def setup_block(path: Path, r: dict) -> list[str]:
    m = r["machine"]
    lines = [
        f"- **Result file:** `{path.relative_to(ROOT)}`",
        f"- **Run:** {r['date']}, commit `{r['git_commit']}`{' (uncommitted changes)' if r['git_dirty'] else ''}",
        f"- **Machine:** {m['processor']}, {m['cpus']} CPUs, {m['platform']}, Python {m['python']}",
    ]
    names = {"llm": "LLM", "stt_tts": "STT and TTS"}
    lines += [f"- **{names.get(k, k.capitalize())}:** {v}" for k, v in r["labels"].items()]
    return lines


def bench_section(path: Path, r: dict) -> list[str]:
    out = ["## Mocked bench: journeys, stages, backend calls (`make bench`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **N:** {r['n']} measured runs per journey after {r['warmup']} warm-up runs; "
        f"{r['turns_measured']} turns in all. Percentiles by nearest rank.",
        "",
        "Turn time is the whole turn, from receiving the customer's text to the end of the reply. "
        "First sentence is when the first checked sentence was released to the screen or speech. "
        "Model time is zero here, so these are the runtime plus backend calls only.",
        "",
        "### Journeys (last turn of each conversation, ms)",
        "",
        "| Journey | Question | Turn p50 / p95 / p99 | First sentence p50 / p95 | Backend calls |",
        "|---|---|---|---|---|",
    ]
    for name, j in r["journeys"].items():
        out.append(
            f"| {name} | {j['question']} | {pct(j['turn_ms'])} | {pct(j['first_text_ms'], ('p50', 'p95'))} | "
            f"{j['backend_calls_per_turn']} |"
        )
    s = r["stages"]
    out += [
        "",
        "### Per stage, all measured turns (ms)",
        "",
        "| Stage | p50 / p95 / p99 | Max |",
        "|---|---|---|",
    ]
    for label, key in [
        ("Runtime-added (turn − model − waiting on tools)", "engine_added_ms"),
        ("Number check (all sentences of a turn)", "grounding_check_ms"),
        ("Waiting on tools and action submits (wall clock, overlaps once)", "tool_wall_ms"),
        ("Model (scripted, zero latency)", "llm_ms"),
    ]:
        out.append(f"| {label} | {pct(s[key])} | {ms(s[key]['max'])} |")
    out += [
        "",
        f"Sentences dropped by the number check: {r['grounding_dropped']}.",
        "",
        "### Backend calls, successful, by operation (ms; synthetic latency over loopback HTTP)",
        "",
        "| System and operation | N | p50 / p95 / p99 |",
        "|---|---|---|",
    ]
    out += [f"| {op} | {p['n']} | {pct(p)} |" for op, p in r["backend_calls"].items()]
    out += [
        "",
        "## Failure behaviour (`make bench`, same run)",
        "",
        f"Each row: {r['failure_turns']} consecutive turns (fresh conversations) after the fault is injected, "
        "starting from a healthy system (breaker closed, policy cache warm). `slow` multiplies latency by 4; "
        "`flaky` fails 30% of calls (seeded); `down` fails every call. Call timeout 2 s, 2 read attempts, "
        "breaker opens after 3 consecutive failures for 10 s.",
        "",
        "| System | Fault | Answers full / partial / unavailable | Retries | Breaker open from turn (after ms) | "
        "Fast-fail turn p50 / p95 | Other turns p50 / p95 |",
        "|---|---|---|---|---|---|---|",
    ]
    for f in r["failures"]:
        o = f["outcomes"]
        opened = (
            "–"
            if f["breaker_open_from_turn"] is None
            else f"{f['breaker_open_from_turn']} ({ms(f['breaker_open_after_ms'])})"
        )
        out.append(
            f"| {f['system']} | {f['mode']} | {o['full']} / {o['partial']} / {o['unavailable']} | {f['retries']} | "
            f"{opened} | {pct(f['fast_fail_turn_ms'], ('p50', 'p95'))} | {pct(f['degraded_turn_ms'], ('p50', 'p95'))} |"
        )
    return out + [""]


def load_section(path: Path, r: dict) -> list[str]:
    out = ["## Load: concurrent conversations in one process (`make load`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **Shape:** each simulated customer holds conversations back to back (read-only journeys from both packs, "
        f"fresh session each), pausing about {r['think_s']} s between turns; {r['step_s']} s per step.",
        "",
        "| Conversations | Turns/s | CPU (% of one core) | Turn p50 / p95 | First sentence p50 / p95 | "
        "Runtime-added p50 / p95 / p99 | Event-loop lag p95 / p99 |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in r["steps"]:
        out.append(
            f"| {s['users']} | {s['turns_per_s']} | {s['cpu_pct_of_one_core']} | {pct(s['turn_ms'], ('p50', 'p95'))} | "
            f"{pct(s['first_text_ms'], ('p50', 'p95'))} | {pct(s['engine_added_ms'])} | "
            f"{pct(s['loop_lag_ms'], ('p95', 'p99'))} |"
        )
    return out + [""]


def evals_section(path: Path, r: dict) -> list[str]:
    n = r["cases"]
    out = ["## Real model: check set and turn time (`bench/evals.py --llm gemini --save`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **N:** each of the {n} check-set cases once, {r['pause_s']} s apart (free-tier rate limit). "
        "Model output varies run to run: indicative, not a benchmark.",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Tool selection (expected tools called, no unasked-for proposal) | {r['tool_selection_ok']} / {n} |",
        f"| Expected figures present in the reply | {r['figures_ok']} / {n} |",
        f"| Sentences dropped by the number check | {r['grounding_violations']} |",
        f"| Turn time, ms (p50 / p95 / max) | {pct(r['turn_ms'], ('p50', 'p95', 'max'))} |",
        f"| First sentence, ms (p50 / p95 / max) | {pct(r['first_text_ms'], ('p50', 'p95', 'max'))} |",
        "",
        "| Case | Result | Tools called | Turn ms | Why it failed |",
        "|---|---|---|---|---|",
    ]
    for c in r["cases_detail"]:
        why = []
        if set(c["expected_tools"]) - set(c["tools"]):
            why.append(f"missed {', '.join(sorted(set(c['expected_tools']) - set(c['tools'])))}")
        extra = [t for t in c["tools"] if t.startswith("propose_") and t not in c["expected_tools"]]
        if extra:
            why.append(f"unasked-for {', '.join(extra)}")
        if c["missing_figures"]:
            why.append(f"reply lacks {', '.join(c['missing_figures'])}")
        if c["violations"]:
            why.append(f"{len(c['violations'])} sentence(s) dropped")
        out.append(
            f"| {c['case']} | {'pass' if c['ok'] else 'fail'} | {', '.join(c['tools']) or '–'} | {ms(c['turn_ms'])} | "
            f"{'; '.join(why)} |"
        )
    return out + [""]


def voice_section(path: Path, r: dict) -> list[str]:
    n = len(r["runs_detail"])
    out = ["## Voice: a caller's view, real speech providers (`bench/voice_check.py --save`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **N:** {n} runs of the `{r['script']}` script. Small N on one machine: indicative, not a benchmark.",
        "",
        "Reply latency runs from the end of the caller's utterance (in the audio sent) to the first audible bot "
        "audio received. Barge-in is from the start of an utterance spoken over the bot to the bot's audio "
        "stopping. Both are timed at the client, so they include WebRTC buffering both ways.",
        "",
        "| Measure | N | p50 / p95 / p99 | Max |",
        "|---|---|---|---|",
        f"| Reply latency (ms) | {r['reply_latency_ms']['n']} | {pct(r['reply_latency_ms'])} | "
        f"{ms(r['reply_latency_ms']['max'])} |",
        f"| Barge-in: bot audio stops after (ms) | {r['barge_in_stop_ms']['n']} | {pct(r['barge_in_stop_ms'])} | "
        f"{ms(r['barge_in_stop_ms']['max'])} |",
        "",
        "Per utterance, every run:",
        "",
        "| Run | Utterance | Reply latency (ms) | Barge-in stop (ms) |",
        "|---|---|---|---|",
    ]
    for i, run in enumerate(r["runs_detail"], 1):
        for u in run["utterances"]:
            out.append(f"| {i} | {u['utterance']} | {ms(u['reply_latency_ms'])} | {ms(u['barge_in_stop_ms'])} |")
    out += [
        "",
        'Pipecat\'s own per-stage breakdown for each voice turn, as it reported it, server side ("pipeline" '
        "includes the model and tool loop; the first turn of a call is timed from connection):",
        "",
        "```",
    ]
    for i, run in enumerate(r["runs_detail"], 1):
        out += [f"run {i}: " + " | ".join(line.split("[")[0].strip() for line in b) for b in run["pipecat_breakdowns"]]
    return out + ["```", ""]


def voice_cpu_section(path: Path, r: dict) -> list[str]:
    out = ["## Voice: local CPU per call (`bench/voice_cpu.py`)", ""]
    out += setup_block(path, r)
    c = r["end_of_turn_cpu_ms_per_check"]
    out += [
        f"- **Audio:** {r['audio_seconds']} s.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Voice-activity detection, CPU ms per second of audio | {r['vad_cpu_ms_per_audio_s']} |",
        f"| End-of-turn model, CPU ms per check (p50 / p95, N={c['n']}) | {ms(c['p50'])} / {ms(c['p95'])} |",
        f"| Pauses (end-of-turn checks) per second of audio | {r['pauses_per_audio_s']} |",
        f"| Derived: CPU ms per second of call | {r['derived_cpu_ms_per_call_second']} |",
        f"| Derived: concurrent calls per core, for these two models only | {r['derived_calls_per_core']} |",
        "",
        "The derived rows are arithmetic on the measured rows above, not separate measurements.",
    ]
    return out + [""]


def main() -> None:
    lines = [
        "# Latency",
        "Generated by `bench/report.py` from the result files in `bench/results/`. Do not edit by hand: rerun "
        "`make bench`, `make load` and `make report`.",
        "",
        "Every figure below comes from a harness run on the machine named with it. Each section says which parts "
        "were real and which were mocked. No figure here involves a real LLM, STT or TTS provider unless its "
        "section says so.",
        "",
    ]
    found = False
    if b := latest("bench"):
        lines += bench_section(*b)
        found = True
    if load := latest("load"):
        lines += load_section(*load)
        found = True
    if ev := latest("evals"):
        lines += evals_section(*ev)
        found = True
    if voice := latest("voice"):
        lines += voice_section(*voice)
        found = True
    if cpu := latest("voice_cpu"):
        lines += voice_cpu_section(*cpu)
        found = True
    if not found:
        lines.append("Status: no measurements yet.")
    notes = ROOT / "docs" / "latency-findings.md"
    if notes.exists():
        lines += ["", notes.read_text().strip(), ""]
    DOC.write_text("\n".join(lines).rstrip() + "\n")
    print(f"wrote {DOC.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
