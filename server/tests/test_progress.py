from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from vocakin.learning.progress import (
    checkin_status,
    choose_goal,
    day_practices,
    english_counts,
    load_micro_skills,
    pick_hook,
    pick_memories,
    review_key,
    review_queue,
    skill_standings,
    weekly_report,
)
from vocakin.models import (
    DayPractice,
    MemoryRecord,
    NewReview,
    PlacementGoal,
    ReviewCheck,
    ReviewGoal,
    Session,
    SessionMetrics,
    SessionReport,
    SkillEvidence,
    SkillGoal,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
CATALOG = load_micro_skills()
NO_METRICS = SessionMetrics(speaking_ms=0, turns=0, en_words=0, zh_words=0, questions=0)
_ids = iter(range(1, 10_000))


def report(day: date, *, evidence=(), checks=(), new=(), dropped=(), goal=None, outcome=None, hook=None,
           status="analyzed", metrics=NO_METRICS) -> SessionReport:
    return SessionReport(
        session_id=next(_ids), child_id=1, day=day, status=status, goal=goal, goal_outcome=outcome,
        evidence=tuple(SkillEvidence(s, st) for s, st in evidence),
        review_checks=tuple(ReviewCheck(k, st) for k, st in checks),
        new_reviews=tuple(NewReview(review_key(e), e, sid) for e, sid in new),
        dropped_reviews=tuple(dropped), fun_card=None, highlight=None, hook=hook, placement=None, metrics=metrics,
    )


def d(month: int, day: int) -> date:
    return date(2026, month, day)


def span(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


# 补签规则：docs/architecture/learning-loop-B.md §8.1 的 8 行例子表
CHECKIN_TABLE = [
    (span(d(12, 1), d(12, 5)), d(12, 5), 5, False, 5, 1),
    (span(d(12, 1), d(12, 4)), d(12, 5), 4, False, 4, 1),
    (span(d(12, 1), d(12, 3)), d(12, 5), 3, True, 3, 1),
    (span(d(12, 1), d(12, 3)) + [d(12, 5)], d(12, 5), 4, False, 4, 0),
    (span(d(12, 1), d(12, 3)) + span(d(12, 5), d(12, 9)) + [d(12, 11)], d(12, 11), 1, False, 9, 0),
    (span(d(11, 27), d(11, 29)) + [d(12, 1)], d(12, 1), 4, False, 4, 1),
    (span(d(12, 1), d(12, 3)) + [d(12, 6)], d(12, 6), 1, False, 4, 1),
    (span(d(12, 1), d(12, 3)), d(12, 6), 0, False, 3, 1),
]


@pytest.mark.parametrize("row", range(len(CHECKIN_TABLE)), ids=lambda i: f"row{i + 1}")
def test_checkin_makeup_table(row):
    done, today, streak, at_risk, total, left = CHECKIN_TABLE[row]
    status = checkin_status([DayPractice(x, 0, 5) for x in done], today)
    assert (status.streak, status.streak_at_risk, status.total_days, status.makeup_left_this_month) == \
        (streak, at_risk, total, left)


def test_checkin_calendar_marks_made_up_and_missed_days():
    days = [DayPractice(x, 0, 5) for x in span(d(12, 1), d(12, 3)) + span(d(12, 5), d(12, 9)) + [d(12, 11)]]
    kinds = {c.day: c.kind for c in checkin_status(days, d(12, 11)).days}
    assert kinds[d(12, 4)] == "made_up"
    assert kinds[d(12, 10)] == "missed"
    assert kinds[d(12, 11)] == "practiced"


def test_checkin_threshold_is_three_minutes_or_five_turns():
    assert checkin_status([DayPractice(d(12, 5), 180_000, 1)], d(12, 5)).today_done
    assert checkin_status([DayPractice(d(12, 5), 0, 5)], d(12, 5)).today_done
    short = checkin_status([DayPractice(d(12, 5), 179_999, 4)], d(12, 5))
    assert not short.today_done and short.streak == 0 and short.today_turns == 4


def test_day_practices_uses_child_timezone_and_sums_sessions():
    def s(hour_utc: int, day: int, ms: int, turns: int) -> Session:
        start = datetime(2026, 12, day, hour_utc, tzinfo=UTC)
        return Session(1, 1, start, start + timedelta(minutes=5), ms, turns)

    # UTC 12-04 17:00 是上海 12-05 01:00
    out = day_practices([s(17, 4, 1000, 2), s(2, 5, 2000, 3), s(1, 4, 50, 1)], SHANGHAI)
    assert out == [DayPractice(d(12, 4), 50, 1), DayPractice(d(12, 5), 3000, 5)]


def test_mastery_needs_last_two_evidence_independent():
    reports = [report(d(12, 1), evidence=[("L2-04", "independent")]),
               report(d(12, 2), evidence=[("L2-04", "prompted")]),
               report(d(12, 3), evidence=[("L2-04", "independent")])]
    st = skill_standings(reports)["L2-04"]
    assert (st.latest, st.evidence_count, st.mastered) == ("independent", 3, False)
    st = skill_standings(reports + [report(d(12, 4), evidence=[("L2-04", "independent")])])["L2-04"]
    assert st.mastered


def test_mastery_shows_regression():
    reports = [report(d(12, 1), evidence=[("L2-04", "independent")]),
               report(d(12, 2), evidence=[("L2-04", "independent")]),
               report(d(12, 3), evidence=[("L2-04", "modelled")])]
    st = skill_standings(reports)["L2-04"]
    assert st.latest == "modelled" and not st.mastered


def test_review_due_dates_and_retirement():
    created = report(d(12, 1), new=[("went into", "L2-04")])
    q = review_queue([created])
    assert q["went into"].due_on == d(12, 3)
    q = review_queue([created, report(d(12, 3), checks=[("went into", "independent")])])
    assert (q["went into"].wins, q["went into"].due_on) == (1, d(12, 7))
    q = review_queue([created, report(d(12, 3), checks=[("went into", "independent")]),
                      report(d(12, 7), checks=[("went into", "prompted")])])
    assert (q["went into"].wins, q["went into"].due_on, q["went into"].retired) == (1, d(12, 9), False)
    q = review_queue([created, report(d(12, 3), checks=[("went into", "independent")]),
                      report(d(12, 7), checks=[("went into", "independent")])])
    assert q["went into"].retired and q["went into"].retired_on == d(12, 7)


def test_review_drop_retires_and_duplicate_new_is_ignored():
    q = review_queue([report(d(12, 1), new=[("went into", None)]),
                      report(d(12, 2), new=[("Went into.", None)])])
    assert q["went into"].created_on == d(12, 1)
    q = review_queue([report(d(12, 1), new=[("went into", None)]), report(d(12, 2), dropped=["went into"])])
    assert q["went into"].retired


def test_choose_goal_order_placement_then_due_review_then_next_skill():
    reports = [report(d(12, 1), new=[("went into", "L2-04")])]
    args = dict(level="L2", catalog=CATALOG, standings=skill_standings(reports), recent=[])
    assert choose_goal(needs_placement=True, reviews=review_queue(reports), today=d(12, 3), **args) == PlacementGoal()
    assert choose_goal(needs_placement=False, reviews=review_queue(reports), today=d(12, 3), **args) == \
        ReviewGoal("went into", "went into", "L2-04")
    assert choose_goal(needs_placement=False, reviews=review_queue(reports), today=d(12, 2), **args) == \
        SkillGoal("L2-01")


def test_choose_goal_skips_mastered_and_three_times_no_opportunity():
    mastered = [report(d(12, i), evidence=[("L2-01", "independent")]) for i in (1, 2)]
    args = dict(level="L2", needs_placement=False, catalog=CATALOG, reviews={}, today=d(12, 5),
                standings=skill_standings(mastered))
    assert choose_goal(recent=[], **args) == SkillGoal("L2-02")
    no_chance = [(SkillGoal("L2-02"), "no_opportunity")] * 3
    assert choose_goal(recent=no_chance, **args) == SkillGoal("L2-03")
    assert choose_goal(recent=no_chance[:2] + [(SkillGoal("L2-02"), "prompted")], **args) == SkillGoal("L2-02")


def test_choose_goal_high_levels_use_l3_catalog():
    goal = choose_goal(level="L5", needs_placement=False, catalog=CATALOG, reviews={}, standings={}, recent=[],
                       today=d(12, 5))
    assert goal == SkillGoal("L3-01")


def test_pick_memories_prefers_search_hits_then_kind_and_recency():
    t = datetime(2026, 12, 1, tzinfo=UTC)
    recs = [MemoryRecord("a", "likes cats", "interest", t), MemoryRecord("b", "show on Friday", "upcoming", t),
            MemoryRecord("c", "friend Amy", "person", t + timedelta(days=1)),
            MemoryRecord("d", "lost tooth story", "unfinished_story", t)]
    assert pick_memories(recs, ["c"], limit=3) == ("friend Amy", "show on Friday", "lost tooth story")
    assert pick_memories(recs, ["zzz", "a", "a"], limit=2) == ("likes cats", "show on Friday")


def test_pick_hook_skips_too_short_and_old_reports():
    reports = [report(d(12, 1), hook="Did you win?"), report(d(12, 2), status="too_short")]
    assert pick_hook(reports, d(12, 3)).hook == "Did you win?"
    assert pick_hook(reports, d(12, 9)) is None


def test_english_counts():
    assert english_counts(["I don't know", "排练怎么说", "well-done!"]) == (4, round(5 / 1.5, 2))


def test_weekly_report_summarises_week_without_transcript_text():
    monday = d(11, 30)
    start = datetime(2026, 11, 30, 2, tzinfo=UTC)
    sessions = [Session(1, 1, start, start + timedelta(minutes=10), 200_000, 6),
                Session(2, 1, start + timedelta(days=1), start + timedelta(days=1, minutes=4), 30_000, 2)]
    m = SessionMetrics(speaking_ms=0, turns=0, en_words=30, zh_words=10, questions=2)
    reports = [
        report(d(11, 20), evidence=[("L2-04", "modelled")]),
        report(d(11, 30), evidence=[("L2-04", "prompted"), ("L2-03", "independent")], goal=SkillGoal("L2-04"),
               new=[("went into", "L2-04")], metrics=m),
        report(d(12, 1), evidence=[("L2-04", "independent")], goal=SkillGoal("L2-05"), metrics=m),
    ]
    w = weekly_report(week_start=monday, now_local=datetime(2026, 12, 3, 9, tzinfo=SHANGHAI), level="L2",
                      catalog=CATALOG, reports=reports, sessions=sessions, tz=SHANGHAI)
    assert w.partial and w.practice_days == 1 and w.total_minutes == 14 and w.speaking_minutes == 4
    assert w.english_ratio == 0.75 and w.questions == 4
    change = {c.skill_id: c for c in w.changes}
    assert (change["L2-04"].before, change["L2-04"].after) == ("modelled", "independent")
    assert dict(change["L2-04"].counts) == {"independent": 1, "prompted": 1, "modelled": 0}
    assert set(w.watch) == {"L2-03", "L2-05"}
    assert w.next_focus == ("L2-04", "L2-01")
    assert (w.reviews_open, w.reviews_retired) == (1, 0)
    done = weekly_report(week_start=monday, now_local=datetime(2026, 12, 6, 20, 1, tzinfo=SHANGHAI), level="L2",
                         catalog=CATALOG, reports=reports, sessions=sessions, tz=SHANGHAI)
    assert not done.partial
