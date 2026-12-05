"""伙伴系统指令渲染与按钮指令。"""

import re
from collections.abc import Mapping
from typing import Literal

from .config import COMPANION_PROMPT_PATH
from .models import Child, Goal, MicroSkill, Persona, PlacementGoal, ReviewGoal, SessionBrief, SkillGoal, SkillId

HelpKind = Literal["slower", "simpler", "start_for_me"]

HELP_MESSAGES: dict[HelpKind, str] = {
    "slower": "[Help button: slower]",
    "simpler": "[Help button: simpler]",
    "start_for_me": "[Help button: start for me]",
}
# 孩子很久没出声，前端要暂停会话前让伙伴说的最后一句。不提问，免得孩子回来时面对一个早就过期的问题
AWAY_MESSAGE = ("[The child has been quiet for a long time and may have stepped away. In one short, warm sentence, "
                "say something like \"I'll be here when you're back.\" Do not ask a question.]")
THINK_START_MESSAGE = "[Let me think]"
THINK_STOP_MESSAGE = "[The child is ready to talk again. Listen.]"
THINK_REPLY_MESSAGE = "[The child finished thinking. Reply to what they just said.]"
WRAP_UP_MESSAGE = (
    "[Time is almost up for today. In one or two sentences, warmly wrap up the chat, "
    "praise one thing the child said, and leave one small question about their own story for next time.]"
)
# 聊满一阵提议休息：只给建议，不说教，也不暗示继续聊会怎样，孩子说要接着聊就接着聊
REST_MESSAGE = ("[You two have been chatting for a while. In one or two gentle sentences, suggest a short break, "
                "like standing up to stretch or having some water, and say they can keep chatting if they like. "
                "Do not lecture and do not say what happens if they keep going. Then follow what the child picks.]")
# 昨天三颗星拿满后今天第一场的开场附加一句，加在开场说明的开头。小故事开场例外：
# 实测"照原文讲"会盖过开头这句，模型直接跳过，所以小故事模板里单独留了一步（STORY_PRAISE）
STARS_YESTERDAY = ('The child earned all three stars yesterday. Your first words must be a hi plus one short line '
                   'like "You got all three stars yesterday!" Do not skip it. After that, follow the rest: ')
OPENING_MESSAGE = "[The child just joined. Greet them by name in one short sentence and ask one easy question.]"
OPENING_WITH_MEMORIES = ("[The child just joined. Greet them by name in a few words and ask one short question "
                         "about something you remember from last time.]")
OPENING_PLACEMENT = ("[The child just joined. This is your first chat. Greet them by name and say your name in one "
                     "short sentence, then ask one very easy question.]")
OPENING_RESUME = "[The connection is back. Do not greet again. In one short sentence, pick up where you left off.]"
OPENING_ASK_NAME = ("[The child just joined. Greet them{intro}, then ask in one short sentence if you can call them "
                    "{nickname} or if they like another name.]")
OPENING_TOPIC = ("[The child just joined and tapped today's topic card. Greet them by name in a few words, then start "
                 "the topic. {opener}]")
# 小故事是我们写死的一句引子加一个问题，要照原文说，不能被后面的"问二选一"说明改写
OPENING_STORY = ('[The child just joined. Say hi with just their name, {praise}then tell them this little story '
                 'about yourself, word for word: "{story}" Then wait for their answer.]')
OPENING_STORY_TOPIC = ("[The child just joined and tapped today's topic card. Say hi with just their name, {praise}"
                       'then tell them this little story about yourself, word for word: "{story}" After the child '
                       'answers and you reply, move on to the topic. {opener}]')
STORY_PRAISE = 'then say "You got all three stars yesterday!", '

TOPIC_LINE = ("Today's topic, picked by the child: \"{title}\". {opener} If the child wants to talk about "
              "something else, follow the child.")
PLACEMENT_LEVEL = "not known yet (start very simple)"

NO_MEMORIES = "This is a fresh chat. You do not remember anything about the child yet."
MEMORIES_HEADER = "Things you remember about the child:"
HEARD_HEADER = ("You have never chatted with the child before, but your friends told you a few things about them. "
                "Do not pretend you chatted before:")
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def _render(template: str, values: dict[str, str]) -> str:
    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise KeyError(f"模板变量 {name} 没有提供值")
        return values[name]

    return _PLACEHOLDER.sub(sub, template)


def goal_directive(goal: Goal, catalog: Mapping[SkillId, MicroSkill]) -> str:
    """今天的微目标渲染成伙伴能照做的话。微目标只影响伙伴怎么提问，不打断孩子想聊的话题。"""
    match goal:
        case PlacementGoal():
            return ("This is your first chat with the child. Chat like a new friend. Start with very easy questions "
                    "(yes or no, this or that). If the child answers easily, ask a little harder ones: what happened, "
                    "why, how it ended. Never say this is a test or a level check.")
        case ReviewGoal(expression=expression):
            return (f'A few days ago the child learned to say "{expression}". Give them a natural chance to use it '
                    "again in a new topic. Do not say it first. If they use it, just keep chatting.")
        case SkillGoal(skill_id):
            skill = catalog[skill_id]
            return (f'help the child say things like "{skill.example}". How: {skill.opportunity_en} '
                    "Weave it into whatever the child wants to talk about. Never turn it into a drill and never "
                    "mention the goal.")


EASY_QUESTION = (' Make your question a this-or-that question with two choices, like "Cats or dogs?", '
                 "so one word is enough to answer.]")
CONCRETE_QUESTION = " Make your question concrete and easy to answer. Ask open questions only after the child answers.]"
_EASY_LEVELS = frozenset({"L1", "L2"})


def opening_message(brief: SessionBrief, child: Child) -> str:
    """开场说明。新手阶段孩子最容易在开场愣住：L1、L2 和定级前一律先问二选一，一个词就能答。"""
    message = _opening(brief, child)
    if not (brief.resume or tells_story(brief, child)):
        easy = brief.placement or brief.first_meeting or child.level in _EASY_LEVELS
        message = message.removesuffix("]") + (EASY_QUESTION if easy else CONCRETE_QUESTION)
    if brief.stars_yesterday and not (brief.resume or tells_story(brief, child)):
        message = "[" + STARS_YESTERDAY + message.removeprefix("[")
    return message


def tells_story(brief: SessionBrief, child: Child) -> bool:
    """开场优先级：断线续聊 > 还没称呼 > 新解锁的小故事 > 孩子点的话题卡 > 原有逻辑。
    昨天三颗星的那句是附加在前面的一小句，除了断线续聊，哪种开场都带。"""
    return brief.story is not None and not brief.resume and child.call_name is not None


def _opening(brief: SessionBrief, child: Child) -> str:
    if brief.resume:
        return OPENING_RESUME
    if child.call_name is None:
        intro = " and say your name" if brief.first_meeting else ""
        return OPENING_ASK_NAME.format(intro=intro, nickname=child.nickname)
    praise = STORY_PRAISE if brief.stars_yesterday else ""
    if brief.story and brief.topic:
        return OPENING_STORY_TOPIC.format(story=brief.story.en, opener=brief.topic.opener, praise=praise)
    if brief.story:
        return OPENING_STORY.format(story=brief.story.en, praise=praise)
    if brief.topic:
        return OPENING_TOPIC.format(opener=brief.topic.opener)
    if brief.first_meeting:
        return OPENING_PLACEMENT
    if brief.hook:
        return (f"[The child just joined. Greet them by name in a few words, then ask your question from last time: "
                f'"{brief.hook}"]')
    if brief.placement:
        return OPENING_PLACEMENT
    return OPENING_WITH_MEMORIES if brief.memories else OPENING_MESSAGE


def _continuation(brief: SessionBrief) -> str:
    if not brief.resume:
        return ""
    lines = "\n".join(f"{'Child' if speaker == 'child' else 'You'}: {text}" for speaker, text in brief.resume)
    return ("You were chatting with the child a moment ago and the connection dropped. The last lines were:\n"
            f"{lines}\nContinue from there. Do not greet again.")


def build_instructions(
    child: Child, persona: Persona, brief: SessionBrief, catalog: Mapping[SkillId, MicroSkill],
    template: str | None = None,
) -> str:
    """把孩子档案、角色、记忆、悬念、微目标填进伙伴指令模板。
    称呼用孩子自己说的名字，没说过就用家长填的昵称；两者都不是档案里的真名字段。"""
    if template is None:
        template = COMPANION_PROMPT_PATH.read_text(encoding="utf-8")
    header = HEARD_HEADER if brief.first_meeting else MEMORIES_HEADER
    memory_text = (
        header + "\n" + "\n".join(f"- {m}" for m in brief.memories)
        if brief.memories
        else NO_MEMORIES
    )
    if brief.hook:
        memory_text += f"\nYour question from last time: {brief.hook}"
    return _render(
        template,
        {
            "companion_name": child.persona_name or persona.default_name,
            "persona_prompt": persona.persona_prompt,
            "child_name": child.name_for_companion,
            "child_grade": child.grade,
            "child_level": PLACEMENT_LEVEL if brief.placement else child.level,
            "memories": memory_text,
            "continuation": _continuation(brief),
            "goal": goal_directive(brief.goal, catalog),
            "topic": TOPIC_LINE.format(title=brief.topic.title_en, opener=brief.topic.opener) if brief.topic else "",
        },
    )
