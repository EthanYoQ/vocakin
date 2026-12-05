import asyncio
from datetime import timedelta

import httpx

from tests.conftest import CHILD, login
from vocakin.db import now_utc

OFFER = {"sdp": "v=0", "type": "offer"}


def login_child(app):
    return login(app, CHILD["username"], CHILD["password"])


def choose_persona(child_client):
    child_client.post("/api/me/persona", json={"persona_id": "sprite", "persona_name": "Sprout"})


def test_parent_cannot_open_voice_session(parent_client):
    assert parent_client.post("/api/offer", json=OFFER).status_code == 403


def test_offer_without_persona_explains_in_chinese(child_client):
    r = child_client.post("/api/offer", json=OFFER)
    assert r.status_code == 409
    assert r.json()["detail"] == "还没有选伙伴，先去选一个吧"


def test_offer_without_key_explains_in_chinese(child_client):
    choose_persona(child_client)
    for r in (child_client.get("/api/session/preflight"), child_client.post("/api/offer", json=OFFER)):
        assert r.status_code == 409
        assert "家长还没有给你配置 API key" in r.json()["detail"]


def test_offer_when_daily_time_is_used_up(app, parent_client, child_id, child_client):
    choose_persona(child_client)
    parent_client.put(f"/api/children/{child_id}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    db = app.state.db
    s = db.start_session(child_id, now_utc() - timedelta(minutes=31))
    db.end_session(s.id, now_utc() - timedelta(seconds=1), 0)
    r = child_client.get("/api/session/preflight")
    assert r.status_code == 429
    assert r.json()["detail"] == "今天的练习时间已经用完啦，明天再来吧"


def test_preflight_ok_reports_remaining_time(parent_client, child_id, child_client):
    choose_persona(child_client)
    parent_client.put(f"/api/children/{child_id}/key", json={"provider": "gemini", "api_key": "AIza-abcdefgh"})
    r = child_client.get("/api/session/preflight")
    assert r.status_code == 200
    assert 29 * 60 < r.json()["remaining_seconds"] <= 30 * 60


def test_ice_patch_requires_child_login(parent_client):
    r = parent_client.patch("/api/offer", json={"pc_id": "x", "candidates": []})
    assert r.status_code == 403


# 同一个孩子只留一个会话


class FakeConnection:
    def __init__(self, pc_id: str):
        self.pc_id = pc_id

    def event_handler(self, _name):
        return lambda handler: handler

    async def disconnect(self):
        pass


async def test_concurrent_offers_leave_one_session_and_end_the_older_first(app, parent_client, child_id, monkeypatch):
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequestHandler

    import vocakin.app as app_module

    choose_persona(login_child(app))
    parent_client.put(f"/api/children/{child_id}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    counter = iter(range(1, 100))

    async def fake_negotiate(self, request, webrtc_connection_callback):
        await asyncio.sleep(0.05)  # 握手期间让出事件循环，两个 offer 才会真正交错
        conn = FakeConnection(f"pc-{next(counter)}")
        await webrtc_connection_callback(conn)
        return {"sdp": "v=0", "type": "answer", "pc_id": conn.pc_id}

    alive, events, finish = set(), [], asyncio.Event()
    max_alive = 0

    async def fake_run_session(connection, plan, db, handle):
        nonlocal max_alive
        alive.add(connection.pc_id)
        max_alive = max(max_alive, len(alive))
        events.append(f"start {connection.pc_id}")
        try:
            stop = asyncio.ensure_future(handle.stop_requested.wait())
            done = asyncio.ensure_future(finish.wait())
            await asyncio.wait([stop, done], return_when=asyncio.FIRST_COMPLETED)
            events.append(f"{'stopped' if handle.stop_requested.is_set() else 'finished'} {connection.pc_id}")
        finally:
            alive.discard(connection.pc_id)
            handle.ended.set()

    monkeypatch.setattr(SmallWebRTCRequestHandler, "handle_web_request", fake_negotiate)
    monkeypatch.setattr(app_module, "run_session", fake_run_session)
    monkeypatch.setattr(app_module, "webrtc_transport", lambda connection: connection)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as kid:
        await kid.post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
        offers = asyncio.gather(*(kid.post("/api/offer", json=OFFER) for _ in range(2)))
        for _ in range(100):
            if len([e for e in events if e.startswith("start")]) == 2:
                break
            await asyncio.sleep(0.02)
        finish.set()
        responses = await asyncio.wait_for(offers, 5)

    assert [r.status_code for r in responses] == [200, 200]
    assert max_alive == 1
    assert events == ["start pc-1", "stopped pc-1", "start pc-2", "finished pc-2"]


async def test_old_session_that_ignores_stop_is_disconnected_before_the_new_one_starts(monkeypatch):
    from vocakin.voice.session import OneSessionPerChild

    monkeypatch.setattr(OneSessionPerChild, "STOP_TIMEOUT_SECONDS", 0.05)
    sessions = OneSessionPerChild()

    class StuckConnection:
        def __init__(self):
            self.handle = None

        async def disconnect(self):
            self.handle.ended.set()

    conn = StuckConnection()
    async with sessions.claim(1) as old:
        conn.handle = old
        old.disconnect = conn.disconnect
    async with sessions.claim(1):
        assert old.stop_requested.is_set()
        assert old.ended.is_set(), "旧会话没响应收尾时要强制断开，不能和新会话并存"
