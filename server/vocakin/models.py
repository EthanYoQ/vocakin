"""业务数据类型。所有模块只认这里的类型，数据库行和接口请求在边界处转换成它们。"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal, get_args

# doubao：豆包识别 + 文本模型 + 合成的级联原型，只在本机实测费用和体验，家长页不提供
# seed：豆包端到端实时语音 Seed-Realtime，和 doubao 一样用服务端环境变量里的 key；服务器配了 key 时家长页可选
Provider = Literal["openai", "gemini", "doubao", "seed"]
# OpenAI 线路的模型档位：standard 是 gpt-realtime-2.1，mini 是 gpt-realtime-2.1-mini（约省七成，纠错和安全应对弱一些）。
# 两档用同一个 key
RealtimeTier = Literal["standard", "mini"]
TurnMode = Literal["natural", "push_to_talk"]
Level = Literal["L1", "L2", "L3", "L4", "L5", "L6"]
Speaker = Literal["child", "companion"]
Role = Literal["parent", "child"]
# default：还没定级，下一次会话走定级闲聊；parent：家长设过；placement：定级闲聊给出的
LevelSource = Literal["default", "parent", "placement"]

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
    level_source: LevelSource = "default"
    call_name: str | None = None  # 孩子想让伙伴怎么叫自己；没说过就是 None，先用昵称
    # 深夜时段（孩子时区，"HH:MM"）。关掉时保留时间，家长再打开不用重填
    quiet_on: bool = True
    quiet_start: str = "00:00"
    quiet_end: str = "06:00"
    realtime_tier: RealtimeTier = "standard"
    api_key_provider: Provider | None = None  # 保存的 key 属于哪个厂商；切线路时用它判断要不要重填

    @property
    def name_for_companion(self) -> str:
        return self.call_name or self.nickname

    @property
    def quiet_hours(self) -> "QuietHours | None":
        if not self.quiet_on:
            return None
        return QuietHours(time.fromisoformat(self.quiet_start), time.fromisoformat(self.quiet_end))


@dataclass(frozen=True)
class QuietHours:
    """不能开聊的时段，start 到 end，end 早于 start 就是跨零点。"""

    start: time
    end: time


MAX_CALL_NAME = 32
MAX_CALL_NAME_WORDS = 3
# 字母（任何文字）开头，中间可以有空格、连字符、撇号、点：Tom、Mary Jane、O'Neil、小雨
_CALL_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ '’.\-])*")


def clean_call_name(raw: str | None) -> str | None:
    """称呼来自模型输出或家长输入，最终进系统提示：只收一行、不超长、像名字的文字，否则当作没有。"""
    name = " ".join((raw or "").split())
    if (not name or len(name) > MAX_CALL_NAME or len(name.split()) > MAX_CALL_NAME_WORDS
            or not _CALL_NAME.fullmatch(name)):
        return None
    return name


@dataclass(frozen=True)
class Session:
    id: int
    child_id: int
    started_at: datetime
    ended_at: datetime | None
    child_speaking_ms: int
    child_turns: int = 0
    goal: "Goal | None" = None
    persona_id: str | None = None  # 和哪位伙伴聊的；加这一列之前的旧会话是 None


@dataclass(frozen=True)
class TranscriptLine:
    id: int
    session_id: int
    speaker: Speaker
    text: str
    at: datetime


@dataclass(frozen=True)
class CompanionStory:
    """伙伴的小故事：好友等级升到 level 时解锁，下次和这位伙伴开聊时在开场讲。内容写死在人设数据里。"""

    level: int  # 2 到 6
    en: str  # 一句英文引子加一个问题，伙伴照原文说
    zh: str  # 一句中文摘要，给家长端和伙伴相册


@dataclass(frozen=True)
class Persona:
    id: str
    default_name: str
    intro_line: str
    persona_prompt: str
    voice_openai: str
    voice_gemini: str
    voice_doubao: str
    suitable_levels: tuple[Level, ...]
    stories: tuple[CompanionStory, ...] = ()


# ---- 学习闭环 ----

SkillId = str  # 形如 "L2-03"；只在边界解析时校验是否在目录里


@dataclass(frozen=True)
class SkillCoach:
    """会话中逐轮提示伙伴要用的句型数据（learning/coach.py）。句型不显眼、代码判不准的技能没有这一项。"""
    frame: str  # 伙伴说自己的事时用的句型，如 "I'm going to ..."
    starter: str  # 留给孩子接的句头，如 "This weekend I'm going to"
    uses: str  # 孩子用上了这个句型（正则，不分大小写）


@dataclass(frozen=True)
class MicroSkill:
    id: SkillId
    level: Level
    name_zh: str
    example: str
    opportunity_en: str  # 伙伴怎么制造机会，英文，直接写进伙伴指令
    daily_goal: bool = True  # False：只记证据，不当每日目标（比如更像伙伴提问方式的技能）
    coach: SkillCoach | None = None


@dataclass(frozen=True)
class SkillGoal:
    skill_id: SkillId


@dataclass(frozen=True)
class ReviewGoal:
    review_key: str  # 规范化后的表达，待复测项的身份
    expression: str
    skill_id: SkillId | None


@dataclass(frozen=True)
class PlacementGoal:
    pass


Goal = SkillGoal | ReviewGoal | PlacementGoal

EvidenceState = Literal["independent", "prompted", "modelled"]  # 独立说出 / 提示后说出 / 示范后复述
GoalOutcome = Literal["independent", "prompted", "modelled", "no_opportunity", "not_produced"]
EVIDENCE_STATES: tuple[EvidenceState, ...] = get_args(EvidenceState)


@dataclass(frozen=True)
class SkillEvidence:
    """同一会话里每个 skill_id 至多一条。不保存引文：边界校验通过后就丢掉。"""

    skill_id: SkillId
    state: EvidenceState


@dataclass(frozen=True)
class ReviewCheck:
    review_key: str
    state: EvidenceState


@dataclass(frozen=True)
class NewReview:
    review_key: str
    expression: str  # 可换话题复用的短语块，不带故事细节
    skill_id: SkillId | None


@dataclass(frozen=True)
class FunCard:
    title: str
    summary: str


@dataclass(frozen=True)
class SessionMetrics:
    """全部由代码算出，不让模型给数字。"""

    speaking_ms: int
    turns: int
    en_words: int
    zh_words: float
    questions: int

    @property
    def english_ratio(self) -> float | None:
        total = self.en_words + self.zh_words
        return self.en_words / total if total else None


# 分析不设失败终态：失败就退避重试，所以报告只有这两种状态
ReportStatus = Literal["analyzed", "too_short"]


@dataclass(frozen=True)
class SessionReport:
    """一次会话的全部学习结果。写入后不可变；所有进度从它推导。"""

    session_id: int
    child_id: int
    day: date
    status: ReportStatus
    goal: Goal | None
    goal_outcome: GoalOutcome | None
    evidence: tuple[SkillEvidence, ...]
    review_checks: tuple[ReviewCheck, ...]
    new_reviews: tuple[NewReview, ...]
    dropped_reviews: tuple[str, ...]
    fun_card: FunCard | None
    highlight: str | None  # 孩子自己的一句原话，只给孩子看
    hook: str | None  # 明日悬念
    placement: Level | None
    metrics: SessionMetrics
    hook_zh: str | None = None  # 悬念的中文卡面；旧报告没有这个字段


MemoryKind = Literal["interest", "upcoming", "unfinished_story", "person", "other"]
MEMORY_KINDS: tuple[MemoryKind, ...] = get_args(MemoryKind)


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    text: str
    kind: MemoryKind
    updated_at: datetime


@dataclass(frozen=True)
class AddMemory:
    text: str
    kind: MemoryKind


@dataclass(frozen=True)
class UpdateMemory:
    memory_id: str
    text: str


@dataclass(frozen=True)
class DeleteMemory:
    memory_id: str


MemoryOp = AddMemory | UpdateMemory | DeleteMemory


@dataclass(frozen=True)
class AnalysisResult:
    report: SessionReport
    memory_ops: tuple[MemoryOp, ...]
    call_name: str | None = None  # 孩子这次说了想被怎么叫
    long_sentence: str | None = None  # 已核对：孩子自己说的长句，扣掉伙伴上一句的词后仍够长
    own_question: str | None = None  # 已核对：孩子主动问伙伴的一句话


@dataclass(frozen=True)
class SkillStanding:
    skill_id: SkillId
    latest: EvidenceState | None
    evidence_count: int
    mastered: bool
    last_day: date


@dataclass(frozen=True)
class ReviewItem:
    review_key: str
    expression: str
    skill_id: SkillId | None
    created_on: date
    due_on: date
    wins: int  # 复测时独立说出的次数
    retired_on: date | None

    @property
    def retired(self) -> bool:
        return self.retired_on is not None


@dataclass(frozen=True)
class DayPractice:
    day: date
    speaking_ms: int
    turns: int


WEEK_BADGES = (3, 5)  # 一周来满 3 天、5 天各一枚徽章，5 天封顶，不鼓励天天来


@dataclass(frozen=True)
class WeekStatus:
    """一周（周一起）来了哪几天。"来了一天"沿用打卡口径：当天开口约 3 分钟或 5 轮。
    每周一从零开始，没有"断了"这回事。"""

    week_start: date
    today: date  # 看过去的周时不在这一周里
    came: tuple[bool, ...]  # 周一到周日
    today_speaking_ms: int
    today_turns: int

    @property
    def days(self) -> int:
        return sum(self.came)

    @property
    def today_done(self) -> bool:
        index = (self.today - self.week_start).days
        return 0 <= index < 7 and self.came[index]

    @property
    def badges(self) -> tuple[int, ...]:
        return tuple(b for b in WEEK_BADGES if self.days >= b)


TopicKind = Literal["hook", "persona", "general"]
TITLE_ZH_MAX = 12  # 话题卡中文卡面的字数上限，手机卡片上两行放得下


@dataclass(frozen=True)
class TopicCard:
    """今日话题卡。opener 是给伙伴的英文开场说明，只在服务端使用。"""

    id: str
    kind: TopicKind
    icon: str  # lucide 图标名
    title_zh: str
    title_en: str
    opener: str
    levels: tuple[Level, ...]


@dataclass(frozen=True)
class SessionBrief:
    goal: Goal
    memories: tuple[str, ...]
    hook: str | None
    resume: tuple[tuple[Speaker, str], ...]  # 接着聊：上次会话最后几句；空就是正常开场
    first_meeting: bool = False  # 这位伙伴还没和孩子聊过；记忆是从别的伙伴那里听来的
    hook_zh: str | None = None
    topic: TopicCard | None = None  # 孩子点的话题卡；随便聊和接着聊时为空
    story: CompanionStory | None = None  # 新解锁、还没讲过的小故事；接着聊和还没称呼时为空
    stars_yesterday: bool = False  # 昨天三颗星拿满、今天还没聊过：开场夸一句；接着聊时为 False
    first_today: bool = False  # 今天（孩子时区）还没有哪位伙伴开过口：开场问孩子的今天；接着聊时为 False

    @property
    def placement(self) -> bool:
        return isinstance(self.goal, PlacementGoal)


# ---- 每日星星与好友等级 ----

StarKind = Literal["speak", "long", "curious"]  # 开口星、长句星、好奇星
STAR_KINDS: tuple[StarKind, ...] = get_args(StarKind)


@dataclass(frozen=True)
class Star:
    """同一天每种星至多一颗（星星的日期是会话开始那天）。点数记给拿到时聊天的那位伙伴。"""

    day: date
    kind: StarKind
    persona_id: str | None
    session_id: int
    quote: str | None = None  # 长句星、好奇星：孩子的原句
    count: int | None = None  # 开口星：拿到时当天已经回答了几次


@dataclass(frozen=True)
class Friendship:
    """好友等级只由点数算出，点数就是这位伙伴名下的星星数，所以永不下降。"""

    persona_id: str
    points: int
    level: int  # 1 到 6
    floor: int  # 本级的起点
    next_at: int | None  # 下一级的门槛；满级是 None


AnalysisView = Literal["pending", "ready", "too_short"]


@dataclass(frozen=True)
class Settlement:
    session_id: int
    week: WeekStatus
    analysis: AnalysisView
    fun_card: FunCard | None
    fun_card_title: str | None  # 孩子改过的标题；没改是 None
    fun_card_kept: bool
    highlight: str | None
    hook: str | None
    persona_id: str | None = None  # 这次会话的伙伴，不是孩子现在选的伙伴
    english_turns: int = 0  # 这次孩子说了几句带英文的话
    day_stars: tuple[Star, ...] = ()  # 这次会话那天的全部星星
    friendship_before: Friendship | None = None
    friendship: Friendship | None = None


@dataclass(frozen=True)
class KeptCard:
    session_id: int
    day: date
    title: str
    summary: str


@dataclass(frozen=True)
class SkillChange:
    skill_id: SkillId
    name_zh: str
    before: EvidenceState | None
    after: EvidenceState | None
    counts: tuple[tuple[EvidenceState, int], ...]


@dataclass(frozen=True)
class WeeklyReport:
    """类型里没有任何来自转写的字符串：只有目录里的技能名和数字。"""

    week_start: date
    partial: bool
    practice_days: int
    total_minutes: int
    speaking_minutes: int
    english_ratio: float | None
    questions: int
    changes: tuple[SkillChange, ...]
    watch: tuple[SkillId, ...]
    next_focus: tuple[SkillId, ...]
    reviews_retired: int
    reviews_open: int
