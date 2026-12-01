from collections.abc import AsyncIterator

import httpx
import pytest

from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.core import Gateway
from servicing.mocks import loans as loans_mock
from servicing.runtime.engine import Engine
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.settings import Settings
from servicing.tools.base import ToolRegistry
from servicing.tools.loans import LOAN_TOOLS


@pytest.fixture
def settings() -> Settings:
    # Instant, in-process and independent of any local .env.
    return Settings(_env_file=None, backend_mode="inprocess", mock_latency_scale=0, scripted_ttft_s=0)


@pytest.fixture
async def loans() -> AsyncIterator[LoansAdapter]:
    transport = httpx.ASGITransport(app=loans_mock.create_app(latency_scale=0))
    async with httpx.AsyncClient(transport=transport, base_url="http://loans") as client:
        yield LoansAdapter(Gateway({"loans": client}, timeout_s=2.0))


@pytest.fixture
def engine() -> Engine:
    return Engine(ScriptedLLM(ttft_s=0), ToolRegistry(LOAN_TOOLS))
