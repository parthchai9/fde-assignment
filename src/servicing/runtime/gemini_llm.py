"""Gemini adapter for the LLM interface (google-genai SDK), with native function calling.

Maps our provider-neutral history to Gemini contents and streams the reply back as text deltas
and one batch of tool calls. The SDK's automatic function calling is off: the engine runs
tools, so their results stay sourced, checked and traced.
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

from google import genai
from google.genai import types

from servicing.runtime.llm import LLMEvent, TextDelta, ToolCallsRequested
from servicing.runtime.messages import AssistantMsg, Message, ToolCall, ToolResultMsg, UserMsg
from servicing.tools.base import ToolSpec


def declaration(spec: ToolSpec) -> types.FunctionDeclaration:
    schema = spec.input_schema()
    schema.pop("title", None)
    return types.FunctionDeclaration(name=spec.name, description=spec.description, parameters_json_schema=schema)


def tool_response(msg: ToolResultMsg) -> dict[str, Any]:
    """What the model sees of a tool result: data, status, gaps and sources. Cards (for the UI)
    and proposals (for the action flow) are not the model's business."""
    return msg.result.model_dump(mode="json", exclude={"card", "proposal"})


def to_contents(history: Sequence[Message]) -> list[types.Content]:
    contents: list[types.Content] = []
    for m in history:
        if isinstance(m, UserMsg):
            contents.append(types.Content(role="user", parts=[types.Part(text=m.text)]))
        elif isinstance(m, AssistantMsg):
            parts = [types.Part(text=m.text)] if m.text else []
            parts += [
                types.Part(
                    function_call=types.FunctionCall(name=c.name, args=c.args),
                    thought_signature=base64.b64decode(c.signature) if c.signature else None,
                )
                for c in m.tool_calls
            ]
            if parts:  # Gemini rejects empty turns
                contents.append(types.Content(role="model", parts=parts))
        elif isinstance(m, ToolResultMsg):
            part = types.Part(function_response=types.FunctionResponse(name=m.name, response=tool_response(m)))
            last = contents[-1] if contents else None
            if last is not None and last.role == "user" and last.parts and last.parts[0].function_response:
                last.parts.append(part)  # results of one step's parallel calls go back together
            else:
                contents.append(types.Content(role="user", parts=[part]))
    return contents


class GeminiLLM:
    def __init__(
        self, api_key: str, model: str, *, thinking_level: str | None = "minimal", client: genai.Client | None = None
    ):
        self.label = f"gemini:{model}"
        self._model = model
        self._thinking_level = thinking_level
        self._client = client or genai.Client(api_key=api_key)

    def _config(self, system: str, tools: Sequence[ToolSpec]) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=[declaration(t) for t in tools])] if tools else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            # Thinking delays the first token; "minimal" keeps voice responsive (configurable).
            thinking_config=types.ThinkingConfig(thinking_level=self._thinking_level) if self._thinking_level else None,
            temperature=0.2,
        )

    async def stream(
        self, system: str, history: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> AsyncIterator[LLMEvent]:
        calls: list[ToolCall] = []
        stream = await self._client.aio.models.generate_content_stream(
            model=self._model, contents=to_contents(history), config=self._config(system, tools)
        )
        async for chunk in stream:
            for part in _parts(chunk):
                if part.text and not part.thought:
                    yield TextDelta(part.text)
                if part.function_call is not None:
                    fc = part.function_call
                    calls.append(
                        ToolCall(
                            id=uuid.uuid4().hex[:12],
                            name=fc.name or "",
                            args=dict(fc.args or {}),
                            signature=base64.b64encode(part.thought_signature).decode()
                            if part.thought_signature
                            else None,
                        )
                    )
        if calls:
            yield ToolCallsRequested(calls)


def _parts(chunk: types.GenerateContentResponse) -> list[types.Part]:
    if not chunk.candidates or chunk.candidates[0].content is None:
        return []
    return chunk.candidates[0].content.parts or []
