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
        assert state["faults"] == {
            "crm": "normal",
            "loans": "normal",
            "payments": "normal",
            "policy": "down",
            "serviceops": "normal",
            "cards": "normal",
        }
        assert any(c["system"] == "policy" and c["outcome"] == "http_503" for c in state["calls"])
        assert client.post("/api/dev/faults/reset").json()["faults"]["policy"] == "normal"
        assert client.put("/api/dev/faults/nope", json={"profile": "down"}).status_code == 404

    sim = next(e for e in events if e["type"] == "tool_finished")
    assert sim["status"] == "degraded" and sim["notes"]


def test_actions_over_websocket_with_buttons_and_one_time_code(settings):
    with TestClient(create_app(settings)) as client:
        client.post("/api/login", json={"customer_id": "C001"})
        with client.websocket_connect("/ws/chat") as ws:
            # J2: failed payments, then a dispute approved with the Confirm button.
            ws.send_json({"text": "Did any of my payments fail? Please dispute the charge."})
            events = receive_turn(ws)
            card = next(e for e in events if e["type"] == "tool_finished" and e.get("proposal"))
            assert card["card"]["kind"] == "confirm"
            ws.send_json({"type": "action", "proposal_id": card["proposal"]["id"], "decision": "confirm"})
            events = receive_turn(ws)
            assert events[0]["channel"] == "ui" and events[0]["user_text"] == "Confirm"
            assert [e["stage"] for e in events if e["type"] == "action_update"] == ["submitting", "done"]

            # J3: a part-prepayment, confirmed, then the code from the stub SMS in the dev panel.
            ws.send_json({"text": "Go ahead with a prepayment of 50,000"})
            proposal = next(e["proposal"] for e in receive_turn(ws) if e.get("proposal"))
            ws.send_json({"type": "action", "proposal_id": proposal["id"], "decision": "confirm"})
            receive_turn(ws)
            sms = client.get("/api/dev/state").json()["stub_sms"]
            assert sms["to"] == "4821" and len(sms["code"]) == 6
            ws.send_json({"type": "action", "proposal_id": proposal["id"], "decision": "otp", "otp": sms["code"]})
            events = receive_turn(ws)
            assert "".join(e["text"] for e in events if e["type"] == "text").startswith("Done. Part-prepayment request")

            ws.send_json({"type": "action", "proposal_id": "x", "decision": "launch"})
            assert ws.receive_json() == {"type": "error", "message": "Invalid action message."}

        audit = client.get("/api/dev/state").json()["audit"]
        assert [(a["action"], a["outcome"], a["confirmed_via"]) for a in audit] == [
            ("part_prepayment", "done", "button"),
            ("payment_dispute", "done", "button"),
        ]


def test_login_offers_the_customers_products_and_switching_changes_the_workflow(settings):
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/login", json={"customer_id": "C001"}).json()
        assert login["pack"]["id"] == "loans"  # the CRM lists the home loan first
        assert [p["id"] for p in login["packs"]] == ["loans", "cards"]
        assert login["pack"]["suggestions"]

        with client.websocket_connect("/ws/chat") as ws:
            assert client.post("/api/pack", json={"pack_id": "cards"}).json()["pack"]["id"] == "cards"
            assert ws.receive_json() == {"type": "pack_switched", "pack_id": "cards"}
            ws.send_json({"text": "Why is my credit card bill higher this month?"})
            events = receive_turn(ws)

        assert [e["name"] for e in events if e["type"] == "tool_finished"] == ["explain_card_bill"]
        assert client.post("/api/pack", json={"pack_id": "insurance"}).status_code == 400


def test_crm_down_at_login_still_signs_in(settings):
    with TestClient(create_app(settings)) as client:
        client.put("/api/dev/faults/crm", json={"profile": "down"})
        login = client.post("/api/login", json={"customer_id": "C002"})
        assert login.status_code == 200 and len(login.json()["packs"]) == 2


def test_each_turn_has_a_trace_with_its_stages(settings):
    with TestClient(create_app(settings)) as client:
        client.post("/api/login", json={"customer_id": "C001"})
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_json({"text": "My EMI went up. Why?"})
            end = receive_turn(ws)[-1]
            ws.send_json({"text": "When is my next EMI due?"})
            assert receive_turn(ws)[-1]["trace_id"] != end["trace_id"]  # one trace per turn, not per connection
        spans = client.get(f"/api/dev/trace/{end['trace_id']}").json()["spans"]

    by_id = {s["id"]: s for s in spans}
    [turn] = [s for s in spans if s["name"] == "turn"]
    assert turn["attrs"]["turn.pack"] == "loans" and "turn.first_text_ms" in turn["attrs"]
    llm = [s for s in spans if s["name"] == "llm"]
    assert len(llm) == 2 and all(by_id[s["parent"]]["name"] == "turn" for s in llm)  # tool call, then answer
    [tool] = [s for s in spans if s["name"] == "tool"]
    assert tool["attrs"]["tool.name"] == "get_rate_history" and by_id[tool["parent"]]["name"] == "turn"
    backend = [s for s in spans if s["name"] == "backend"]
    assert {s["attrs"]["backend.system"] for s in backend} == {"loans", "policy"}
    assert all(by_id[s["parent"]]["name"] == "tool" for s in backend if s["attrs"]["backend.system"] == "policy")
    assert {s["attrs"]["backend.op"] for s in backend} >= {"/loans/{id}/rate-history", "/clauses/{id}"}
    assert all(s["attrs"]["backend.outcome"] == "ok" for s in backend)
