"""Fault injection for the mock systems (ADR-0006): make a backend slow, flaky or down on cue.

Randomness is seeded per system so tests and the bench are repeatable.
"""

from __future__ import annotations

import asyncio
import random
from enum import StrEnum

from fastapi import HTTPException


class FaultProfile(StrEnum):
    NORMAL = "normal"
    SLOW = "slow"  # every call takes slow_factor x its normal latency
    FLAKY = "flaky"  # a share of calls fail with 503
    DOWN = "down"  # every call fails with 503


class FaultInjector:
    def __init__(self, latency_scale: float = 1.0, seed: int = 7, flaky_rate: float = 0.3, slow_factor: float = 4.0):
        self.latency_scale = latency_scale
        self._seed = seed
        self._flaky_rate = flaky_rate
        self._slow_factor = slow_factor
        self._profiles: dict[str, FaultProfile] = {}
        self._rngs: dict[str, random.Random] = {}

    def profiles(self) -> dict[str, FaultProfile]:
        return dict(self._profiles)

    def register(self, system: str) -> None:
        self._profiles.setdefault(system, FaultProfile.NORMAL)

    def set(self, system: str, profile: FaultProfile) -> None:
        if system not in self._profiles:
            raise KeyError(system)
        self._profiles[system] = profile
        self._rngs[system] = random.Random(f"{self._seed}:{system}")  # same sequence each time it's set

    def reset(self) -> None:
        for system in self._profiles:
            self.set(system, FaultProfile.NORMAL)

    async def before(self, system: str, base_latency_s: float) -> None:
        """Call at the start of every read handler: applies injected failures, then latency."""
        self.check(system)
        await self.delay(system, base_latency_s)

    def check(self, system: str) -> None:
        """Raise the injected failure, if any. Write handlers call this before changing state."""
        profile = self._profiles.get(system, FaultProfile.NORMAL)
        if profile is FaultProfile.DOWN:
            raise HTTPException(503, f"{system} unavailable (injected fault)")
        if profile is FaultProfile.FLAKY:
            rng = self._rngs.setdefault(system, random.Random(f"{self._seed}:{system}"))
            if rng.random() < self._flaky_rate:
                raise HTTPException(503, f"{system} failed (injected flaky fault)")

    async def delay(self, system: str, base_latency_s: float) -> None:
        """Simulated latency. Write handlers call this after committing, so a slow reply can
        time out the caller after the change was made: the case reconciliation exists for."""
        delay = base_latency_s * self.latency_scale
        if self._profiles.get(system) is FaultProfile.SLOW:
            delay *= self._slow_factor
        if delay > 0:
            await asyncio.sleep(delay)
