import json
from datetime import timedelta

import pytest

from tests.conftest import CHILD, login
from vocakin.app import create_app
from vocakin.db import Database, now_utc
from vocakin.learning import LearningLoop
from vocakin.models import AddMemory, MemoryRecord, SkillGoal
from vocakin.security import KeyCipher
from vocakin.voice.session import OneSessionPerChild

SENTINEL = "ZQXSECRET"


class SentinelBank:
    """记忆和检索结果都带哨兵串，确认它们不会流进家长接口。"""

    def __init__(self):
        self.rows = [MemoryRecord("m-1", f"{SENTINEL} memory", "upcoming", now_utc())]

    async def records(self, child_id, api_key):
        return self.rows

    async def search(self, child_id, api_key, query, limit):
        return ["m-1"]

    async def apply(self, child_id, api_key, op, op_key):
        if isinstance(op, AddMemory):
            self.rows.append(MemoryRecord(op_key, op.text, op.kind, now_utc()))

    def close(self):
        pass


async def sentinel_model(provider, api_key, system, user):
    return json.dumps({
        "goal_outcome": {"state": "independent", "line": 2, "quote": f"{SENTINEL} went"},
        "skill_evidence": [{"skill_id": "L2-07", "state": "prompted", "line": 4, "quote": f"{SENTINEL} big"}],
        "review_checks": [], "drop_reviews": [],
        "new_reviews": [{"expression": f"{SENTINEL} went to", "skill_id": "L2-04", "child_line": 2}],
        "fun_card": {"title": f"{SENTINEL} title", "summary": f"{SENTINEL} summary"},
        "highlight": {"line": 2, "quote": f"{SENTINEL} went"},
        "tomorrow_hook": f"{SENTINEL} hook?", "hook_zh": None, "child_questions": [], "placement": None,
        "memory": {"add": [{"text": f"{SENTINEL} new memory", "kind": "interest"}], "update": [], "delete": []},
        "call_name": None, "long_sentence": None, "own_question": None,
    })


@pytest.fixture
def learning_app(settings):
    db = Database(settings.db_path)
    cipher = KeyCipher(settings.secret_key)
    loop = LearningLoop(db, cipher, settings.data_dir, bank=SentinelBank(), complete=sentinel_model)
    return create_app(settings, learning=loop), loop


def setup_child(app) -> tuple:
    parent = login(app, "mom", "parent-pass")
    r = parent.post("/api/children", json={**CHILD, "level": "L2"})
    child_id = r.json()["id"]
    parent.put(f"/api/children/{child_id}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    return parent, login(app, CHILD["username"], CHILD["password"]), child_id


def add_session(app, child_id):
    db = app.state.db
    start = now_utc() - timedelta(minutes=10)
    s = db.start_session(child_id, start)
    db.set_session_goal(s.id, SkillGoal("L2-04"))
    for i, (speaker, text) in enumerate([("companion", "Hi!"), ("child", f"{SENTINEL} went to the zoo."),
                                         ("companion", "Cool!"), ("child", f"{SENTINEL} big lion.")]):
        db.add_transcript_line(s.id, speaker, text, start + timedelta(seconds=i))
    db.end_session(s.id, start + timedelta(minutes=5), 200_000)
    return s.id


async def test_parent_endpoints_never_contain_chat_text(learning_app):
    app, loop = learning_app
    parent, kid, child_id = setup_child(app)
    sid = add_session(app, child_id)
    await loop.process_due()
    assert kid.put(f"/api/me/fun-cards/{sid}", json={"title": f"{SENTINEL} renamed"}).status_code == 200
    app.state.db.record_attempt(sid, child_id, f"{SENTINEL} error", now_utc(), now_utc())
    child_side = kid.get("/api/me/settlement").text
    assert SENTINEL in child_side  # 孩子自己的结算页可以看到自己的话
    # 星星接口只带星星对应的那句话；这里没有长句星和好奇星，所以也不能出现任何原话
    for path in (f"/api/children/{child_id}/weekly", f"/api/children/{child_id}/week", "/api/children",
                 f"/api/children/{child_id}/stars"):
        r = parent.get(path)
        assert r.status_code == 200, path
        assert SENTINEL not in r.text, path
    weekly = parent.get(f"/api/children/{child_id}/weekly").json()
    assert {c["skill_id"] for c in weekly["changes"]} == {"L2-04", "L2-07"}
    assert weekly["reviews_open"] == 1 and weekly["practice_days"] == 1


async def test_settlement_flow_and_fun_card_endpoints(learning_app):
    app, loop = learning_app
    parent, kid, child_id = setup_child(app)
    assert kid.get("/api/me/settlement").status_code == 404
    sid = add_session(app, child_id)
    pending = kid.get("/api/me/settlement").json()
    assert pending["analysis"] == "pending" and pending["week"]["today_done"]
    await loop.process_due()
    ready = kid.get("/api/me/settlement").json()
    assert ready["analysis"] == "ready" and ready["fun_card"]["kept"] is False and ready["hook"]
    assert kid.put(f"/api/me/fun-cards/{sid}", json={}).status_code == 200
    assert kid.get("/api/me/settlement").json()["fun_card"]["kept"] is True
    assert [c["session_id"] for c in kid.get("/api/me/fun-cards").json()] == [sid]
    assert kid.put(f"/api/me/fun-cards/{sid + 9}", json={}).status_code == 404
    assert parent.get("/api/me/settlement").status_code == 403
    assert kid.get(f"/api/children/{child_id}/weekly").status_code == 403
    week = kid.get("/api/me/week").json()
    assert week["days"] == 1 and week["today_done"] and week["badges"] == [] and week["next_badge"] == 3
    assert parent.get(f"/api/children/{child_id}/week").json()["came"] == week["came"]
    assert "streak" not in pending["week"] and "makeup_left_this_month" not in pending["week"]
    # 补签和连续天数的接口已下线
    assert kid.get("/api/me/checkin").status_code == 404
    assert parent.get(f"/api/children/{child_id}/checkin").status_code == 404


def test_level_source_follows_who_set_the_level(parent_client):
    placed = parent_client.post("/api/children", json=CHILD).json()
    assert (placed["level"], placed["level_source"]) == ("L1", "default")
    given = parent_client.post("/api/children", json={**CHILD, "username": "kiki2", "level": "L3"}).json()
    assert (given["level"], given["level_source"]) == ("L3", "parent")
    changed = parent_client.patch(f"/api/children/{placed['id']}", json={"level": "L2"}).json()
    assert changed["level_source"] == "parent"


async def test_release_wakes_learning_even_for_a_replaced_session():
    woken = []
    sessions = OneSessionPerChild(on_release=lambda: woken.append(1))
    async with sessions.claim(1) as old:
        old.connection = object()
    sessions.release(1, old)
    async with sessions.claim(1) as new:
        new.connection = object()
    sessions.release(1, old)  # 被顶替的旧会话：已不在登记表里
    assert woken == [1, 1]


def test_existing_database_is_migrated(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE children (id INTEGER PRIMARY KEY, parent_id INTEGER, nickname TEXT, grade TEXT,
            username TEXT, password_hash TEXT, level TEXT NOT NULL DEFAULT 'L1', persona_id TEXT,
            persona_name TEXT, provider TEXT NOT NULL DEFAULT 'openai', api_key_encrypted BLOB,
            daily_minutes_limit INTEGER NOT NULL DEFAULT 30, turn_mode TEXT NOT NULL DEFAULT 'natural');
        CREATE TABLE sessions (id INTEGER PRIMARY KEY, child_id INTEGER, started_at TEXT NOT NULL, ended_at TEXT,
            child_speaking_ms INTEGER NOT NULL DEFAULT 0);
        INSERT INTO children (parent_id, nickname, grade, username, password_hash) VALUES (1, 'a', '1', 'a', 'x');
    """)
    con.close()
    db = Database(path)
    assert db.get_child(1).level_source == "default"
    assert db._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_settlement_waits_while_the_session_is_still_closing(learning_app):
    app, _ = learning_app
    _, kid, child_id = setup_child(app)
    sid = add_session(app, child_id)
    closing = app.state.db.start_session(child_id, now_utc())
    assert kid.get("/api/me/settlement").status_code == 409
    app.state.db.end_session(closing.id, now_utc(), 0)
    assert kid.get("/api/me/settlement").json()["session_id"] == closing.id != sid
