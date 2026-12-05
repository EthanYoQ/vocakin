from fastapi.testclient import TestClient

from vocakin.app import create_app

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


def test_four_digit_child_password_can_create_and_log_in(app, parent_client):
    child = {**CHILD, "username": "lulu", "password": "4244"}
    r = parent_client.post("/api/children", json=child)
    assert r.status_code == 201, r.text
    assert login(app, "lulu", "4244").get("/api/me").json()["role"] == "child"


def test_parent_can_reset_child_password_to_four_digits(app, parent_client, child_id):
    r = parent_client.patch(f"/api/children/{child_id}", json={"password": "1234"})
    assert r.status_code == 200, r.text
    login(app, CHILD["username"], "1234")


def test_child_password_shorter_than_four_is_rejected(parent_client, child_id):
    r = parent_client.post("/api/children", json={**CHILD, "username": "lulu", "password": "123"})
    assert r.status_code == 422
    assert parent_client.patch(f"/api/children/{child_id}", json={"password": "123"}).status_code == 422


def test_parent_changes_own_password(app, parent_client):
    r = parent_client.post("/api/me/password", json={"current_password": PARENT[1], "new_password": "brand-new-pass"})
    assert r.status_code == 200, r.text
    old = TestClient(app).post("/api/login", json={"username": PARENT[0], "password": PARENT[1]})
    assert old.status_code == 401
    login(app, PARENT[0], "brand-new-pass")


def test_parent_password_change_needs_correct_current_password(app, parent_client):
    r = parent_client.post("/api/me/password", json={"current_password": "wrong", "new_password": "brand-new-pass"})
    assert r.status_code == 400
    assert r.json()["detail"] == "当前密码不对"
    login(app, *PARENT)


def test_parent_new_password_needs_six_characters(parent_client):
    r = parent_client.post("/api/me/password", json={"current_password": PARENT[1], "new_password": "4244"})
    assert r.status_code == 422


def test_child_cannot_change_password_via_me(child_client):
    r = child_client.post("/api/me/password", json={"current_password": CHILD["password"], "new_password": "whatever-1"})
    assert r.status_code == 403


def test_restart_keeps_parent_changed_password(app, settings, parent_client):
    parent_client.post("/api/me/password", json={"current_password": PARENT[1], "new_password": "brand-new-pass"})
    app.state.db.close()
    restarted = create_app(settings)
    login(restarted, PARENT[0], "brand-new-pass")
    r = TestClient(restarted).post("/api/login", json={"username": PARENT[0], "password": PARENT[1]})
    assert r.status_code == 401


def test_ensure_parent_does_not_overwrite_existing_password(app):
    db = app.state.db
    before = db.get_parent_by_username(PARENT[0])
    assert db.ensure_parent(PARENT[0], "other-hash").password_hash == before.password_hash
    login(app, *PARENT)


def test_login_is_locked_after_repeated_wrong_passwords(app):
    from vocakin import config
    client = TestClient(app)
    for _ in range(config.LOGIN_MAX_FAILURES):
        assert client.post("/api/login", json={"username": PARENT[0], "password": "wrong"}).status_code == 401
    locked = client.post("/api/login", json={"username": PARENT[0], "password": PARENT[1]})
    assert locked.status_code == 429 and "分钟后再试" in locked.json()["detail"]
    assert client.post("/api/login", json={"username": "someone-else", "password": "x"}).status_code == 401  # 只锁这个账号
