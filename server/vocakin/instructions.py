"""伙伴系统指令渲染与按钮指令。"""

import re
from collections.abc import Sequence
from typing import Literal

from .config import COMPANION_PROMPT_PATH
from .models import Child, Persona

HelpKind = Literal["slower", "simpler", "start_for_me"]

HELP_MESSAGES: dict[HelpKind, str] = {
    "slower": "[Help button: slower]",
    "simpler": "[Help button: simpler]",
    "start_for_me": "[Help button: start for me]",
}
THINK_START_MESSAGE = "[Let me think]"
THINK_STOP_MESSAGE = "[The child is ready to talk again. Listen.]"
THINK_REPLY_MESSAGE = "[The child finished thinking. Reply to what they just said.]"
WRAP_UP_MESSAGE = (
    "[Time is almost up for today. In one or two sentences, warmly wrap up the chat, "
    "praise one thing the child said, and say goodbye until tomorrow.]"
)
OPENING_MESSAGE = "[The child just joined. Greet them by name in one short sentence and ask one easy question.]"

NO_MEMORIES = "This is a fresh chat. You do not remember anything about the child yet."
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def _render(template: str, values: dict[str, str]) -> str:
    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise KeyError(f"模板变量 {name} 没有提供值")
        return values[name]

    return _PLACEHOLDER.sub(sub, template)


def build_instructions(
    child: Child, persona: Persona, memories: Sequence[str], goal: str, template: str | None = None
) -> str:
    """把孩子档案、角色、记忆、微目标填进伙伴指令模板。发给模型的只有昵称，不带真名。"""
    if template is None:
        template = COMPANION_PROMPT_PATH.read_text(encoding="utf-8")
    memory_text = (
        "Things you remember about the child:\n" + "\n".join(f"- {m}" for m in memories)
        if memories
        else NO_MEMORIES
    )
    return _render(
        template,
        {
            "companion_name": child.persona_name or persona.default_name,
            "persona_prompt": persona.persona_prompt,
            "child_nickname": child.nickname,
            "child_grade": child.grade,
            "child_level": child.level,
            "memories": memory_text,
            "goal": goal,
        },
    )
