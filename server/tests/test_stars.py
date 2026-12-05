import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tests.test_learning_api import SentinelBank, setup_child
from tests.test_learning_loop import START, Clock, Model, add_session, env, make_loop  # noqa: F401
from vocakin.app import create_app
from vocakin.db import Database, _report_to_json
from vocakin.instructions import OPENING_ASK_NAME, opening_message
from vocakin.learning import LearningLoop
from vocakin.learning.analysis import too_short_report
from vocakin.learning.stars import answers, friendship, own_word_count
from vocakin.config import CHILD_TIMEZONE, PERSONAS_PATH
from vocakin.models import STAR_KINDS, SkillGoal, Star, TranscriptLine
from vocakin.personas import load_personas, personas
from vocakin.security import KeyCipher
from vocakin.topics import find_topic


def lines(*pairs):
    return [TranscriptLine(i, 1, sp, text, START) for i, (sp, text) in enumerate(pairs)]


def test_answers_count_child_turns_after_the_companion_with_english():
    t = lines(("child", "Hello?"),  # 伙伴还没开口，不算回答
              ("companion", "Hi! Cats or dogs?"), ("child", "Dogs."), ("child", "I like dogs."),  # 切成两行，算一次
              ("companion", "Why?"), ("child", "因为很可爱"),  # 没有英文词
              ("companion", "Cool!"), ("child", "嗯 cute"))
    assert answers(t) == 2


def test_own_words_skip_what_the_companion_just_said():
    t = lines(("companion", "Did you go to the park with your dad?"), ("child", "Yes."),
              ("child", "I went to the park with my dad."))
    # 扣掉伙伴上一句的 to、the、park、with、dad 以后只剩 I、went、my
    assert own_word_count(t, 2, "I went to the park with my dad") == 3


@pytest.mark.parametrize("points,level,next_at", [(0, 1, 3), (2, 1, 3), (3, 2, 8), (7, 2, 8), (8, 3, 15),
                                                  (15, 4, 25), (25, 5, 40), (39, 5, 40), (40, 6, None), (99, 6, None)])
def test_friendship_levels_follow_the_threshold_table(points, level, next_at):
    f = friendship("bengbeng", points)
    assert (f.level, f.next_at) == (level, next_at)


def say(db, sid, at, pairs):
    for i, (speaker, text) in enumerate(pairs):
        db.add_transcript_line(sid, speaker, text, at + timedelta(seconds=i))


def session(db, cid, pairs, *, at=START, persona="bengbeng", minutes=5):
    s = db.start_session(cid, at, persona)
    db.set_session_goal(s.id, SkillGoal("L2-04"))
    say(db, s.id, at, pairs)
    db.end_session(s.id, at + timedelta(minutes=minutes), 60_000)
    return s.id


LONG_CHAT = [("companion", "What did you do today?"), ("child", "Yesterday I went to the zoo with my mom."),
             ("companion", "Did you see a big lion?"), ("child", "I saw a big lion."),
             ("companion", "Wow!"), ("child", "你最喜欢什么动物 BengBeng?")]


def kinds(db, cid):
    return {(s.day.isoformat(), s.kind) for s in db.stars(cid)}


async def test_long_and_curious_stars_need_the_childs_own_quote(env):
    db, _, cid = env
    session(db, cid, LONG_CHAT)
    model = Model({"long_sentence": {"line": 2, "quote": "Yesterday I went to the zoo with my mom"},
                   "own_question": {"line": 6, "quote": "你最喜欢什么动物 BengBeng?"}})
    await make_loop(env, model).process_due()
    stars = {s.kind: s for s in db.stars(cid)}
    assert set(stars) == {"long", "curious"}  # 只答了 3 次，还没有开口星
    assert stars["long"].quote == "Yesterday I went to the zoo with my mom" and stars["long"].persona_id == "bengbeng"


@pytest.mark.parametrize("long_sentence,own_question", [
    ({"line": 4, "quote": "I saw a big lion"}, None),  # 照念伙伴的半句：扣掉 big、lion 只剩 3 个词
    ({"line": 2, "quote": "Yesterday I flew to the moon with my mom"}, None),  # 转写里没有这句
    ({"line": 3, "quote": "Did you see a big lion"}, None),  # 伙伴的行
    (None, {"line": 4, "quote": "Do you like lions?"}),  # 转写里没有这个问题
    (None, {"line": 5, "quote": "Wow"}),  # 伙伴的行
])
async def test_unverified_quotes_earn_nothing(env, long_sentence, own_question):
    db, _, cid = env
    session(db, cid, LONG_CHAT)
    await make_loop(env, Model({"long_sentence": long_sentence, "own_question": own_question})).process_due()
    assert db.stars(cid) == []


async def test_two_short_sentences_are_not_one_long_sentence(env):
    db, _, cid = env
    chat = [("companion", "How are you?"), ("child", "The show is on Friday. I am a little nervous."),
            ("companion", "And?"), ("child", "Yesterday I went to the park with my dad. We played.")]
    session(db, cid, chat)
    await make_loop(env, Model({"long_sentence": {"line": 2, "quote": chat[1][1]}})).process_due()
    assert db.stars(cid) == []
    session(db, cid, chat, at=START + timedelta(hours=1))
    await make_loop(env, Model({"long_sentence": {"line": 4, "quote": chat[3][1]}})).process_due()
    assert [s.quote for s in db.stars(cid)] == ["Yesterday I went to the park with my dad."]


async def test_l1_needs_only_four_own_words(env):
    db, _, cid = env
    db.update_child(cid, level="L1")
    session(db, cid, [("companion", "Hi! What do you like?"), ("child", "My dog runs fast."),
                      ("companion", "Cool!"), ("child", "Yes.")])
    await make_loop(env, Model({"long_sentence": {"line": 2, "quote": "My dog runs fast."}})).process_due()
    assert kinds(db, cid) == {("2026-12-05", "long")}


async def test_speak_star_adds_up_answers_across_the_days_sessions(env):
    db, _, cid = env
    add_session(db, cid, child_lines=3)
    # 第二场只有 2 句孩子转写，太短不调模型，但当天累计到了 5 次
    second = add_session(db, cid, at=START + timedelta(hours=1), child_lines=2)
    model = Model({}, {})
    await make_loop(env, model).process_due()
    assert len(model.prompts) == 2
    [star] = db.stars(cid)
    assert (star.kind, star.session_id, star.count) == ("speak", second, 5)


async def test_too_short_session_can_complete_the_speak_star(env):
    db, _, cid = env
    add_session(db, cid, child_lines=4)
    short = add_session(db, cid, at=START + timedelta(hours=1), child_lines=1)
    await make_loop(env, Model({})).process_due()
    assert [(s.kind, s.session_id) for s in db.stars(cid)] == [("speak", short)]


async def test_a_session_over_midnight_counts_for_the_day_it_started(env):
    db, _, cid = env
    late = datetime(2026, 12, 5, 15, 58, tzinfo=UTC)  # 上海 23:58，聊到第二天
    add_session(db, cid, at=late, child_lines=5, minutes=10)
    await make_loop(env, Model({})).process_due()
    assert kinds(db, cid) == {("2026-12-05", "speak")}


async def test_three_stars_a_day_at_most_and_replays_add_nothing(env):
    db, _, cid = env
    full = {"long_sentence": {"line": 2, "quote": "Yesterday I went to the zoo with my mom"},
            "own_question": {"line": 6, "quote": "你最喜欢什么动物 BengBeng?"}}
    for h in range(3):
        session(db, cid, LONG_CHAT * 2, at=START + timedelta(hours=h))
    loop = make_loop(env, Model(full, full, full))
    await loop.process_due()
    assert len(db.stars(cid)) == 3 and db.star_points(cid) == {"bengbeng": 3}
    # 第一场就拿满了，后两场一颗都没有
    assert {s.session_id for s in db.stars(cid)} == {db.sessions(cid)[0].id}
    # 重放：同一份报告再提交一次、worker 再跑一次，都不会多出星星或点数
    first = db.sessions(cid)[0]
    _, report = db.analysis_state(first.id)
    assert not db.commit_analysis(report, (), START, db.stars(cid))
    await loop.process_due()
    assert db.star_points(cid) == {"bengbeng": 3}


async def test_points_go_to_the_companion_of_that_session_and_never_drop(env):
    db, _, cid = env
    add_session(db, cid, child_lines=5, persona="sprite")
    add_session(db, cid, at=START + timedelta(days=1), child_lines=5, persona="bengbeng")
    add_session(db, cid, at=START + timedelta(days=2), child_lines=5, persona="bengbeng")
    loop = make_loop(env, Model({}, {}, {}))
    await loop.process_due()
    assert db.star_points(cid) == {"sprite": 1, "bengbeng": 2}
    child = db.get_child(cid)
    assert loop.friendship(child, "elder").points == 0


def unlock(db, cid, persona, days, *, start=START):
    """每天一场、每场三颗星：days 天后这位伙伴有 3*days 点。"""
    for d in range(days):
        at = start + timedelta(days=d)
        sid = session(db, cid, LONG_CHAT, at=at, persona=persona)
        report = too_short_report(db.sessions(cid)[-1], [], CHILD_TIMEZONE)
        db.commit_analysis(report, (), at, [Star(report.day, k, persona, sid) for k in STAR_KINDS])


def test_new_story_opens_the_next_chat_once(env):
    db, _, cid = env
    db.update_child(cid, call_name="Mia")
    unlock(db, cid, "bengbeng", 1)
    clock = Clock()
    clock.now = START + timedelta(days=2)
    loop = make_loop(env, Model(), clock=clock)
    child = db.get_child(cid)
    brief = loop.outline(child)
    lv2 = personas()["bengbeng"].stories[0]
    assert brief.story == lv2
    opening = opening_message(brief, child)
    assert lv2.en in opening and "this-or-that" not in opening
    # 点了话题卡：先讲小故事，再转到卡的话题
    with_card = replace(brief, topic=find_topic(child, brief, "general.snack"))
    both = opening_message(with_card, child)
    assert lv2.en in both and with_card.topic.opener in both and both.index(lv2.en) < both.index(with_card.topic.opener)
    # 开场讲了、伙伴开过口才算讲过
    s = db.start_session(cid, clock.now, "bengbeng", story_level=2)
    assert loop.outline(child).story == lv2
    db.add_transcript_line(s.id, "companion", lv2.en, clock.now)
    db.end_session(s.id, clock.now + timedelta(minutes=1), 0)
    clock.now += timedelta(hours=1)
    assert loop.outline(child).story is None


def test_story_waits_for_resume_and_for_the_name_question(env):
    db, _, cid = env
    unlock(db, cid, "bengbeng", 1)
    clock = Clock()
    clock.now = START + timedelta(days=1)
    loop = make_loop(env, Model(), clock=clock)
    child = db.get_child(cid)
    assert child.call_name is None
    brief = loop.outline(child)
    assert brief.story is None
    assert opening_message(brief, child).startswith(OPENING_ASK_NAME[:30])
    db.update_child(cid, call_name="Mia")
    child = db.get_child(cid)
    # 刚断线：接着聊优先，小故事留着
    s = db.start_session(cid, clock.now - timedelta(minutes=3), "bengbeng")
    db.set_session_goal(s.id, SkillGoal("L2-04"))
    db.add_transcript_line(s.id, "child", "Hello there.", clock.now - timedelta(minutes=2))
    db.end_session(s.id, clock.now - timedelta(minutes=2), 0)
    assert loop.outline(child).resume and loop.outline(child).story is None
    clock.now += timedelta(minutes=20)
    assert loop.outline(child).story.level == 2


def test_lowest_untold_story_comes_first_and_other_companions_have_their_own(env):
    db, _, cid = env
    db.update_child(cid, call_name="Mia")
    unlock(db, cid, "bengbeng", 3)  # 9 点：Lv3
    clock = Clock()
    clock.now = START + timedelta(days=5)
    loop = make_loop(env, Model(), clock=clock)
    assert loop.outline(db.get_child(cid)).story.level == 2
    db.update_child(cid, persona_id="sprite")
    assert loop.outline(db.get_child(cid)).story is None


def test_every_companion_has_five_stories_without_secrets():
    for p in personas().values():
        assert [s.level for s in p.stories] == [2, 3, 4, 5, 6]


def test_persona_loader_rejects_secret_stories(tmp_path):
    raw = json.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
    raw[0]["stories"][0]["en"] = "This is our secret. Can you keep it?"
    path = tmp_path / "p.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="秘密"):
        load_personas(path)


# 接口


async def star_model(provider, api_key, system, user):
    return json.dumps({
        "goal_outcome": None, "skill_evidence": [], "review_checks": [], "drop_reviews": [], "new_reviews": [],
        "fun_card": None, "highlight": None, "tomorrow_hook": None, "hook_zh": None, "child_questions": [],
        "placement": None, "memory": {"add": [], "update": [], "delete": []}, "call_name": None,
        "long_sentence": {"line": 2, "quote": "Yesterday I went to the zoo with my mom"}, "own_question": None,
    })


@pytest.fixture
def star_app(settings):
    db = Database(settings.db_path)
    loop = LearningLoop(db, KeyCipher(settings.secret_key), settings.data_dir, bank=SentinelBank(),
                        complete=star_model)
    return create_app(settings, learning=loop), loop


async def test_settlement_reveals_stars_and_friendship(star_app):
    app, loop = star_app
    parent, kid, child_id = setup_child(app)
    kid.post("/api/me/persona", json={"persona_id": "bengbeng"})
    db = app.state.db
    now = loop.today()
    at = datetime.now(UTC) - timedelta(minutes=30)
    session(db, child_id, LONG_CHAT * 2, at=at)
    pending = kid.get("/api/me/settlement").json()
    assert pending["analysis"] == "pending" and not any(s["earned"] for s in pending["stars"])
    await loop.process_due()
    view = kid.get("/api/me/settlement").json()
    assert [(s["kind"], s["earned"], s["new"]) for s in view["stars"]] == [
        ("speak", True, True), ("long", True, True), ("curious", False, False)]
    assert view["stars"][0]["count"] == 6 and view["stars"][1]["quote"].startswith("Yesterday")
    assert view["english_turns"] == 6 and not view["stars_full_before"]
    f = view["friendship"]
    assert (f["persona_id"], f["name"], f["before"]["points"], f["after"]["points"]) == ("bengbeng", "BengBeng", 0, 2)
    mine = kid.get("/api/me/stars").json()
    assert mine["today"] == ["speak", "long"]
    beng = next(x for x in mine["friends"] if x["persona_id"] == "bengbeng")
    assert (beng["level"], beng["points"], beng["next_at"], beng["stories"]) == (1, 2, 3, [])
    stars = parent.get(f"/api/children/{child_id}/stars").json()
    assert stars["days"][0]["day"] == now.isoformat()
    assert [(s["kind"], s["persona_name"]) for s in stars["days"][0]["stars"]] == [
        ("speak", "BengBeng"), ("long", "BengBeng")]
    assert stars["days"][0]["stars"][1]["quote"] == "Yesterday I went to the zoo with my mom"
    assert kid.get(f"/api/children/{child_id}/stars").status_code == 403


async def test_level_up_shows_in_settlement_and_unlocks_the_story(star_app):
    app, loop = star_app
    parent, kid, child_id = setup_child(app)
    kid.post("/api/me/persona", json={"persona_id": "bengbeng"})
    db = app.state.db
    at = datetime.now(UTC) - timedelta(minutes=30)
    session(db, child_id, LONG_CHAT * 2 + [("companion", "And?"), ("child", "Do you like the zoo, BengBeng?")],
            at=at)

    async def full(provider, api_key, system, user):
        data = json.loads(await star_model(provider, api_key, system, user))
        return json.dumps({**data, "own_question": {"line": 14, "quote": "Do you like the zoo, BengBeng?"}})

    loop._complete = full
    await loop.process_due()
    f = kid.get("/api/me/settlement").json()["friendship"]
    assert (f["before"]["level"], f["after"]["level"], f["after"]["floor"], f["after"]["next_at"]) == (1, 2, 3, 8)
    beng = next(x for x in kid.get("/api/me/stars").json()["friends"] if x["persona_id"] == "bengbeng")
    assert [s["level"] for s in beng["stories"]] == [2]
    # 当天再聊一场：三颗已经齐了，结算页只说齐了
    session(db, child_id, LONG_CHAT * 2, at=at + timedelta(minutes=10))
    await loop.process_due()
    again = kid.get("/api/me/settlement").json()
    assert again["stars_full_before"] and not any(s["new"] for s in again["stars"])
    assert again["friendship"]["before"] == again["friendship"]["after"]


def test_old_reports_without_new_fields_still_settle(app, child_id, child_client):
    """改版前分析的会话：报告里没有 hook_zh，库里没有星星。结算页照常打开，星星都是没拿到。"""
    db = app.state.db
    sid = session(db, child_id, LONG_CHAT, at=datetime.now(UTC) - timedelta(minutes=30))
    s = db.sessions(child_id)[-1]
    report = too_short_report(s, [], CHILD_TIMEZONE)
    old = json.loads(_report_to_json(report))
    old.pop("hook_zh")
    db._conn.execute(
        "INSERT INTO session_analysis (session_id, child_id, status, report, day, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (sid, child_id, "too_short", json.dumps(old), report.day.isoformat(), datetime.now(UTC).isoformat()))
    view = child_client.get("/api/me/settlement").json()
    assert view["analysis"] == "too_short" and not any(st["earned"] for st in view["stars"])
    assert view["friendship"]["after"]["points"] == 0
