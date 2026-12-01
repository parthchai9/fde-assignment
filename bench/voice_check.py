"""Headless voice check and measurement (needs DEEPGRAM_API_KEY): no microphone or person needed.

Synthesizes the voice script with Deepgram TTS, plays it into a running app over WebRTC as a
fake microphone, and prints what the app heard, said and measured. The second utterance is
timed to land while the bot is answering, to exercise barge-in.

Timed from the client's side, as a caller would experience it (ADR-0010):
- reply latency: end of each utterance to the first audible bot audio after it;
- barge-in: start of an utterance that lands on bot speech to that bot audio stopping.
With --runs N --save, repeats the script N times and writes bench/results/voice-<time>.json.

Usage: make voice-check                (app must be running: make run)
       uv run --env-file .env python bench/voice_check.py http://127.0.0.1:8000 actions
       uv run --env-file .env python bench/voice_check.py http://127.0.0.1:8000 j1 --runs 5 --save
The "actions" script raises a dispute and confirms it by saying "Yes."
"""

import argparse
import asyncio
import fractions
import json
import os
import sys

import httpx
import numpy as np
import websockets
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamTrack
from av import AudioFrame

RATE = 16000
FRAME = 320  # 20 ms
# (utterance, silence after it in seconds). In "j1" the 3.5 s gap lands the 2nd utterance on the
# bot's answer (barge-in). In "actions" the gaps let each answer finish before the next utterance.
SCRIPTS = {
    "j1": [
        ("My EMI went up this month. Why is that?", 3.5),
        ("Actually, when is my next EMI due?", 10),
        ("What if I prepay fifty thousand rupees?", 12),
    ],
    "actions": [
        ("Did any of my EMI payments fail in the last six months?", 40),
        ("Please dispute that charge.", 16),
        ("Yes.", 14),
    ],
}


def synth(text: str) -> np.ndarray:
    r = httpx.post(
        "https://api.deepgram.com/v1/speak",
        params={
            "model": "aura-2-thalia-en",
            "encoding": "linear16",
            "sample_rate": RATE,
            "container": "none",
        },
        headers={"Authorization": f"Token {os.environ['DEEPGRAM_API_KEY']}"},
        json={"text": text},
        timeout=30,
    )
    r.raise_for_status()
    return np.frombuffer(r.content, dtype=np.int16)


class ScriptTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self, pcm: np.ndarray):
        super().__init__()
        self._pcm = pcm
        self._pos = 0
        self._start = None

    @property
    def started_at(self) -> float:
        """Loop time when the first audio frame was sent: utterance offsets count from here."""
        return self._start or 0.0

    async def recv(self):
        loop = asyncio.get_event_loop()
        if self._start is None:
            self._start = loop.time()
        target = self._start + self._pos / RATE
        await asyncio.sleep(max(0, target - loop.time()))
        chunk = self._pcm[self._pos : self._pos + FRAME]
        if len(chunk) < FRAME:
            chunk = np.pad(chunk, (0, FRAME - len(chunk)))
        frame = AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = RATE
        frame.pts = self._pos
        frame.time_base = fractions.Fraction(1, RATE)
        self._pos += FRAME
        return frame


def build(script: str) -> tuple[np.ndarray, list[tuple[str, float, float]]]:
    """The fake microphone's audio, and where each utterance sits in it (seconds from its start)."""
    silence = lambda s: np.zeros(int(RATE * s), dtype=np.int16)  # noqa: E731
    parts, spans, pos = [silence(5)], [], 5.0  # let the greeting play
    for q, gap in SCRIPTS[script]:
        speech = synth(q)
        spans.append((q, pos, pos + len(speech) / RATE))
        parts += [speech, silence(gap)]
        pos += (len(speech) + int(RATE * gap)) / RATE
    return np.concatenate(parts), spans


async def main(base: str, pcm: np.ndarray, spans: list[tuple[str, float, float]]):

    async with httpx.AsyncClient(base_url=base) as http:
        (await http.post("/api/login", json={"customer_id": "C001"})).raise_for_status()
        cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())

        ws_url = base.replace("http", "ws") + "/ws/chat"
        async with websockets.connect(ws_url, additional_headers={"Cookie": cookie}) as ws:
            pc = RTCPeerConnection()
            track = ScriptTrack(pcm)
            pc.addTrack(track)
            received = {"frames": 0, "loud": 0}
            loud_at: list[float] = []  # loop time of each audible bot audio frame (20 ms)

            @pc.on("track")
            def on_track(track):
                async def consume():
                    while True:
                        try:
                            f = await track.recv()
                        except Exception:
                            return
                        received["frames"] += 1
                        if np.abs(f.to_ndarray()).mean() > 200:
                            received["loud"] += 1
                            loud_at.append(asyncio.get_event_loop().time())

                asyncio.ensure_future(consume())

            await pc.setLocalDescription(await pc.createOffer())
            r = await http.post(
                "/api/voice/offer",
                json={"sdp": pc.localDescription.sdp, "type": pc.localDescription.type},
                cookies=http.cookies,
            )
            r.raise_for_status()
            await pc.setRemoteDescription(RTCSessionDescription(**{k: r.json()[k] for k in ("sdp", "type")}))

            deadline = asyncio.get_event_loop().time() + len(pcm) / RATE + 3
            text = ""
            breakdowns: list[list[str]] = []
            while asyncio.get_event_loop().time() < deadline:
                try:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=1))
                except TimeoutError:
                    continue
                t = ev["type"]
                if t == "text":
                    text += ev["text"]
                elif t == "turn_start":
                    print(f"USER ({ev['channel']}): {ev['user_text']}")
                elif t == "tool_finished":
                    print(f"  tool {ev['name']} {ev['status']} {ev['ms']}ms")
                elif t == "turn_end":
                    print(f"  BOT: {text}\n  turn {ev['ms']}ms interrupted={ev['interrupted']}")
                    text = ""
                elif t == "voice_latency":
                    breakdowns.append(ev["lines"])
                    print("  latency:", " | ".join(ev["lines"]))
                else:
                    print(" ", ev)
            print(f"bot audio frames received: {received['frames']} (non-silent: {received['loud']})")
            await pc.close()
    return timings(track.started_at, spans, loud_at), breakdowns


def bot_segments(loud_at: list[float], gap_s: float = 0.4) -> list[tuple[float, float]]:
    """Audible bot speech as (start, end) runs; pauses shorter than gap_s are within one segment."""
    segments: list[list[float]] = []
    for t in loud_at:
        if segments and t - segments[-1][1] <= gap_s:
            segments[-1][1] = t + FRAME / RATE
        else:
            segments.append([t, t + FRAME / RATE])
    return [(a, b) for a, b in segments]


def timings(start: float, spans: list[tuple[str, float, float]], loud_at: list[float]) -> list[dict]:
    """Per utterance: reply latency, and for one spoken over the bot, how long the bot kept talking."""
    segments = bot_segments(loud_at)
    out = []
    for text, a, b in spans:
        u_start, u_end = start + a, start + b
        over = next((s for s in segments if s[0] < u_start < s[1]), None)
        reply = next((s for s in segments if s[0] > u_end), None)
        out.append(
            {
                "utterance": text,
                "reply_latency_ms": round((reply[0] - u_end) * 1000) if reply else None,
                "barge_in_stop_ms": round((over[1] - u_start) * 1000) if over else None,
            }
        )
    return out


async def run(args) -> None:
    pcm, spans = build(args.script)
    async with httpx.AsyncClient() as http:
        llm = (await http.get(f"{args.base}/api/config")).json()["llm"]
    llm_label = (
        "scripted-mock with simulated timing (first token 0.35 s): not a real model"
        if llm == "scripted-mock"
        else f"{llm} (real model, hosted)"
    )
    print(f"app's model: {llm}")
    runs = []
    for i in range(args.runs):
        if args.runs > 1:
            print(f"--- run {i + 1} of {args.runs}")
        measured, breakdowns = await main(args.base, pcm, spans)
        for m in measured:
            print(f"  measured: {m}")
        runs.append({"utterances": measured, "pipecat_breakdowns": breakdowns})
        await asyncio.sleep(2)
    if args.save:
        sys.path.insert(0, os.path.dirname(__file__))
        from harness import metadata, percentiles, save

        flat = [u for r in runs for u in r["utterances"]]
        result = {
            **metadata(
                "voice",
                labels={
                    "stt_tts": "real: Deepgram STT (nova) and TTS (aura-2), over the internet",
                    "llm": llm_label,
                    "client": "headless WebRTC client on the same machine; synthesized speech as the microphone",
                    "timing": "client side: utterance audio boundaries vs audible bot audio frames (20 ms)",
                },
                script=args.script,
                runs=args.runs,
            ),
            "reply_latency_ms": percentiles(u["reply_latency_ms"] for u in flat),
            "barge_in_stop_ms": percentiles(u["barge_in_stop_ms"] for u in flat),
            "runs_detail": runs,
        }
        print(f"wrote {save(result, 'voice')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:8000")
    parser.add_argument("script", nargs="?", default="j1", choices=sorted(SCRIPTS))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--save", action="store_true", help="write bench/results/voice-<time>.json")
    asyncio.run(run(parser.parse_args()))
