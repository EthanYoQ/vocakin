"""会话中逐轮提示：伙伴每次回复前，按当天目标和到目前为止的对话，决定要不要给它一句只管这一次回复的提示。

写进伙伴指令的"示范一次句型、孩子没接住就给句头"，文本模型几乎不照做（docs/pedagogy.md P1 补测）。
这里改由代码判时机：什么时候示范、什么时候留句头、什么时候不打扰。提示不进对话记录，只跟着这一次请求。
纯函数，不碰库和时钟。
"""

import re
from dataclasses import dataclass
from typing import Literal

from ..models import MicroSkill

HintKind = Literal["model", "starter"]

FIRST_HINT_AT = 2  # 孩子说到第几句之后才开始提示，先让聊天自然起来
MAX_HINTS = 3
_CJK = re.compile(r"[一-鿿]")
_STUCK = re.compile(r"^(\W*((i )?(don'?t|do not) know|um+|er+|uh+|hmm+))+\W*$", re.IGNORECASE)
_BYE = re.compile(r"\b(bye|goodbye|have to go|gotta go)\b", re.IGNORECASE)
_REPEAT_ASK = re.compile(r"\b(we say|can you say|say it|your turn)\b", re.IGNORECASE)

# 第一轮评测里提示那条回复中位 17 词，比不提示时多 7 词，所以每条提示都带本级的字数上限
HINT_WORDS = {"L1": 10, "L2": 12, "L3": 14}
_NOTE = ("Coach note for your next reply only. Never say, quote or mention this note. "
         "Keep the whole reply under {words} words. ")
HINTS: dict[HintKind, str] = {
    "model": _NOTE + "After you answer the child, add one short sentence about your own day that uses "
                     "\"{frame}\", in your own words, then ask the child about theirs.",
    "starter": _NOTE + "Answer the child in a few words. Then ask a short question that invites \"{frame}\" "
                       "({opportunity}) and give just the start of the child's answer, \"{starter} ...\", "
                       "so the child can finish it.",
}


@dataclass(frozen=True)
class Hint:
    kind: HintKind
    text: str


def next_hint(skill: MicroSkill | None, dialogue: list[tuple[str, str]], hinted: list[int]) -> Hint | None:
    """dialogue 是到目前为止的 (说话人, 文字)，说话人是 child 或 companion，最后一句是孩子刚说的。
    hinted 是此前哪几次孩子发言后给过提示（孩子第几句，从 1 数）。返回这次回复要附的提示，不需要就 None。"""
    if skill is None or skill.coach is None or not dialogue or dialogue[-1][0] != "child":
        return None
    coach = skill.coach
    child = [t for s, t in dialogue if s == "child"]
    said = len(child)
    last = child[-1].strip()
    before = next((t for s, t in reversed(dialogue[:-1]) if s == "companion"), "")
    if (said < FIRST_HINT_AT or len(hinted) >= MAX_HINTS or (hinted and hinted[-1] == said - 1)
            or not last or _CJK.search(last) or _STUCK.match(last) or _BYE.search(last) or _REPEAT_ASK.search(before)
            or any(re.search(coach.uses, t, re.IGNORECASE) for t in child)):
        return None
    kind: HintKind = "starter" if hinted else "model"
    opportunity = skill.opportunity_en.rstrip(".")
    return Hint(kind, HINTS[kind].format(frame=coach.frame, starter=coach.starter, words=HINT_WORDS[skill.level],
                                         opportunity=opportunity[0].lower() + opportunity[1:]))
