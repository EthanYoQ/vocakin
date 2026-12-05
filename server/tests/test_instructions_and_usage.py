from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from vocakin.instructions import (
    HEARD_HEADER, NO_MEMORIES, OPENING_PLACEMENT, OPENING_RESUME, build_instructions, opening_message,
)
from vocakin.learning.progress import load_micro_skills
from vocakin.models import Child, PlacementGoal, Session, SessionBrief, SkillGoal
from vocakin.personas import personas
from vocakin.usage import remaining_seconds_today

SHANGHAI = ZoneInfo("Asia/Shanghai")


def make_child(**overrides) -> Child:
    base = dict(id=1, nickname="Kiki", grade="4", username="kiki", password_hash="x", level="L2",
                persona_id="bengbeng", persona_name="Beep", provider="openai", api_key_encrypted=None,
                daily_minutes_limit=30, turn_mode="natural")
    return Child(**{**base, **overrides})


CATALOG = load_micro_skills()


def brief(memories=(), goal=SkillGoal("L2-04"), hook=None, resume=(), first_meeting=False) -> SessionBrief:
    return SessionBrief(goal=goal, memories=tuple(memories), hook=hook, resume=tuple(resume),
                        first_meeting=first_meeting)


def test_build_instructions_fills_every_placeholder():
    text = build_instructions(make_child(), personas()["bengbeng"], brief(), CATALOG)
    assert "{{" not in text
    assert "Your name is Beep." in text
    assert "Siberian husky" in text
    assert "You are Kai" not in text
    assert "Kiki" in text and "grade 4" in text and "level is L2" in text
    assert NO_MEMORIES in text
    assert "Today's small goal: help the child say things like \"We went to the park.\"" in text
    assert "Every reply is at most two short sentences" in text


def test_build_instructions_lists_memories_and_falls_back_to_default_name():
    child = make_child(persona_name=None)
    text = build_instructions(child, personas()["sprite"], brief(["Has a show on Friday"], hook="How was the show?"),
                              CATALOG)
    assert "Your name is Sprout." in text
    assert "- Has a show on Friday" in text
    assert "Your question from last time: How was the show?" in text


def test_build_instructions_placement_hides_level_and_resume_carries_last_lines():
    text = build_instructions(make_child(), personas()["sprite"],
                              brief(goal=PlacementGoal(), resume=[("child", "We have a show"), ("companion", "Cool!")]),
                              CATALOG)
    assert "level is not known yet" in text and "Never say this is a test" in text
    assert "Child: We have a show\nYou: Cool!" in text and "Do not greet again" in text


def test_companion_uses_the_name_the_child_chose_and_hears_about_strangers_from_friends():
    text = build_instructions(make_child(call_name="Tommy"), personas()["sprite"],
                              brief(["Has a show on Friday"], first_meeting=True), CATALOG)
    assert "Call the child Tommy." in text and "Kiki" not in text
    assert f"{HEARD_HEADER}\n- Has a show on Friday" in text


def test_opening_asks_for_a_name_until_the_child_has_given_one():
    ask = opening_message(brief(hook="How was the show?"), make_child())
    assert "call them Kiki" in ask and "say your name" not in ask
    assert "say your name" in opening_message(brief(first_meeting=True), make_child())
    assert "How was the show?" in opening_message(brief(hook="How was the show?"), make_child(call_name="Tommy"))
    assert opening_message(brief(first_meeting=True), make_child(call_name="Tommy")).startswith(OPENING_PLACEMENT[:-1])
    assert "Do not greet again" in opening_message(brief(resume=[("child", "Hi")]), make_child())


@pytest.mark.parametrize(("level", "first_meeting", "easy"), [
    ("L1", False, True), ("L2", False, True), ("L4", True, True), ("L4", False, False),
])
def test_beginners_open_with_a_this_or_that_question(level, first_meeting, easy):
    text = opening_message(brief(first_meeting=first_meeting), make_child(call_name="Tommy", level=level))
    assert ("this-or-that" in text) is easy and text.endswith("]") and text.count("]") == 1


def test_resume_opening_stays_short():
    assert opening_message(brief(resume=[("child", "Hi")]), make_child(level="L1")) == OPENING_RESUME


def test_build_instructions_rejects_unknown_placeholder():
    with pytest.raises(KeyError):
        build_instructions(make_child(), personas()["sprite"], brief(), CATALOG, template="{{nope}}")


def at(hour: int, minute: int = 0, day: int = 4) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SHANGHAI)


def session(start: datetime, end: datetime | None) -> Session:
    return Session(id=1, child_id=1, started_at=start.astimezone(UTC),
                   ended_at=end.astimezone(UTC) if end else None, child_speaking_ms=0)


def test_remaining_time_counts_finished_and_open_sessions():
    sessions = [session(at(9), at(9, 10)), session(at(20), None)]
    assert remaining_seconds_today(sessions, 30, now=at(20, 5), tz=SHANGHAI) == 15 * 60


def test_remaining_time_counts_only_the_part_after_local_midnight():
    sessions = [session(at(23, 50, day=3), at(0, 10, day=4))]
    assert remaining_seconds_today(sessions, 30, now=at(8), tz=SHANGHAI) == 20 * 60


def test_remaining_time_uses_child_timezone_not_utc():
    # 上海 12-04 07:00 = UTC 12-03 23:00，前一晚 22:00（上海）用掉的时间不算今天
    sessions = [session(at(22, day=3), at(22, 30, day=3))]
    assert remaining_seconds_today(sessions, 30, now=at(7), tz=SHANGHAI) == 30 * 60


def test_remaining_time_never_negative():
    sessions = [session(at(9), at(10))]
    assert remaining_seconds_today(sessions, 30, now=at(11), tz=SHANGHAI) == 0


def test_remaining_time_ignores_future_portion_of_bad_rows():
    sessions = [session(at(9), at(9) + timedelta(hours=5))]
    assert remaining_seconds_today(sessions, 30, now=at(9, 10), tz=SHANGHAI) == 20 * 60
