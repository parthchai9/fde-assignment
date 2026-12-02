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
    names = {"llm": "LLM", "stt_tts": "STT and TTS", "load_generators": "Load generators"}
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


def latest_load(scale_out: bool) -> tuple[Path, dict[str, Any]] | None:
    """The newest load run on one app process, or on several (the scale-out run)."""
    for f in sorted(RESULTS.glob("load-*.json"), reverse=True):
        r = json.loads(f.read_text())
        if (r.get("apps", 1) > 1) == scale_out:
            return f, r
    return None


SATURATION_RISE = 1.25  # turn p50 this many times its light-load value
SATURATION_PARTIAL = 0.01  # or more than this share of answers partial
LIGHT_LOAD_MIN_TURNS = 30


def partial_share(s: dict) -> float:
    return s["partial_answers"] / s["turns"] if s["turns"] else 0.0


def light_load(steps: list[dict]) -> dict | None:
    return next((s for s in steps if s["turns"] >= LIGHT_LOAD_MIN_TURNS), None)


def is_saturated(s: dict, base_p50: float) -> bool:
    return bool(
        s["turn_ms"]["p50"] > base_p50 * SATURATION_RISE or partial_share(s) > SATURATION_PARTIAL or s["failures"]
    )


def saturation(steps: list[dict]) -> str:
    """Where one process saturates, by a stated rule, computed from the steps."""
    light = light_load(steps)
    if light is None:
        return "Too few turns at light load to judge saturation."
    base = light["turn_ms"]["p50"]
    rule = (
        f"Saturation rule: a step is saturated when its turn p50 is more than "
        f"{round((SATURATION_RISE - 1) * 100)}% above the light-load value ({ms(base)} ms at {light['users']} "
        f"conversations), more than {SATURATION_PARTIAL:.0%} of its answers are partial, or any conversation fails."
    )

    for prev, s in zip(steps, steps[1:], strict=False):
        if s["users"] > light["users"] and is_saturated(s, base):
            return (
                f"{rule} The first saturated step is **{s['users']}** conversations (turn p50 "
                f"{ms(s['turn_ms']['p50'])} ms, {partial_share(s):.0%} partial, {s['failures']} failed); the last "
                f"step before it is **{prev['users']}** ({prev['turns_per_s']} turns/s, turn p50 "
                f"{ms(prev['turn_ms']['p50'])} ms, app CPU {prev['app_cpu_pct_of_one_core'][0]}% of one core). So "
                f"one app process saturates between {prev['users']} and {s['users']} concurrent conversations on "
                "this machine."
            )
    return f"{rule} No step reached it, up to {steps[-1]['users']} conversations."


def harness_cpu(s: dict) -> str:
    flag = " ⚠" if s["limited_by_harness"] else ""
    return f"{s['mock_cpu_pct_max_worker']} / {s['generator_cpu_pct_max']}{flag}"


LOAD_INTRO = [
    "Columns, all per step:",
    "- *App CPU*: averaged over the whole step, including its last seconds while in-flight turns finish, so it "
    "understates how busy a saturated process is. *App CPU per turn* is the app's CPU time divided by the turns "
    "it completed: turns per second per core is 1,000 divided by it, while a step is not saturated. It is high "
    "at very light load, where the process's fixed background work is spread over few turns, and falls again "
    "once most answers are partial, because a refused backend call costs little.",
    "- *Partial*: answers where a backend call failed or was refused (timeout, open breaker). Under overload "
    "this is the first symptom: a saturated process times out its own backend calls, and the breakers then open "
    "against healthy backends.",
    "- *Turn*, *First sentence*, *Connect*: timed by the simulated customer: from sending the text to the end "
    "of the reply, to the first sentence, and from signing in to the chat being open.",
    "- *Wait outside the turn*: that client turn time minus the app's own turn time: queueing inside a busy "
    "process, plus the WebSocket.",
    "- *Runtime-added*: the turn minus model time minus waiting on tools, from the app's traces (the most recent "
    "turns of each step, fetched after it).",
    "- *Harness CPU*: the busiest mock-server worker and the busiest load generator, as % of one core; ⚠ marks a "
    "step where either passed 80%, so the harness may have limited it.",
    "- *Failures*: visits that broke (connection errors, timeouts).",
]


def load_section(path: Path, r: dict) -> list[str]:
    out = ["## Load: concurrent conversations in one process (`make load`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **Shape:** each simulated customer makes back-to-back visits: sign in, open the chat WebSocket, then "
        f"{r['journeys_per_visit']} read-only journeys from both packs in one session, pausing about {r['think_s']} s "
        f"between turns; {r['step_s']} s per step. All processes share the machine above (nice {r['nice']}).",
        "",
        *LOAD_INTRO,
        "",
        "| Conversations | Turns/s | App CPU (% of one core) | App CPU per turn (ms) | Partial | Turn p50 / p95 | "
        "First sentence p50 / p95 | "
        "Connect p50 / p95 | Wait outside the turn p95 / p99 | Runtime-added p50 / p95 / p99 | "
        "Harness CPU (mocks / generators) | Failures |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in r["steps"]:
        out.append(
            f"| {s['users']} | {s['turns_per_s']} | {s['app_cpu_pct_of_one_core'][0]} | {s['app_cpu_ms_per_turn']} | "
            f"{partial_share(s):.0%} | "
            f"{pct(s['turn_ms'], ('p50', 'p95'))} | {pct(s['first_text_ms'], ('p50', 'p95'))} | "
            f"{pct(s['connect_ms'], ('p50', 'p95'))} | {pct(s['wait_ms'], ('p95', 'p99'))} | "
            f"{pct(s['engine_added_ms'])} | {harness_cpu(s)} | {s['failures']} |"
        )
    out += [
        "",
        saturation(r["steps"]),
        "",
        "### Where turn time goes under load (from the sampled traces, ms)",
        "",
        "The model is simulated: it sleeps before each word, so when the event loop runs late every word is late, "
        "and model time grows with load although no model is slower. Backend calls are timed by the app, so they "
        "include its own queueing.",
        "",
        "| Conversations | Model p50 | Waiting on tools p50 | Backend call p50 / p95 | Runtime-added p95 |",
        "|---|---|---|---|---|",
    ]
    for s in r["steps"]:
        out.append(
            f"| {s['users']} | {ms(s['llm_ms']['p50'])} | {ms(s['tool_wall_ms']['p50'])} | "
            f"{pct(s['backend_call_ms'], ('p50', 'p95'))} | {ms(s['engine_added_ms']['p95'])} |"
        )
    return out + [""]


def scale_out_section(path: Path, r: dict, single: dict | None) -> list[str]:
    n = r["apps"]
    out = [f"## Scale-out: {n} app processes (`make load-scaleout`)", ""]
    out += setup_block(path, r)
    out += [
        f"- **Shape:** as in *Load*, with customers spread evenly over {n} app processes, as a load balancer would "
        "spread them. The processes share nothing but the mock systems. All processes share the machine above.",
        "",
        f"*Expected* is {n} × the turns/s of one process at the same per-process load, from the *Load* run above; "
        "*Scaling* is measured turns/s divided by that. Where the single process was already saturated at that load "
        "(by the rule under *Load*), the comparison is between two overloaded states and no ratio is given.",
        "",
        "| Conversations | Per process | Turns/s | Expected | Scaling | App CPU each (% of one core) | Partial | "
        "Turn p50 / p95 | Wait outside the turn p95 | Harness CPU (mocks / generators) | Failures |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    by_users = {s["users"]: s for s in single["steps"]} if single else {}
    light = light_load(single["steps"]) if single else None
    for s in r["steps"]:
        per = s["users"] / n
        ref = by_users.get(per) if per.is_integer() else None
        expected = round(ref["turns_per_s"] * n, 1) if ref else None
        if expected is None:
            scaling = "–"
        elif light is not None and is_saturated(ref, light["turn_ms"]["p50"]):
            scaling = "– (one process saturated here)"
        else:
            scaling = f"{s['turns_per_s'] / expected:.2f}"
        out.append(
            f"| {s['users']} | {per:g} | {s['turns_per_s']} | {expected if expected else '–'} | {scaling} | "
            f"{', '.join(str(c) for c in s['app_cpu_pct_of_one_core'])} | {partial_share(s):.0%} | "
            f"{pct(s['turn_ms'], ('p50', 'p95'))} | "
            f"{ms(s['wait_ms']['p95'])} | {harness_cpu(s)} | {s['failures']} |"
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
        "`make bench`, `make load`, `make load-scaleout` and `make report`.",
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
    single = latest_load(scale_out=False)
    if single:
        lines += load_section(*single)
        found = True
    if scaled := latest_load(scale_out=True):
        lines += scale_out_section(*scaled, single[1] if single else None)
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
