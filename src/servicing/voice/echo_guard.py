"""Stop the bot interrupting itself on its own echo (ADR-0003 spike outcome).

Found in the voice spike: with browser echo cancellation on, residual speaker echo still
triggered voice activity, the bot "barged in" on itself, transcribed its own words and
answered them. Pipecat's default start strategy lets any voice activity interrupt.

Two layers:
1. While the bot speaks, an interruption needs >= min_words transcribed words (counted across
   transcript fragments), not just voice activity.
2. A transcript arriving while the bot speaks, or shortly after, is dropped if it mostly
   repeats what the bot just said (word-bigram overlap with recent bot speech).
Cost: barge-in waits for words, so it is slower than VAD alone (to be measured, ADR-0010).
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import Callable

from pipecat.frames.frames import BotStoppedSpeakingFrame, InterimTranscriptionFrame, TranscriptionFrame
from pipecat.turns.user_start.min_words_user_turn_start_strategy import MinWordsUserTurnStartStrategy
from pipecat.utils.text.word_count import count_spoken_words

log = logging.getLogger("servicing.voice.echo")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class RecentBotSpeech:
    """Rolling record of what the bot sent to TTS."""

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
    """Fraction of the transcript's word bigrams found in recent bot speech (unigram if one word)."""
    w = _words(transcript)
    if not w or not bot_words:
        return 0.0
    if len(w) == 1:
        return 1.0 if w[0] in set(bot_words) else 0.0
    bot_bigrams = set(zip(bot_words, bot_words[1:], strict=False))
    grams = list(zip(w, w[1:], strict=False))
    return sum(g in bot_bigrams for g in grams) / len(grams)


class EchoAwareUserTurnStartStrategy(MinWordsUserTurnStartStrategy):
    def __init__(
        self,
        recent: RecentBotSpeech,
        *,
        min_words: int = 2,
        echo_tail_s: float = 2.0,
        echo_threshold: float = 0.6,
        on_suppressed: Callable[[str, float], None] | None = None,
        **kwargs,
    ):
        super().__init__(min_words=min_words, **kwargs)
        self._recent = recent
        self._echo_tail_s = echo_tail_s
        self._threshold = echo_threshold
        self._on_suppressed = on_suppressed
        self._bot_stopped_at = 0.0
        # Words from final transcripts heard while the bot speaks that haven't yet reached
        # min_words. Pipecat's base class judges each fragment alone and discards short ones,
        # which lost the start of real interruptions ("Actually, when" arrived as separate
        # finals and "is my next EMI due?" was all that remained). We count across fragments.
        self._pending_words = 0

    async def handle_user_turn_started(self):
        await super().handle_user_turn_started()
        self._pending_words = 0

    async def _handle_bot_stopped_speaking(self, frame: BotStoppedSpeakingFrame):
        await super()._handle_bot_stopped_speaking(frame)
        self._bot_stopped_at = time.monotonic()
        if self._pending_words:
            # A lone "okay" or "mm-hmm" over the bot: not an interruption, and it shouldn't
            # be prefixed to the customer's next turn.
            self._pending_words = 0
            await self.trigger_reset_aggregation()

    async def _handle_transcription(self, frame: TranscriptionFrame | InterimTranscriptionFrame):
        in_echo_window = self._bot_speaking or (time.monotonic() - self._bot_stopped_at) < self._echo_tail_s
        if in_echo_window:
            score = echo_score(frame.text, self._recent.words())
            if score >= self._threshold:
                log.info("echo suppressed score=%.2f text=%r", score, frame.text)
                if self._on_suppressed and isinstance(frame, TranscriptionFrame):
                    self._on_suppressed(frame.text, score)
                self._pending_words = 0
                await self.trigger_reset_aggregation()
                return
        if not self._bot_speaking:
            await super()._handle_transcription(frame)  # bot silent: one word starts a turn
            return

        words = self._pending_words + count_spoken_words(frame.text)
        if isinstance(frame, TranscriptionFrame):
            self._pending_words = words  # finals accumulate; interims are previews of the next final
        if words >= self._min_words:
            self._pending_words = 0
            await self.report_user_turn_started()
        # Below the threshold: keep the fragment in the aggregation and wait for more words.
