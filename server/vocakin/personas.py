"""角色注册表。加角色只改 data/personas.json。"""

import json
import re
from functools import cache
from pathlib import Path

from .config import PERSONAS_PATH
from .models import LEVELS, PROVIDERS, CompanionStory, Persona
from .voices import default_voice, is_voice

STORY_LEVELS = (2, 3, 4, 5, 6)
# 小故事家长都能看到，不能和孩子之间有"只有我们知道"的秘密（docs/design-gamification.md 第 2 节）
_STORY_BANNED = re.compile(r"secret|only you|just between|秘密|只告诉你|别告诉", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")


def _story(persona_id: str, item: dict) -> CompanionStory:
    story = CompanionStory(level=item["level"], en=item["en"].strip(), zh=item["zh"].strip())
    # 引子会原样拼进开场说明的 "[... \"引子\"]" 里，带方括号或双引号会把说明提前截断
    if not story.en or not story.zh or any(c in story.en for c in '[]"'):
        raise ValueError(f"角色 {persona_id} 的 Lv{story.level} 小故事缺字段或带了方括号、双引号")
    if _STORY_BANNED.search(story.en) or _STORY_BANNED.search(story.zh):
        raise ValueError(f"角色 {persona_id} 的 Lv{story.level} 小故事用了秘密一类的说法")
    if len(_SENTENCE_END.findall(story.en)) > 2:
        raise ValueError(f"角色 {persona_id} 的 Lv{story.level} 小故事超过两句")
    return story


def load_personas(path: Path = PERSONAS_PATH) -> dict[str, Persona]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    personas: dict[str, Persona] = {}
    for item in raw:
        levels = tuple(item["suitable_levels"])
        if not set(levels) <= set(LEVELS):
            raise ValueError(f"角色 {item['id']} 的 suitable_levels 不合法：{levels}")
        stories = tuple(sorted((_story(item["id"], s) for s in item["stories"]), key=lambda s: s.level))
        if tuple(s.level for s in stories) != STORY_LEVELS:
            raise ValueError(f"角色 {item['id']} 要有 Lv2 到 Lv6 各一个小故事")
        persona = Persona(**{**item, "suitable_levels": levels, "stories": stories})
        for provider in PROVIDERS:
            if not is_voice(provider, default_voice(persona, provider)):
                raise ValueError(f"角色 {persona.id} 的 {provider} 默认音色不在 data/voices.json 里")
        personas[persona.id] = persona
    return personas


@cache
def personas() -> dict[str, Persona]:
    return load_personas()
