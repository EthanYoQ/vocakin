import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.conftest import CHILD
from tests.test_instructions_and_usage import CATALOG, make_child
from tests.test_learning_loop import START, Clock, Model, add_session, env, make_loop  # noqa: F401
from vocakin.db import _report_from_json
from vocakin.instructions import build_instructions, opening_message
from vocakin.models import LEVELS, TITLE_ZH_MAX, SessionBrief, SkillGoal
from vocakin.personas import personas
from vocakin.topics import DAILY_CARDS, find_topic, todays_topics, topics

DAY = date(2026, 12, 5)
OFFER = {"sdp": "v=0", "type": "offer"}
SAME_ORIGIN = {"origin": "http://testserver"}


def brief(**overrides) -> SessionBrief:
    return SessionBrief(**{"goal": SkillGoal("L2-04"), "memories": (), "hook": None, "resume": (), **overrides})


def ids(cards) -> list[str]:
    return [c.id for c in cards]


# 话题池数据


def test_every_level_a_companion_supports_has_its_own_card_and_enough_general_cards():
    pool = topics()
    for persona in personas().values():
        for level in persona.suitable_levels:
            assert any(level in c.levels for c in pool.persona[persona.id]), (persona.id, level)
    for level in LEVELS:
        assert sum(level in c.levels for c in pool.general) >= DAILY_CARDS, level
    assert all(len(cs) >= 6 for cs in pool.persona.values()) and len(pool.general) >= 12
    assert all(len(c.title_zh) <= TITLE_ZH_MAX for cs in pool.persona.values() for c in cs)


# 选卡


def test_same_day_child_and_companion_always_get_the_same_three_cards():
    child = make_child(id=7, level="L2", persona_id="bengbeng")
    first = todays_topics(child, brief(), DAY)
    assert ids(first) == ids(todays_topics(child, brief(), DAY))
    assert [c.kind for c in first] == ["persona", "general", "general"]
    assert all(c.id.startswith("bengbeng.") for c in first[:1])
    assert len(set(ids(first))) == DAILY_CARDS


def test_cards_rotate_by_day_child_and_companion():
    child = make_child(id=7, level="L2", persona_id="bengbeng")
    week = [ids(todays_topics(child, brief(), DAY + timedelta(days=i))) for i in range(7)]
    assert all(a != b for a, b in zip(week, week[1:])), "相邻两天不该重样"
    assert len({w[0] for w in week}) > 1, "伙伴邀请卡也要轮换"
    others = [ids(todays_topics(make_child(id=8, level="L2", persona_id="bengbeng"), brief(), DAY)),
              ids(todays_topics(make_child(id=7, level="L2", persona_id="sprite"), brief(), DAY))]
    assert any(o != week[0] for o in others)


def test_cards_only_fit_the_child_level_and_general_cards_fill_in():
    child = make_child(level="L6", persona_id="bengbeng")  # BengBeng 只陪到 L5
    cards = todays_topics(child, brief(), DAY)
    assert [c.kind for c in cards] == ["general"] * 3
    assert all("L6" in c.levels for c in cards)


def test_first_meeting_with_a_companion_gets_only_the_meet_card():
    cards = todays_topics(make_child(), brief(first_meeting=True), DAY)
    assert ids(cards) == ["meet"]


def test_hook_card_comes_first_and_the_rest_keep_their_order():
    child = make_child(id=7, level="L2")
    plain = todays_topics(child, brief(), DAY)
    hooked = todays_topics(child, brief(hook="Did your show go well?", hook_zh="演出怎么样了"), DAY)
    assert ids(hooked) == ["hook", *ids(plain)[:2]]
    assert hooked[0].kind == "hook" and hooked[0].title_zh == "演出怎么样了"
    assert hooked[0].title_en == "Did your show go well?"


def test_hook_without_chinese_face_shows_a_generic_card_and_hides_the_hook():
    card = todays_topics(make_child(), brief(hook="Is your grandma feeling better?"), DAY)[0]
    assert card.id == "hook" and card.title_zh == "接着上次聊"
    assert "grandma" not in card.title_en and "grandma" in card.opener


# 卡 id 换成卡


def test_find_topic_ignores_unknown_ids_and_cards_that_do_not_apply():
    child = make_child(persona_id="bengbeng")
    assert find_topic(child, brief(), "nope") is None
    assert find_topic(child, brief(), None) is None
    assert find_topic(child, brief(), "sprite.school") is None, "别的伙伴的卡不算"
    assert find_topic(child, brief(), "hook") is None
    assert find_topic(child, brief(), "meet") is None
    assert find_topic(child, brief(first_meeting=True), "meet").id == "meet"
    assert find_topic(child, brief(hook="How was the show?"), "hook").kind == "hook"
    assert find_topic(child, brief(), "general.fly").id == "general.fly"
    assert find_topic(child, brief(), "bengbeng.car_ride").kind == "persona"


# 开场和系统指令


def topic_brief(topic_id="bengbeng.car_ride", **overrides):
    b = brief(**overrides)
    return SessionBrief(**{**b.__dict__, "topic": find_topic(make_child(), b, topic_id)})


@pytest.mark.parametrize(("level", "easy"), [("L1", True), ("L4", False)])
def test_topic_card_opener_drives_the_opening_and_keeps_the_question_rule(level, easy):
    b = topic_brief()
    text = opening_message(b, make_child(call_name="Tommy", level=level))
    assert b.topic.opener in text
    assert ("only a warm-up" in text) is easy and ("in an open way" in text) is not easy
    assert text.endswith("]") and text.count("]") == 1


def test_asking_the_name_and_resuming_still_come_before_the_topic():
    b = topic_brief()
    assert "if you can call them" in opening_message(b, make_child(call_name=None))
    assert b.topic.opener not in opening_message(b, make_child(call_name=None))
    instructions = build_instructions(make_child(), personas()["bengbeng"], b, CATALOG)
    assert 'Today\'s topic, picked by the child: "Car ride! Beach or zoo?"' in instructions
    assert "follow the child" in instructions


def test_no_topic_leaves_the_instructions_unchanged():
    instructions = build_instructions(make_child(), personas()["bengbeng"], brief(), CATALOG)
    assert "Today's topic" not in instructions


# 会后分析的中文卡面，以及它在会前的去留


def test_old_reports_without_hook_zh_still_load():
    report = {"session_id": 1, "child_id": 1, "day": "2026-12-01", "status": "analyzed", "goal": None,
              "goal_outcome": None, "evidence": [], "review_checks": [], "new_reviews": [], "dropped_reviews": [],
              "fun_card": None, "highlight": None, "hook": "Did you win?", "placement": None,
              "metrics": {"speaking_ms": 1, "turns": 1, "en_words": 1, "zh_words": 0,
                          "questions": 0}}
    assert _report_from_json(json.dumps(report)).hook_zh is None


async def test_hook_card_appears_after_settlement_and_expires_after_a_week(env):  # noqa: F811
    db, _, cid = env
    clock = Clock()
    add_session(db, cid)
    loop = make_loop(env, Model({"tomorrow_hook": "How was the show?", "hook_zh": "演出怎么样了"}), clock=clock)
    clock.now = START + timedelta(hours=1)
    child = db.get_child(cid)
    assert loop.outline(child).hook is None, "还没分析完不出悬念卡"
    await loop.process_due()
    card = todays_topics(child, loop.outline(child), loop.today())[0]
    assert (card.id, card.title_zh, card.title_en) == ("hook", "演出怎么样了", "How was the show?")
    clock.now += timedelta(days=8)
    assert todays_topics(child, loop.outline(child), loop.today())[0].kind != "hook"


@pytest.mark.parametrize(("hook", "hook_zh", "kept"), [
    ("How was the show?", "演出怎么样了", "演出怎么样了"),
    ("How was the show?", "上次你说的那场学校演出后来怎么样了", None),
    (None, "演出怎么样了", None),
])
async def test_analysis_keeps_a_short_chinese_face_only_with_a_hook(env, hook, hook_zh, kept):  # noqa: F811
    db, _, cid = env
    add_session(db, cid)
    clock = Clock()
    loop = make_loop(env, Model({"tomorrow_hook": hook, "hook_zh": hook_zh}), clock=clock)
    clock.now = START + timedelta(hours=1)
    await loop.process_due()
    assert db.reports(cid)[0].hook_zh == kept


# 接口


def capture_plans(app, monkeypatch) -> list:
    from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequestHandler

    import vocakin.app as app_module

    plans = []

    class Conn:
        pc_id = "pc-1"

        def event_handler(self, _name):
            return lambda handler: handler

        async def disconnect(self):
            pass

    async def fake_negotiate(self, request, webrtc_connection_callback):
        await webrtc_connection_callback(Conn())
        return {"sdp": "v=0", "type": "answer", "pc_id": "pc-1"}

    async def fake_run_session(transport, plan, db, handle):
        plans.append(plan)
        handle.ended.set()

    monkeypatch.setattr(SmallWebRTCRequestHandler, "handle_web_request", fake_negotiate)
    monkeypatch.setattr(app_module, "run_session", fake_run_session)
    monkeypatch.setattr(app_module, "webrtc_transport", lambda connection: connection)
    return plans


@pytest.fixture
def ready_kid(app, parent_client, child_id):
    parent_client.put(f"/api/children/{child_id}/key", json={"provider": "openai", "api_key": "sk-abcdefgh"})
    parent_client.patch(f"/api/children/{child_id}", json={"call_name": "Kiki"})
    kid = TestClient(app)
    kid.post("/api/login", json={"username": CHILD["username"], "password": CHILD["password"]})
    kid.post("/api/me/persona", json={"persona_id": "bengbeng"})
    return kid


def test_topics_endpoint_lists_cards_without_openers(app, ready_kid, child_id):
    cards = ready_kid.get("/api/me/topics").json()
    assert [c["id"] for c in cards] == ["meet"]
    assert set(cards[0]) == {"id", "kind", "icon", "title_zh", "title_en"}
    db = app.state.db
    s = db.start_session(child_id, START, "bengbeng")
    db.end_session(s.id, START + timedelta(minutes=5), 0)
    assert len(ready_kid.get("/api/me/topics").json()) == DAILY_CARDS


def test_topics_endpoint_is_empty_before_a_companion_is_chosen(child_client):
    assert child_client.get("/api/me/topics").json() == []


@pytest.mark.parametrize(("topic", "picked"), [("meet", True), ("nope", False), (None, False)])
def test_offer_topic_reaches_the_opening_and_the_instructions(app, ready_kid, monkeypatch, topic, picked):
    plans = capture_plans(app, monkeypatch)
    with ready_kid:
        url = "/api/offer" + (f"?topic={topic}" if topic else "")
        assert ready_kid.post(url, json=OFFER).status_code == 200
    opener = topics().meet.opener
    assert (opener in plans[0].opening) is picked
    assert ("Today's topic" in plans[0].instructions) is picked


def test_ws_topic_reaches_the_opening(app, ready_kid, monkeypatch):
    plans = capture_plans(app, monkeypatch)
    with ready_kid, ready_kid.websocket_connect("/api/ws?topic=meet", headers=SAME_ORIGIN) as ws:
        ws.close()
    assert topics().meet.opener in plans[0].opening


def test_tapped_hook_card_opens_with_the_hook_without_a_conflicting_today_line():
    b = topic_brief("hook", hook="How was the show?", hook_zh="演出怎么样了")
    assert "How was the show?" in opening_message(b, make_child(call_name="Tommy"))
    instructions = build_instructions(make_child(), personas()["bengbeng"], b, CATALOG)
    assert "How was the show?" in instructions and "Do not open the chat with it" not in instructions
