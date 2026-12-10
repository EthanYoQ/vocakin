"""逐轮提示的时机：先聊两句再提示，孩子卡住、说中文、在跟读或已经用上句型时不打扰，不连着提示，每场有上限。"""

from vocakin.learning.coach import MAX_HINTS, next_hint
from vocakin.learning.progress import load_micro_skills

SKILLS = load_micro_skills()
PLANS = SKILLS["L2-08"]


def chat(*child_lines: str) -> list[tuple[str, str]]:
    out = [("companion", "Hi Tommy! What did you do today?")]
    for line in child_lines:
        out += [("child", line), ("companion", "Nice!")]
    return out[:-1]


def test_first_hint_models_the_pattern_then_later_hints_hand_over_its_start():
    first = next_hint(PLANS, chat("I played football.", "We won."), [])
    assert first and first.kind == "model" and "I'm going to ..." in first.text
    later = next_hint(PLANS, chat("I played football.", "We won.", "It was fun.", "My friend Tom."), [2])
    assert later and later.kind == "starter" and "This weekend I'm going to ..." in later.text


def test_no_hint_when_it_would_interrupt_the_child():
    assert next_hint(PLANS, chat("I played football."), []) is None  # 还没聊开
    assert next_hint(PLANS, chat("I played football.", "嗯……我不知道。"), []) is None
    assert next_hint(PLANS, chat("I played football.", "Um... I don't know."), []) is None
    assert next_hint(PLANS, chat("I played football.", "Okay, I have to go. Bye bye!"), []) is None
    following_a_correction = [("companion", "Hi!"), ("child", "I go park."),
                              ("companion", "We say: I went to the park. Can you say it?"),
                              ("child", "I went to the park.")]
    assert next_hint(PLANS, following_a_correction, []) is None


def test_no_hint_once_the_child_used_it_back_to_back_or_past_the_cap():
    assert next_hint(PLANS, chat("I'm going to swim.", "With my dad."), []) is None
    assert next_hint(PLANS, chat("I played.", "We won.", "It was fun."), [2]) is None
    assert next_hint(PLANS, chat(*["Fine."] * 9), list(range(2, 2 + 2 * MAX_HINTS, 2))) is None


def test_skills_without_pattern_data_get_no_hints():
    assert SKILLS["L2-03"].coach is None
    assert next_hint(SKILLS["L2-03"], chat("I played.", "We won."), []) is None
