# 学习闭环模块设计（候选 B）

> 一句话：**每次会话只产出一份不可变的"会话报告"，学习进度不建可变表，都从报告推导。** 微技能三态、待复测队列、打卡连续天数和补签、周报，全部是纯函数对"会话行 + 报告"的折叠。唯一的外部副作用（写 mem0）走发件箱表，逐条幂等执行。

阅读顺序：§1 调用方用法 → §2 类型 → §3 函数签名 → §4 模块图 → §5 SQLite → §6 分析输出 JSON → §7 触发与幂等 → §8 规则细节（打卡、补签、掌握、复测） → §9 mem0 配置 → §10 理由 → §11 核心差异。

---

## 1. 调用方用法（先写，类型从这里推出）

### 1.1 README：调用方只需要认识一个对象

```python
from vocakin.learning import LearningLoop

learning = LearningLoop(db, cipher, settings.data_dir)

await learning.start()                    # 启动：扫一遍积压（覆盖崩溃恢复），开始后台处理
brief = await learning.brief(child)       # 会前：今日微目标、记忆、悬念、是否定级
learning.wake()                           # 任何会话结束后调用：非阻塞，可重复调用
view = learning.settlement(child)         # 结算页：打卡立即可用，分析部分可能还在 pending
status = learning.checkin(child)          # 打卡日历（家长页也用）：纯推导，不依赖模型
report = learning.weekly(child, monday)   # 家长周报：按需推导，不落库、不需要定时任务
learning.keep_fun_card(child, session_id) # 孩子把趣事卡收进《趣事集》
await learning.stop()
```

调用方不需要知道分析有几步、mem0 怎么配、补签怎么算。下面每个调用点都只多出一两行。

### 1.2 会话开始前（app.py）

现在的 `plan_session` 是同步函数，preflight 和 offer 各调用一次，offer 还是在 claim 锁里、在事件循环上调用。这里把它拆成两步：便宜的**检查**和需要 IO 的**组装**。组装只在 offer 里做。

```python
def check_can_start(child: Child) -> tuple[Persona, str, int]:
    """preflight 和 offer 共用的检查：伙伴、key、剩余时长。不碰 mem0，不发网络请求。"""
    ...  # 即现有 plan_session 的前半段，原样搬过来

@app.get("/api/session/preflight")
def preflight(child: Annotated[Child, Depends(require_child)]) -> dict:
    _, _, left = check_can_start(child)
    return {"ok": True, "remaining_seconds": left}

async def plan_session(child: Child) -> SessionPlan:
    persona, api_key, left = check_can_start(child)
    brief = await learning.brief(child)          # 内部有 2.5 秒超时，超时就降级为"不带记忆"
    return SessionPlan(
        child_id=child.id, provider=child.provider, api_key=api_key,
        instructions=build_instructions(child, persona, brief),
        opening=opening_message(brief),           # 原来的 OPENING_MESSAGE 常量改为按悬念生成
        goal=brief.goal,                          # 由 start_session 落到会话行，作为微目标的唯一来源
        voice=..., turn_mode=child.turn_mode, remaining_seconds=left,
    )

@app.post("/api/offer")
async def offer(...):
    ...
    async with live_sessions.claim(child.id) as handle:
        plan = await plan_session(child)          # 旧会话已结束落库，这时算的剩余时长和"是否已结清"才准
        async def supervised(connection) -> None:
            try:
                await run_session(connection, plan, db, handle)
            finally:
                live_sessions.release(child.id, handle)
                learning.wake()                   # 正常结束、到点收尾、被顶替：都走这一个 finally
        ...
```

`voice/session.py` 里只改两处：

```python
session = db.start_session(plan.child_id, now_utc(), goal=plan.goal)    # 微目标写在会话行上
context.add_message({"role": "user", "content": plan.opening})          # 原 OPENING_MESSAGE
# finally 里的 db.end_session 签名不变；child_turns 由 db 在同一条 UPDATE 里按转写行数算
```

### 1.3 会话结束时

调用方只做 `learning.wake()`，见 1.2 的 `supervised`。四种结束方式最后都落到同一个判据上：`sessions.ended_at IS NOT NULL`，并且 `session_analysis` 里没有终态行。

| 结束方式 | 怎么写入 ended_at | 谁来唤醒 |
| --- | --- | --- |
| 孩子点结束、断线 | `_run_session` 的 finally | `supervised` 的 finally |
| 到点收尾 | 同上（`worker.end`） | 同上 |
| 被新会话顶替 | 同上（`runner.cancel`） | 同上 |
| 进程崩溃后恢复 | 启动时 `close_dangling_sessions()` | `learning.start()` 立即扫描 |

启动顺序（`create_app` 和 lifespan）：

```python
db = Database(settings.db_path)
db.close_dangling_sessions()              # 先给崩溃残留的会话收尾（同时补上 child_turns）
learning = LearningLoop(db, cipher, settings.data_dir)

@asynccontextmanager
async def lifespan(_app):
    await learning.start()
    yield
    await learning.stop()
    await webrtc.close()
```

### 1.4 结算页

服务端：

```python
@app.get("/api/me/settlement")
def settlement(child: Annotated[Child, Depends(require_child)]) -> SettlementView:
    view = learning.settlement(child)     # 取孩子"最近一次已结束的会话"，前端不需要 session id
    if view is None:
        raise HTTPException(404, "还没有练习记录")
    return SettlementView.of(view)        # 接口模型在 app.py，域类型不直接出网

@app.post("/api/me/fun-cards/{session_id}/keep")
def keep(session_id: int, child: Annotated[Child, Depends(require_child)]) -> dict:
    learning.keep_fun_card(child, session_id)   # 幂等；不是这个孩子的会话就抛 LookupError，转成 404
    return {"ok": True}
```

前端（Chat.tsx）：`Phase` 增加 `"summary"`。`Disconnected` 时，如果之前是 `live` 就进入 `summary`，不再直接回到 `ready`。`<Settlement/>` 每 2 秒轮询一次 `/api/me/settlement`，直到 `analysis !== "pending"`，最多 60 秒。打卡区一进来就显示，趣事卡、高光句、明日悬念在 pending 时显示"伙伴正在回想刚才聊的…"。页面上有"继续聊"（即可选延长，调用 `start()`）和"收进趣事集"。

```ts
// api.ts 新增
export interface CheckinView { today_done: boolean; today_speaking_seconds: number; today_turns: number;
  streak: number; streak_at_risk: boolean; total_days: number; makeup_left_this_month: number;
  days: { day: string; kind: "practiced" | "made_up" | "missed" }[] }
export interface SettlementView { session_id: number; checkin: CheckinView;
  analysis: "pending" | "ready" | "too_short" | "failed";
  fun_card: { title: string; summary: string; kept: boolean } | null;
  highlight: string | null; hook: string | null }
```

### 1.5 家长周报

```python
@app.get("/api/children/{child_id}/weekly")
def weekly(week: date, child: Annotated[Child, Depends(owned_child)]) -> WeeklyView:
    # week 必须是周一（按孩子时区）。当前周在周日 20:00 之前返回 partial=True
    return WeeklyView.of(learning.weekly(child, week))

@app.get("/api/children/{child_id}/checkin")
def checkin(child: Annotated[Child, Depends(owned_child)]) -> CheckinView:
    return CheckinView.of(learning.checkin(child))      # 家长页的打卡日历，和结算页同一个纯函数
```

周报不落库，也不需要定时任务。"每周日晚上生成"改成"周日 20:00 之后这一周的报告算完整"。周报是从不可变的报告推导出来的，同一周什么时候算结果都一样。

### 1.6 其他调用方的变化

- `ChildCreate.level` 改为 `Level | None = None`。家长显式填了等级就记 `level_source='parent'`，孩子不再走定级闲聊。`ChildUpdate` 改等级时也写 `'parent'`。
- `companion.md` 增加忘掉规则，"# Today" 区块增加 `{{opening}}`，见 §3.5。

---

## 2. 类型草图（加在 models.py，沿用"所有模块只认这里的类型"的约定）

```python
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

# ---- 已有类型的改动 ----
LevelSource = Literal["default", "parent", "placement"]
# Child 增加字段：level_source: LevelSource
#   default：还没定级，下一次会话走定级闲聊；parent：家长手动设过；placement：定级闲聊给出的
# Session 增加字段：child_turns: int, goal: "Goal | None"

# ---- 微技能目录（data/micro_skills.json 加载而来，附录 A1 的唯一来源）----
SkillId = str   # 形如 "L2-03"；只在边界解析时校验是否在目录里

@dataclass(frozen=True)
class MicroSkill:
    id: SkillId
    level: Level
    name_zh: str            # 家长周报显示用
    example: str
    opportunity_en: str     # 伙伴怎么制造机会（英文，直接写进伙伴指令）

# ---- 微目标：会前选定，经 SessionPlan 写进 sessions.goal ----
@dataclass(frozen=True)
class SkillGoal:
    skill_id: SkillId

@dataclass(frozen=True)
class ReviewGoal:
    review_key: str         # 规范化后的表达，待复测项的身份
    expression: str
    skill_id: SkillId | None

@dataclass(frozen=True)
class PlacementGoal:
    pass

Goal = SkillGoal | ReviewGoal | PlacementGoal

def goal_key(goal: Goal) -> str:
    """"连续 3 次没机会"按这个键计数。skill:L2-03 / review:<key> / placement"""
    raise NotImplementedError

# ---- 三态证据与本次结果 ----
EvidenceState = Literal["independent", "prompted", "modelled"]   # 独立说出 / 提示后说出 / 示范后复述
GoalOutcome = Literal["independent", "prompted", "modelled", "no_opportunity", "not_produced"]

@dataclass(frozen=True)
class SkillEvidence:
    """同一会话里每个 skill_id 至多一条（取最好的状态）。SkillGoal 的目标结果在 parse_analysis 里
    并进这里，skill_standings 只读 evidence，不读 goal_outcome。"""
    skill_id: SkillId
    state: EvidenceState
    # 不保存引用原话：边界校验通过后就丢掉，免得聊天原文活过 30 天保留期

@dataclass(frozen=True)
class ReviewCheck:
    """同一会话里每个 review_key 至多一条。ReviewGoal 的目标结果也在 parse_analysis 里并进这里。"""
    review_key: str
    state: EvidenceState

@dataclass(frozen=True)
class NewReview:
    review_key: str
    expression: str         # 可复用的短语块（≤ 8 词，不含人名、地名、学校细节），如 "went into"、"I was late because ..."
    skill_id: SkillId | None

@dataclass(frozen=True)
class FunCard:
    title: str              # 夸张英文标题
    summary: str            # 一句话摘要

@dataclass(frozen=True)
class SessionMetrics:
    """全部由代码确定性地算出，不让模型给数字。存分子分母，周汇总时按词加权，口径稳定。"""
    speaking_ms: int        # TranscriptRecorder 计时；崩溃会话为 0
    turns: int              # 孩子转写行数
    en_words: int           # 孩子文本中的英文词数
    zh_words: float         # 汉字数 / ZH_CHARS_PER_WORD
    questions: int          # 孩子主动提问次数：模型列出、代码校验确实是孩子原话

    @property
    def english_ratio(self) -> float | None: raise NotImplementedError

ReportStatus = Literal["analyzed", "too_short", "failed"]

@dataclass(frozen=True)
class SessionReport:
    """一次会话的全部学习结果。写入后不可变；所有进度从它推导。"""
    session_id: int
    child_id: int
    day: date                       # 会话开始时间按孩子时区落的日期
    status: ReportStatus
    goal: Goal | None
    goal_outcome: GoalOutcome | None        # 只用于"连续 3 次没机会"规则和结算页，不参与三态和复测折叠
    evidence: tuple[SkillEvidence, ...]
    review_checks: tuple[ReviewCheck, ...]
    new_reviews: tuple[NewReview, ...]
    dropped_reviews: tuple[str, ...]        # 孩子要求忘掉的那件事所对应的待复测项（review_key），折叠时直接退役
    fun_card: FunCard | None
    highlight: str | None           # 孩子自己的一句原话，只给孩子看
    hook: str | None                # 明日悬念：下次开场的问题
    placement: Level | None         # 只有 goal 是 PlacementGoal 时才可能非空，限 L1–L3
    metrics: SessionMetrics

# ---- 记忆（mem0 之上的域类型；mem0 的 dict 不出 learning/memory.py）----
MemoryKind = Literal["interest", "upcoming", "unfinished_story", "person", "other"]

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
    """边界解析的产物：一份报告，外加要发给 mem0 的写操作（进发件箱，不进报告）。"""
    report: SessionReport
    memory_ops: tuple[MemoryOp, ...]

# ---- 推导出的状态（纯函数的输出，从不落库）----
@dataclass(frozen=True)
class SkillStanding:
    skill_id: SkillId
    latest: EvidenceState | None
    evidence_count: int
    mastered: bool

@dataclass(frozen=True)
class ReviewItem:
    review_key: str
    expression: str
    skill_id: SkillId | None
    created_on: date
    due_on: date
    wins: int               # 复测时独立说出的次数
    retired: bool

@dataclass(frozen=True)
class DayPractice:
    day: date
    speaking_ms: int
    turns: int

CalendarKind = Literal["practiced", "made_up", "missed"]

@dataclass(frozen=True)
class CalendarDay:
    day: date
    kind: CalendarKind

@dataclass(frozen=True)
class CheckinStatus:
    today: date
    today_done: bool
    today_speaking_ms: int
    today_turns: int
    streak: int
    streak_at_risk: bool            # 昨天断了、本月补签卡还在：今天练完就自动补上
    total_days: int
    makeup_left_this_month: int     # 0 或 1
    days: tuple[CalendarDay, ...]   # 最近 35 天，给日历用

@dataclass(frozen=True)
class SessionBrief:
    goal: Goal
    memories: tuple[str, ...]       # 已选好的几条，按顺序渲染
    hook: str | None
    placement: bool

AnalysisView = Literal["pending", "ready", "too_short", "failed"]

@dataclass(frozen=True)
class Settlement:
    session_id: int
    checkin: CheckinStatus
    analysis: AnalysisView
    fun_card: FunCard | None
    fun_card_kept: bool
    highlight: str | None
    hook: str | None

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
    watch: tuple[SkillId, ...]       # 仍需观察：本周证据少于 2 条的相关技能
    next_focus: tuple[SkillId, ...]  # 1 到 2 个
    reviews_retired: int
    reviews_open: int
```

---

## 3. 函数签名

### 3.1 `learning/progress.py`：纯函数，没有 IO，当前日期由调用方传入

```python
def load_micro_skills(path: Path = MICRO_SKILLS_PATH) -> dict[SkillId, MicroSkill]:
    """唯一的 IO：读目录文件（@cache）。其余函数都把目录当参数。"""
    raise NotImplementedError

def skill_standings(reports: Sequence[SessionReport]) -> dict[SkillId, SkillStanding]:
    """按时间折叠证据。掌握 = 最近 2 条证据都是 independent，且来自不同会话【默认】。"""
    raise NotImplementedError

def review_queue(reports: Sequence[SessionReport]) -> dict[str, ReviewItem]:
    """按时间折叠 new_reviews、review_checks、dropped_reviews，不读 goal_outcome（避免同一事实计两次）。
    - 新建：due = day + INTERVALS[0]；同 key 已存在且未退役就忽略
    - 复测 independent：wins+1；wins 满 2 就退役，否则 due = day + INTERVALS[wins]
    - 复测 prompted/modelled：wins 不变，due = day + INTERVALS[0]
    - dropped：立即退役
    - 以它为目标但 no_opportunity：不变（由 choose_goal 的三次规则处理）
    INTERVALS = (2, 4, 7) 天【默认】"""
    raise NotImplementedError

def catalog_level(level: Level) -> Level:
    """目录只有 L1–L3。L4–L6 的孩子（家长手设）按 L3 目录选目标和给分析列技能，是确定行为。"""
    raise NotImplementedError

def choose_goal(
    *, level: Level, needs_placement: bool, catalog: Mapping[SkillId, MicroSkill],
    reviews: Mapping[str, ReviewItem], standings: Mapping[SkillId, SkillStanding],
    recent: Sequence[tuple[Goal, GoalOutcome | None]],   # 最近的会话在前
    today: date,
) -> Goal:
    """design.md 5.3：
    0. needs_placement → PlacementGoal
    1. 有到期（due_on <= today）的未退役复测项：选最早到期的
    2. 否则选 catalog_level(level) 目录顺序里第一个没掌握的技能
    3. 候选的 goal_key 在 recent 开头连续 3 次都是 no_opportunity → 跳过它，看下一个
    本级全部掌握：选本级里最久没有证据的技能（自动升级放到下一版）"""
    raise NotImplementedError

def pick_memories(records: Sequence[MemoryRecord], cue: str, *, limit: int = 5) -> tuple[str, ...]:
    """熟人式记忆，不发网络请求：先取和 cue（悬念或目标的 opportunity_en）有词重叠的至多 2 条，
    再按 kind 优先级（upcoming > unfinished_story > interest > person > other）和 updated_at 从新到旧补满。"""
    raise NotImplementedError

def pick_hook(reports: Sequence[SessionReport], today: date) -> str | None:
    """取最近一份 status != too_short 的报告：是 analyzed 就返回它的 hook（可能为 None），
    是 failed 就返回 None（不越过失败的会话把更早的悬念带回来）。超过 7 天不用。"""
    raise NotImplementedError

def day_practices(sessions: Sequence[Session], tz: tzinfo) -> list[DayPractice]:
    """会话按 started_at 在孩子时区的日期归属，开口时长和轮数按天加总。"""
    raise NotImplementedError

def checkin_status(days: Sequence[DayPractice], today: date) -> CheckinStatus:
    """达标：speaking_ms >= 180_000 或 turns >= 5【默认】。补签规则和例子见 §8.1。"""
    raise NotImplementedError

def english_counts(child_lines: Sequence[str]) -> tuple[int, float]:
    """英文词 = [A-Za-z]+(['-][A-Za-z]+)*；中文词 = CJK 字数 / ZH_CHARS_PER_WORD(1.5)【默认】"""
    raise NotImplementedError

def weekly_report(
    *, week_start: date, now_local: datetime, catalog: Mapping[SkillId, MicroSkill],
    reports: Sequence[SessionReport], sessions: Sequence[Session],   # 都是截至本周日的全部记录
) -> WeeklyReport:
    """before = 本周以前最新一条证据的状态，after = 截至本周日的最新状态。
    watch = 本周是目标或有证据、但证据少于 2 条的技能。
    next_focus = 下周会到期的复测项对应的技能 → prompted/modelled 的技能 → 下一个没掌握的技能，取前 2 个。"""
    raise NotImplementedError
```

### 3.2 `learning/analysis.py`：提示词渲染、模型调用、边界解析

```python
@dataclass(frozen=True)
class AnalysisInput:
    """渲染提示词和校验输出共用同一份输入，ref 的映射只存在这里。"""
    nickname: str
    level: Level
    goal: Goal | None
    skills: tuple[MicroSkill, ...]                  # 定级时给 L1–L3 全部，否则给 catalog_level(level) 这一级
    reviews: tuple[tuple[str, ReviewItem], ...]     # ("r1", item) …
    memories: tuple[tuple[str, MemoryRecord], ...]  # ("m1", record) …，至多 150 条最新的
    lines: tuple[TranscriptLine, ...]               # 渲染为 "#<序号> child: ..."
    metrics: SessionMetrics                         # 代码已算好；模型只补 questions

def render_prompt(inp: AnalysisInput) -> tuple[str, str]:
    """(system, user)。system 来自 prompts/analysis.md。"""
    raise NotImplementedError

async def call_model(provider: Provider, api_key: str, system: str, user: str) -> str:
    """一次结构化输出调用，60 秒超时。OpenAI 用 chat.completions + json_schema strict，
    Gemini 用 response_schema；两边的 schema 都由私有的 pydantic 模型 _WireAnalysis 生成。
    网络错误、429、5xx 抛 TransientAnalysisError，其余错误原样抛出。"""
    raise NotImplementedError

def parse_analysis(raw: str, inp: AnalysisInput, session: Session, tz: tzinfo) -> AnalysisResult:
    """边界：把线上 JSON 变成域类型。纯函数。
    - 整体结构不对（JSON 坏、缺字段）→ 抛 AnalysisRejected，计一次失败
    - 单个条目不合格就丢掉并记日志，不拖垮整份报告：
      line 不是孩子的行、quote 不在那一行里（大小写和空白规范化后做子串比较）、
      skill_id 不在 inp.skills 里、ref 不在映射里、定级结果超出 L1–L3、目标不是定级时却给了 placement
    - 归一：goal_outcome 的状态如果是三态之一，SkillGoal 就并进 evidence，ReviewGoal 就并进 review_checks；
      然后每个 skill_id、每个 review_key 只留最好的一条（independent > prompted > modelled）。
      同一事实只有一种表示
    - 到期日、英文占比、开口时长不由模型给"""
    raise NotImplementedError

def worth_analyzing(lines: Sequence[TranscriptLine]) -> bool:
    """孩子转写少于 2 行就不调模型，直接出 too_short 报告（key 失效、秒断的会话不消耗定级）"""
    raise NotImplementedError
```

### 3.3 `learning/memory.py`：mem0 的唯一使用者

```python
class MemoryBank:
    """mem0 只在这个类里出现。所有 mem0 调用都在一个单线程执行器里串行执行，
    因为本地 Qdrant 不是线程安全的。每个孩子用自己的 OpenAI key，所以按 (child_id, key 指纹) 缓存
    一个 mem0.Memory 实例，所有实例共享同一个 QdrantClient。"""

    def __init__(self, data_dir: Path): raise NotImplementedError
        # 只记住路径。第一次调用时才设置环境变量、import mem0、打开 QdrantClient，
        # 所以现有测试 create_app 时不会碰 mem0
    async def list(self, child_id: int, api_key: str) -> list[MemoryRecord]: raise NotImplementedError
        # 走 scroll，不发网络请求。会前组装只用它（见 Tradeoffs）
    async def apply(self, child_id: int, api_key: str, op: MemoryOp, op_key: str) -> None:
        """幂等：
        - AddMemory：先用 get_all(filters={user_id, op_key}) 查有没有，有就跳过，没有就 add(infer=False, metadata={kind, op_key})
        - UpdateMemory：update(memory_id, text)；id 不存在（ValueError）当作已完成
        - DeleteMemory：delete(memory_id)；id 不存在当作已完成"""
        raise NotImplementedError
    def close(self) -> None: raise NotImplementedError
```

### 3.4 `learning/loop.py`：外壳，唯一的公开对象

```python
class LearningLoop:
    def __init__(self, db: Database, cipher: KeyCipher, data_dir: Path, *,
                 bank: MemoryBank | None = None,
                 complete: Callable[[Provider, str, str, str], Awaitable[str]] = call_model,
                 clock: Callable[[], datetime] = now_utc):
        """bank 和 complete 是测试替身的接缝。"""
        raise NotImplementedError

    async def start(self) -> None: raise NotImplementedError
    async def stop(self) -> None: raise NotImplementedError
    def wake(self) -> None: raise NotImplementedError

    async def brief(self, child: Child) -> SessionBrief:
        # TODO 伪代码
        # reports = db.reports(child.id); recent = db.recent_goals(child.id, 6)
        # goal = choose_goal(... needs_placement = child.level_source == "default" ...)
        # 孩子没结清（有未完成的分析或待写的记忆操作）→ memories = (), hook = None   ← 失败时宁可不带记忆
        # 已结清但不是 OpenAI 孩子 → memories = ()，hook = pick_hook(reports, today)
        # 否则 hook = pick_hook(...)；records = await bank.list(...)（2.5 秒超时，超时就不带记忆）
        #      memories = pick_memories(records, cue = hook or 目标的 opportunity_en)
        raise NotImplementedError

    def settlement(self, child: Child) -> Settlement | None: raise NotImplementedError
    def checkin(self, child: Child) -> CheckinStatus: raise NotImplementedError
    def weekly(self, child: Child, week_start: date) -> WeeklyReport: raise NotImplementedError
    def keep_fun_card(self, child: Child, session_id: int) -> None: raise NotImplementedError

    # ---- 私有 ----
    async def _run(self) -> None:
        # while True:
        #   await wake 事件，或最近的 retry_at 到了
        #   for child_id in db.children_needing_work(now):
        #       try:
        #           if not await self._drain(child_id):     # 发件箱没清空 → 这一轮跳过这个孩子
        #               continue
        #           s = db.oldest_unsettled_session(child_id)  # 每个孩子只处理最旧的非终态会话
        #           if s and s.retry_at_due(now):            # 它在等重试，更新的会话也一起等，顺序不会乱
        #               await self._settle(s)
        #               await self._drain(child_id)
        #       except Exception:                            # 一个孩子出错不能杀死 worker
        #           logger.exception(...); 由 _settle / _drain 自己记录失败
        raise NotImplementedError

    async def _settle(self, session: Session) -> None:
        # 整个函数体包在 try 里：任何异常（包括 401、400、编码错误）都记一次失败，计入 attempts
        # lines = db.transcript(session.id); metrics = 代码计算
        # 不值得分析 → db.commit_analysis(too_short 报告, ops=()); return
        # 尝试次数达到 MAX_ATTEMPTS(4) → db.commit_analysis(failed 报告，只含 metrics); return
        # key = 解密；解不开 → 记一次失败（下次再试，家长可能会换 key）
        # inp = AnalysisInput(... 当前的复测队列、记忆快照 ...)
        # raw = await complete(...); result = parse_analysis(...)
        # 失败 → db.record_attempt(session.id, 错误类别, retry_at = now + 2^attempts 分钟); return
        # ops = result.memory_ops if 孩子是 OpenAI 孩子 else ()
        # db.commit_analysis(result.report, ops)      # 一个事务；已有终态行就什么都不做
        raise NotImplementedError

    async def _drain(self, child_id: int) -> bool:
        """返回发件箱是否已清空。"""
        # 顺序：先所有 delete（不需要嵌入、不需要 key），再 update，最后 add；同类按 (session_id, seq)
        # for op in db.pending_memory_ops(child_id, due_at=now):
        #     孩子已不是 OpenAI 孩子、或 key 解不开 → add/update 直接放弃（删行并记日志），delete 照做
        #     try: await bank.apply(child_id, key, op.op, op_key=f"s{op.session_id}-{op.seq}"); db.delete_memory_op(...)
        #     except: op.attempts+1、retry_at 退避；add/update 满 MAX_OP_ATTEMPTS(5) 就放弃并删行；
        #             delete 不放弃（失败只会让 brief 一直不带记忆，这是安全方向）
        raise NotImplementedError
```

### 3.5 已有模块的改动

```python
# db.py（仍然是唯一写 SQL 的地方）
def start_session(self, child_id: int, started_at: datetime, goal: Goal | None = None) -> Session
def end_session(self, session_id: int, ended_at: datetime, child_speaking_ms: int) -> None
    # 同一条 UPDATE 里把 child_turns 设为孩子转写行数
def close_dangling_sessions(self) -> None      # 同上，也补上 child_turns
def children_needing_work(self, now: datetime) -> list[int]
def oldest_unsettled_session(self, child_id: int) -> Session | None   # 带上 retry_at
def record_attempt(self, session_id: int, child_id: int, error: str, retry_at: datetime) -> None
def commit_analysis(self, report: SessionReport, ops: Sequence[MemoryOp]) -> bool
    # BEGIN IMMEDIATE；已经是终态 → ROLLBACK 并返回 False
    # 写 session_analysis（终态 + report JSON）、写 pending_memory_ops、
    # 报告带 placement 时：UPDATE children SET level=?, level_source='placement' WHERE id=? AND level_source='default'
    # 事务里没有 await，也不跨线程
def reports(self, child_id: int, until: date | None = None) -> list[SessionReport]
def recent_goals(self, child_id: int, n: int) -> list[tuple[Goal, GoalOutcome | None]]
def child_is_settled(self, child_id: int) -> bool
def pending_memory_ops(self, child_id: int, due_at: datetime) -> list[PendingOp]
def record_op_failure(self, session_id: int, seq: int, error: str, retry_at: datetime) -> None
def delete_memory_op(self, session_id: int, seq: int) -> None
def children_with_pending_memory_ops(self) -> list[int]
def latest_ended_session(self, child_id: int) -> Session | None
def analysis_state(self, session_id: int) -> tuple[AnalysisView, SessionReport | None]
def keep_fun_card(self, child_id: int, session_id: int, at: datetime) -> None   # INSERT OR IGNORE
def kept_fun_cards(self, child_id: int) -> set[int]
# 私有：_migrate()、_tx()、_goal_to_json/_goal_from_json、_report_to_json/_report_from_json（存储编码只在 db.py）

# instructions.py
def build_instructions(child: Child, persona: Persona, brief: SessionBrief, template: str | None = None) -> str
def goal_directive(goal: Goal, catalog: Mapping[SkillId, MicroSkill]) -> str   # 定级目标渲染成"由易到难的闲聊，不说是测试"
def opening_message(brief: SessionBrief) -> str                                 # 有悬念就开场问它，否则沿用原来的话术

# voice/session.py：SessionPlan 增加 goal: Goal、opening: str；删掉对 OPENING_MESSAGE 的引用
```

`companion.md` 的改动：

```markdown
# Memories
- If the child asks you to forget something or not to bring it up again, agree in a few words, change the topic, and never mention it again. Do not ask why.

# Today

{{memories}}

{{opening}}

Today's small goal: {{goal}}
```

---

## 4. 模块图

```text
server/vocakin/
  models.py                 + 学习域类型（§2）
  db.py                     + 新表、迁移、事务、报告编码（唯一的 SQL 所有者）
  instructions.py           ~ build_instructions(brief)、goal_directive、opening_message
  app.py                    ~ check_can_start / async plan_session / 结算、打卡、周报、收卡接口
  config.py                 + ANALYSIS_MODEL_OPENAI / ANALYSIS_MODEL_GEMINI / MEMORY_EMBEDDING_MODEL / MEMORY_DIMS / 打卡阈值
  prompts/companion.md      ~ 忘掉规则、{{opening}}
  prompts/analysis.md       + 分析系统提示词
  data/micro_skills.json    + 附录 A1 的 22 条（含 opportunity_en）
  voice/session.py          ~ SessionPlan.goal / opening；start_session(goal=...)
  learning/
    __init__.py             只导出 LearningLoop
    loop.py                 外壳：worker、brief、settlement、weekly、checkin
    progress.py             纯函数：目标、三态、复测、打卡、补签、周报、英文计数
    analysis.py             提示词渲染、模型调用、边界解析（私有的 _Wire* pydantic 模型）
    memory.py               MemoryBank，mem0 只在这里 import
web/src/
  api.ts                    + CheckinView / SettlementView / WeeklyView
  pages/Chat.tsx            ~ summary 阶段 + <Settlement/>
  pages/Parent*.tsx         + 周报、打卡日历
```

调用链：`app.py → LearningLoop → {progress（纯）| analysis | memory | db}`，最深 3 个文件。`learning/__init__.py` 只导出 `LearningLoop`，`analysis`、`memory` 不在公开面上（测试可以直接 import `progress` 的纯函数）。

---

## 5. SQLite 表变更

现在的库只有 `CREATE TABLE IF NOT EXISTS`。这里给 `Database.__init__` 加一个 `_migrate()`：读 `PRAGMA table_info`，缺列才 `ALTER TABLE ... ADD COLUMN`。只给旧表加 3 列，其余都是新表。

```sql
-- 旧表加列（_migrate 按需执行）
ALTER TABLE children ADD COLUMN level_source TEXT NOT NULL DEFAULT 'default';   -- default | parent | placement
ALTER TABLE sessions ADD COLUMN goal TEXT;                                       -- Goal 的 JSON，会话开始时写入
ALTER TABLE sessions ADD COLUMN child_turns INTEGER NOT NULL DEFAULT 0;          -- 结束时按转写行数写入

-- 分析状态与报告：一会话一行，学习模块是唯一写入方
CREATE TABLE IF NOT EXISTS session_analysis (
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
    child_id   INTEGER NOT NULL REFERENCES children(id),
    status     TEXT NOT NULL CHECK (status IN ('retry', 'analyzed', 'too_short', 'failed')),
    attempts   INTEGER NOT NULL DEFAULT 0,
    retry_at   TEXT,                    -- status = 'retry' 时有值
    last_error TEXT,                    -- 只记错误类别和 HTTP 状态，不记转写
    report     TEXT,                    -- 终态时是 SessionReport 的 JSON（含 schema_version）
    day        TEXT,                    -- 冗余自 report.day，周报按日期范围查
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_analysis_child_day ON session_analysis(child_id, day);

-- 记忆发件箱：写进 mem0 之后逐行删除；表里有行，就说明这个孩子还没结清
CREATE TABLE IF NOT EXISTS pending_memory_ops (
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    seq        INTEGER NOT NULL,
    child_id   INTEGER NOT NULL,
    op         TEXT NOT NULL CHECK (op IN ('add', 'update', 'delete')),
    memory_id  TEXT,                    -- update / delete
    text       TEXT,                    -- add / update
    kind       TEXT,                    -- add
    attempts   INTEGER NOT NULL DEFAULT 0,
    retry_at   TEXT,
    PRIMARY KEY (session_id, seq)
);

-- 趣事集：孩子的收藏动作，是独立的事实，报告本身不改
CREATE TABLE IF NOT EXISTS fun_card_keeps (
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
    child_id   INTEGER NOT NULL,
    kept_at    TEXT NOT NULL
);
```

- "未结清会话"：`sessions.ended_at IS NOT NULL`，并且 `session_analysis` 没有这一行或 `status='retry'`。
- "可处理"：每个孩子只看**最旧**的那个未结清会话，并且只有在 `retry_at` 为空或已到、这个孩子的发件箱已清空时才处理。更新的会话一律等在后面，所以同一个孩子的报告和记忆写入严格按会话顺序发生。
- "已结清"的定义：这个孩子的会话都已有终态行，并且 `pending_memory_ops` 里没有他的行。
- 没有 `skill_evidence`、`review_items`、`streaks`、`weekly_reports` 表，它们都是推导值。
- 写锁：`Database` 加一把 `threading.RLock`。`_tx()` 和所有写方法都拿这把锁，防止 FastAPI 线程池里的同步接口在 `commit_analysis` 的事务中途插进来写。

---

## 6. 分析提示词的输出 JSON（线上格式）

线上格式由 `analysis.py` 里的私有 pydantic 模型 `_WireAnalysis` 定义（`extra="forbid"`，全部字段必填，可空字段用 `X | None`）。OpenAI strict schema 和 Gemini response_schema 都从它生成，不另外手写 schema。

```jsonc
{
  "goal_outcome": {                          // 本次微目标的结果；定级会话给 null
    "state": "independent | prompted | modelled | no_opportunity | not_produced",
    "line": 12,                              // 证据行号；no_opportunity 时为 null
    "quote": "We went to the park"           // 必须出现在那一行孩子的话里；no_opportunity 时为 null
  },
  "skill_evidence": [                        // 只能用输入里列出的技能 id
    { "skill_id": "L2-04", "state": "prompted", "line": 15, "quote": "He went into the wrong room" }
  ],
  "review_checks": [                         // 只能用输入里的 r1..rn
    { "ref": "r2", "state": "independent", "line": 20, "quote": "I was late because the bus was slow" }
  ],
  "new_reviews": [                           // 本次被纠正过、值得几天后复测的表达（每个故事至多 1 个，与纠错原则一致）
    { "expression": "went into", "skill_id": "L2-04", "child_line": 7 }   // 可复用的短语块，≤ 8 词，不带故事细节
  ],
  "drop_reviews": [ { "ref": "r3" } ],       // 孩子要求忘掉的那件事所对应的待复测项
  "fun_card": { "title": "Right Teacher, Wrong Room!", "summary": "Mia's teacher walked into the wrong class and started teaching." },
                                             // 孩子没讲成一件事就给 null
  "highlight": { "line": 22, "quote": "In the end, we won!" },   // 孩子说得最好的一句；没有就给 null
  "tomorrow_hook": "Did your team win the next match?",          // 和孩子有关的一个小问题；没有就给 null
  "child_questions": [ { "line": 9, "quote": "What do you eat?" } ],  // 孩子主动问伙伴的问题（不算问词）
  "placement": { "level": "L2", "reason": "Tells simple past events in short sentences; no sequencing yet." },
                                             // 只在定级会话给；证据不够就给 null
  "memory": {
    "add":    [ { "text": "Has a school show next Friday (Dec 12) and plays the dragon.", "kind": "upcoming" } ],
    "update": [ { "ref": "m3", "text": "Best friend is Amy; they sit together now." } ],
    "delete": [ { "ref": "m5" } ]
  }
}
```

提示词（`prompts/analysis.md`）的要点：

- 输入格式：孩子昵称、等级、本次目标（含 opportunity 说明）、可用的技能清单、待复测清单 `r1..`、已有记忆 `m1..`、带行号的转写 `#n child|companion: text`。
- 三态的判定口径。`independent`：伙伴没有给词、没有给句子开头、没有示范，孩子自己说出。`prompted`：伙伴给了一个词或句子开头，孩子说完。`modelled`：伙伴说了整句，孩子跟着复述。判断依据只看伙伴的行（求助按钮不进转写，见 Tradeoffs）。
- 孩子说"别再提了 / 忘掉 / don't talk about it"：把相关的已有记忆放进 `delete`，相关的待复测项放进 `drop_reviews`；本次关于这件事的内容不写进 `add` 和 `new_reviews`，也不用于 `fun_card`、`highlight`、`tomorrow_hook`。
- `new_reviews.expression` 写可以换个话题再用的短语块（如 "went into"、"I was late because ..."），不写孩子故事里的整句。这既符合"换话题能否独立说出"的判断标准，也让它不带校园细节。
- 记忆只写能成为开口理由的事（兴趣、期待的事、没讲完的故事、常提到的人），只写开头不写结局；不写安全相关内容，不写真名以外的身份信息；孩子更正了事实（"是下周五"）就用 `update`。
- 禁止输出日期计算、百分比、时长。

边界校验（`parse_analysis`）的规则写在 §3.2。另外：`quote` 和 `highlight` 必须是那一行孩子原话的子串；`placement` 只在 `goal` 是 `PlacementGoal` 时接受；`new_reviews.review_key` 由代码规范化生成（小写、折叠空白、去掉句末标点）。

---

## 7. 触发与幂等

### 7.1 状态机（每个会话一条线）

```text
ended_at 写入 ──► [积压] ──_settle──► 模型暂时失败 ──► status=retry, retry_at=now+2^n 分钟 ──► [积压]
                    │                    （第 4 次失败）──► status=failed（报告只含 metrics）
                    ├─ 孩子转写少于 2 行 ─► status=too_short
                    └─ 解析成功 ─► commit_analysis（一个事务：终态 + 报告 + 发件箱 + 定级）
                                          └─► _drain：逐条写 mem0，写一条删一条
```

### 7.2 场景表

| 场景 | 结果 |
| --- | --- |
| 分析跑两次（重复唤醒、重启重扫） | 单消费者 worker 串行处理，同一会话不会并发。`commit_analysis` 发现已有终态行就 ROLLBACK 返回 False，第二次模型调用的结果丢弃。 |
| 会话 A 暂时失败等重试，会话 B 已结束（B 里说了"别再提 X"） | B 不会先于 A 分析（每个孩子只处理最旧的未结清会话）。A 先把 X 写入记忆，B 再把它删掉。顺序颠倒会让删除落空，这条规则就是为此设的。 |
| 某个孩子的分析抛出意外异常（401、400、编码错误） | `_settle` 记一次失败并退避；`_run` 对每个孩子单独 try，worker 不会退出。满 4 次就写 failed 报告。 |
| 写 mem0 持续失败（key 换成 Gemini、没有嵌入权限、网络问题） | delete 先执行，不需要 key；add 和 update 退避 5 次后放弃并删行，孩子随后恢复"已结清"。delete 不放弃：失败只会让 brief 一直不带记忆。 |
| 模型调用中途崩溃 | 什么都没写，重启后这个会话仍在积压里，重新分析。 |
| 事务提交后、写 mem0 中途崩溃 | 发件箱里剩下的行就是没做完的。重启后 `_drain` 接着做：`add` 用 `op_key` 查回避免重复；`update`、`delete` 遇到 id 不存在当作已完成。 |
| 分析还没完成，孩子又开新会话 | `brief` 看到孩子没结清：不注入记忆，不带悬念（宁可不带，也不能把"别再提了"的事又说出来），微目标按已完成的报告选。新会话结束后，worker 按会话 id 顺序先处理旧的，再处理新的。 |
| 被顶替的会话 | claim 里旧会话结束落库，`supervised` 的 finally 唤醒 worker。新会话的 `brief` 发生在旧会话落库之后，所以它会看到旧会话"未结清"，走上一行的降级。 |
| 零转写或秒断（key 无效） | `too_short`，不调模型，不消耗定级（`level_source` 仍是 `default`），也不顶掉上一次的悬念。 |
| 第一次会话的分析还没完成时开了第二次 | 两次都是定级闲聊。先完成的那份报告写入等级，后一份的 `UPDATE ... WHERE level_source='default'` 不会生效。 |
| 家长手改等级之后，定级分析重跑或迟到 | `WHERE level_source='default'` 不满足，不覆盖。 |
| 家长换了 key | MemoryBank 的缓存按 key 指纹区分，新 key 会建新实例；旧实例在下一次访问时清掉。 |
| 永久失败的会话 | 打卡不受影响（打卡只看会话行）。这次会话里的"别再提了"会丢失，列在开放问题里。 |

### 7.3 "别再提了"：选择会后删除，不做实时删除

- **会话内**：靠伙伴提示词（新增的忘掉规则）。伙伴答应、换话题、不再提起。会话上下文里本来就有这件事，实时删 mem0 对本次会话没有作用。
- **会后**：分析把相关记忆放进 `delete`，本次内容不写入。
- **竞态**：分析完成之前开的新会话一律不带记忆（7.2）。
- 不做实时删除的原因：实时删除需要在语音管线里加函数调用，或者逐句跑一个分类器。而且本次会话里刚说的事也只能会后处理，所以会后这条路无论如何都要有。两条路做同一件事，正是 red flag 里的"一件事两种做法"。

---

## 8. 规则细节

### 8.1 打卡与补签【数值为默认；补签以任务书为准，design.md §10 原列为待决】

- **达标日**：当天（孩子时区，按会话开始时间归属）所有会话的 `speaking_ms` 之和 ≥ 180,000，或 `turns` 之和 ≥ 5。只看会话行，不依赖模型，结算页立刻可算。
- **补签**：从第一个达标日开始按时间顺序折叠。一个早于今天的未达标日 d 被补签，当且仅当三个条件同时满足：**d−1 达标**（只补单独断掉的一天）、**d+1 达标**、**d 所在月份的补签卡还没用**。补签日记为 `made_up`，连续天数不中断。补签日本身不计入连续天数，也不计入累计天数。其余未达标日让连续天数清零。补签卡不跨月累积，记在断掉那天所在的月份。
- **今天**：今天还没达标不算断。如果昨天未达标、前天达标、昨天所在月的补签卡还在，就显示到前天为止的连续天数，并标 `streak_at_risk=True`（"今天练完会自动用补签卡"）。
- 补签是推导出来的，不存"已用"状态。会话行只追加不修改，所以折叠结果是稳定的。
- 下表就是 `checkin_status` 的第一批测试用例。"本月剩余"指 today 所在月份。

| # | 达标日集合 | today | streak | at_risk | total | 本月剩余 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 12/1–12/5 | 12/5 | 5 | 否 | 5 | 1 | |
| 2 | 12/1–12/4 | 12/5 | 4 | 否 | 4 | 1 | 今天还没练，不算断 |
| 3 | 12/1–12/3 | 12/5 | 3 | 是 | 3 | 1 | 12/4 断，等今天 |
| 4 | 12/1–12/3、12/5 | 12/5 | 4 | 否 | 4 | 0 | 12/4 记 made_up，不加 1 |
| 5 | 12/1–12/3、12/5–12/9、12/11 | 12/11 | 1 | 否 | 9 | 0 | 12/4 用掉 12 月的卡；12/10 再断就补不了 |
| 6 | 11/27–11/29、12/1 | 12/1 | 4 | 否 | 4 | 1 | 11/30 用 11 月的卡；12 月的卡还在 |
| 7 | 12/1–12/3、12/6 | 12/6 | 1 | 否 | 4 | 1 | 连断两天：12/4 的 d+1 未达标，12/5 的 d−1 未达标，都不补 |
| 8 | 12/1–12/3 | 12/6 | 0 | 否 | 3 | 1 | 连断两天，今天还没练 |

### 8.2 掌握与三态【默认】

- 每个技能的状态 = 最近一条证据的状态。
- **掌握** = 最近 2 条证据都是 `independent`，并且来自不同会话。
- 周报的"变化"是 before → after；本周证据少于 2 条的技能列入"仍需观察"。
- 用"最近一条"而不是"最好的一条"：退步也要能看出来。

### 8.3 待复测

- 来源：模型输出的 `new_reviews`（被纠正过的表达）。到期日由代码算：创建后 2 天到期；复测时独立说出，间隔按 4 天、7 天递增；独立说出累计 2 次就退役；复测时需要提示或示范，就退回 2 天后到期。
- `review_checks` 不要求以它为当天目标：孩子在新话题里自发用出来，也算数。这正是产品的判断标准。

---

## 9. mem0 配置方案

### 9.1 用法：`infer=False`，判断交给我们自己的那一次分析调用

mem0 2.2.1 源码里，`add(infer=True)` 走的 V3 管线只会新增记忆（`ADDITIVE_EXTRACTION_PROMPT`："Your sole operation is ADD"）。它不会更新，也不会删除，没法满足"说是下周五就更新、说别再提了就删除"。而且它要再调一次大模型，还会把原始消息存进 mem0 自己的 messages 表。

所以 mem0 在这里的角色是：**嵌入 + 持久化的向量存储 + 按 user_id 隔离**。首版会前只按时间和类型挑选（§10 Tradeoffs），语义检索留到记忆量变大时再接。增、改、删由分析那一次调用给出（已有记忆用 `m1..` 编号，防止模型编造 id，这和 mem0 内部的做法一样），然后用 `add(infer=False)`、`update`、`delete` 执行。这样一次会话只调用一次文本模型，加上几次嵌入请求。

### 9.2 配置

```python
# learning/memory.py —— 这两行必须在第一次 import mem0 之前执行
os.environ["MEM0_TELEMETRY"] = "False"     # 遥测在 import 时读取，默认开启：会多建一个 Qdrant 库、向 posthog 上报
                                           # encoded_ids，还会拉取通知的功能开关。孩子的数据不往外报
os.environ["MEM0_DIR"] = str(data_dir / "mem0")   # mem0.memory.setup 在 import 时就会 makedirs(~/.mem0)
from mem0 import Memory                    # 延迟 import，放在 MemoryBank.__init__ 里

qdrant = QdrantClient(path=str(data_dir / "memory_qdrant"))   # 进程内嵌入式 Qdrant，整个进程只有这一个 client

def _memory_for(child_id: int, api_key: str) -> Memory:      # 按 (child_id, sha256(key)[:12]) 缓存
    return Memory.from_config({
        "vector_store": {"provider": "qdrant", "config": {
            "client": qdrant,                                 # 共享 client：同一路径只能有一个本地 client（文件锁）
            "path": str(data_dir / "memory_qdrant"),          # 仅为通过 QdrantConfig 的校验（传了 client 时不使用）
            "collection_name": "vocakin_memories",
            "embedding_model_dims": config.MEMORY_DIMS,       # 512
        }},
        "embedder": {"provider": "openai", "config": {
            "api_key": api_key, "model": config.MEMORY_EMBEDDING_MODEL,   # text-embedding-3-small
            "embedding_dims": config.MEMORY_DIMS,             # 会传 dimensions=512 给 API
        }},
        "llm": {"provider": "openai", "config": {"api_key": api_key, "model": config.ANALYSIS_MODEL_OPENAI}},
                                                              # infer=False 时不会调用，只是构造时需要
        "history_db_path": ":memory:",                        # 不落盘：mem0 的 DELETE 历史会保留被删的原文，
                                                              # 落盘就违背了"别再提了"
    })
# 隔离：user_id = f"child-{child_id}"（mem0 会校验 id 不能含空白）
# 元数据：{"kind": ..., "op_key": "s123-0"}
```

- 所有调用都放进 `ThreadPoolExecutor(max_workers=1)`。mem0 本身只对 update 和 delete 加锁，本地 Qdrant 不是线程安全的。
- 传入共享 client 后，mem0 的 Qdrant 包装会把 `is_local` 置为 False，于是对本地库调用 `create_payload_index`。本地模式下这个调用无效，异常被 mem0 吞掉，影响只是一条 debug 日志。按 metadata 过滤的 `scroll` 在本地模式下由 QdrantLocal 在 Python 里逐条比对，几百条数据可以忽略。
- **不要安装** `mem0ai[nlp]` 或 `mem0ai[extras]`。没有 spaCy 时，lemmatize 和实体抽取自动退化为空操作（源码 `get_nlp_full`、`get_nlp_lemma` 加载失败返回 None）。没有 fastembed 时，BM25 关闭，只用语义检索（Qdrant 打一条警告）。装了 spaCy 反而会在运行时自动下载 `en_core_web_sm`，常驻内存还要再加上百 MB。
- Gemini 孩子在首版不启用记忆：`brief` 返回空记忆，分析给出的记忆操作也丢弃不写。

### 9.3 向量库选择

| 选项 | 额外依赖 | 结论 |
| --- | --- | --- |
| **Qdrant 本地嵌入式**（`path=`） | **无**：`qdrant-client` 是 mem0ai 的硬依赖，并且 `MemoryConfig()` 的默认值在 import 时就会导入它；grpcio 已经在 venv 里（google-genai 带进来的） | **选用**：持久化用 SQLite 文件，支持 payload 过滤，备份就是复制目录 |
| FAISS | `faiss-cpu` wheel | 不选：它不能替代 qdrant-client（后者无论如何都会被 import），只会叠加；过滤在 Python 侧做；每次写入都重写整个索引文件 |
| Chroma | chromadb（含 onnxruntime 默认嵌入、hnswlib 等一串依赖） | 不选：最重 |
| pgvector / Redis / Milvus / Elasticsearch | 需要额外跑一个服务 | 不选：460MB 可用内存放不下另一个服务 |

### 9.4 内存估计（向量部分算出来的，import 部分待实测）

- **向量与载荷**：6 个孩子 × 300 条 × 512 维 × 4 字节 ≈ 3.7 MB。QdrantLocal 把全部点读进 numpy 和 Python dict，算上载荷大约 3 倍，约 10 MB。如果用 1536 维约 30 MB，这就是选 512 维的理由。
- **import 常驻**：mem0（pydantic、openai 已加载）+ qdrant_client（大量 pydantic 模型）+ posthog 库。这一项是主要开销，**不凭印象写数字，S4 在服务器上实测**：

```bash
uv run python -c "
import re
rss=lambda: int(re.search(r'VmRSS:\s+(\d+)', open('/proc/self/status').read()).group(1))//1024
import pipecat, openai; a=rss()
import os; os.environ['MEM0_TELEMETRY']='False'; os.environ['MEM0_DIR']='/tmp/m0'
from mem0 import Memory; from qdrant_client import QdrantClient; b=rss()
c=QdrantClient(path='/tmp/q'); # 再插入 2000 个 512 维的点
print('import', b-a, 'MB; total', rss(), 'MB')"
```

- **否决阈值**：import 加上 2000 个点后增量超过 **100 MB**，就停下来请发起人决定。备选方案见 §10 的替代方案。

---

## 10. 理由（按 rationale-template）

### Problem

要在现有语音会话后面接一个学习闭环：会后分析写回 → 会前选目标、带记忆 → 打卡结算 → 家长周报。几个约束让这个形状不那么显然：

- 会话有四种结束方式，其中崩溃只能在启动时补救。
- 每个孩子用自己的 key，mem0 的 `Memory` 实例在构造时就绑定 key。
- mem0 2.x 的推断模式只会新增，不能做更新和删除。
- 本地 Qdrant 不是线程安全的，同一路径只能有一个 client。
- SQLite 是单连接、自动提交，没有迁移机制。
- `plan_session` 是同步的，又在 claim 锁里执行。
- 前端拿不到 session id。
- 求助按钮不进转写。
- `children.level` 已经由家长接口写入。
- 转写只保留 30 天，而周报和打卡要看更长的历史。
- 家长不能看到任何聊天原文。

### Usage (caller's view)

见 §1。核心是调用方只认识 `LearningLoop` 的 7 个方法：`start / stop / wake / brief / settlement / checkin / weekly`，外加 `keep_fun_card`。

### Shape

- **数据结构先行：一会话一份不可变报告**。`SessionReport` 是学习结果唯一的落库形态。三态进度、复测队列、打卡和补签、周报都是对"会话行 + 报告"的纯函数折叠（per single source of truth / derive instead of sync）。数据量是每个孩子每天约一份，一年 365 份，全量折叠是毫秒级，不需要缓存或物化表。
- **为什么不建可变表**：可变的 `review_items.due_on`、`streak`、`skill_state` 一旦有两个写入方（分析写、到期调整、家长改），就会出现 split ownership，规则会悄悄分叉。推导出来的值不可能和来源不一致。
- **不落库的周报**：规则改了，历史周报会跟着变。这里认为这是特性而不是缺陷。家长看到的永远是同一套口径。
- **报告里不存聊天原文**：证据引用在边界校验通过后就丢掉（per boundary-discipline）；只保留 `highlight` 和 `fun_card`，它们是给孩子看的《趣事集》内容。`WeeklyReport` 类型里没有任何来自转写的字符串字段，"家长看不到原文"由类型保证。
- **记忆写入走发件箱**：mem0 无法参与 SQLite 事务，也不能指定 id。所以先把要做的操作和报告在同一个事务里落库，再逐条执行、逐条删除（per make-operations-idempotent）。这张表还兼任"没结清"的信号，`brief` 据此在失败时宁可不带记忆。被删记忆的文字在 mem0 写完之后就不会留在我们的库里。
- **单一触发判据、单消费者 worker**：四种结束方式都归结为"已结束且没有终态行"。worker 按会话 id 顺序串行处理，所以同一个孩子的记忆快照和 ref 映射不会被并发写乱（per separate-before-serializing-shared-state：mem0 只有 worker 一个写入方，`brief` 只读）。
- **边界解析**：线上格式由私有的 pydantic 模型定义，schema 从它生成，不出现第二份手写 schema；`parse_analysis` 是纯函数，把行号、引用、ref、技能 id 逐条校验后转成域类型。不合格的条目丢掉，结构错误才整份拒收。模型不给任何日期和数字（到期日、占比、时长都由代码算）。
- **等级的所有权**：`children.level` 仍然是唯一的列，新增的 `level_source` 编码"谁设的"。定级只在 `default` 状态下用条件 UPDATE 写入。"是否首次"也由它推导：`level_source == 'default'`。不另设标志。
- **微目标的唯一来源**：会前选定，经 `SessionPlan` 写进 `sessions.goal`。分析读它，"连续 3 次没机会"也读它。
- **接口深度**：调用方面对 8 个方法。它们背后藏着重试和退避、发件箱、ref 映射、执行器线程模型、key 指纹缓存、补签折叠、降级策略。`progress.py` 对测试公开，对业务调用方不公开。
- **明确不做**：实时删除记忆；周报定时任务；自动升降级；Gemini 孩子的记忆；会话内落库求助按钮。

### Synthesis decision

（由 arena 填写）

### Tradeoffs accepted

- 历史报告被永久重新折叠，换取没有任何可变的进度状态和同步代码。代价是改规则（间隔、掌握判定）会追溯改变过去的周报。
- 分析未结清时新会话不带记忆和悬念，换取"别再提了"在任何时序下都不会被重新提起。代价是孩子刷新页面后的那次会话少了熟人式开场。
- 求助按钮不进转写，三态判定只看伙伴说了什么（给词 / 起头 / 示范）。换取转写表不混入非孩子语音的行（否则英文占比和轮数会被污染）。代价是孩子按了"帮我起个头"、伙伴却没起头时，会被误判为 independent。
- 崩溃恢复的会话 `speaking_ms` 为 0，只能按轮数（≥ 5）达标，换取不在会话中途增量写库。
- `highlight` 和 `fun_card` 存活超过 30 天的转写保留期，换取《趣事集》可以长期收藏。它们只在孩子端出现。
- mem0 只当存储用，增删改由我们的分析调用决定，换取一次会话只调一次文本模型，并且能真正支持更新和删除。代价是 mem0 自带的抽取提示词、去重和语义检索在首版都用不上；它在首版提供的价值主要是持久化、按孩子隔离和以后接检索的路径。
- 会前只用 `list`（scroll，不发网络请求），按 kind、时间和与悬念或目标的词重叠来挑记忆，不用 mem0 的语义检索。原因有两个：会前没有孩子的话可以当查询；所有 mem0 调用都在一个单线程执行器里，超时取消不了线程，一次挂起的嵌入请求会让所有孩子的会前组装一起排队。代价是"相关"只是词级别的；每个孩子的记忆超过几百条时再加检索。
- 会前读记忆仍然要和 worker 共用这个执行器：worker 正在写 mem0（嵌入请求）时，`list` 要排队，2.5 秒超时后本次不带记忆。mem0 的 OpenAI 客户端默认超时很长，所以 `MemoryBank` 构造 Memory 后会用 `with_options(timeout=15, max_retries=1)` 替换 `embedding_model.client`。这是对 mem0 内部属性的唯一一处改动，只发生在 memory.py 里。
- `create_app(settings, *, learning: LearningLoop | None = None)` 提供注入点；`MemoryBank` 第一次使用时才 import mem0，现有测试不受影响。
- Database 加全局写锁，换取线程池接口不会混进 `commit_analysis` 的事务。代价是写操作完全串行（个位数用户，无感）。

### Alternatives considered

1. **规范化的可变学习表**（`skill_evidence`、`review_items` 带 `due_on` 和 `status` 原地更新、`streaks` 表、`weekly_reports` 由周日定时任务生成）。它的查询最直接，周报是一次 SELECT。但每一份进度都要有写入和同步代码：复测要更新，补签要记"已用"，周报要定时任务和补跑。幂等也要逐表考虑，分析重跑时要防止证据重复插入，等于把"推导"变成了"同步"，暴露给维护者的状态更多。在个位数用户的规模下，它省下的查询成本不存在。
2. **实时删除记忆**（实时模型的函数调用 `forget(ref)`，或逐句的"忘掉意图"分类器）。会话中途就能删，竞态窗口为零。但需要往实时管线加函数调用，OpenAI 和 Gemini 的行为不同，会增加延迟风险。本次刚说的事仍然要会后处理，于是变成"两条路做一件事"。竞态窗口在本设计里已经用"未结清就不带记忆"封住。
3. **mem0 `infer=True` 管记忆、分析只管学习**（两次独立的模型调用）。职责分得更开，但 2.x 的推断模式只新增，做不了更新和删除，硬性需求无法满足；还会把原始对话再存一份进 mem0 的 SQLite。
4. **不用 mem0，记忆放 SQLite 加 numpy 余弦检索**。内存最省，代码最少，但违背已确认的"记忆用 mem0"。只作为 §9.4 否决阈值触发后的备选，需要发起人同意。

### Open questions and risks

- 补签日要不要计入连续天数和累计天数？本设计两者都不计。
- 分析永久失败（4 次）时，那次会话里的"别再提了"会丢失。要不要在家长页提示"有一次练习没能分析"，或者在下次会话的分析输入里附上失败会话的转写（30 天内还在）让它补做删除？
- 家长创建孩子时填了等级，就跳过定级闲聊，这符合预期吗？还是应该始终先定级、家长的值只作初值？
- 达标线"5 轮"明显低于"3 分钟"（5 句 "Yes!" 就能达标）。要不要改成"且"，或者把轮数提到 8 到 10？
- Gemini 孩子首版没有记忆，伙伴每次都是"初次见面"。可以接受吗？还是首版就接 mem0 的 Gemini 嵌入？
- `highlight` 要不要和转写一样 30 天后清掉（趣事卡保留）？
- import mem0 和 qdrant_client 的常驻内存增量还没实测（§9.4）。超过 100 MB 时，是回退到"SQLite + numpy"，还是削减别处的内存？
- 按本设计，首版只用到 mem0 的存储和隔离能力（抽取、去重、检索都没用上）。它带来的依赖和常驻内存还值得吗？还是在 §9.4 实测之后再决定？
- `MEMORY_DIMS=512` 一旦建集合就固定，以后改维度要迁移整个集合。现在就定 512 可以吗？
- 现有 FastAPI 同步接口在线程池里共用一个 SQLite 连接，这个风险在本模块之前就存在。本设计只为写操作加锁，读写交错的一致性问题要不要一并处理？

### Next implementation step

先写 `learning/progress.py` 的纯函数和测试（`checkin_status` 用 §8.1 的 8 个例子，`review_queue`，`choose_goal`），同时写 `data/micro_skills.json`。它们不依赖模型和 mem0，并且定下了 `SessionReport` 的最终形状，后面的 `parse_analysis` 和 `commit_analysis` 都以它为目标。

---

## 11. 与最可能的替代方案的核心差异（≤10 行）

1. 学习进度**不存可变状态**：三态、复测到期、连续天数、补签、周报都由纯函数从"会话行 + 不可变报告"推导；替代方案多半会建 `review_items` 和 `streaks` 表并原地更新，周报用定时任务落库。
2. mem0 用 **`infer=False`**，增删改由同一次分析调用给出；替代方案多半直接 `add(messages)`，但 2.x 的推断模式只会新增，做不了"更新"和"别再提了"。
3. 记忆写入走**发件箱表**，`op_key` 保证重放安全；发件箱同时充当"未结清"信号，失败时新会话宁可不带记忆。
4. "别再提了"在**会后删除**，会话内只靠提示词，不往实时管线加函数调用。
5. "首次"和"谁定的等级"用一个 `level_source` 列推导，定级用条件 UPDATE，不会覆盖家长手改的等级。
6. 向量库用 **Qdrant 本地模式加共享 client**：qdrant-client 本来就是 mem0 的硬依赖，选 FAISS 只会叠加依赖；512 维嵌入；不装 spaCy 和 fastembed；遥测在 import 前关闭。
7. 周报类型里**没有任何转写字符串**，"家长看不到原文"由类型保证，不靠约定。
