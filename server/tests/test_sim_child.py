"""模拟孩子评测：骰子可复现、孩子看不到伙伴指令、目标相关的计数按句子判对。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from sim_child import BYE, TURNS, child_states, child_view, sim_metrics


def test_both_arms_face_the_same_dice():
    assert child_states("L1", 3) == child_states("L1", 3)
    assert len(child_states("L2", 1)) == TURNS
    runs = [s for run in range(1, 41) for s in child_states("L3", run)]
    assert "chinese" not in runs  # L3 的概率表里没有说中文
    assert {"normal", "stuck", "error"} <= set(runs)


def test_child_sees_companion_as_the_other_speaker_and_nothing_else():
    msgs = child_view("PERSONA", "normal", ["companion: Hi Tommy! Do you like cats?", "child: Yes."])
    assert msgs[0]["role"] == "system" and msgs[0]["content"].startswith("PERSONA")
    assert [m["role"] for m in msgs[1:]] == ["user", "assistant"]
    assert msgs[1]["content"] == "Hi Tommy! Do you like cats?"


def test_goal_counts_skip_corrections_and_the_goodbye():
    transcript = [
        "companion: Hi Tommy! What are you going to do this weekend?",
        "child: I go park.",
        "companion: We say: I'm going to go to the park. This weekend I'm going to bake a cake. Can you say it?",
        "child: 嗯……",
        "companion: Swim or read? This weekend I'm going to...",
        "child: I'm going to swim.",
        "companion: Cool! What did you do yesterday?",
        f"child: {BYE}",
        "companion: Bye! Tell me about your plans next time, okay?",
    ]
    m = sim_metrics(transcript, ["error", "stuck", "normal"], "L2-08", 8)
    assert m["offers"] == 1  # 问昨天的不算，告别那句不算
    assert m["modeled"] == 1  # "We say" 那句是纠错，不算示范
    assert m["starters"] == 1
    assert (m["stuck"], m["choice_after_stuck"]) == (1, 1)
    assert m["child_uses"] == 1
