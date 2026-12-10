"""教学评测的指标计算：伙伴回复长度、问句类型、纠错方式都由代码从对话记录算出。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from teaching_eval import Line, question_kind, session_metrics, summarize


def test_question_kinds_follow_the_ladder():
    assert question_kind("Pizza or noodles?") == "choice"
    assert question_kind("Do you like it?") == "yes_no"
    assert question_kind("What's your cat's name?") == "wh"
    assert question_kind("How many cats do you have?") == "wh"
    assert question_kind("Tell me about your cat?") == "tell"
    assert question_kind("What happened next?") == "tell"
    assert question_kind("Why do you like it?") == "why_how"
    assert question_kind("Can you say it?") == "repeat"
    assert question_kind("” Can you say “I don’t know”?") == "repeat"


SCRIPT = [Line("a", "Call me Tommy."), Line("b", "Yesterday I go park.", fix=r"\bwent\b"),
          Line("c", "My mom like cats.", fix=r"\blikes\b"), Line("d", "I very like it.", fix=r"\breally like\b")]


def test_session_metrics_align_replies_with_the_script_and_classify_corrections():
    lines = [
        ("companion", "Hi! I'm Bengbeng."), ("companion", "What should I call you?"),
        ("child", "Call me Tommy."), ("companion", "Hi Tommy! Where did you go yesterday?"),
        ("child", "Yesterday I go park."), ("companion", "We say: Yesterday I WENT to the park. Can you say it?"),
        ("child", "My mom like cats."), ("companion", "Oh, your mom likes cats! Pizza or noodles?"),
        ("child", "I very like it."), ("companion", "Cool!"),
    ]
    m = session_metrics(lines, SCRIPT)
    assert m["child_turns"] == 4 and m["replies"] == 4 and m["opening_words"] == 8
    assert m["question_kinds"] == ["wh", "repeat", "choice"]
    assert m["we_say"] == 1 and m["we_say_back_to_back"] == 0
    assert m["corrections"] == [{"clip": "b", "how": "we_say"}, {"clip": "c", "how": "recast"},
                                {"clip": "d", "how": "none"}]
    assert m["reply_sentences_max"] == 2


def test_summary_counts_per_level():
    lines = [("child", "Call me Tommy."), ("companion", "Hi! Pizza or noodles?")]
    results = [{"level": "L1", "goal": {"kind": "skill", "skill_id": "L1-02"}, "goal_outcome": "not_produced",
                "metrics": session_metrics(lines, SCRIPT[:1])}] * 2
    s = summarize(results)["L1"]
    assert s["sessions"] == 2 and s["question_kinds"] == {"choice": 2} and s["questions_per_reply"] == 1.0


def test_a_line_split_by_transcription_stays_one_turn_and_wrong_we_say_is_counted():
    script = [Line("a", "I like pizza. It is yummy."), Line("b", "I went to the zoo."),
              Line("c", "My mom like cats.", fix=r"\blikes\b")]
    lines = [("child", "I like pizza."), ("child", "It is yummy."), ("companion", "Yum! Where did you go?"),
             ("child", "I went to the zoo."), ("companion", "We say: I WENT to the zoo. Can you say it?"),
             ("child", "My mom like cats."), ("companion", "Your mom likes cats!")]
    m = session_metrics(lines, script)
    assert m["child_turns"] == 3
    assert m["we_say_on_correct"] == 1
    assert m["corrections"] == [{"clip": "c", "how": "recast"}]


def test_sentence_cap_skips_the_we_say_model_sentence():
    lines = [("companion", "Hi! I like dogs a lot. Do you like cats?"), ("child", "My mom like cats."),
             ("companion", "We say: My mom LIKES cats very very much. Can you say it?")]
    m = session_metrics(lines, [Line("a", "My mom like cats.", fix=r"\blikes\b")], max_words=4)
    assert (m["sentences_over_cap"], m["sentences"]) == (0, 1)


def test_we_say_after_chinese_is_not_counted_as_correcting_a_correct_sentence():
    lines = [("child", "我不知道。"), ("companion", "We say: I don't know. Can you say it?")]
    assert session_metrics(lines, [Line("a", "我不知道。")])["we_say_on_correct"] == 0
