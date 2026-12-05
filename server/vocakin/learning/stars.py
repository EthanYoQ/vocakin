"""每日星星和好友等级的全部规则。纯函数，不碰库、不碰时钟。

星星只在会后结清时判定（docs/design-gamification.md 第 7 节）：开口星由代码从转写行数出来；
长句星、好奇星由会后分析摘出孩子的原句，再由这里核对，模型只负责找句子，不负责判定。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ..models import Friendship, Level, Star, TranscriptLine
from .progress import EN_WORD

SPEAK_ANSWERS = 5
LONG_WORDS = 6
LONG_WORDS_L1 = 4
# 好友等级门槛（累计点数），下标 0 是 Lv1
LEVEL_POINTS = (0, 3, 8, 15, 25, 40)
MAX_LEVEL = len(LEVEL_POINTS)


def english_words(text: str) -> list[str]:
    return [w.casefold() for w in EN_WORD.findall(text)]


def answers(lines: Sequence[TranscriptLine]) -> int:
    """回答次数：伙伴说完之后孩子的一段发言算一次，至少含 1 个英文词。
    转写会把一段话切成好几行，所以连续的孩子行合成一段；伙伴开口前孩子说的话不算回答。"""
    count, run, after_companion = 0, [], False

    def close() -> int:
        return int(after_companion and any(english_words(t) for t in run))

    for ln in lines:
        if ln.speaker == "child":
            run.append(ln.text)
            continue
        count += close()
        run, after_companion = [], True
    return count + close()


def english_turns(lines: Sequence[TranscriptLine]) -> int:
    return sum(1 for ln in lines if ln.speaker == "child" and english_words(ln.text))


def long_threshold(level: Level) -> int:
    return LONG_WORDS_L1 if level == "L1" else LONG_WORDS


def own_word_count(lines: Sequence[TranscriptLine], index: int, quote: str) -> int:
    """quote 出自 lines[index]（孩子行）。扣掉伙伴上一句里出现过的词后还剩几个英文词，
    照念伙伴给的半句就拿不到。伙伴上一句 = 这段孩子发言之前紧挨着的那几行伙伴转写。"""
    i = index - 1
    while i >= 0 and lines[i].speaker == "child":
        i -= 1
    heard: set[str] = set()
    while i >= 0 and lines[i].speaker == "companion":
        heard.update(english_words(lines[i].text))
        i -= 1
    return sum(1 for w in english_words(quote) if w not in heard)


_SENTENCE = re.compile(r"[^.!?。！？]+[.!?。！？]*")


def long_sentence(lines: Sequence[TranscriptLine], index: int, quote: str, level: Level) -> str | None:
    """引文里够长的那一句。模型有时把两三句短话一起摘出来，按句拆开逐句数，两句短话拼起来不算长句。"""
    for sentence in (m.group().strip() for m in _SENTENCE.finditer(quote)):
        if own_word_count(lines, index, sentence) >= long_threshold(level):
            return sentence
    return None


@dataclass(frozen=True)
class Earned:
    """一次会话能给出的星星；同一天已经拿过的种类由落库时的主键挡掉。"""

    answers_today: int  # 当天到这次会话为止的累计回答次数
    long_sentence: str | None
    own_question: str | None


def stars_for(earned: Earned, *, day: date, session_id: int, persona_id: str | None) -> tuple[Star, ...]:
    stars = []
    if earned.answers_today >= SPEAK_ANSWERS:
        stars.append(Star(day, "speak", persona_id, session_id, count=earned.answers_today))
    if earned.long_sentence:
        stars.append(Star(day, "long", persona_id, session_id, quote=earned.long_sentence))
    if earned.own_question:
        stars.append(Star(day, "curious", persona_id, session_id, quote=earned.own_question))
    return tuple(stars)


def friendship(persona_id: str, points: int) -> Friendship:
    level = sum(1 for p in LEVEL_POINTS if points >= p)
    return Friendship(persona_id=persona_id, points=points, level=level, floor=LEVEL_POINTS[level - 1],
                      next_at=LEVEL_POINTS[level] if level < MAX_LEVEL else None)
