"""Echo scoring: the bot's own words coming back through the mic score high; a real interruption scores low.

Cases come from the voice spike, where speaker echo made the bot answer itself (ADR-0003).
"""

import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
)

from servicing.voice.echo_guard import EchoAwareUserTurnStartStrategy, RecentBotSpeech, echo_score

BOT_SAID = (
    "Your EMI changed from 24 thousand 471 rupees to 25 thousand 575 rupees because your floating rate "
    "was reset from 8.5 percent to 9.25 percent. If you prepay 50 thousand rupees today and keep your EMI "
    "the same, your loan finishes 7 months sooner."
)


def bot_words() -> list[str]:
    recent = RecentBotSpeech()
    recent.add(BOT_SAID)
    return recent.words()


@pytest.mark.parametrize(
    "echo",
    ["because your floating rate was reset", "keep your EMI the same", "your loan finishes 7 months sooner"],
)
def test_echo_of_bot_speech_scores_high(echo):
    assert echo_score(echo, bot_words()) >= 0.6


@pytest.mark.parametrize(
    "interruption",
    ["Actually, check my last payment first", "what if I prepay twenty thousand", "wait stop", "hold on"],
)
def test_real_interruptions_score_low(interruption):
    assert echo_score(interruption, bot_words()) < 0.6


def test_nothing_said_means_no_echo():
    assert echo_score("anything at all", []) == 0.0


# --- start strategy: when does speech over the bot count as an interruption? ---


class Recorder(EchoAwareUserTurnStartStrategy):
    """Records decisions instead of signalling the user aggregator."""

    def __init__(self, recent):
        super().__init__(recent, min_words=2)
        self.calls: list[str] = []

    async def report_user_turn_started(self):
        self.calls.append("start")

    async def trigger_reset_aggregation(self):
        self.calls.append("reset")


def final(text):
    return TranscriptionFrame(text=text, user_id="u", timestamp="0")


def interim(text):
    return InterimTranscriptionFrame(text=text, user_id="u", timestamp="0")


async def speaking_strategy():
    recent = RecentBotSpeech()
    recent.add(BOT_SAID)
    strategy = Recorder(recent)
    await strategy.process_frame(BotStartedSpeakingFrame())
    return strategy


async def test_interruption_split_across_fragments_is_kept():
    s = await speaking_strategy()
    await s.process_frame(final("Actually,"))
    assert s.calls == []  # one word: wait, don't discard
    await s.process_frame(interim("when is"))
    assert s.calls == ["start"]


async def test_echo_while_speaking_is_dropped():
    s = await speaking_strategy()
    await s.process_frame(final("because your floating rate was reset"))
    assert s.calls == ["reset"]


async def test_lone_backchannel_is_discarded_when_bot_finishes():
    s = await speaking_strategy()
    await s.process_frame(final("okay"))
    await s.process_frame(BotStoppedSpeakingFrame())
    assert s.calls == ["reset"]


async def test_one_word_starts_a_turn_when_bot_is_silent():
    s = Recorder(RecentBotSpeech())
    await s.process_frame(final("hello"))
    assert s.calls == ["start"]
