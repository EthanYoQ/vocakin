"""角色注册表。加角色只改 data/personas.json。"""

import json
from functools import cache
from pathlib import Path

from .config import PERSONAS_PATH
from .models import LEVELS, Persona


def load_personas(path: Path = PERSONAS_PATH) -> dict[str, Persona]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    personas: dict[str, Persona] = {}
    for item in raw:
        levels = tuple(item["suitable_levels"])
        if not set(levels) <= set(LEVELS):
            raise ValueError(f"角色 {item['id']} 的 suitable_levels 不合法：{levels}")
        personas[item["id"]] = Persona(**{**item, "suitable_levels": levels})
    return personas


@cache
def personas() -> dict[str, Persona]:
    return load_personas()
