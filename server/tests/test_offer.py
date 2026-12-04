from datetime import timedelta

from vocakin.db import now_utc

OFFER = {"sdp": "v=0", "type": "offer"}


def choose_persona(child_client):
    child_client.post("/api/me/persona", json={"persona_id": "pip", "persona_name": "Pip"})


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
