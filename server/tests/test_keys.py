import sqlite3

import httpx

from vocakin import app as app_module
from vocakin.keycheck import KeyCheckResult, check_key

SECRET_KEY = "sk-test-SECRET-abcd1234"


def save_key(parent_client, child_id, provider="openai", api_key=SECRET_KEY):
    return parent_client.put(f"/api/children/{child_id}/key", json={"provider": provider, "api_key": api_key})


def test_key_is_encrypted_at_rest_and_never_returned(settings, parent_client, child_id, child_client):
    r = save_key(parent_client, child_id, "gemini")
    assert r.status_code == 200
    assert r.json()["api_key_last4"] == "1234"
    assert r.json()["provider"] == "gemini"

    for body in (r.text, parent_client.get("/api/children").text, child_client.get("/api/me").text):
        assert SECRET_KEY not in body
        assert "api_key_encrypted" not in body

    raw = sqlite3.connect(settings.db_path).execute("SELECT api_key_encrypted FROM children").fetchone()[0]
    assert raw and SECRET_KEY.encode() not in raw
    assert app_module.KeyCipher(settings.secret_key).decrypt(raw) == SECRET_KEY


def test_child_cannot_set_key(child_client, child_id):
    assert save_key(child_client, child_id).status_code == 403


def test_parent_cannot_touch_another_parents_child(app, parent_client, child_id):
    app.state.db.ensure_parent("dad", app_module.hash_password("dad-pass"))
    from tests.conftest import login

    dad = login(app, "dad", "dad-pass")
    assert save_key(dad, child_id).status_code == 404
    assert dad.get("/api/children").json() == []


def test_key_test_endpoint_uses_stored_key(monkeypatch, parent_client, child_id):
    assert parent_client.post(f"/api/children/{child_id}/key/test").status_code == 400
    save_key(parent_client, child_id)
    seen = {}

    async def fake_check(provider, api_key):
        seen.update(provider=provider, api_key=api_key)
        return KeyCheckResult(True, "key 可用")

    monkeypatch.setattr(app_module, "check_key", fake_check)
    r = parent_client.post(f"/api/children/{child_id}/key/test")
    assert r.json() == {"ok": True, "message": "key 可用"}
    assert seen == {"provider": "openai", "api_key": SECRET_KEY}


async def test_check_key_sends_key_in_header_not_url():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(401 if "bad" in request.headers.get("x-goog-api-key", "") else 200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await check_key("gemini", "good-key", client)
        bad = await check_key("gemini", "bad-key", client)
        await check_key("openai", "sk-1", client)
    assert ok.ok and not bad.ok
    assert all("key" not in str(r.url.query) for r in requests)
    assert requests[2].headers["authorization"] == "Bearer sk-1"


def test_key_from_old_secret_shows_as_unset_instead_of_crashing(settings, parent_client, child_id, child_client):
    save_key(parent_client, child_id)
    other = app_module.KeyCipher("a-different-secret-key-999").encrypt("sk-old-key-xyz")
    sqlite3.connect(settings.db_path, isolation_level=None).execute(
        "UPDATE children SET api_key_encrypted = ?", (other,))
    r = parent_client.get("/api/children")
    assert r.status_code == 200
    assert r.json()[0]["api_key_last4"] is None
    child_client.post("/api/me/persona", json={"persona_id": "sprite", "persona_name": "Sprout"})
    r = child_client.get("/api/session/preflight")
    assert r.status_code == 409
    assert "无法解密" in r.json()["detail"]
