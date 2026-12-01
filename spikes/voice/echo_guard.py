"""SPIKE (throwaway): stop the bot from interrupting itself on its own echo.

Observed in the first voice run: browser AEC was on, yet residual speaker echo
triggered VAD, the bot "barged in" on itself, transcribed its own words and
answered them. Pipecat's default start strategy lets any VAD activity interrupt.

Two layers:
1. While the bot speaks, an interruption needs >= min_words transcribed words
   (Pipecat's MinWordsUserTurnStartStrategy), not just voice activity.
2. A transcript arriving while the bot speaks (or shortly after) is dropped if
   it mostly repeats what the bot just said: bigram overlap with recent bot text.
"""

from __future__ import annotations

import re
import time
from collections import deque

from loguru import logger

from pipecat.frames.frames import BotStoppedSpeakingFrame, InterimTranscriptionFrame, TranscriptionFrame
from pipecat.turns.user_start.min_words_user_turn_start_strategy import MinWordsUserTurnStartStrategy


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class RecentBotSpeech:
    """Rolling record of text the bot sent to TTS."""

    def __init__(self, window_s: float = 20.0):
        self._window_s = window_s
        self._items: deque[tuple[float, str]] = deque()

    def add(self, text: str) -> None:
        self._items.append((time.monotonic(), text))

    def words(self) -> list[str]:
        cutoff = time.monotonic() - self._window_s
        while self._items and self._items[0][0] < cutoff:
            self._items.popleft()
        return _words(" ".join(t for _, t in self._items))


def echo_score(transcript: str, bot_words: list[str]) -> float:
    """Fraction of the transcript's bigrams (unigrams if one word) found in recent bot speech."""
    w = _words(transcript)
    if not w or not bot_words:
        return 0.0
    if len(w) == 1:
        return 1.0 if w[0] in set(bot_words) else 0.0
    bot_bigrams = set(zip(bot_words, bot_words[1:]))
    grams = list(zip(w, w[1:]))
    return sum(g in bot_bigrams for g in grams) / len(grams)


class EchoAwareUserTurnStartStrategy(MinWordsUserTurnStartStrategy):
    def __init__(self, recent: RecentBotSpeech, *, min_words: int = 2, echo_tail_s: float = 2.0,
                 echo_threshold: float = 0.6, on_suppressed=None, **kwargs):
        super().__init__(min_words=min_words, **kwargs)
        self._recent = recent
        self._echo_tail_s = echo_tail_s
        self._threshold = echo_threshold
        self._bot_stopped_at = 0.0
        self._on_suppressed = on_suppressed

    async def _handle_bot_stopped_speaking(self, frame: BotStoppedSpeakingFrame):
        await super()._handle_bot_stopped_speaking(frame)
        self._bot_stopped_at = time.monotonic()

    async def _handle_transcription(self, frame: TranscriptionFrame | InterimTranscriptionFrame):
        in_echo_window = self._bot_speaking or (time.monotonic() - self._bot_stopped_at) < self._echo_tail_s
        if in_echo_window:
            score = echo_score(frame.text, self._recent.words())
            if score >= self._threshold:
                logger.info(f"echo suppressed (score={score:.2f}): {frame.text!r}")
                if self._on_suppressed and isinstance(frame, TranscriptionFrame):
                    self._on_suppressed(frame.text, score)
                await self.trigger_reset_aggregation()
                return
        await super()._handle_transcription(frame)
