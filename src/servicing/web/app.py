"""FastAPI app: simulated login, text chat WebSocket, static UI, and the mock systems under /mock.

Run: uv run uvicorn --factory servicing.web.app:create_app
"""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.core import Gateway
from servicing.mocks import loans as loans_mock
from servicing.runtime.engine import Engine
from servicing.runtime.llm import LLM
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore, SessionStore, VersionConflict
from servicing.settings import Settings
from servicing.tools.base import ToolDeps, ToolRegistry
from servicing.tools.loans import LOAN_TOOLS

log = logging.getLogger("servicing.web")
STATIC = Path(__file__).parent / "static"

# Simulated login (ADR-0008): pick a synthetic customer. The CRM mock will own this list.
DEMO_CUSTOMERS = {"C001": "Asha Rao", "C002": "Vikram Shah"}


class LoginRequest(BaseModel):
    customer_id: str


def _configure_logging() -> None:
    # uvicorn configures only its own loggers; ours need a handler. OpenTelemetry and trace IDs
    # replace this in the observability phase (ADR-0010).
    logger = logging.getLogger("servicing")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def create_app(
    settings: Settings | None = None, llm: LLM | None = None, store: SessionStore | None = None
) -> FastAPI:
    _configure_logging()
    settings = settings or Settings()
    llm = llm or ScriptedLLM(ttft_s=settings.scripted_ttft_s)
    store = store or InMemorySessionStore()
    mocks = {"loans": loans_mock.create_app(settings.mock_latency_scale)}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.backend_mode == "inprocess":
            clients = {
                name: httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url=f"http://{name}")
                for name, mock in mocks.items()
            }
        else:
            clients = {name: httpx.AsyncClient(base_url=settings.system_base_url(name)) for name in mocks}
        gateway = Gateway(clients, timeout_s=settings.tool_timeout_s)
        app.state.loans = LoansAdapter(gateway)
        app.state.engine = Engine(llm, ToolRegistry(LOAN_TOOLS), max_rounds=settings.max_tool_rounds)
        log.info("started: llm=%s backends=%s", llm.label, settings.backend_mode)
        yield
        for client in clients.values():
            await client.aclose()

    app = FastAPI(title="Servicing assistant", lifespan=lifespan)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, same_site="strict")
    for name, mock in mocks.items():
        app.mount(f"/mock/{name}", mock)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/config")
    async def config() -> dict:
        return {"llm": llm.label, "customers": [{"id": k, "name": v} for k, v in DEMO_CUSTOMERS.items()]}

    @app.post("/api/login")
    async def login(body: LoginRequest, request: Request) -> dict:
        if body.customer_id not in DEMO_CUSTOMERS:
            raise HTTPException(400, "unknown customer")
        session = await store.create(body.customer_id)
        request.session["sid"] = session.id
        return {"customer_id": body.customer_id, "name": DEMO_CUSTOMERS[body.customer_id]}

    @app.post("/api/logout")
    async def logout(request: Request) -> dict:
        request.session.clear()
        return {}

    @app.websocket("/ws/chat")
    async def chat(ws: WebSocket) -> None:
        sid = ws.session.get("sid")
        if not sid or await store.get(sid) is None:
            await ws.close(code=4401, reason="login required")
            return
        await ws.accept()
        try:
            while True:
                msg = await ws.receive_json()
                text = str(msg.get("text", "")).strip()
                if text:
                    await _run_turn(ws, sid, text)
        except WebSocketDisconnect:
            pass

    async def _run_turn(ws: WebSocket, sid: str, text: str) -> None:
        # Stateless turn (ADR-0009): load, run, save with a version check.
        session = await store.get(sid)
        if session is None:
            await ws.send_json({"type": "error", "message": "session expired"})
            return
        turn_id = uuid.uuid4().hex[:12]
        start = time.perf_counter()
        await ws.send_json({"type": "turn_start", "turn_id": turn_id})
        deps = ToolDeps(customer_id=session.customer_id, loans=app.state.loans)
        async for ev in app.state.engine.respond(session, text, deps):
            await ws.send_json(ev.model_dump(mode="json"))
        try:
            await store.save(session)
        except VersionConflict:
            log.warning("session %s changed during turn %s; turn not saved", sid, turn_id)
        await ws.send_json(
            {"type": "turn_end", "turn_id": turn_id, "ms": round((time.perf_counter() - start) * 1000, 1)}
        )

    return app
