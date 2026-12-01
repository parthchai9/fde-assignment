"""Provider-neutral conversation history. Serialisable, so sessions can move to an external store."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from servicing.tools.base import ToolResult


class ToolCall(BaseModel):
    id: str
    name: str
    args: dict[str, Any]
    signature: str | None = None  # opaque provider data to send back with the call (Gemini thought signature)


class UserMsg(BaseModel):
    role: Literal["user"] = "user"
    text: str


class AssistantMsg(BaseModel):
    role: Literal["assistant"] = "assistant"
    text: str = ""
    tool_calls: list[ToolCall] = []


class ToolResultMsg(BaseModel):
    role: Literal["tool"] = "tool"
    call_id: str
    name: str
    args: dict[str, Any]
    result: ToolResult


Message = Annotated[UserMsg | AssistantMsg | ToolResultMsg, Field(discriminator="role")]
