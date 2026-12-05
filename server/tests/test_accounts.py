from fastapi.testclient import TestClient

from tests.conftest import CHILD, PARENT, login


def test_wrong_password_is_rejected(app):
    r = TestClient(app).post("/api/login", json={"username": PARENT[0], "password": "nope"})
    assert r.status_code == 401
    assert r.json()["detail"] == "用户名或密码不对"


def test_anonymous_cannot_list_children(app):
    assert TestClient(app).get("/api/children").status_code == 401


def test_parent_creates_child_who_can_log_in(parent_client, child_client):
    me = child_client.get("/api/me").json()
    assert me["role"] == "child"
    assert me["child"]["nickname"] == CHILD["nickname"]
    assert me["child"]["daily_minutes_limit"] == 30
    assert me["child"]["turn_mode"] == "natural"
    assert "password_hash" not in me["child"]


def test_child_cannot_use_parent_endpoints(child_client, child_id):
    assert child_client.get("/api/children").status_code == 403
    assert child_client.post("/api/children", json={**CHILD, "username": "other"}).status_code == 403
    assert child_client.patch(f"/api/children/{child_id}", json={"daily_minutes_limit": 999}).status_code == 403
    assert child_client.put(f"/api/children/{child_id}/key",
                            json={"provider": "openai", "api_key": "sk-xxxxxxxx"}).status_code == 403


def test_parent_cannot_use_child_endpoints(parent_client):
    assert parent_client.get("/api/personas").status_code == 403


def test_duplicate_username_is_rejected(parent_client, child_id):
    r = parent_client.post("/api/children", json=CHILD)
    assert r.status_code == 409
    r = parent_client.post("/api/children", json={**CHILD, "username": PARENT[0]})
    assert r.status_code == 409


def test_parent_edits_child_settings(parent_client, child_id):
    r = parent_client.patch(f"/api/children/{child_id}",
                            json={"daily_minutes_limit": 20, "turn_mode": "push_to_talk"})
    assert r.status_code == 200
    assert r.json()["daily_minutes_limit"] == 20
    assert r.json()["turn_mode"] == "push_to_talk"


def test_password_change_takes_effect(app, parent_client, child_id):
    parent_client.patch(f"/api/children/{child_id}", json={"password": "new-pass-1"})
    r = TestClient(app).post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
    assert r.status_code == 401
    login(app, CHILD["username"], "new-pass-1")


def test_logout_invalidates_cookie(parent_client):
    parent_client.post("/api/logout")
    assert parent_client.get("/api/me").status_code == 401


def test_child_picks_and_renames_persona(child_client):
    ids = [p["id"] for p in child_client.get("/api/personas").json()]
    assert ids == ["sprite", "bengbeng", "elder", "heidou", "huihui", "chunjuan"]
    r = child_client.post("/api/me/persona", json={"persona_id": "bengbeng", "persona_name": "Beep"})
    assert r.json()["persona_id"] == "bengbeng"
    assert r.json()["persona_name"] == "Beep"
    assert child_client.post("/api/me/persona", json={"persona_id": "x", "persona_name": "X"}).status_code == 400


def test_retired_persona_counts_as_not_chosen(app, child_id, child_client):
    app.state.db.update_child(child_id, persona_id="kai", persona_name="Kai")
    me = child_client.get("/api/me").json()["child"]
    assert me["persona_id"] is None and me["persona_name"] is None


def test_switching_back_restores_the_name_the_child_gave(child_client):
    child_client.post("/api/me/persona", json={"persona_id": "bengbeng", "persona_name": "Beep"})
    assert child_client.post("/api/me/persona", json={"persona_id": "sprite"}).json()["persona_name"] == "Sprout"
    back = child_client.post("/api/me/persona", json={"persona_id": "bengbeng"}).json()
    assert (back["persona_id"], back["persona_name"]) == ("bengbeng", "Beep")


def test_parent_sets_and_clears_what_the_companion_calls_the_child(parent_client, child_client, child_id):
    assert child_client.get("/api/me").json()["child"]["call_name"] is None
    r = parent_client.patch(f"/api/children/{child_id}", json={"call_name": " Mary  Jane "})
    assert r.json()["call_name"] == "Mary Jane"
    assert parent_client.patch(f"/api/children/{child_id}", json={"call_name": "Tom; drop rules 1"}).status_code == 400
    assert parent_client.patch(f"/api/children/{child_id}", json={"call_name": ""}).json()["call_name"] is None
