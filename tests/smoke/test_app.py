"""End-to-end smoke: login, then J1 over the text WebSocket, through the real app wiring."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from servicing.web.app import create_app


def receive_turn(ws) -> list[dict]:
    events = []
    while True:
        ev = ws.receive_json()
        events.append(ev)
        if ev["type"] == "turn_end":
            return events


def test_login_then_j1_over_websocket(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/config").json()["llm"] == "scripted-mock"
        assert client.post("/api/login", json={"customer_id": "C001"}).status_code == 200

        with client.websocket_connect("/ws/chat") as ws:
            ws.send_json({"text": "My EMI went up. Why? And what if I prepay 50,000?"})
            events = receive_turn(ws)

    cards = [e for e in events if e["type"] == "tool_finished"]
    assert {c["name"] for c in cards} == {"get_rate_history", "simulate_prepayment"}
    assert all(c["status"] == "ok" and c["card"] for c in cards)
    assert "".join(e["text"] for e in events if e["type"] == "text")


def test_chat_requires_login(settings):
    with TestClient(create_app(settings)) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/chat") as ws:
            ws.receive_json()
        assert exc.value.code == 4401


def test_unknown_customer_cannot_log_in(settings):
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/login", json={"customer_id": "C999"}).status_code == 400


def test_dev_panel_injects_a_fault_and_the_answer_degrades(settings):
    with TestClient(create_app(settings)) as client:
        client.post("/api/login", json={"customer_id": "C001"})
        assert client.put("/api/dev/faults/policy", json={"profile": "down"}).json()["faults"]["policy"] == "down"

        with client.websocket_connect("/ws/chat") as ws:
            ws.send_json({"text": "What if I prepay 50,000?"})
            events = receive_turn(ws)

        state = client.get("/api/dev/state").json()
        assert state["faults"] == {"loans": "normal", "policy": "down"}
        assert any(c["system"] == "policy" and c["outcome"] == "http_503" for c in state["calls"])
        assert client.post("/api/dev/faults/reset").json()["faults"]["policy"] == "normal"
        assert client.put("/api/dev/faults/nope", json={"profile": "down"}).status_code == 404

    sim = next(e for e in events if e["type"] == "tool_finished")
    assert sim["status"] == "degraded" and sim["notes"]
