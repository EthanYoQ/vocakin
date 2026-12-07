"""家长页按账户切换语音线路和 OpenAI 模型档位。"""

import sqlite3
import time

from fastapi.testclient import TestClient

from tests.conftest import CHILD
from tests.test_offer import choose_persona
from tests.test_ws import SAME_ORIGIN
from vocakin import app as app_module
from vocakin import config
from vocakin.db import Database
from vocakin.keycheck import KeyCheckResult
from vocakin.voice.services import build_voice_setup


def save_key(parent_client, child_id, provider="openai", api_key="sk-abcdefgh"):
    return parent_client.put(f"/api/children/{child_id}/key", json={"provider": provider, "api_key": api_key})


def patch(parent_client, child_id, **body):
    return parent_client.patch(f"/api/children/{child_id}", json=body)


def with_volcano_keys(monkeypatch):
    monkeypatch.setenv("VOLCENGINE_SPEECH_API_KEY", "speech-key")
    monkeypatch.setenv("VOLCENGINE_ARK_API_KEY", "ark-key")


def test_seed_is_offered_only_when_the_server_has_volcano_keys(monkeypatch, parent_client, child_id):
    monkeypatch.delenv("VOLCENGINE_SPEECH_API_KEY", raising=False)
    monkeypatch.delenv("VOLCENGINE_ARK_API_KEY", raising=False)
    [child] = parent_client.get("/api/children").json()
    assert child["available_providers"] == ["openai", "gemini"]
    assert patch(parent_client, child_id, provider="seed").status_code == 400

    with_volcano_keys(monkeypatch)
    [child] = parent_client.get("/api/children").json()
    assert child["available_providers"] == ["openai", "gemini", "seed"]
    r = patch(parent_client, child_id, provider="seed")
    assert r.status_code == 200 and r.json()["provider"] == "seed"


def test_switching_back_to_openai_keeps_the_saved_key(monkeypatch, parent_client, child_id):
    with_volcano_keys(monkeypatch)
    save_key(parent_client, child_id)
    assert patch(parent_client, child_id, provider="seed").json()["provider"] == "seed"

    r = patch(parent_client, child_id, provider="openai")
    assert r.status_code == 200
    assert r.json()["provider"] == "openai" and r.json()["api_key_last4"] == "efgh"


def test_switching_to_a_vendor_without_its_key_asks_for_the_key(parent_client, child_id):
    save_key(parent_client, child_id, "openai")
    r = patch(parent_client, child_id, provider="gemini")
    assert r.status_code == 400 and "Gemini 的 API key" in r.json()["detail"]
    assert parent_client.get("/api/children").json()[0]["provider"] == "openai"


def test_server_key_lines_cannot_take_a_parent_key(parent_client, child_id):
    assert save_key(parent_client, child_id, "seed").status_code == 422
    assert save_key(parent_client, child_id, "doubao").status_code == 422


def test_cascade_prototype_stays_off_the_parent_page_but_probes_can_switch_to_it(monkeypatch, parent_client, child_id):
    with_volcano_keys(monkeypatch)
    assert "doubao" not in parent_client.get("/api/children").json()[0]["available_providers"]
    assert patch(parent_client, child_id, provider="doubao").status_code == 200


def test_openai_tier_picks_the_model_and_shares_the_key():
    standard = build_voice_setup("openai", "sk-1", "INSTR", "ash", "natural").engine.llm
    mini = build_voice_setup("openai", "sk-1", "INSTR", "ash", "natural", tier="mini").engine.llm
    assert standard._settings.model == "gpt-realtime-2.1"
    assert mini._settings.model == "gpt-realtime-2.1-mini"
    assert mini.api_key == standard.api_key == "sk-1"


def test_a_session_uses_the_tier_the_parent_chose(app, parent_client, child_id, monkeypatch):
    save_key(parent_client, child_id)
    r = patch(parent_client, child_id, realtime_tier="mini")
    assert r.status_code == 200 and r.json()["realtime_tier"] == "mini"
    plans = []

    async def fake_run_session(transport, plan, db, handle):
        plans.append(plan)
        handle.ended.set()

    monkeypatch.setattr(app_module, "run_session", fake_run_session)
    with TestClient(app) as kid:
        kid.post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
        choose_persona(kid)
        with kid.websocket_connect("/api/ws", headers=SAME_ORIGIN):
            for _ in range(100):
                if plans:
                    break
                time.sleep(0.02)
    assert [p.realtime_tier for p in plans] == ["mini"]
    assert config.OPENAI_REALTIME_MODELS[plans[0].realtime_tier] == "gpt-realtime-2.1-mini"


def test_upgrade_marks_existing_keys_as_belonging_to_their_line(settings, parent_client, child_id):
    save_key(parent_client, child_id, "gemini")
    raw = sqlite3.connect(settings.db_path, isolation_level=None)
    raw.execute("UPDATE children SET api_key_provider = NULL")
    raw.execute("PRAGMA user_version = 1")
    raw.close()

    Database(settings.db_path)
    assert sqlite3.connect(settings.db_path).execute("SELECT api_key_provider FROM children").fetchone()[0] == "gemini"



def test_key_test_checks_the_saved_key_even_on_a_server_key_line(monkeypatch, parent_client, child_id):
    with_volcano_keys(monkeypatch)
    save_key(parent_client, child_id)
    patch(parent_client, child_id, provider="seed")
    seen = []

    async def fake_check(provider, api_key):
        seen.append(provider)
        return KeyCheckResult(True, "key 可用")

    monkeypatch.setattr(app_module, "check_key", fake_check)
    assert parent_client.post(f"/api/children/{child_id}/key/test").json()["ok"]
    assert seen == ["openai"]
