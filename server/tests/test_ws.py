import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport
from starlette.websockets import WebSocketDisconnect

from tests.conftest import CHILD
from tests.test_offer import OFFER, FakeConnection, choose_persona

SAME_ORIGIN = {"origin": "http://testserver"}


def refusal(client: TestClient, headers=SAME_ORIGIN) -> tuple[int, str]:
    with client.websocket_connect("/api/ws", headers=headers) as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_bytes()
    return closed.value.code, closed.value.reason


def test_health(app):
    assert TestClient(app).get("/api/health").json() == {"ok": True}


def test_ws_requires_login(app):
    assert refusal(TestClient(app))[0] == 4401


def test_ws_refuses_parent(parent_client):
    assert refusal(parent_client)[0] == 4403


def test_ws_refuses_other_origins(child_client):
    choose_persona(child_client)
    assert refusal(child_client, {"origin": "https://other.orz.md"})[0] == 4403
    assert refusal(child_client, {})[0] == 4403


def test_ws_explains_missing_key_in_chinese(child_client):
    choose_persona(child_client)
    code, reason = refusal(child_client)
    assert code == 4409
    assert "家长还没有给你配置 API key" in reason


def test_ws_and_offer_share_one_session_per_child(app, parent_client, child_id, monkeypatch):
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequestHandler

    import vocakin.app as app_module

    parent_client.put(f"/api/children/{child_id}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    events, plans = [], []

    async def fake_negotiate(self, request, webrtc_connection_callback):
        conn = FakeConnection("pc-1")
        await webrtc_connection_callback(conn)
        return {"sdp": "v=0", "type": "answer", "pc_id": conn.pc_id}

    async def fake_run_session(transport, plan, db, handle):
        name = "ws" if isinstance(transport, FastAPIWebsocketTransport) else "webrtc"
        plans.append(plan)
        events.append(f"start {name}")
        try:
            if name == "ws":
                await asyncio.wait_for(handle.stop_requested.wait(), 5)
                events.append("stopped ws")
        finally:
            handle.ended.set()

    monkeypatch.setattr(SmallWebRTCRequestHandler, "handle_web_request", fake_negotiate)
    monkeypatch.setattr(app_module, "run_session", fake_run_session)
    monkeypatch.setattr(app_module, "webrtc_transport", lambda connection: connection)

    # 同一个事件循环里跑 WebSocket 和 HTTP 请求，会话锁才是同一把
    with TestClient(app) as kid:
        kid.post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
        choose_persona(kid)
        with kid.websocket_connect("/api/ws", headers=SAME_ORIGIN):
            for _ in range(100):
                if events:
                    break
                time.sleep(0.02)
            assert kid.post("/api/offer", json=OFFER).status_code == 200

    assert events == ["start ws", "stopped ws", "start webrtc"]
    assert {p.child_id for p in plans} == {child_id}
    assert all(p.remaining_seconds > 0 and p.credentials == "sk-abcdefgh" for p in plans)

