"""LLM interface the engine depends on. Implementations: ScriptedLLM (key-free), Claude (later)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from servicing.runtime.messages import Message, ToolCall
from servicing.tools.base import ToolSpec


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCallsRequested:
    calls: list[ToolCall]


LLMEvent = TextDelta | ToolCallsRequested


class LLM(Protocol):
    label: str  # recorded with every measurement, e.g. "scripted-mock" or a model ID

    def stream(
        self, system: str, history: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> AsyncIterator[LLMEvent]:
        """Stream one model step: text deltas, then optionally one batch of tool calls."""
        ...
