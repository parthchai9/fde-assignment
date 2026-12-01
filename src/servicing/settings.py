"""Typed settings from the environment (prefix SERVICING_), with .env support."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SERVICING_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    # Signs the session cookie. The default is for local runs only.
    session_secret: str = "dev-only-not-a-secret"

    # "http": call the mock systems over real HTTP (loopback to this app's /mock/*, or
    # backend_base_url). "inprocess": same HTTP semantics via httpx's ASGI transport, no
    # socket; used by tests (ADR-0006).
    backend_mode: Literal["http", "inprocess"] = "http"
    backend_base_url: str | None = None
    # Multiplies every mock system's simulated latency; 0 makes tests instant.
    mock_latency_scale: float = 1.0

    tool_timeout_s: float = 2.0
    max_tool_rounds: int = 4
    # Simulated time-to-first-token of the scripted LLM (labelled mocked in any measurement).
    scripted_ttft_s: float = 0.35

    def system_base_url(self, system: str) -> str:
        root = self.backend_base_url or f"http://{self.host}:{self.port}/mock"
        return f"{root.rstrip('/')}/{system}"
