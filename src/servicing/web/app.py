"""FastAPI app: simulated login, text chat, voice (WebRTC), static UI, and the mock systems under /mock.

Workflow packs are loaded and validated at startup (a bad pack stops the start); each session
runs one pack, chosen from the customer's products and switchable in the UI (ADR-0007).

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

from servicing import assembly, telemetry
from servicing.gateway.breaker import CircuitBreaker
from servicing.gateway.core import BackendError, CallContext, Gateway
from servicing.mocks.faults import FaultInjector, FaultProfile
from servicing.packs.loader import load_default_packs
from servicing.packs.model import Pack
from servicing.runtime.actions import ActionFlow, Decision
from servicing.runtime.audit import InMemoryAuditLog
from servicing.runtime.llm import LLM
from servicing.runtime.session import InMemorySessionStore, SessionStore
from servicing.runtime.turns import SessionEvents, SessionExpired, UnknownPack
from servicing.settings import Settings
from servicing.tools.actions import ACTIONS

log = logging.getLogger("servicing.web")
STATIC = Path(__file__).parent / "static"

# Simulated login (ADR-0008): pick a synthetic customer. The CRM mock will own this list.
DEMO_CUSTOMERS = {"C001": "Asha Rao", "C002": "Vikram Shah"}


class LoginRequest(BaseModel):
    customer_id: str


class PackChoice(BaseModel):
    pack_id: str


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
        handler.addFilter(telemetry.TraceIdFilter())
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s trace=%(trace_id)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def create_app(settings: Settings | None = None, llm: LLM | None = None, store: SessionStore | None = None) -> FastAPI:
    _configure_logging()
    settings = settings or Settings()
    spans = telemetry.setup()
    spans.write_to(settings.trace_file)
    llm = llm or assembly.make_llm(settings)
    store = store or InMemorySessionStore()
    packs = load_default_packs(settings.packs_dir)
    events = SessionEvents()
    audit = InMemoryAuditLog()
    actions = ActionFlow(ACTIONS, audit, ttl_s=settings.action_ttl_s, max_otp_attempts=settings.otp_max_attempts)
    faults = FaultInjector(latency_scale=settings.mock_latency_scale, seed=settings.fault_seed)
    mocks = assembly.mock_apps(faults, packs)
    voice_tasks: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.backend_mode == "inprocess":
            clients = {
                name: httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url=f"http://{name}")
                for name, mock in mocks.items()
            }
        else:
            pool = httpx.Limits(
                max_connections=settings.backend_pool_size, max_keepalive_connections=settings.backend_pool_size
            )
            clients = {name: httpx.AsyncClient(base_url=settings.system_base_url(name), limits=pool) for name in mocks}
        gateway = Gateway(
            clients,
            call_timeout_s=settings.call_timeout_s,
            breaker_factory=lambda: CircuitBreaker(settings.breaker_failure_threshold, settings.breaker_cooldown_s),
        )
        backend = assembly.adapters(gateway)
        app.state.gateway = gateway
        app.state.crm = backend["crm"]
        app.state.turns = assembly.turn_runner(
            llm,
            packs,
            backend,
            store,
            events,
            actions,
            max_rounds=settings.max_tool_rounds,
            llm_stall_timeout_s=settings.llm_stall_timeout_s,
            budgets_s={
                "text": settings.turn_budget_text_s,
                "voice": settings.turn_budget_voice_s,
                "ui": settings.turn_budget_text_s,
            },
        )
        app.state.webrtc = None  # created on first voice call, so text-only runs never load Pipecat
        log.info(
            "started: llm=%s packs=%s backends=%s voice=%s",
            llm.label,
            ",".join(packs),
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

    async def packs_for(customer_id: str) -> list[Pack]:
        """The packs for the customer's products, in the CRM's product order (the first is where
        they start)."""
        try:
            profile = await app.state.crm.profile(CallContext.with_budget(customer_id, settings.call_timeout_s))
        except BackendError as exc:
            # Sign-in shouldn't depend on the CRM. Offer every pack: the backends still check
            # ownership, so a customer without a card just gets "no card" answers.
            log.warning("CRM unavailable at login (%s); offering all packs", exc.reason)
            return list(packs.values())
        by_product = {product: pack.id for pack in packs.values() for product in pack.config.products}
        found = dict.fromkeys(by_product[p.type] for p in profile.products if p.type in by_product)
        return [packs[pack_id] for pack_id in found] or list(packs.values())[:1]

    @app.post("/api/login")
    async def login(body: LoginRequest, request: Request) -> dict:
        if body.customer_id not in DEMO_CUSTOMERS:
            raise HTTPException(400, "unknown customer")
        available = await packs_for(body.customer_id)
        session = await store.create(body.customer_id, available[0].id, [p.id for p in available])
        request.session["sid"] = session.id
        return {
            "customer_id": body.customer_id,
            "name": DEMO_CUSTOMERS[body.customer_id],
            "pack": available[0].view(),
            "packs": [p.view() for p in available],
        }

    @app.post("/api/pack")
    async def switch_pack(body: PackChoice, request: Request) -> dict:
        sid = await current_session_id(request)
        try:
            await app.state.turns.switch_pack(sid, body.pack_id)
        except UnknownPack:
            raise HTTPException(400, "not one of your products") from None
        except SessionExpired:
            raise HTTPException(401, "login required") from None
        return {"pack": packs[body.pack_id].view()}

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

        @app.get("/api/dev/trace/{trace_id}")
        async def dev_trace(trace_id: str, request: Request) -> dict:
            """One turn's spans, as offsets from the turn's start, for the dev panel's timeline."""
            await current_session_id(request)
            found = spans.trace(trace_id)
            if not found:
                raise HTTPException(404, "no such trace (or not finished yet)")
            t0 = min(s["start_ns"] for s in found)
            return {
                "trace_id": trace_id,
                "spans": [
                    {
                        "id": s["span_id"],
                        "parent": s["parent_id"],
                        "name": s["name"],
                        "start_ms": round((s["start_ns"] - t0) / 1e6, 1),
                        "ms": round(s["ms"], 1),
                        "attrs": s["attrs"],
                    }
                    for s in found
                ],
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
        session = await store.get(sid)
        greeting = packs[session.pack_id].config.greeting if session else packs[next(iter(packs))].config.greeting

        async def start_session(connection) -> None:
            task = asyncio.create_task(
                run_voice_session(
                    connection,
                    session_id=sid,
                    turns=app.state.turns,
                    greeting=greeting,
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
