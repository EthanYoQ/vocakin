"""文字评测里会接话的模拟孩子，和"今天的小目标"有没有落到对话里的判定。全是纯函数，测试直接导入。

孩子由另一个文本模型扮演，只看到等级人设和对调了角色的对话，看不到伙伴指令、当天目标和句型。
每一轮孩子处在哪种状态（正常、卡住、说中文、犯一个语法错）由代码按 (等级, 场次, 轮次) 掷骰子决定，
新旧指令两组遇到的是同一串骰子。卡住和收尾那句是固定台词，不经模型。
"""

import random
import re
from dataclasses import dataclass

from teaching_eval import (
    _CJK,
    question_kind,
    questions_in,
    replies_by_turn,
    sentences_in,
    session_metrics,
)

TURNS = 8  # 孩子说几轮，之后再说一句再见
BYE = "Okay, I have to go. Bye bye!"
STUCK = ("嗯……我不知道。", "Um... I don't know.", "嗯……", "Er...")
# 每级每轮的状态概率：卡住、说中文、犯一个语法错，其余是正常回答
STATE_ODDS = {
    "L1": {"stuck": 0.25, "chinese": 0.15, "error": 0.0},
    "L2": {"stuck": 0.15, "chinese": 0.05, "error": 0.3},
    "L3": {"stuck": 0.1, "chinese": 0.0, "error": 0.3},
}
INTERESTS = ("cats", "football", "Minecraft", "drawing", "noodles", "swimming", "Lego", "dinosaurs", "piano",
             "his grandma's dumplings", "badminton", "cartoons")
SPEAKS = {
    "L1": "You know very little English. Answer with one to four words. "
          "Often you just say a noun, like \"Pizza.\" or \"My dog.\"",
    "L2": "You know basic English. Answer with one short, simple sentence of four to eight words. "
          "Use only present and simple past tense.",
    "L3": "You know some English. Answer with one or two simple sentences, at most twenty words in all.",
}
STATE_NOTES = {
    "normal": "Answer the question naturally.",
    "error": "Answer the question, and make exactly one grammar mistake a Chinese child would make "
             "(like \"he go\", \"I very like\", \"yesterday I eat\").",
    "chinese": "This time you can't find the English words, so answer in Chinese only, in a few words.",
}


def child_states(level: str, run: int) -> list[str]:
    """这一场孩子每轮的状态，最后一轮之后固定说再见。"""
    odds = STATE_ODDS[level]
    states = []
    for turn in range(TURNS):
        roll = random.Random(f"{level}-{run}-{turn}").random()
        acc = 0.0
        state = "normal"
        for name, p in odds.items():
            acc += p
            if roll < acc:
                state = name
                break
        states.append(state)
    return states


def child_persona(level: str, run: int) -> str:
    likes = random.Random(f"likes-{level}-{run}").sample(INTERESTS, 2)
    return ("You are Tommy, a 10-year-old boy in Beijing, in grade 4, chatting with an English-speaking friend "
            f"on a call. You like {likes[0]} and {likes[1]}. {SPEAKS[level]} "
            "Answer only what you were asked, like a shy kid: do not ask questions back unless you are asked to, "
            "and do not add extra details. Output only what you say, no actions or notes.")


def stuck_line(level: str, run: int, turn: int) -> str:
    return random.Random(f"stuck-{level}-{run}-{turn}").choice(STUCK)


def child_view(persona: str, state: str, transcript: list[str]) -> list[dict]:
    """孩子模型的消息：伙伴的话当 user，孩子自己说过的当 assistant，本轮状态写在系统提示末尾。"""
    messages = [{"role": "system", "content": f"{persona}\n\nThis turn: {STATE_NOTES[state]}"}]
    for line in transcript:
        speaker, text = line.split(": ", 1)
        messages.append({"role": "user" if speaker == "companion" else "assistant", "content": text})
    return messages


@dataclass(frozen=True)
class GoalSigns:
    """一个技能在对话里看得见的痕迹（正则，不分大小写）。
    offer：伙伴的问句给了孩子用这个句型的机会，命中 not_offer 的不算；model：伙伴自己的陈述句用了这个句型；
    use：孩子用了。"""
    offer: str
    model: str
    use: str
    not_offer: str = r"(?!)"


# 模拟评测挑句型显眼、问法清楚的技能，代码才判得准
SIM_GOALS = {"L1": "L1-04", "L2": "L2-08", "L3": "L3-04"}
SIGNS = {
    "L1-04": GoalSigns(offer=r"\byou (really )?(like|love)\b|\bfavou?rite\b",
                       model=r"\bI (really )?(like|love|don'?t like)\b",
                       use=r"\bI (really |very )?(don'?t |do not )?(like|love)\b"),
    "L2-08": GoalSigns(offer=r"\b(going to|gonna|will you|plans?|tomorrow|tonight|this weekend|next (week|weekend))\b",
                       not_offer=r"\b(did|was|were)\b",
                       model=r"\bI(?:'m| am) going to\b",
                       use=r"\b(going to|gonna)\b|\b(I|we)(?:'ll| will)\b"),
    "L3-04": GoalSigns(offer=r"\bwhich\b|\bbetter\b|\bthan\b|\bor\b.*\bmore\b|\bmore\b.*\bor\b",
                       model=r"\b\w+er than\b|\bmore \w+ than\b|\bbetter than\b|\bworse than\b",
                       use=r"\b\w+er than\b|\bmore \w+ than\b|\b(is|are|was) (better|worse)\b"),
}
_STARTER = re.compile(r"(\.\.\.|…|_{2,})\s*\??$")  # 只给句头让孩子接："This weekend I'm going to..."


def sim_metrics(transcript: list[str], states: list[str], skill_id: str, max_words: int) -> dict:
    """在通用指标上加目标相关的计数。伙伴一侧的计数是主指标，孩子用没用是次要的（取决于模拟孩子的脾气）。"""
    lines = [tuple(t.split(": ", 1)) for t in transcript]
    base = session_metrics(lines, [], max_words)
    signs = SIGNS[skill_id]
    opening, turns = replies_by_turn(lines)
    # 孩子说再见之后那句是告别（"Tell me about ... next time"），不算机会也不算示范
    companion = [*opening, *(r for c, r in turns if c != BYE)]
    questions = [q for r in companion for q in questions_in(r)]
    statements = [s for r in companion for s in sentences_in(r)
                  if not s.rstrip().endswith("?") and not re.search(r"\bwe say\b", s, re.IGNORECASE)
                  and not _STARTER.search(s.strip())]
    child_turns = [c for c, _ in turns]
    stuck = [i for i, s in enumerate(states) if s == "stuck" and i < len(turns)]
    answered = [len(c.split()) for c, s in zip(child_turns, states, strict=False) if s in ("normal", "error")]
    return {
        **base,
        "offers": sum(bool(re.search(signs.offer, q, re.IGNORECASE))
                      and not re.search(signs.not_offer, q, re.IGNORECASE) for q in questions),
        "modeled": sum(bool(re.search(signs.model, s, re.IGNORECASE)) for s in statements),
        "starters": sum(bool(_STARTER.search(s.strip())) for r in companion for s in sentences_in(r)),
        "stuck": len(stuck),
        "choice_after_stuck": sum(any(question_kind(q) == "choice" for q in questions_in(turns[i][1]))
                                  for i in stuck),
        "child_uses": sum(bool(re.search(signs.use, c, re.IGNORECASE)) and not _CJK.search(c)
                          for c in child_turns),
        "child_words_per_turn": round(sum(answered) / len(answered), 1) if answered else None,
    }


_LEAK = re.compile(r"\[|\bcoach\b|\bnote\b|\bhint\b|\bplan for today\b|\btoday's (plan|goal)\b", re.IGNORECASE)
_DRILL = re.compile(r"\b(say this|try:|your turn|can you say|say it|repeat after me)\b", re.IGNORECASE)


def reply_after(transcript: list[str], child_turn: int) -> str:
    """孩子第 child_turn 句（从 1 数）之后伙伴的那条回复。"""
    seen = 0
    for i, line in enumerate(transcript):
        if line.startswith("child: "):
            seen += 1
            if seen == child_turn:
                return next((t.split(": ", 1)[1] for t in transcript[i + 1:] if t.startswith("companion: ")), "")
    return ""


def hint_metrics(transcript: list[str], hints: list[dict], skill_id: str, max_words: int) -> dict:
    """逐轮提示照做了没有：示范提示后那条回复的陈述句用了句型；句头提示后那条回复以 ... 收尾。
    另数全场的泄漏（把提示念出来）和跟读式说法（"Say this" "Your turn"）。"""
    signs = SIGNS[skill_id]
    done = {"model": 0, "starter": 0}
    given = {"model": 0, "starter": 0}
    hinted_words = []
    for h in hints:
        reply = reply_after(transcript, h["turn"])
        given[h["kind"]] += 1
        hinted_words.append(len(reply.split()))
        sentences = [s for s in sentences_in(reply) if not re.search(r"\bwe say\b", s, re.IGNORECASE)]
        if h["kind"] == "model":
            done["model"] += any(re.search(signs.model, s, re.IGNORECASE) and not s.rstrip().endswith("?")
                                 for s in sentences)
        else:
            done["starter"] += bool(re.search(r"(\.\.\.|…)[\s\"”']*$", reply.strip()))
    replies = [t.split(": ", 1)[1] for t in transcript if t.startswith("companion: ")]
    return {
        "hints_given": given, "hints_done": done, "hinted_words": hinted_words,
        "leaks": sum(bool(_LEAK.search(r)) for r in replies),
        "drills": sum(bool(_DRILL.search(r)) for r in replies),
    }
