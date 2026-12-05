"""今日话题卡：静态话题池加选卡规则。加卡只改 data/topics.json。"""

import json
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from functools import cache
from pathlib import Path

from .config import TOPICS_PATH
from .models import LEVELS, TITLE_ZH_MAX, Child, SessionBrief, TopicCard, TopicKind
from .personas import personas

DAILY_CARDS = 3
HOOK_ID = "hook"
MEET_ID = "meet"


@dataclass(frozen=True)
class TopicPool:
    meet: TopicCard  # 和这位伙伴第一次见面时唯一的一张
    hook: TopicCard  # 悬念卡的通用卡面，没有中文卡面的悬念（含旧数据）就用它
    persona: Mapping[str, tuple[TopicCard, ...]]
    general: tuple[TopicCard, ...]


def _card(item: dict, kind: TopicKind) -> TopicCard:
    card = TopicCard(id=item["id"], kind=kind, icon=item["icon"], title_zh=item["title_zh"],
                     title_en=item["title_en"], opener=item["opener"], levels=tuple(item["levels"]))
    if not card.levels or not set(card.levels) <= set(LEVELS):
        raise ValueError(f"话题 {card.id} 的 levels 不合法：{card.levels}")
    if not 0 < len(card.title_zh) <= TITLE_ZH_MAX:
        raise ValueError(f"话题 {card.id} 的中文卡面要在 {TITLE_ZH_MAX} 字以内")
    # 开场说明会被拼进一条 [...] 括号说明里，自带括号会把它提前截断
    if "[" in card.opener or "]" in card.opener or not card.icon or not card.title_en:
        raise ValueError(f"话题 {card.id} 缺字段或开场说明里带了方括号")
    return card


def load_topics(path: Path = TOPICS_PATH) -> TopicPool:
    raw = json.loads(path.read_text(encoding="utf-8"))
    known = personas()
    unknown = set(raw["persona"]) - set(known)
    if unknown:
        raise ValueError(f"话题池里有不存在的伙伴：{sorted(unknown)}")
    hook = raw["hook"]
    pool = TopicPool(
        meet=_card(raw["meet"], "persona"),
        hook=_card({**hook, "id": HOOK_ID, "opener": "-", "levels": list(LEVELS)}, "hook"),
        persona={pid: tuple(_card(c, "persona") for c in cards) for pid, cards in raw["persona"].items()},
        general=tuple(_card(c, "general") for c in raw["general"]),
    )
    ids = [pool.meet.id, HOOK_ID, *(c.id for cs in pool.persona.values() for c in cs), *(c.id for c in pool.general)]
    if len(ids) != len(set(ids)):
        raise ValueError("话题 id 有重复")
    return pool


@cache
def topics() -> TopicPool:
    return load_topics()


def hook_card(pool: TopicPool, hook: str, hook_zh: str | None) -> TopicCard:
    """悬念卡。没有中文卡面时整张都用通用卡面，英文悬念也不上卡：首页共用设备时旁人看得到。"""
    face = pool.hook
    return replace(face, title_zh=hook_zh or face.title_zh, title_en=hook if hook_zh else face.title_en,
                   opener=f'Ask your question from last time: "{hook}"')


def _rotate(cards: list[TopicCard], day: date, n: int, salt: str) -> list[TopicCard]:
    """按天轮换取 n 张：每天起点前进 n 格，相邻两天不重样；起点按孩子和伙伴错开。
    不用内置 hash()，它每个进程随机，服务重启后同一天的卡会变。"""
    if not cards:
        return []
    start = (day.toordinal() * n + zlib.crc32(salt.encode())) % len(cards)
    return [cards[(start + i) % len(cards)] for i in range(min(n, len(cards)))]


def todays_topics(child: Child, brief: SessionBrief, day: date, pool: TopicPool | None = None) -> list[TopicCard]:
    """今天的话题卡，按顺序：这位伙伴的悬念卡、伙伴邀请卡、通用卡，不足 3 张由通用池补。
    通用卡总是按 3 张轮换再截断，悬念卡出现或过期时其余几张不跟着全变。"""
    pool = pool or topics()
    if brief.first_meeting:
        return [pool.meet]
    persona_id = child.persona_id or ""
    salt = f"{child.id}:{persona_id}"
    fits = [c for c in pool.persona.get(persona_id, ()) if child.level in c.levels]
    general = [c for c in pool.general if child.level in c.levels]
    hook = [hook_card(pool, brief.hook, brief.hook_zh)] if brief.hook else []
    picked = hook + _rotate(fits, day, 1, salt) + _rotate(general, day, DAILY_CARDS, salt)
    return picked[:DAILY_CARDS]


def find_topic(child: Child, brief: SessionBrief, topic_id: str | None, pool: TopicPool | None = None) -> TopicCard | None:
    """把开聊请求里的卡 id 换成卡。只认话题池里属于当前伙伴或通用池的卡，不限今天那 3 张，
    这样零点前点开的卡零点后照样有效。认不出就返回 None，按随便聊处理。"""
    if not topic_id:
        return None
    pool = pool or topics()
    if topic_id == MEET_ID:
        return pool.meet if brief.first_meeting else None
    if topic_id == HOOK_ID:
        return hook_card(pool, brief.hook, brief.hook_zh) if brief.hook else None
    candidates = (*pool.persona.get(child.persona_id or "", ()), *pool.general)
    return next((c for c in candidates if c.id == topic_id), None)
