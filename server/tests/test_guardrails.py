"""时间护栏（深夜时段、聊满一阵提议休息、跨进深夜时段收尾）和昨天三颗星的开场那句。"""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.conftest import CHILD, login
from tests.test_learning_loop import START, Clock, Model, env, make_loop  # noqa: F401
from tests.test_stars import session, unlock
from vocakin.app import create_app
from vocakin.instructions import (
    OPENING_RESUME, REST_MESSAGE, STARS_YESTERDAY, WRAP_UP_MESSAGE, opening_message,
)
from vocakin.models import STAR_KINDS, QuietHours, SessionBrief, SkillGoal, Star
from vocakin.personas import personas
from vocakin.topics import find_topic
from vocakin.usage import in_quiet_hours, quiet_reason, seconds_until_quiet
from vocakin.voice.session import Cue, play_cues, session_cues

SHANGHAI = ZoneInfo("Asia/Shanghai")
NIGHT = QuietHours(time(22), time(6))


def at(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SHANGHAI)


# 深夜时段：纯函数


@pytest.mark.parametrize("now,inside", [(at(21, 59), False), (at(22), True), (at(23, 30), True),
                                        (at(0, 10), True), (at(5, 59), True), (at(6), False), (at(12), False)])
def test_quiet_hours_across_midnight(now, inside):
    assert in_quiet_hours(NIGHT, now, SHANGHAI) is inside


def test_quiet_hours_within_one_day():
    nap = QuietHours(time(13), time(14, 30))
    assert [in_quiet_hours(nap, at(h, m), SHANGHAI) for h, m in [(12, 59), (13, 0), (14, 29), (14, 30)]] == \
        [False, True, True, False]


def test_quiet_hours_use_child_timezone():
    # UTC 14:30 = 上海 22:30
    assert in_quiet_hours(NIGHT, datetime(2026, 12, 5, 14, 30, tzinfo=UTC), SHANGHAI)


def test_seconds_until_quiet_counts_to_the_next_start():
    assert seconds_until_quiet(NIGHT, at(21, 50), SHANGHAI) == 600
    assert seconds_until_quiet(NIGHT, at(6), SHANGHAI) == 16 * 3600


def test_quiet_reason_tells_when_to_come_back_without_guilt():
    assert quiet_reason(NIGHT, at(23), SHANGHAI, "BengBeng") == "太晚啦，BengBeng 也去睡觉了，明天早上 6 点见"
    assert quiet_reason(NIGHT, at(1), SHANGHAI, "BengBeng") == "太晚啦，BengBeng 也去睡觉了，早上 6 点见"
    late = QuietHours(time(21, 30), time(7, 30))
    assert quiet_reason(late, at(22), SHANGHAI, "Moss").endswith("明天早上 7 点半见")
    nap = QuietHours(time(13), time(14, 30))
    assert quiet_reason(nap, at(13, 10), SHANGHAI, "Moss") == "现在是休息时间，Moss 也在休息，下午 2 点半见"


# 深夜时段：开聊前检查和家长设置


class FixedClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def night(settings):
    clock = FixedClock(at(0, 30, day=5).astimezone(UTC))
    app = create_app(settings, clock=clock)
    parent = login(app, "mom", "parent-pass")
    child = parent.post("/api/children", json={**CHILD, "quiet_on": True}).json()
    parent.put(f"/api/children/{child['id']}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    kid = login(app, CHILD["username"], CHILD["password"])
    kid.post("/api/me/persona", json={"persona_id": "sprite", "persona_name": "Sprout"})
    return clock, parent, kid, child["id"]


def test_new_children_have_quiet_hours_on_by_default(parent_client):
    child = parent_client.post("/api/children", json={**CHILD, "username": "nora", "quiet_on": True}).json()
    plain = {k: v for k, v in CHILD.items() if k != "quiet_on"}
    fresh = parent_client.post("/api/children", json={**plain, "username": "olly"}).json()
    for c in (child, fresh):
        assert (c["quiet_on"], c["quiet_start"], c["quiet_end"]) == (True, "00:00", "06:00")


def test_old_databases_get_quiet_hours_on(tmp_path):
    import sqlite3

    from vocakin.db import Database
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE children (id INTEGER PRIMARY KEY, parent_id INTEGER, nickname TEXT,
        grade TEXT, username TEXT, password_hash TEXT, level TEXT, persona_id TEXT, persona_name TEXT,
        provider TEXT, api_key_encrypted BLOB, daily_minutes_limit INTEGER, turn_mode TEXT);
        INSERT INTO children VALUES (1, 1, 'Old', '3', 'old', 'x', 'L1', NULL, NULL, 'openai', NULL, 30, 'natural');""")
    conn.commit()
    conn.close()
    child = Database(path).get_child(1)
    assert child.quiet_hours == QuietHours(time(0), time(6))


def test_late_at_night_chat_is_refused_in_words_a_child_understands(night):
    _, _, kid, _ = night
    for r in (kid.get("/api/session/preflight"), kid.post("/api/offer", json={"sdp": "v=0", "type": "offer"})):
        assert r.status_code == 403
        assert r.json()["detail"] == "太晚啦，Sprout 也去睡觉了，早上 6 点见"


def test_parent_can_move_or_turn_off_quiet_hours(night):
    clock, parent, kid, cid = night
    clock.now = at(23).astimezone(UTC)
    r = parent.patch(f"/api/children/{cid}", json={"quiet_start": "23:30", "quiet_end": "07:00"})
    assert (r.json()["quiet_start"], r.json()["quiet_end"]) == ("23:30", "07:00")
    # 23:00 不在新时段里，能聊到 23:30，到时按收尾结束
    ok = kid.get("/api/session/preflight")
    assert ok.status_code == 200 and ok.json()["remaining_seconds"] == 30 * 60
    clock.now = at(23, 45).astimezone(UTC)
    assert kid.get("/api/session/preflight").json()["detail"].endswith("明天早上 7 点见")
    off = parent.patch(f"/api/children/{cid}", json={"quiet_on": False}).json()
    assert off["quiet_on"] is False and off["quiet_start"] == "23:30"  # 关掉也留着时间
    assert kid.get("/api/session/preflight").status_code == 200


def test_chat_before_quiet_hours_is_cut_to_end_when_they_start(night):
    clock, _, kid, _ = night
    clock.now = at(23, 50).astimezone(UTC)
    assert kid.get("/api/session/preflight").json()["remaining_seconds"] == 600


@pytest.mark.parametrize("body", [{"quiet_start": "06:00"}, {"quiet_start": "7:00"}, {"quiet_end": "24:00"},
                                  {"quiet_start": "22:00", "quiet_end": "22:00"}])
def test_quiet_hours_are_validated(night, body):
    _, parent, _, cid = night
    assert parent.patch(f"/api/children/{cid}", json=body).status_code in (400, 422)


# 会话里的时间线：提议休息、到点收尾


def kinds(cues: list[Cue]) -> list[str]:
    return [c.kind for c in cues]


def test_rest_is_suggested_once_after_twenty_minutes():
    cues = session_cues(60 * 60, rest_after=1200, grace=30, min_lead=120)
    assert cues == [Cue(1200, "rest"), Cue(3570, "wrap_up"), Cue(3600, "end")]
    assert kinds(cues).count("rest") == 1


def test_no_rest_suggestion_when_the_chat_ends_first_or_right_after():
    assert kinds(session_cues(20 * 60, rest_after=1200, grace=30, min_lead=120)) == ["wrap_up", "end"]
    assert kinds(session_cues(22 * 60 + 29, rest_after=1200, grace=30, min_lead=120)) == ["wrap_up", "end"]
    assert kinds(session_cues(22 * 60 + 30, rest_after=1200, grace=30, min_lead=120))[0] == "rest"


async def test_cues_play_in_order_at_their_times():
    slept, done = [], []

    async def sleep(s):
        slept.append(s)

    async def act(kind):
        done.append(kind)

    await play_cues(session_cues(3600, rest_after=1200, grace=30, min_lead=120), act, sleep)
    assert done == ["rest", "wrap_up", "end"] and slept == [1200, 2370, 30]


def test_rest_message_offers_a_choice_without_pressure():
    assert "keep chatting if they like" in REST_MESSAGE and "Do not lecture" in REST_MESSAGE
    assert "Time is almost up" in WRAP_UP_MESSAGE


# 昨天三颗星拿满：今天第一场开场夸一句


def all_stars(db, cid, day_start: datetime):
    sid = session(db, cid, [("companion", "Hi!"), ("child", "Hello!")], at=day_start)
    for k in STAR_KINDS:
        db._conn.execute("INSERT INTO daily_stars VALUES (?, ?, ?, 'bengbeng', ?, NULL, NULL, ?)",
                         (cid, day_start.astimezone(SHANGHAI).date().isoformat(), k, sid, day_start.isoformat()))


def test_stars_yesterday_only_in_the_first_chat_of_the_next_day(env):
    db, _, cid = env
    db.update_child(cid, call_name="Mia")
    all_stars(db, cid, START)
    clock = Clock()
    clock.now = START + timedelta(days=1)
    loop = make_loop(env, Model(), clock=clock)
    child = db.get_child(cid)
    assert loop.outline(child).stars_yesterday
    # 开场连上了但伙伴还没开口就断了：不算说过
    s = db.start_session(cid, clock.now, "bengbeng")
    db.end_session(s.id, clock.now + timedelta(seconds=5), 0)
    clock.now += timedelta(minutes=30)
    assert loop.outline(child).stars_yesterday
    session(db, cid, [("companion", "Hi Mia! You got all three stars yesterday!")], at=clock.now)
    clock.now += timedelta(hours=1)
    assert not loop.outline(child).stars_yesterday
    clock.now += timedelta(days=1)  # 再过一天就是"前天"了
    assert not loop.outline(child).stars_yesterday


def test_two_stars_yesterday_are_not_praised(env):
    db, _, cid = env
    sid = session(db, cid, [("companion", "Hi!")], at=START)
    db._conn.execute("INSERT INTO daily_stars VALUES (?, '2026-12-05', 'speak', 'bengbeng', ?, NULL, 5, ?)",
                     (cid, sid, START.isoformat()))
    clock = Clock()
    clock.now = START + timedelta(days=1)
    assert not make_loop(env, Model(), clock=clock).outline(db.get_child(cid)).stars_yesterday


def test_no_praise_when_the_chat_resumes_after_a_drop(env):
    db, _, cid = env
    all_stars(db, cid, START)
    clock = Clock()
    clock.now = START + timedelta(days=1)
    s = db.start_session(cid, clock.now - timedelta(minutes=3), "bengbeng")
    db.set_session_goal(s.id, SkillGoal("L2-04"))
    db.add_transcript_line(s.id, "child", "Hello there.", clock.now - timedelta(minutes=2))
    db.end_session(s.id, clock.now - timedelta(minutes=2), 0)
    brief = make_loop(env, Model(), clock=clock).outline(db.get_child(cid))
    assert brief.resume and not brief.stars_yesterday


def test_praise_is_added_in_front_of_every_opening_but_resume(env, monkeypatch):
    monkeypatch.setattr("vocakin.instructions.random.choice", lambda seq: seq[0])  # 两次开场要逐字比较
    db, _, cid = env
    unlock(db, cid, "bengbeng", 1)
    child = db.get_child(cid)
    plain = SessionBrief(goal=SkillGoal("L2-04"), memories=(), hook=None, resume=(), stars_yesterday=True)
    named = replace(child, call_name="Mia")
    story = replace(plain, story=personas()["bengbeng"].stories[0])
    variants = {
        "问称呼": (plain, child),
        "小故事": (story, named),
        "话题卡": (replace(plain, topic=find_topic(named, plain, "general.snack")), named),
        "普通": (plain, named),
    }
    for name, (brief, who) in variants.items():
        opening = opening_message(brief, who)
        without = opening_message(replace(brief, stars_yesterday=False), who)
        assert "all three stars" not in without, name
        assert opening.count("You got all three stars yesterday") == 1, name
        if name == "小故事":
            # 夸奖是讲故事前的一步，故事原文照旧
            assert opening.index("all three stars") < opening.index(story.story.en)
        else:
            assert opening == "[" + STARS_YESTERDAY + without.removeprefix("["), name
    resumed = replace(plain, resume=(("child", "Hi"),))
    assert opening_message(resumed, named) == OPENING_RESUME


def test_old_default_quiet_start_moves_to_midnight_once(tmp_path):
    from vocakin.db import Database
    path = tmp_path / "v0.db"
    db = Database(path)
    db._conn.execute("PRAGMA user_version = 0")
    db._conn.execute("INSERT INTO parents (username, password_hash) VALUES ('p', 'x')")
    db._conn.execute("""INSERT INTO children (parent_id, nickname, grade, username, password_hash, level, provider,
        daily_minutes_limit, turn_mode, quiet_start) VALUES (1, 'A', '3', 'a', 'x', 'L1', 'openai', 30, 'natural', '22:00')""")
    db.close()
    assert Database(path).get_child(1).quiet_start == "00:00"
    again = Database(path)
    again._conn.execute("UPDATE children SET quiet_start = '22:00'")
    again.close()
    assert Database(path).get_child(1).quiet_start == "22:00"


def test_first_today_until_some_companion_speaks_in_the_childs_day(env):
    db, _, cid = env
    clock = Clock()
    clock.now = datetime(2026, 12, 5, 15, 40, tzinfo=UTC)  # 上海 23:40
    loop = make_loop(env, Model(), clock=clock)
    child = db.get_child(cid)
    assert loop.outline(child).first_today
    # 连上就断、伙伴没开口，不算今天聊过
    s = db.start_session(cid, clock.now, "bengbeng")
    db.end_session(s.id, clock.now + timedelta(seconds=5), 0)
    assert loop.outline(child).first_today
    session(db, cid, [("companion", "Hi Mia!")], at=clock.now, persona="sprite")
    clock.now += timedelta(minutes=8)  # 上海 23:48，另一位伙伴今天说过话了
    later = loop.outline(child)
    assert not later.resume and not later.first_today
    clock.now += timedelta(minutes=20)  # 上海 00:08，过了孩子时区的零点
    assert loop.outline(child).first_today


def test_resume_is_never_first_today(env):
    db, _, cid = env
    clock = Clock()
    clock.now = START + timedelta(days=1)
    s = db.start_session(cid, clock.now - timedelta(minutes=3), "bengbeng")
    db.set_session_goal(s.id, SkillGoal("L2-04"))
    db.add_transcript_line(s.id, "child", "Hello there.", clock.now - timedelta(minutes=2))
    db.end_session(s.id, clock.now - timedelta(minutes=2), 0)
    brief = make_loop(env, Model(), clock=clock).outline(db.get_child(cid))
    assert brief.resume and not brief.first_today
