"""伙伴可选的音色表。加减音色只改 data/voices.json，家长页的下拉和服务端校验都读这里。"""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .config import VOICES_PATH
from .models import PROVIDERS, Persona, Provider


@dataclass(frozen=True)
class VoiceOption:
    id: str
    label: str  # 给家长看的中文简短描述


def load_voices(path: Path = VOICES_PATH) -> dict[Provider, tuple[VoiceOption, ...]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if set(raw) != set(PROVIDERS):
        raise ValueError(f"音色表要正好覆盖这些线路：{PROVIDERS}")
    return {p: tuple(VoiceOption(id=v["id"], label=v["label"]) for v in raw[p]) for p in PROVIDERS}


@cache
def voice_options() -> dict[Provider, tuple[VoiceOption, ...]]:
    return load_voices()


def is_voice(provider: Provider, voice: str) -> bool:
    return any(v.id == voice for v in voice_options()[provider])


def default_voice(persona: Persona, provider: Provider) -> str:
    return {"openai": persona.voice_openai, "gemini": persona.voice_gemini, "doubao": persona.voice_doubao,
            # Seed-Realtime 支持合成 2.0 的音色，和豆包级联共用一套
            "seed": persona.voice_doubao}[provider]


def voice_for(persona: Persona, provider: Provider, overrides: dict[str, str]) -> str:
    """家长选过就用家长选的。音色表删掉了家长选的那个，就回到伙伴默认。"""
    chosen = overrides.get(persona.id)
    return chosen if chosen and is_voice(provider, chosen) else default_voice(persona, provider)
