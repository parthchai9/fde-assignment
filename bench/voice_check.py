"""Headless voice check (needs DEEPGRAM_API_KEY): no microphone or person needed.

Synthesizes the voice script with Deepgram TTS, plays it into a running app over WebRTC as a
fake microphone, and prints what the app heard, said and measured. The second utterance is
timed to land while the bot is answering, to exercise barge-in.

Usage: make voice-check                (app must be running: make run)
       uv run --env-file .env python bench/voice_check.py http://127.0.0.1:8000 actions
The "actions" script raises a dispute and confirms it by saying "Yes."
"""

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


async def main(base: str, script: str):
    silence = lambda s: np.zeros(int(RATE * s), dtype=np.int16)  # noqa: E731
    parts = [silence(5)]  # let the greeting play
    for q, gap in SCRIPTS[script]:
        parts += [synth(q), silence(gap)]
    pcm = np.concatenate(parts)

    async with httpx.AsyncClient(base_url=base) as http:
        (await http.post("/api/login", json={"customer_id": "C001"})).raise_for_status()
        cookie = "; ".join(f"{k}={v}" for k, v in http.cookies.items())

        ws_url = base.replace("http", "ws") + "/ws/chat"
        async with websockets.connect(ws_url, additional_headers={"Cookie": cookie}) as ws:
            pc = RTCPeerConnection()
            pc.addTrack(ScriptTrack(pcm))
            received = {"frames": 0, "loud": 0}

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
                    print("  latency:", " | ".join(ev["lines"]))
                else:
                    print(" ", ev)
            print(f"bot audio frames received: {received['frames']} (non-silent: {received['loud']})")
            await pc.close()


asyncio.run(
    main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000", sys.argv[2] if len(sys.argv) > 2 else "j1")
)
