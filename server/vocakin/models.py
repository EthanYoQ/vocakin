"""业务数据类型。所有模块只认这里的类型，数据库行和接口请求在边界处转换成它们。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

Provider = Literal["openai", "gemini"]
TurnMode = Literal["natural", "push_to_talk"]
Level = Literal["L1", "L2", "L3", "L4", "L5", "L6"]
Speaker = Literal["child", "companion"]
Role = Literal["parent", "child"]

PROVIDERS: tuple[Provider, ...] = get_args(Provider)
TURN_MODES: tuple[TurnMode, ...] = get_args(TurnMode)
LEVELS: tuple[Level, ...] = get_args(Level)


@dataclass(frozen=True)
class Parent:
    id: int
    username: str
    password_hash: str


@dataclass(frozen=True)
class Child:
    id: int
    nickname: str
    grade: str
    username: str
    password_hash: str
    level: Level
    persona_id: str | None
    persona_name: str | None
    provider: Provider
    api_key_encrypted: bytes | None
    daily_minutes_limit: int
    turn_mode: TurnMode


@dataclass(frozen=True)
class Session:
    id: int
    child_id: int
    started_at: datetime
    ended_at: datetime | None
    child_speaking_ms: int


@dataclass(frozen=True)
class TranscriptLine:
    id: int
    session_id: int
    speaker: Speaker
    text: str
    at: datetime


@dataclass(frozen=True)
class Persona:
    id: str
    default_name: str
    intro_line: str
    persona_prompt: str
    voice_openai: str
    voice_gemini: str
    suitable_levels: tuple[Level, ...]
    avatar_set: dict[str, str]
