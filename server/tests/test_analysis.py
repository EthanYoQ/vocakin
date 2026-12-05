import json
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from vocakin.learning.analysis import (
    AnalysisInput,
    AnalysisRejected,
    parse_analysis,
    render_prompt,
    worth_analyzing,
)
from vocakin.learning.progress import load_micro_skills
from vocakin.models import (
    AddMemory,
    DeleteMemory,
    MemoryRecord,
    PlacementGoal,
    ReviewGoal,
    ReviewItem,
    Session,
    SkillGoal,
    TranscriptLine,
    UpdateMemory,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
T = datetime(2026, 12, 5, 2, tzinfo=UTC)
CATALOG = load_micro_skills()
L2 = tuple(s for s in CATALOG.values() if s.level == "L2")
SCRIPT = [
    ("companion", "What did you do today?"),
    ("child", "Yesterday I go to the park with Amy."),
    ("companion", "Oh, you went to the park! What happened?"),
    ("child", "I went to the park and I saw a big dog."),
    ("companion", "Wow. Was it scary?"),
    ("child", "A little. What is your favourite animal?"),
]
LINES = tuple(TranscriptLine(i, 7, sp, tx, T) for i, (sp, tx) in enumerate(SCRIPT, 1))
REVIEW = ReviewItem("went to", "went to", "L2-04", date(2026, 12, 1), date(2026, 12, 3), 0, None)
MEMS = (("m1", MemoryRecord("mem-a", "Has a school show on Friday.", "upcoming", T)),
        ("m2", MemoryRecord("mem-b", "Likes dogs.", "interest", T)))


def make_input(goal=SkillGoal("L2-04")) -> AnalysisInput:
    return AnalysisInput("Mia", "L2", goal, L2, (("r1", REVIEW),), MEMS, LINES)


def wire(**overrides) -> str:
    base = {
        "goal_outcome": None, "skill_evidence": [], "review_checks": [], "new_reviews": [], "drop_reviews": [],
        "fun_card": None, "highlight": None, "tomorrow_hook": None, "hook_zh": None, "child_questions": [], "placement": None,
        "memory": {"add": [], "update": [], "delete": []}, "call_name": None, "long_sentence": None,
        "own_question": None,
    }
    return json.dumps({**base, **overrides})


def parse(raw: str, goal=SkillGoal("L2-04")):
    session = Session(7, 3, T, T, 40_000, 3, goal)
    return parse_analysis(raw, make_input(goal), session, SHANGHAI)


def test_valid_evidence_is_kept_and_goal_outcome_merges_into_evidence():
    r = parse(wire(
        goal_outcome={"state": "prompted", "line": 4, "quote": "I went to the park"},
        skill_evidence=[{"skill_id": "L2-07", "state": "independent", "line": 4, "quote": "I saw a big dog"},
                        {"skill_id": "L2-04", "state": "modelled", "line": 4, "quote": "i went to the PARK"}],
    )).report
    assert r.goal_outcome == "prompted"
    assert dict((e.skill_id, e.state) for e in r.evidence) == {"L2-07": "independent", "L2-04": "prompted"}
    assert r.day == date(2026, 12, 5) and r.metrics.turns == 3 and r.metrics.speaking_ms == 40_000


@pytest.mark.parametrize("item", [
    {"skill_id": "L2-07", "state": "independent", "line": 3, "quote": "you went to the park"},  # 伙伴的行
    {"skill_id": "L2-07", "state": "independent", "line": 99, "quote": "big dog"},  # 不存在的行号
    {"skill_id": "L2-07", "state": "independent", "line": 4, "quote": "a huge purple dragon"},  # 编造的引文
    {"skill_id": "L9-99", "state": "independent", "line": 4, "quote": "big dog"},  # 不在清单里的技能
    {"skill_id": "L3-01", "state": "independent", "line": 4, "quote": "big dog"},  # 别的等级的技能
])
def test_forged_evidence_is_dropped(item):
    assert parse(wire(skill_evidence=[item])).report.evidence == ()


def test_forged_refs_are_dropped():
    r = parse(wire(
        review_checks=[{"ref": "r7", "state": "independent", "line": 4, "quote": "went to"},
                       {"ref": "r1", "state": "independent", "line": 4, "quote": "I went to the park"}],
        drop_reviews=[{"ref": "r9"}],
        memory={"add": [{"text": "Saw a big dog.", "kind": "other"}],
                "update": [{"ref": "m9", "text": "x"}, {"ref": "m2", "text": "Loves big dogs."}],
                "delete": [{"ref": "m5"}, {"ref": "m1"}]},
    ))
    assert [(c.review_key, c.state) for c in r.report.review_checks] == [("went to", "independent")]
    assert r.report.dropped_reviews == ()
    assert r.memory_ops == (DeleteMemory("mem-a"), UpdateMemory("mem-b", "Loves big dogs."),
                            AddMemory("Saw a big dog.", "other"))


def test_delete_wins_over_update_of_the_same_memory():
    r = parse(wire(memory={"add": [], "update": [{"ref": "m1", "text": "Show is on Monday."}],
                           "delete": [{"ref": "m1"}]}))
    assert r.memory_ops == (DeleteMemory("mem-a"),)


def test_goal_outcome_with_fake_quote_is_unknown_not_evidence():
    r = parse(wire(goal_outcome={"state": "independent", "line": 2, "quote": "I goed swimming"})).report
    assert r.goal_outcome is None and r.evidence == ()
    r = parse(wire(goal_outcome={"state": "no_opportunity", "line": None, "quote": None})).report
    assert r.goal_outcome == "no_opportunity"


def test_review_goal_outcome_becomes_review_check():
    goal = ReviewGoal("went to", "went to", "L2-04")
    r = parse(wire(goal_outcome={"state": "independent", "line": 4, "quote": "I went to the park"}), goal).report
    assert [(c.review_key, c.state) for c in r.review_checks] == [("went to", "independent")]
    assert r.evidence == ()


def test_new_reviews_need_child_line_and_short_reusable_expression():
    r = parse(wire(new_reviews=[
        {"expression": "Went to.", "skill_id": "L2-04", "child_line": 2},
        {"expression": "went to", "skill_id": "L2-04", "child_line": 4},  # 同一个 key
        {"expression": "a", "skill_id": None, "child_line": 1},  # 伙伴的行
        {"expression": "one two three four five six seven eight nine", "skill_id": None, "child_line": 2},
        {"expression": "saw", "skill_id": "L7-01", "child_line": 2},  # 编造的技能
    ])).report
    assert [(n.review_key, n.expression) for n in r.new_reviews] == [("went to", "Went to.")]


def test_highlight_questions_and_placement_are_checked():
    r = parse(wire(
        highlight={"line": 4, "quote": "I saw a big dog"},
        child_questions=[{"line": 6, "quote": "What is your favourite animal?"},
                         {"line": 5, "quote": "Was it scary?"}],
        placement={"level": "L2", "reason": "simple past"},
    )).report
    assert r.highlight == "I saw a big dog" and r.metrics.questions == 1 and r.placement is None
    placed = parse(wire(placement={"level": "L3", "reason": "tells a story"}), PlacementGoal()).report
    assert placed.placement == "L3"


def test_structure_errors_reject_the_whole_report():
    with pytest.raises(AnalysisRejected):
        parse("{not json")
    with pytest.raises(AnalysisRejected):
        parse(json.dumps({"skill_evidence": []}))
    with pytest.raises(AnalysisRejected):
        parse(wire(placement={"level": "L5", "reason": "x"}))


def test_render_prompt_numbers_lines_and_refs():
    _, user = render_prompt(make_input(), "2026-12-05")
    assert "#2 child: Yesterday I go to the park with Amy." in user
    assert '- r1: "went to"' in user and "- m2: Likes dogs." in user and "- L2-04:" in user


def test_worth_analyzing_needs_two_child_lines():
    assert worth_analyzing(LINES)
    assert not worth_analyzing(LINES[:2])


def test_adding_a_memory_that_already_exists_is_skipped():
    r = parse(wire(memory={"add": [{"text": "has a school show on Friday", "kind": "upcoming"},
                                   {"text": "Likes cats.", "kind": "interest"},
                                   {"text": "likes cats", "kind": "interest"}],
                           "update": [], "delete": []}))
    assert r.memory_ops == (AddMemory("Likes cats.", "interest"),)


def test_a_memory_deleted_in_the_same_reply_can_still_be_added():
    r = parse(wire(memory={"add": [{"text": "Has a school show on Friday.", "kind": "upcoming"}],
                           "update": [], "delete": [{"ref": "m1"}]}))
    assert r.memory_ops == (DeleteMemory("mem-a"), AddMemory("Has a school show on Friday.", "upcoming"))
