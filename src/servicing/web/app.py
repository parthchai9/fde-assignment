"""FastAPI app: simulated login, text chat, voice (WebRTC), static UI, and the mock systems under /mock.

Run: uv run uvicorn --factory servicing.web.app:create_app
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.sessions import SessionMiddleware

from servicing.gateway.adapters.crm import CrmAdapter
from servicing.gateway.adapters.loans import LoansAdapter
from servicing.gateway.adapters.payments import PaymentsAdapter
from servicing.gateway.adapters.policy import PolicyAdapter
from servicing.gateway.adapters.serviceops import ServiceOpsAdapter
from servicing.gateway.breaker import CircuitBreaker
from servicing.gateway.core import Gateway
from servicing.mocks import crm as crm_mock
from servicing.mocks import loans as loans_mock
from servicing.mocks import payments as payments_mock
from servicing.mocks import policy as policy_mock
from servicing.mocks import serviceops as serviceops_mock
from servicing.mocks.faults import FaultInjector, FaultProfile
from servicing.runtime.actions import ActionFlow, Decision
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.engine import Engine
from servicing.runtime.llm import LLM
from servicing.runtime.scripted_llm import ScriptedLLM
from servicing.runtime.session import InMemorySessionStore, SessionStore
from servicing.runtime.turns import SessionEvents, SessionExpired, TurnRunner
from servicing.settings import Settings
from servicing.tools.actions import ACTIONS
from servicing.tools.base import ToolDeps, ToolRegistry
from servicing.tools.loans import LOAN_TOOLS
from servicing.tools.payments import PAYMENT_TOOLS

log = logging.getLogger("servicing.web")
STATIC = Path(__file__).parent / "static"

# Simulated login (ADR-0008): pick a synthetic customer. The CRM mock will own this list.
DEMO_CUSTOMERS = {"C001": "Asha Rao", "C002": "Vikram Shah"}


class LoginRequest(BaseModel):
    customer_id: str


class ActionMessage(BaseModel):
    """A button press or code entered on a confirmation card."""

    type: Literal["action"]
    proposal_id: str
    decision: Decision
    otp: str | None = Field(None, max_length=20)


class FaultUpdate(BaseModel):
    profile: FaultProfile


class VoiceOffer(BaseModel):
    """Browser WebRTC offer. ICE candidates are gathered before sending, so no trickle/PATCH."""

    sdp: str
    type: str
    pc_id: str | None = None
    restart_pc: bool | None = None


def _configure_logging() -> None:
    # uvicorn configures only its own loggers; ours need a handler. OpenTelemetry and trace IDs
    # replace this in the observability phase (ADR-0010).
    logger = logging.getLogger("servicing")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def create_app(settings: Settings | None = None, llm: LLM | None = None, store: SessionStore | None = None) -> FastAPI:
    _configure_logging()
    settings = settings or Settings()
    llm = llm or ScriptedLLM(ttft_s=settings.scripted_ttft_s)
    store = store or InMemorySessionStore()
    registry = ToolRegistry(LOAN_TOOLS + PAYMENT_TOOLS)
    events = SessionEvents()
    audit = InMemoryAuditLog()
    actions = ActionFlow(ACTIONS, audit, ttl_s=settings.action_ttl_s, max_otp_attempts=settings.otp_max_attempts)
    faults = FaultInjector(latency_scale=settings.mock_latency_scale, seed=settings.fault_seed)
    mocks = {
        name: module.create_app(faults)
        for name, module in {
            "crm": crm_mock,
            "loans": loans_mock,
            "payments": payments_mock,
            "policy": policy_mock,
            "serviceops": serviceops_mock,
        }.items()
    }
    voice_tasks: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.backend_mode == "inprocess":
            clients = {
                name: httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url=f"http://{name}")
                for name, mock in mocks.items()
            }
        else:
            clients = {name: httpx.AsyncClient(base_url=settings.system_base_url(name)) for name in mocks}
        gateway = Gateway(
            clients,
            call_timeout_s=settings.call_timeout_s,
            breaker_factory=lambda: CircuitBreaker(settings.breaker_failure_threshold, settings.breaker_cooldown_s),
        )
        adapters = {
            "loans": LoansAdapter(gateway),
            "policy": PolicyAdapter(gateway),
            "crm": CrmAdapter(gateway),
            "payments": PaymentsAdapter(gateway),
            "serviceops": ServiceOpsAdapter(gateway),
        }
        engine = Engine(llm, registry, actions=actions, max_rounds=settings.max_tool_rounds)
        app.state.gateway = gateway
        app.state.turns = TurnRunner(
            store,
            engine,
            lambda ctx: ToolDeps(ctx=ctx, **adapters),
            events,
            actions,
            budgets_s={
                "text": settings.turn_budget_text_s,
                "voice": settings.turn_budget_voice_s,
                "ui": settings.turn_budget_text_s,
            },
        )
        app.state.webrtc = None  # created on first voice call, so text-only runs never load Pipecat
        log.info(
            "started: llm=%s backends=%s voice=%s",
            llm.label,
            settings.backend_mode,
            "on" if settings.deepgram_api_key else "off (no DEEPGRAM_API_KEY)",
        )
        yield
        for task in list(voice_tasks):
            task.cancel()
        if app.state.webrtc is not None:
            await app.state.webrtc.close()
        for client in clients.values():
            await client.aclose()

    app = FastAPI(title="Servicing assistant", lifespan=lifespan)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, same_site="strict")
    for name, mock in mocks.items():
        app.mount(f"/mock/{name}", mock)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    async def current_session_id(request: Request) -> str:
        sid = request.session.get("sid")
        if not sid or await store.get(sid) is None:
            raise HTTPException(401, "login required")
        return sid

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/config")
    async def config() -> dict:
        return {
            "llm": llm.label,
            "voice": settings.deepgram_api_key is not None,
            "dev_panel": settings.dev_panel,
            "customers": [{"id": k, "name": v} for k, v in DEMO_CUSTOMERS.items()],
        }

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
        """Text input, plus every event for this session (text and voice turns) out to the UI."""
        sid = ws.session.get("sid")
        if not sid or await store.get(sid) is None:
            await ws.close(code=4401, reason="login required")
            return
        await ws.accept()
        queue = events.subscribe(sid)

        async def forward() -> None:
            while True:
                await ws.send_json(await queue.get())

        forwarder = asyncio.create_task(forward())
        try:
            while True:
                msg = await ws.receive_json()
                try:
                    if msg.get("type") == "action":
                        action = ActionMessage.model_validate(msg)
                        turn = app.state.turns.decide(sid, action.proposal_id, action.decision, action.otp)
                    else:
                        text = str(msg.get("text", "")).strip()
                        if not text:
                            continue
                        turn = app.state.turns.run(sid, text, "text")
                    async for _ in turn:
                        pass  # events reach the UI through the session's event stream
                except ValidationError:
                    await ws.send_json({"type": "error", "message": "Invalid action message."})
                except SessionExpired:
                    await ws.send_json({"type": "error", "message": "Session expired. Please sign in again."})
        except WebSocketDisconnect:
            pass
        finally:
            forwarder.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await forwarder
            events.unsubscribe(sid, queue)

    if settings.dev_panel:

        @app.get("/api/dev/state")
        async def dev_state(request: Request) -> dict:
            """Fault profiles, breaker states, recent backend calls, the audit trail, and this
            session's stub one-time code (standing in for the SMS a real provider would send)."""
            gateway: Gateway = app.state.gateway
            sid = request.session.get("sid")
            session = await store.get(sid) if sid else None
            pending = session.pending_action if session else None
            stub_sms = None
            if pending is not None and pending.stage == "otp":
                stub_sms = {"to": pending.proposal.otp_to, "code": pending.otp, "action": pending.proposal.title}
            return {
                "faults": faults.profiles(),
                "breakers": gateway.breaker_states(),
                "calls": [vars(c) for c in list(gateway.recent_calls)[-25:]][::-1],
                "audit": [r.model_dump(mode="json") for r in audit.recent(10)][::-1],
                "stub_sms": stub_sms,
            }

        @app.put("/api/dev/faults/{system}")
        async def set_fault(system: str, body: FaultUpdate) -> dict:
            try:
                faults.set(system, body.profile)
            except KeyError:
                raise HTTPException(404, f"unknown system {system!r}") from None
            log.warning("fault injected: %s -> %s", system, body.profile)
            return {"faults": faults.profiles()}

        @app.post("/api/dev/faults/reset")
        async def reset_faults() -> dict:
            faults.reset()
            return {"faults": faults.profiles()}

    @app.post("/api/voice/offer")
    async def voice_offer(body: VoiceOffer, request: Request) -> dict:
        sid = await current_session_id(request)  # voice is bound to the same login as text (ADR-0008)
        if settings.deepgram_api_key is None:
            raise HTTPException(503, "Voice needs DEEPGRAM_API_KEY in .env")

        from pipecat.transports.smallwebrtc.request_handler import (  # heavy: imported on first use
            SmallWebRTCRequest,
            SmallWebRTCRequestHandler,
        )

        from servicing.voice.pipeline import run_voice_session

        if app.state.webrtc is None:
            app.state.webrtc = SmallWebRTCRequestHandler()
        fillers = {spec.name: spec.filler for spec in registry.specs() if spec.filler}

        async def start_session(connection) -> None:
            task = asyncio.create_task(
                run_voice_session(
                    connection,
                    session_id=sid,
                    turns=app.state.turns,
                    fillers=fillers,
                    settings=settings,
                    events=events,
                )
            )
            voice_tasks.add(task)
            task.add_done_callback(voice_tasks.discard)

        answer = await app.state.webrtc.handle_web_request(
            request=SmallWebRTCRequest(sdp=body.sdp, type=body.type, pc_id=body.pc_id, restart_pc=body.restart_pc),
            webrtc_connection_callback=start_session,
        )
        return answer

    return app
