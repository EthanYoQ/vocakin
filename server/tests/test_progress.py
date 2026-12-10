from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from vocakin.learning.progress import (
    choose_goal,
    day_practices,
    english_counts,
    load_micro_skills,
    pick_hook,
    pick_memories,
    review_key,
    review_queue,
    skill_standings,
    week_status,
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
    WeekStatus,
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


# 2026-11-30 和 12-07 都是周一
def came(days: list[date], today: date, week_start: date | None = None) -> WeekStatus:
    return week_status([DayPractice(x, 0, 5) for x in days], today, week_start)


def test_week_counts_from_monday():
    w = came([d(11, 29), d(11, 30), d(12, 2), d(12, 3)], d(12, 3))
    assert w.week_start == d(11, 30)
    assert w.came == (True, False, True, True, False, False, False)
    assert w.days == 3 and w.today_done


def test_week_resets_on_monday_without_any_break():
    w = came(span(d(11, 30), d(12, 6)), d(12, 7))
    assert w.week_start == d(12, 7) and w.days == 0 and not w.today_done
    assert w.badges == ()


def test_week_badges_at_three_and_five_days_and_stop_at_five():
    assert came(span(d(11, 30), d(12, 1)), d(12, 1)).badges == ()
    assert came(span(d(11, 30), d(12, 2)), d(12, 2)).badges == (3,)
    assert came(span(d(11, 30), d(12, 3)), d(12, 3)).badges == (3,)
    assert came(span(d(11, 30), d(12, 4)), d(12, 4)).badges == (3, 5)
    assert came(span(d(11, 30), d(12, 6)), d(12, 6)).badges == (3, 5)


def test_week_threshold_is_three_minutes_or_five_turns():
    assert week_status([DayPractice(d(12, 5), 180_000, 1)], d(12, 5)).today_done
    assert week_status([DayPractice(d(12, 5), 0, 5)], d(12, 5)).today_done
    short = week_status([DayPractice(d(12, 5), 179_999, 4)], d(12, 5))
    assert not short.today_done and short.days == 0 and short.today_turns == 4


def test_past_week_is_read_whole_and_future_week_falls_back_to_this_week():
    past = came([d(11, 30), d(12, 6), d(12, 7)], d(12, 9), week_start=d(12, 2))
    assert past.week_start == d(11, 30) and past.days == 2 and not past.today_done
    future = came([d(12, 7)], d(12, 9), week_start=d(12, 21))
    assert future.week_start == d(12, 7) and future.days == 1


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


def test_choose_goal_moves_on_after_three_sessions_without_the_goal():
    """线上 18 次目标全是 L1-01：给了机会孩子没说（not_produced）不算没机会，就一直选它。"""
    args = dict(level="L2", needs_placement=False, catalog=CATALOG, reviews={}, today=d(12, 5), standings={})
    missed = [(SkillGoal("L2-01"), "not_produced"), (SkillGoal("L2-01"), "no_opportunity"),
              (SkillGoal("L2-01"), "not_produced")]
    assert choose_goal(recent=missed, **args) == SkillGoal("L2-02")


def test_choose_goal_reaches_up_a_level_when_this_level_is_done_or_stuck():
    l1 = [s.id for s in CATALOG.values() if s.level == "L1" and s.daily_goal]
    mastered = skill_standings([report(d(12, i), evidence=[(sid, "independent") for sid in l1]) for i in (1, 2)])
    args = dict(level="L1", needs_placement=False, catalog=CATALOG, reviews={}, today=d(12, 5))
    assert choose_goal(standings=mastered, recent=[], **args) == SkillGoal("L2-01")
    # 本级只剩一条没掌握且已卡住 3 次：不再回落到它，去够下一级
    almost = skill_standings([report(d(12, i), evidence=[(sid, "independent") for sid in l1[1:]]) for i in (1, 2)])
    stuck = [(SkillGoal(l1[0]), "not_produced")] * 3
    assert choose_goal(standings=almost, recent=stuck, **args) == SkillGoal("L2-01")


def test_skills_that_are_not_daily_goals_are_never_chosen_but_still_count_as_evidence():
    assert not CATALOG["L1-01"].daily_goal
    goal = choose_goal(level="L1", needs_placement=False, catalog=CATALOG, reviews={}, standings={}, recent=[],
                       today=d(12, 5))
    assert goal == SkillGoal("L1-02")
    assert skill_standings([report(d(12, 1), evidence=[("L1-01", "independent")])])["L1-01"].latest == "independent"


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
