import json

import pytest
from fastapi.testclient import TestClient

from tests.conftest import CHILD
from tests.test_offer import OFFER, FakeConnection
from vocakin.config import PERSONAS_PATH
from vocakin.personas import load_personas


def voices(client, child_id):
    r = client.get(f"/api/children/{child_id}/voices")
    assert r.status_code == 200, r.text
    return r.json()


def sprite(view):
    return next(c for c in view["companions"] if c["persona_id"] == "sprite")


def choose(client, child_id, persona_id, voice):
    return client.put(f"/api/children/{child_id}/voices/{persona_id}", json={"voice": voice})


def set_key(client, child_id, provider):
    r = client.put(f"/api/children/{child_id}/key", json={"provider": provider, "api_key": "sk-abcdefgh"})
    assert r.status_code == 200, r.text


def planned_voice(app, monkeypatch) -> str:
    """孩子选 sprite 开一次聊天，返回这次会话计划里的音色。"""
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequestHandler

    import vocakin.app as app_module

    plans = []

    async def fake_negotiate(self, request, webrtc_connection_callback):
        conn = FakeConnection("pc-1")
        await webrtc_connection_callback(conn)
        return {"sdp": "v=0", "type": "answer", "pc_id": conn.pc_id}

    async def fake_run_session(transport, plan, db, handle):
        plans.append(plan)
        handle.ended.set()

    monkeypatch.setattr(SmallWebRTCRequestHandler, "handle_web_request", fake_negotiate)
    monkeypatch.setattr(app_module, "run_session", fake_run_session)
    monkeypatch.setattr(app_module, "webrtc_transport", lambda connection: connection)
    with TestClient(app) as kid:
        kid.post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
        kid.post("/api/me/persona", json={"persona_id": "sprite", "persona_name": "Sprout"})
        assert kid.post("/api/offer", json=OFFER).status_code == 200
    assert len(plans) == 1
    return plans[0].voice


def test_parent_sees_defaults_for_the_childs_provider(parent_client, child_id):
    view = voices(parent_client, child_id)
    assert view["provider"] == "openai"
    ids = [o["id"] for o in view["options"]]
    assert {"alloy", "marin", "cedar", "shimmer"} <= set(ids)
    assert all(o["label"] for o in view["options"])
    assert sprite(view) == {"persona_id": "sprite", "name": "Sprout", "default_voice": "marin", "voice": "marin"}
    assert all(c["voice"] in ids for c in view["companions"])


def test_parent_choice_is_saved_and_choosing_default_clears_it(app, parent_client, child_id):
    r = choose(parent_client, child_id, "sprite", "coral")
    assert r.status_code == 200
    assert sprite(r.json())["voice"] == "coral"
    assert sprite(voices(parent_client, child_id))["voice"] == "coral"

    choose(parent_client, child_id, "sprite", "marin")
    assert sprite(voices(parent_client, child_id))["voice"] == "marin"
    assert app.state.db.companion_voices(child_id, "openai") == {}


@pytest.mark.parametrize("persona_id, voice", [
    ("sprite", "Kore"),  # Gemini 的音色不能给 OpenAI 线路
    ("sprite", "nova"),
    ("nobody", "coral"),
])
def test_invalid_choice_is_rejected(parent_client, child_id, persona_id, voice):
    r = choose(parent_client, child_id, persona_id, voice)
    assert r.status_code == 400
    assert sprite(voices(parent_client, child_id))["voice"] == "marin"


def test_child_cannot_change_voices(child_client, child_id):
    assert child_client.get(f"/api/children/{child_id}/voices").status_code == 403
    assert choose(child_client, child_id, "sprite", "coral").status_code == 403


def test_session_uses_the_parents_choice(app, parent_client, child_id, monkeypatch):
    set_key(parent_client, child_id, "openai")
    choose(parent_client, child_id, "sprite", "cedar")
    assert planned_voice(app, monkeypatch) == "cedar"


def test_session_without_a_choice_uses_the_persona_default(app, parent_client, child_id, monkeypatch):
    set_key(parent_client, child_id, "openai")
    assert planned_voice(app, monkeypatch) == "marin"


def test_choices_are_kept_per_provider(app, parent_client, child_id, monkeypatch):
    set_key(parent_client, child_id, "openai")
    choose(parent_client, child_id, "sprite", "cedar")
    set_key(parent_client, child_id, "gemini")
    view = voices(parent_client, child_id)
    assert view["provider"] == "gemini"
    assert sprite(view)["voice"] == "Leda"
    assert planned_voice(app, monkeypatch) == "Leda"

    choose(parent_client, child_id, "sprite", "Kore")
    set_key(parent_client, child_id, "openai")
    assert sprite(voices(parent_client, child_id))["voice"] == "cedar"


def test_retired_voice_falls_back_to_the_default(app, parent_client, child_id, monkeypatch):
    set_key(parent_client, child_id, "openai")
    app.state.db.set_companion_voice(child_id, "sprite", "openai", "retired-voice")
    assert sprite(voices(parent_client, child_id))["voice"] == "marin"
    assert planned_voice(app, monkeypatch) == "marin"


def test_persona_default_voice_must_be_in_the_voice_table(tmp_path):
    raw = json.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
    raw[0]["voice_openai"] = "nova"
    path = tmp_path / "personas.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="默认音色"):
        load_personas(path)
