"""Typed settings from the environment (prefix SERVICING_), with .env support."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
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

    # Backend resilience (ADR-0006). Starting values, not measurements; tune with the bench.
    call_timeout_s: float = 2.0
    # Connections per backend system, all kept alive for reuse. httpx keeps only 20 alive by
    # default: under load every call beyond that opened and closed a new TCP connection, and the
    # load test showed the churn ending in connect timeouts while the backends were idle.
    backend_pool_size: int = 100
    turn_budget_text_s: float = 10.0
    turn_budget_voice_s: float = 6.0
    breaker_failure_threshold: int = 3
    breaker_cooldown_s: float = 10.0
    fault_seed: int = 7
    # Dev panel and /api/dev/* (fault injection, breaker state). Local demo only: unauthenticated.
    dev_panel: bool = True

    # Actions (ADR-0008): how long a proposal waits for approval, and wrong one-time codes allowed.
    action_ttl_s: float = 300.0
    otp_max_attempts: int = 3

    # Workflow packs (ADR-0007): one folder per pack, validated at startup.
    packs_dir: Path = Path(__file__).resolve().parents[2] / "packs"

    # Tracing (ADR-0010): finished spans are also appended here as JSONL, if set.
    trace_file: Path | None = None

    # The model (ADR-0002, amended): "auto" uses Gemini when GEMINI_API_KEY is set, else scripted.
    llm: Literal["auto", "scripted", "gemini"] = "auto"
    gemini_api_key: SecretStr | None = Field(None, validation_alias="GEMINI_API_KEY")
    # Free-tier availability varies by model and hour; this one answered fastest when chosen.
    gemini_model: str = "gemini-3.5-flash-lite"
    # Thinking delays the first word: minimal | low | medium | high, or empty for the model's default.
    gemini_thinking_level: str | None = "minimal"

    # A model that sends nothing for this long (first token or any gap) ends the turn politely.
    llm_stall_timeout_s: float = 12.0

    max_tool_rounds: int = 4
    # Simulated time-to-first-token of the scripted LLM (labelled mocked in any measurement).
    scripted_ttft_s: float = 0.35

    # Voice (needs DEEPGRAM_API_KEY; read without the SERVICING_ prefix, like other provider keys).
    deepgram_api_key: SecretStr | None = Field(None, validation_alias="DEEPGRAM_API_KEY")
    # While the bot speaks, an interruption needs this many transcribed words (echo guard).
    voice_min_words: int = 2
    # Silence after which a turn ends even if the end-of-turn model says "incomplete".
    # Pipecat's default is 3 s; the spike measured it dominating 4 of 7 turns. Tune with the bench.
    voice_turn_fallback_s: float = 1.5

    def system_base_url(self, system: str) -> str:
        root = self.backend_base_url or f"http://{self.host}:{self.port}/mock"
        return f"{root.rstrip('/')}/{system}"
