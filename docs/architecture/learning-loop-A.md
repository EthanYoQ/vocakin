# 学习闭环模块设计（候选 A）

一句话：**每次会话只落一份不可变的「复盘」（review），其余一切（三态现状、待复测队列、微目标、打卡、补签、周报）都是对「会话行 + 复盘行」的纯函数折叠，不另存状态。** 对外只有一个 `LearningLoop`，六个方法。

读过的依据：`docs/design.md`、`docs/decisions.md`、`server/vocakin/{models,db,instructions,app,config,usage}.py`、`voice/{session,transcript}.py`、`prompts/companion.md`、`web/src/{pages/Chat.tsx,api.ts}`，以及 mem0 2.2.1 源码（`memory/main.py`、`memory/telemetry.py`、`memory/notices.py`、`memory/storage.py`、`vector_stores/qdrant.py`、`utils/spacy_models.py`、`pyproject.toml`）。

---

## 1. 调用方用法

### 1.1 会话结束时（四条结束路径共用一行）

正常结束、到点收尾、被新会话顶替，都从 `run_session` 的 `finally` 落 `sessions.ended_at`；崩溃由启动时的 `close_dangling_sessions()` 补上。所以「待分析」不需要入队，它就是「已结束且没有复盘行」。调用方只负责喊一声：

```python
# app.py，offer 里
async def supervised(connection) -> None:
    try:
        await run_session(connection, plan, db, handle)
    finally:
        live_sessions.release(child.id, handle)
        learning.kick()          # 不带参数、不阻塞、可重复调用

# app.py，启动时
db.close_dangling_sessions()     # 现在同时用转写行数补 child_turns
learning = LearningLoop(db, key_of=openai_key_of, complete=openai_complete,
                        memory=ChildMemory(settings.data_dir / "memory"),
                        skills=load_micro_skills(), clock=now_utc, tz=config.CHILD_TIMEZONE)

@asynccontextmanager
async def lifespan(_app):
    learning.kick()              # 崩溃恢复：把上次没做完的接着做
    yield
    await learning.aclose()
    await webrtc.close()
```

`kick()` 没有参数，调用方传不错 id，也不用知道是哪种结束方式。

### 1.2 会话开始前

`preflight` 只做检查，不组装上下文（记忆检索要联网，不能跑两遍）。把现有 `plan_session` 拆成「检查」和「组装」：

```python
@app.get("/api/session/preflight")
def preflight(child: Annotated[Child, Depends(require_child)]) -> dict:
    ready = check_can_start(child)                     # 伙伴、key、剩余时长；失败抛中文 HTTPException
    return {"ok": True, "remaining_seconds": ready.remaining_seconds}

@app.post("/api/offer")
async def offer(...):
    ...
    async with live_sessions.claim(child.id) as handle:   # 旧会话已落库
        ready = check_can_start(child)
        brief = await learning.brief(child)                # 微目标 + 开场 + 记忆，一个调用
        plan = SessionPlan(
            child_id=child.id, provider=child.provider, api_key=ready.api_key,
            instructions=build_instructions(child, ready.persona, brief, skills),
            opening_message=opening_message(brief.opening, child),
            goal=brief.goal,                               # run_session 开始时写进 sessions.goal
            voice=ready.voice, turn_mode=child.turn_mode, remaining_seconds=ready.remaining_seconds,
        )
```

`voice/session.py` 的改动只有三处：`db.start_session(plan.child_id, now_utc(), plan.goal)`；开场用 `plan.opening_message` 代替常量 `OPENING_MESSAGE`；`db.end_session(session.id, now_utc(), recorder.child_speaking_ms, recorder.child_turns)`。会话内不读学习数据。

### 1.3 结算页

```python
@app.get("/api/me/settlement")
def settlement(child: Annotated[Child, Depends(require_child)]) -> SettlementView:
    return settlement_view(learning.settlement(child))   # 域类型 → 接口模型，在边界转

@app.put("/api/me/cards/{session_id}/{card_no}")
def keep_card(session_id: int, card_no: int, body: KeepBody, child: ...) -> dict:
    learning.keep_card(child, session_id, card_no, kept=body.kept)
    return {"ok": True}

@app.get("/api/me/cards")
def fun_book(child: ...) -> list[CardView]:
    return [card_view(c) for c in learning.fun_book(child)]
```

前端（`Chat.tsx` 新增阶段 `settled`）：`RTVIEvent.Disconnected` 后请求 `/api/me/settlement`。打卡部分立即可用；`recap.state == "pending"` 时每 2 秒重取，最多 20 次，之后显示「趣事卡稍后送到」。

### 1.4 家长周报与日历

```python
@app.get("/api/children/{child_id}/report")
def weekly_report(child: Annotated[Child, Depends(owned_child)], week_of: date | None = None) -> WeeklyReportView:
    return report_view(learning.weekly_report(child, week_of))   # 缺省 = 最近一个完整周（周一到周日，孩子时区）

@app.get("/api/children/{child_id}/checkin")
def checkin(child: Annotated[Child, Depends(owned_child)]) -> CheckinView:
    return checkin_view(learning.checkin(child))
```

周报读时现算，不落表、不要定时任务。

### 1.5 纯函数的用法（测试直接调，不起库）

```python
progress = fold_progress(records)                                   # 三态现状、待复测、目标历史
goal = choose_goal(progress, level="L2", needs_placement=False, skills=skills, today=date(2026, 12, 9))
status = checkin(qualified_days={date(2026, 12, 1), date(2026, 12, 3)}, today=date(2026, 12, 4))
assert status.streak == 2 and status.makeup_days == (date(2026, 12, 2),)
report = weekly_report(records, sessions, week_start=date(2026, 11, 30), skills=skills, tz=tz)
```

---

## 2. 类型草图

域类型按仓库约定放进 `server/vocakin/models.py`（「所有模块只认这里的类型」；`db.py` 也要用它们，放进 `learning/` 会成环）。

```python
# ── models.py 新增 ────────────────────────────────────────────────────────────
EvidenceState = Literal["independent", "prompted", "modelled"]   # 独立说出 / 提示后说出 / 示范后复述
LevelSource = Literal["default", "placement", "parent"]          # 等级是谁定的；default = 还没定级

@dataclass(frozen=True)
class MicroSkill:
    id: str                 # "L2-04"
    level: Level
    name: str
    example: str
    how_to_elicit: str      # 写进伙伴指令的英文提示

# 今日微目标。「是否首次」不是布尔值，是 Goal 的一个分支：还没定级就只能拿到 PlacementGoal。
@dataclass(frozen=True)
class PlacementGoal: ...
@dataclass(frozen=True)
class RetestGoal:
    retest_id: str
    expression: str
@dataclass(frozen=True)
class SkillGoal:
    skill_id: str
@dataclass(frozen=True)
class FreeTalkGoal: ...     # 本级技能都已掌握，或该孩子不支持分析（Gemini）
Goal = PlacementGoal | RetestGoal | SkillGoal | FreeTalkGoal

# 开场方式
@dataclass(frozen=True)
class Greet: ...
@dataclass(frozen=True)
class FollowUp:
    cliffhanger: str        # 上次的明日悬念
@dataclass(frozen=True)
class Resume:
    tail: tuple[TranscriptLine, ...]   # 刚断开的那次会话的最后几句，接着聊，不重新打招呼
Opening = Greet | FollowUp | Resume

@dataclass(frozen=True)
class SessionBrief:
    goal: Goal
    opening: Opening
    memories: tuple[str, ...]          # 只有文本；mem0 的 id 不出 memory.py

# Session 增加两个字段
@dataclass(frozen=True)
class Session:
    id: int; child_id: int; started_at: datetime; ended_at: datetime | None
    child_speaking_ms: int
    child_turns: int                   # 新：孩子说了几轮（转写只留 30 天，打卡不能靠它）
    goal: Goal | None                  # 新：本次微目标；S4 之前的旧会话为 None
# Child 增加 level_source: LevelSource

# ── 复盘：一次会话的分析结论，写入后不再修改 ─────────────────────────────────
@dataclass(frozen=True)
class SkillEvidence:
    skill_id: str
    state: EvidenceState

@dataclass(frozen=True)
class RetestResult:
    retest_id: str
    state: EvidenceState

@dataclass(frozen=True)
class NewExpression:                   # 这次被提示或示范过的表达 → 进入待复测
    expression: str
    skill_id: str | None
    state: Literal["prompted", "modelled"]

@dataclass(frozen=True)
class FunCard:
    title: str                         # 夸张的英文标题
    summary: str                       # 一句摘要

@dataclass(frozen=True)
class Review:
    session_id: int
    child_id: int
    day: date                          # 孩子时区里会话开始的那天
    goal: Goal
    goal_used: bool                    # 这次有没有机会用到微目标（5.3 第 3 条要看它）
    evidence: tuple[SkillEvidence, ...]
    retest_results: tuple[RetestResult, ...]
    new_expressions: tuple[NewExpression, ...]
    cards: tuple[FunCard, ...]
    highlight: str | None              # 高光句：从转写里按行号原样取的孩子原话
    cliffhanger: str | None
    placement: Level | None            # 只有 goal 是 PlacementGoal 时才可能非空
    english_ratio: float | None        # 纯函数从转写算，不问模型
    child_questions: int               # 主动提问次数，模型判断

NoReviewReason = Literal["too_short", "failed", "unsupported", "legacy"]

@dataclass(frozen=True)
class NoReview:                        # 这次会话不会有复盘，原因是终态
    session_id: int
    child_id: int
    day: date
    reason: NoReviewReason

# 记忆操作：分析的产物，放在发件箱里，应用成功后清空
@dataclass(frozen=True)
class Remember:
    text: str
    lasting: bool                      # False = 近期的事，21 天后自然淡忘（mem0 的 expiration_date）
@dataclass(frozen=True)
class Revise:
    memory_id: str
    text: str
@dataclass(frozen=True)
class Forget:
    memory_id: str
MemoryOp = Remember | Revise | Forget

# ── 折叠出来的读模型（都不落库）────────────────────────────────────────────
@dataclass(frozen=True)
class RetestItem:
    id: str                            # "{来源 session_id}-{序号}"，复盘不可变所以稳定
    expression: str
    skill_id: str | None
    due_on: date
    attempts: int                      # 已复测次数

@dataclass(frozen=True)
class Progress:
    standing: Mapping[str, EvidenceState]     # 每个微技能的现状（最近 3 条证据的多数，平局取最近）
    mastered: frozenset[str]                  # 至少 2 个不同日子独立说出，且最近一条是独立说出
    open_retests: tuple[RetestItem, ...]      # 按到期日升序
    goal_history: tuple[tuple[Goal, bool], ...]  # (目标, 是否用到)，旧的在前
    last_cliffhanger: str | None              # 见 fold_progress 的说明：不往前回溯

@dataclass(frozen=True)
class DayTotal:
    day: date
    speaking_ms: int
    child_turns: int
    total_seconds: int

@dataclass(frozen=True)
class Checkin:
    today: DayTotal                    # 今天的进度（没练过也有，全 0）
    today_done: bool
    streak: int                        # 当前连续段里的达标天数；补签日接续但不加数
    total_days: int                    # 累计达标天数，断签不清零
    qualified_days: tuple[date, ...]   # 日历用
    makeup_days: tuple[date, ...]      # 自动补签用掉的日子
    makeup_left_this_month: bool

@dataclass(frozen=True)
class CardInBook:
    session_id: int
    card_no: int
    card: FunCard
    kept: bool

@dataclass(frozen=True)
class RecapPending: ...                # 分析还在跑，前端轮询
@dataclass(frozen=True)
class RecapReady:
    cards: tuple[CardInBook, ...]
    highlight: str | None
    cliffhanger: str | None
@dataclass(frozen=True)
class RecapNone:
    reason: NoReviewReason | Literal["no_session"]
Recap = RecapPending | RecapReady | RecapNone

@dataclass(frozen=True)
class Settlement:
    checkin: Checkin                   # 立即可得，不依赖模型
    recap: Recap

# 周报：字段里没有任何来自转写的自由文本，只有数字、技能 id 和三态
SkillVerdict = Literal["improved", "steady", "slipped", "watch"]   # watch = 仍需观察（本周证据不足 2 条）

@dataclass(frozen=True)
class SkillChange:
    skill_id: str
    before: EvidenceState | None       # 本周开始前的现状
    after: EvidenceState | None        # 本周结束时的现状
    counts: Mapping[EvidenceState, int]   # 本周各状态的次数
    verdict: SkillVerdict

@dataclass(frozen=True)
class WeeklyReport:
    week_start: date
    practice_days: int
    total_seconds: int
    speaking_ms: int
    english_ratio: float | None        # 本周各次复盘按孩子开口时长加权
    child_questions: int
    skills: tuple[SkillChange, ...]
    next_focus: tuple[str, ...]        # 1 到 2 个技能 id
```

---

## 3. 函数签名

### 3.1 外壳：`learning/__init__.py`

```python
Completer = Callable[[str, str, str, dict], Awaitable[str]]
"""(api_key, system, user, json_schema) -> 模型返回的 JSON 文本。生产实现用 openai.AsyncOpenAI 的结构化输出；测试传假的。"""

class LearningLoop:
    """学习闭环的唯一入口。app.py 只认这个类；分析、解析、重试、记忆发件箱、mem0 都藏在后面。"""

    def __init__(self, db: Database, *, key_of: Callable[[Child], str | None], complete: Completer,
                 memory: "ChildMemory", skills: Mapping[str, MicroSkill],
                 clock: Callable[[], datetime], tz: tzinfo): ...
        # key_of 返回该孩子可用于分析和记忆的 OpenAI key；厂商不是 openai、没配 key、解不开都返回 None

    def kick(self) -> None:
        """有活就干：每个有未完成工作的孩子保证有且只有一个后台任务。幂等，不阻塞。
        不变量：同一孩子的会话按 id 顺序逐个复盘；同一会话的复盘行最多一份。"""
        raise NotImplementedError

    async def brief(self, child: Child) -> SessionBrief:
        """开会话前调用。读已提交的复盘 + 最近一次会话，算微目标和开场，再取记忆。
        不变量：该孩子只要有一条会话没有复盘行（含强制断开后仍未落 ended_at 的旧会话），
        或记忆发件箱未清空，memories 就为空。
        任何失败（mem0、网络）都降级为不带记忆，不抛给调用方。"""
        raise NotImplementedError

    def settlement(self, child: Child) -> Settlement:
        """recap 取今天（孩子时区）最近一次孩子开过口的会话：还没有复盘行 → RecapPending；
        Review → RecapReady；NoReview → RecapNone(reason)；今天没有这样的会话 → RecapNone("no_session")。
        刷新产生的零发言碎片不会盖掉前一段的趣事卡。"""
        raise NotImplementedError

    def keep_card(self, child: Child, session_id: int, card_no: int, *, kept: bool) -> None:
        """收进或移出《趣事集》。卡不属于该孩子或不存在时抛 LookupError。"""
        raise NotImplementedError

    def fun_book(self, child: Child) -> list[CardInBook]:
        raise NotImplementedError

    def checkin(self, child: Child) -> Checkin:
        raise NotImplementedError

    def weekly_report(self, child: Child, week_of: date | None = None) -> WeeklyReport:
        raise NotImplementedError

    async def aclose(self) -> None:
        """取消后台任务。没做完的下次启动 kick() 接着做。"""
        raise NotImplementedError

    # ── 内部 ──
    async def _drain(self, child_id: int) -> None:
        # TODO 伪代码
        # loop:
        #   for (session_id, ops) in db.pending_memory_ops(child_id):       # 先清发件箱
        #       await memory.apply(child_id, key, session_id, ops); db.clear_memory_ops(session_id)
        #   session = db.next_unreviewed_session(child_id)                  # ended_at 非空且无复盘行，id 最小
        #   if session is None: return
        #   await self._review(child, session)
        raise NotImplementedError

    async def _review(self, child: Child, session: Session) -> None:
        # TODO 伪代码
        # lines = db.transcript(session.id)
        # if key is None:                      save NoReview("unsupported"); return
        # if 孩子的转写是 0 行:                save NoReview("too_short");   return   # 只有孩子一句没说才短路；
        #                                       一句「这件事别再提了」也要进分析，否则这次删除会丢
        # if db.begin_review_attempt(session.id) > MAX_REVIEW_ATTEMPTS:      save NoReview("failed"); return
        # inp = AnalysisInput(session, lines, child.level, fold_progress(db.review_records(child.id)).open_retests,
        #                     await memory.snapshot(child.id, key), skills)
        # raw = await complete(key, *build_analysis_prompt(inp), ANALYSIS_SCHEMA)
        # review, ops = parse_analysis(raw, inp, day)          # AnalysisError → 退避后重试，仍计入 attempts
        # db.save_review(review, ops)                          # 单事务；已存在则什么都不做
        raise NotImplementedError
```

### 3.2 分析边界：`learning/analysis.py`

```python
@dataclass(frozen=True)
class AnalysisInput:
    session: Session
    lines: tuple[TranscriptLine, ...]
    level: Level
    open_retests: tuple[RetestItem, ...]
    memories: tuple["StoredMemory", ...]     # 提示词里用 1..N 的序号指代，不暴露 mem0 的 UUID
    skills: Mapping[str, MicroSkill]

class AnalysisError(Exception):
    """模型输出的形状不对。会重试。"""

ANALYSIS_SCHEMA: dict   # 第 6 节的 JSON Schema，随 complete() 传给模型做严格结构化输出

def build_analysis_prompt(inp: AnalysisInput) -> tuple[str, str]:
    """(system, user)。system 来自 prompts/analysis.md；user 是带行号的转写、技能表、未结清的复测项、带序号的记忆。"""
    raise NotImplementedError

def parse_analysis(raw: str, inp: AnalysisInput, day: date) -> tuple[Review, tuple[MemoryOp, ...]]:
    """唯一认识模型 JSON 的地方。形状错 → AnalysisError。
    引用错（不存在的技能 id、没给过的复测 id、越界的记忆序号、不是孩子说的行号）→ 丢掉那一条并记日志。
    highlight 按行号从 inp.lines 原样取，模型写不出孩子没说过的话。
    new_expression 与某个未结清复测项同文（忽略大小写）→ 改记为该项的 RetestResult。
    placement 仅在 inp.session.goal 是 PlacementGoal 时保留。"""
    raise NotImplementedError

def english_ratio(lines: Sequence[TranscriptLine]) -> float | None:
    """孩子的话里，英文词数 /（英文词数 + 汉字数）。孩子没说话返回 None。"""
    raise NotImplementedError
```

### 3.3 纯规则：`learning/progress.py` 与 `learning/checkin.py`

```python
# progress.py —— 三态、复测、微目标、周报的全部规则。不碰库、不碰时钟。
RETEST_INTERVALS_DAYS = (2, 4, 7)       # 第 n 次复测未独立说出后，隔多少天再测；超出取最后一个
GOAL_NO_CHANCE_LIMIT = 3                # 5.3 第 3 条
RESUME_WINDOW = timedelta(minutes=10)   # 上次会话结束不到这么久就算「接着聊」
RESUME_TAIL_LINES = 8

def fold_progress(records: Sequence[Review | NoReview]) -> Progress:
    """按 session_id 升序折叠。NoReview 只影响 last_cliffhanger，其余忽略。复测项的生命周期全在这里：
    NewExpression → 开一项，due = day + 间隔[0]；
    RetestResult 独立说出 → 结清；否则 attempts+1，due = 那天 + 间隔[attempts]；
    同一复测目标连续 GOAL_NO_CHANCE_LIMIT 次没机会用到 → 到期日顺延一个间隔，attempts 不变（5.3 第 3 条）。
    last_cliffhanger = 最近一条「孩子开过口」的记录（Review，或 reason 不是 too_short/legacy 的 NoReview）的悬念；
    那条是 NoReview 就为 None，不回溯到更早的复盘。否则分析失败时会拿更早的悬念去问可能已被要求别提的事。"""
    raise NotImplementedError

def choose_goal(progress: Progress, *, level: Level, needs_placement: bool,
                skills: Mapping[str, MicroSkill], today: date, resume: Goal | None = None) -> Goal:
    """resume 非空（接着聊）→ 原样沿用。needs_placement → PlacementGoal。
    否则候选顺序：到期的复测项（最早到期在前）→ 本级按清单顺序第一个未掌握的技能 → FreeTalkGoal。
    复测项的「3 次没机会」已在 fold_progress 里折算成到期日顺延，这里不用再管。
    技能目标连续 3 次没用到 → 歇 3 次会话：goal_history 最近 3 条里出现过别的目标之前，跳过它取下一个技能。"""
    raise NotImplementedError

def choose_opening(last: Session | None, tail: Sequence[TranscriptLine],
                   last_cliffhanger: str | None, now: datetime) -> Opening:
    """上次会话结束距今不到 RESUME_WINDOW 且有转写 → Resume；否则有悬念 → FollowUp；否则 Greet。"""
    raise NotImplementedError

def weekly_report(records: Sequence[Review | NoReview], sessions: Sequence[Session], *, week_start: date,
                  skills: Mapping[str, MicroSkill], tz: tzinfo) -> WeeklyReport:
    """before = fold_progress(本周之前的复盘).standing，after = fold_progress(到本周末为止).standing。
    本周证据不足 2 条的技能 verdict = "watch"。next_focus 取周末状态下 choose_goal 的前两个候选对应的技能。"""
    raise NotImplementedError

# checkin.py —— 出勤规则
CHECKIN_SPEAKING_MS = 180_000
CHECKIN_TURNS = 5

def day_totals(sessions: Iterable[Session], tz: tzinfo) -> dict[date, DayTotal]:
    """会话算在它开始的那一天（孩子时区）。与 usage.py 的跨零点拆分不同：那是算钱，这是算「哪天来过」。"""
    raise NotImplementedError

def is_qualified(total: DayTotal) -> bool:
    raise NotImplementedError

def checkin(qualified_days: Set[date], today: date, today_total: DayTotal | None = None) -> Checkin:
    """从第一个达标日逐日走到昨天。缺的那天：前一天是达标日（连续段还活着）且该日所在月份的补签没用过
    → 用掉并接续；否则连续段清零。已经断了的日子不消耗补签，免得每月白用一张。
    今天没达标不算缺（今天还没过完）。补签是推导出来的，不存「已使用」。"""
    raise NotImplementedError
```

### 3.4 记忆：`learning/memory.py`

```python
@dataclass(frozen=True)
class StoredMemory:
    id: str            # mem0 的 UUID，只在 memory.py 和发件箱里出现
    text: str

class ChildMemory:
    """mem0 的全部用法都在这个文件里。每个孩子一个目录、一个常开的本地 Qdrant 客户端、一把锁；
    Memory 对象每次操作现建（绑当时的 key），用完 close。"""

    def __init__(self, root: Path):
        # 在这里设 MEM0_TELEMETRY=False 和 MEM0_DIR（必须早于首次 import mem0；import 放在方法里）
        raise NotImplementedError

    async def recall(self, child_id: int, api_key: str, query: str | None, limit: int = 8) -> tuple[str, ...]:
        """开场用。有 query 就语义检索（一次嵌入请求），再补最近更新的几条，去重截断。
        整个调用限时 3 秒，含等锁；超时返回空，后台线程跑完才放锁。"""
        raise NotImplementedError

    async def snapshot(self, child_id: int, api_key: str, limit: int = 200) -> tuple[StoredMemory, ...]:
        """分析用：现有记忆（不含已过期），最近更新在前。纯本地读，不联网。
        get_all 的顺序是 Qdrant scroll 的顺序，不是时间顺序，所以先取全（top_k=1000）再按 updated_at 排序截断。"""
        raise NotImplementedError

    async def apply(self, child_id: int, api_key: str, session_id: int, ops: Sequence[MemoryOp]) -> None:
        """幂等。Remember 写入时带 metadata {"op": "s{session_id}:{序号}"}，应用前先列出已带该标记的记忆并跳过；
        Revise 是覆盖写；Revise 和 Forget 遇到「不存在」都视为已完成
        （mem0 的 update 和 delete 对不存在的 id 都抛 ValueError）。"""
        raise NotImplementedError

    def erase(self, child_id: int) -> None:
        """关掉该孩子的客户端，删掉整个记忆目录。"""
        raise NotImplementedError
```

### 3.5 `instructions.py` 与 `db.py` 的变化

```python
# instructions.py
def build_instructions(child: Child, persona: Persona, brief: SessionBrief,
                       skills: Mapping[str, MicroSkill], template: str | None = None) -> str:
    raise NotImplementedError

def opening_message(opening: Opening, child: Child) -> str:
    """代替常量 OPENING_MESSAGE。Greet / FollowUp / Resume 各一句方括号指令。"""
    raise NotImplementedError

def goal_text(goal: Goal, skills: Mapping[str, MicroSkill]) -> str:
    """match goal，四个分支各一段英文。PlacementGoal = 由易到难提问、孩子吃力就停、绝不说这是测试。
    RetestGoal = 不要自己说出这个词，把话题引到需要它的新情境。"""
    raise NotImplementedError

# db.py（Database 的方法）
def start_session(self, child_id: int, started_at: datetime, goal: Goal) -> Session:
    raise NotImplementedError
def end_session(self, session_id: int, ended_at: datetime, child_speaking_ms: int, child_turns: int) -> None:
    raise NotImplementedError
def sessions_of(self, child_id: int) -> list[Session]:
    raise NotImplementedError
def last_session(self, child_id: int) -> Session | None:
    raise NotImplementedError
def next_unreviewed_session(self, child_id: int) -> Session | None:
    """ended_at 非空且没有复盘行的会话里 id 最小的。"""
    raise NotImplementedError
def children_with_work(self) -> list[int]:
    """有可复盘会话或发件箱未清的孩子。"""
    raise NotImplementedError
def begin_review_attempt(self, session_id: int) -> int:
    """review_attempts 先加一再返回，崩溃也不丢。"""
    raise NotImplementedError
def save_review(self, record: Review | NoReview, ops: Sequence[MemoryOp] = ()) -> bool:
    """一个事务：INSERT session_reviews ... ON CONFLICT(session_id) DO NOTHING；没插进去返回 False，不做后续。
    record.placement 非空 → UPDATE children SET level=?, level_source='placement'
                             WHERE id=? AND level_source='default'。"""
    raise NotImplementedError
def review_records(self, child_id: int) -> list[Review | NoReview]:
    """按 session_id 升序。"""
    raise NotImplementedError
def memory_settled(self, child_id: int) -> bool:
    """该孩子的每条会话都有复盘行（未结束的也算没有），且没有未清的发件箱。"""
    raise NotImplementedError
def pending_memory_ops(self, child_id: int) -> list[tuple[int, tuple[MemoryOp, ...]]]:
    raise NotImplementedError
def clear_memory_ops(self, session_id: int) -> None:
    raise NotImplementedError
def set_card_kept(self, session_id: int, card_no: int, kept: bool) -> None:
    raise NotImplementedError
def kept_cards(self, child_id: int) -> set[tuple[int, int]]:
    raise NotImplementedError
```

复盘在库里是一列 JSON。它的编解码（`Review` ↔ JSON，带 `"v": 1`）只在 `db.py` 里，和模型的 JSON 是两种格式：模型那份有行号和序号，库里这份是解析完的域类型。

---

## 4. 模块图

```text
server/vocakin/
  models.py              改  新增第 2 节的域类型；Session、Child 加字段
  db.py                  改  迁移、会话加列、session_reviews、kept_cards、复盘 JSON 编解码
  instructions.py        改  build_instructions 接 SessionBrief；goal_text；opening_message
  app.py                 改  check_can_start / offer 组装；4 组新接口；lifespan 里 kick
  config.py              改  OPENAI_ANALYSIS_MODEL、OPENAI_EMBEDDING_MODEL、MICRO_SKILLS_PATH、ANALYSIS_PROMPT_PATH
  voice/session.py       改  SessionPlan 加 goal、opening_message；end_session 带 child_turns
  voice/transcript.py    改  TranscriptRecorder 加 child_turns 计数
  prompts/companion.md   改  加「孩子说别再提 → 答应、换话题、本次不再提」一条
  prompts/analysis.md    新  分析的 system 提示词
  data/micro_skills.json 新  附录 A1 的 22 条
  learning/
    __init__.py          新  LearningLoop（外壳：读库、调纯函数、触发、重试、发件箱）
    analysis.py          新  提示词组装、ANALYSIS_SCHEMA、parse_analysis、english_ratio
    progress.py          新  纯函数：fold_progress、choose_goal、choose_opening、weekly_report
    checkin.py           新  纯函数：day_totals、is_qualified、checkin
    memory.py            新  ChildMemory（mem0 封装）
web/src/
  api.ts                 改  SettlementView、CheckinView、CardView、WeeklyReportView
  pages/Chat.tsx         改  断开后进入 settled 阶段
  pages/Settlement.tsx   新  打卡、趣事卡（收 / 不收）、高光句、明日悬念
  pages/Parent.tsx       改  周报与日历
```

调用链最长三层：`app.py → learning/__init__.py → (progress | checkin | analysis | memory | db)`。五个文件按「知道什么」分，不按执行先后分：`progress.py` 同时服务会前（选目标）、会后（给分析提供未结清的复测项）和周报，因为它们用的是同一套三态规则。

---

## 5. SQLite 表变更

`db.py` 现在只有 `CREATE TABLE IF NOT EXISTS`，没有迁移。加一个 `PRAGMA user_version` 驱动的迁移列表，这是第 1 版：

```sql
-- 迁移 1
ALTER TABLE sessions ADD COLUMN child_turns INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN goal TEXT;                              -- Goal 的 JSON；旧会话为 NULL
ALTER TABLE sessions ADD COLUMN review_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE children ADD COLUMN level_source TEXT NOT NULL DEFAULT 'default';

CREATE TABLE session_reviews (
    session_id   INTEGER PRIMARY KEY REFERENCES sessions(id),   -- 一次会话最多一份，幂等靠它
    child_id     INTEGER NOT NULL REFERENCES children(id),
    day          TEXT NOT NULL,                                 -- YYYY-MM-DD，孩子时区
    outcome      TEXT NOT NULL,                                 -- ok | too_short | failed | unsupported | legacy
    review       TEXT,                                          -- outcome = ok 时的 Review JSON（v1）
    memory_ops   TEXT,                                          -- 记忆发件箱；应用完置 NULL
    created_at   TEXT NOT NULL
);
CREATE INDEX session_reviews_child ON session_reviews(child_id, session_id);

CREATE TABLE kept_cards (                                       -- 孩子的决定，和分析结论分开存
    session_id INTEGER NOT NULL REFERENCES session_reviews(session_id),
    card_no    INTEGER NOT NULL,
    PRIMARY KEY (session_id, card_no)
);

-- S4 之前的会话没有微目标，标成终态，免得启动时去分析它们
INSERT INTO session_reviews (session_id, child_id, day, outcome, created_at)
SELECT id, child_id, substr(started_at, 1, 10), 'legacy', started_at FROM sessions WHERE ended_at IS NOT NULL;
```

`close_dangling_sessions()` 增加一句：`child_turns = (SELECT COUNT(*) FROM transcript_lines WHERE session_id = sessions.id AND speaker = 'child')`。崩溃时 `child_speaking_ms` 丢了（它在 recorder 的内存里），但轮数能从转写补回来，「5 轮」这条达标线仍然有效。

家长改等级的接口（`PATCH /api/children/{id}` 带 `level`、`POST /api/children` 显式带 `level`）同时写 `level_source = 'parent'`。

**设计文档 8.5 列的「微技能证据」「待复测项」「趣事卡」三张表不建。** 它们是 `session_reviews.review` 的投影。**没有打卡表、补签表、周报表、任务队列表。**

数据归属（每份状态一个写入者）：

| 状态 | 唯一写入者 | 其他人怎么用 |
| --- | --- | --- |
| `sessions`（含 `goal`、`child_turns`） | `voice/session.py` 经 `db.start_session` / `end_session` | 只读 |
| `session_reviews.review` | `LearningLoop._review` 经 `db.save_review`，写一次 | 只读、折叠 |
| `session_reviews.memory_ops` | 同上写入；`_drain` 清空 | 无 |
| `kept_cards` | `LearningLoop.keep_card` | 读时与复盘里的卡合并 |
| `children.level` | 家长接口；定级只在 `level_source='default'` 时写一次 | 只读 |
| mem0 目录 | `ChildMemory.apply` | `recall` / `snapshot` 只读 |

---

## 6. 分析提示词的输出 JSON

输入给模型的 user 消息（示意）：

```text
Child level: L2. Today's goal: retest r2 ("rehearsed").
Skills: L1-01 Yes/No plus one more word | L1-02 ... （全部 22 条，id + 英文名）
Open retests: r1 "went to" | r2 "rehearsed"
Memories: 1. Has a school show next Friday | 2. Best friend is Amy | 3. Has a hamster named Coco
Transcript:
1 companion: Hi Kiki! How did the show go?
2 child: It was... 我们昨天排练了
3 companion: Rehearsed.
4 child: We rehearsed yesterday.
...
```

模型输出（严格结构化输出，所有字段必填，可为空数组或 null）：

```json
{
  "goal_used": true,
  "skill_evidence": [
    {"skill_id": "L2-03", "state": "prompted", "line": 4}
  ],
  "retest_results": [
    {"retest_id": "r2", "state": "prompted", "line": 4}
  ],
  "new_expressions": [
    {"expression": "in the end", "skill_id": "L3-03", "state": "modelled", "line": 18}
  ],
  "fun_cards": [
    {"title": "Right Teacher, Wrong Room!", "summary": "The math teacher walked into the wrong classroom and started the lesson."}
  ],
  "highlight_line": 22,
  "cliffhanger": "Tomorrow, tell me what the dragon costume looks like!",
  "placement": null,
  "child_questions": 2,
  "memory": {
    "remember": [{"text": "Will play the dragon in the school show", "lasting": false}],
    "revise":   [{"memory": 1, "text": "Has a school show next Friday (not this Friday)"}],
    "forget":   [3]
  }
}
```

约定：

- `state` 取 `independent | prompted | modelled`。判定写在提示词里：伙伴没给词也没给句子开头 = independent；给了词或开头后孩子说出 = prompted；伙伴说了整句后孩子跟着说 = modelled。
- `line` 必须是孩子说的那一行。它只用于解析时校验，不入库（转写 30 天后清掉）。
- `highlight_line` 是行号。高光句由解析器从转写里原样取。
- `placement` 只在定级闲聊时填，其余为 null；即使模型填了，解析器也按 `goal` 丢掉。
- `memory.forget`：孩子说「别再提了」「忘掉这件事」时，列出相关记忆的序号；同时提示词要求趣事卡、高光句、明日悬念都不碰这件事。
- `memory.revise`：孩子纠正了旧说法（「是下周五」）。
- `memory.remember`：只记能当明天开口理由的事（兴趣、期待的事、没讲完的故事、常提的人）。`lasting=false` 是有时效的事。
- 到期日、复测次数、三态现状、打卡，模型一概不输出，都是代码算。

---

## 7. 触发与幂等

**触发只有一种：`kick()`。** 它查 `children_with_work()`，给每个还没有后台任务的孩子起一个 `_drain`。会话结束后调一次，启动时调一次。四条结束路径汇到同一个事实（`sessions.ended_at` 非空且没有复盘行），不各自入队。

**一次复盘分三段，各自幂等：**

| 段 | 做什么 | 跑两次 | 中途崩溃 |
| --- | --- | --- | --- |
| 1 模型调用 | 唯一不确定的一步 | 进程内每孩子一个任务，不会并发；即使发生，第 2 段的主键挡住，只浪费一次调用 | 什么都没落库，下次 `kick` 重做。`review_attempts` 先加一后调用，3 次后落 `failed` 终态，不会每次启动都重试到死 |
| 2 写 SQLite | `save_review` 一个事务：复盘行 + 发件箱 + 定级 | `ON CONFLICT DO NOTHING`，后到的整笔作废 | 事务回滚，等于没发生 |
| 3 应用记忆 | 事务外的第二个存储 | 每条 Remember 带 `op` 标记，已有就跳过；Revise 覆盖；Forget 不存在即完成 | 发件箱还在，下次 `_drain` 先清它 |

**分析没跑完孩子又开新会话：**

- 新会话不等分析。`brief()` 只读已提交的复盘。
- 上次会话结束不到 10 分钟 → `Resume`：带上那次转写的最后 8 句，沿用同一个微目标，伙伴不重新打招呼。这条规则不看分析是否完成，所以「刷新页面」的体验稳定。
- **记忆闸门：只要该孩子有任何一条会话没有复盘行，或发件箱未清，`memories` 为空。** 「没有复盘行」包含 `claim` 两次超时后仍未落 `ended_at` 的旧会话。
- **悬念不回溯：** `FollowUp` 只用「最近一次孩子开过口的会话」的悬念；那次没有成功的复盘，就退回 `Greet`。
- 这两条合起来的效果：在删除生效前，被要求别提的那件事既进不了记忆，也进不了开场。闸门挡不住的只剩一种情况，见下面「分析三次都失败」。
- 新会话 N+1 的复盘排在 N 之后做，折叠顺序不乱。

**「这件事别再提了」：会后删，不做实时删。**

- 当次会话里：`companion.md` 加一条规则，伙伴答应、换话题、不追问（附录 A3 第 9 条）。这件事本来就在它的上下文里，不需要删库才能不提。
- 会后：分析输出 `memory.forget`，经发件箱删除。
- 两者之间：记忆闸门。
- 不做实时删的原因：实时管线里没有孩子话的语义理解环节（决策记录：mem0 不挂实时管线）。要实时删就得给 OpenAI 和 Gemini 两套实时服务各接一遍函数调用，再在语音回合中间做一次嵌入检索；而孩子真正在意的不变量「它不再提这件事」已由上面三条保证。

**其他时序：**

- 两个孩子同时结束：各自一个任务、各自一把记忆锁，互不等待。
- 家长在分析期间换了 key：`_review` 每次现取 `key_of(child)`，`ChildMemory` 每次现建 `Memory`，不缓存旧 key。
- 定级迟到：`UPDATE ... WHERE level_source='default'`，家长已经手改过就不覆盖。
- 首次会话连不上或孩子一句没说：落 `too_short`，`level_source` 仍是 `default`，下次还是定级闲聊。孩子只说了一两句时分析照跑，`placement` 多半为 null，下次同样还是定级闲聊。
- 分析三次都失败：落 `failed`。闸门随之打开，这次会话里若有「别再提了」，对应的记忆还在，之后可能被带进指令。这是已知缺口，写错误日志；见「Open questions and risks」。
- Gemini 孩子：`key_of` 返回 None → 复盘落 `unsupported`，微目标恒为 `FreeTalkGoal`（不是 `PlacementGoal`），不带记忆。打卡、结算页的打卡部分、周报的概况数字照常。

---

## 8. mem0 配置方案

### 8.1 怎么用 mem0

**只用它的存储、嵌入和检索，不用它的抽取。** `add(..., infer=False)`。依据（mem0 2.2.1 `memory/main.py` `_add_to_vector_store`）：

- `infer=True` 的管线只产出 ADD（`ADDITIVE_EXTRACTION_PROMPT`），做不了「是下周五」的更新和「别再提了」的删除。
- 它要多一次 LLM 调用，而我们的分析已经读完了整段转写。
- 它会把原始消息存进自己的 `history.db` 的 `messages` 表（`save_messages`，每个范围留最近 10 条），这是转写的第二份拷贝，不受 30 天保留期管。`infer=False` 路径不存。

所以记忆的增、改、删都由分析 JSON 给出，引用带序号的现有记忆；mem0 负责落向量、按 `user_id` 隔离、检索和过期。

### 8.2 向量库：本地 Qdrant（嵌入式，按路径）

```python
# learning/memory.py
class ChildMemory:
    def __init__(self, root: Path):
        self._root = root
        os.environ.setdefault("MEM0_TELEMETRY", "False")          # mem0 在 import 时读这两个变量，
        os.environ.setdefault("MEM0_DIR", str(root / "_mem0"))     # 所以 import mem0 放在 _open 里，晚于这里
        self._clients: dict[int, "QdrantClient"] = {}              # 每孩子一个，进程内常开
        self._locks: dict[int, asyncio.Lock] = {}                  # 每孩子一把

    def _open(self, child_id: int, api_key: str) -> "mem0.Memory":
        from mem0 import Memory                                    # Gemini 孩子和大多数测试不付这笔内存
        from qdrant_client import QdrantClient
        home = self._root / f"child_{child_id}"
        client = self._clients.get(child_id) or self._clients.setdefault(
            child_id, QdrantClient(path=str(home / "qdrant")))
        return Memory.from_config({
            "vector_store": {"provider": "qdrant", "config": {
                "collection_name": "memories", "client": client, "embedding_model_dims": 1536}},
            "embedder": {"provider": "openai", "config": {
                "model": config.OPENAI_EMBEDDING_MODEL, "api_key": api_key}},      # text-embedding-3-small
            "llm": {"provider": "openai", "config": {
                "model": config.OPENAI_ANALYSIS_MODEL, "api_key": api_key}},       # 不会被调用，但构造时要 key
            "history_db_path": str(home / "history.db"),
        })
# 每个公开方法：async with self._locks[child_id] → asyncio.to_thread(_open → 用 → memory.close())。
# user_id = str(child_id)。
```

依据（标了「待验证」的两条读 mem0 源码定不了，要在 S4 第一步跑一下）：

- **为什么是本地 Qdrant。** `qdrant-client` 是 `mem0ai` 的必装依赖（`pyproject.toml` 的 `dependencies`），faiss 和 chroma 在可选的 `vector-stores` 里。选它不新增任何依赖，也不多一个进程。其余选项（pgvector、milvus、redis、weaviate 等）都要另起服务，460MB 的机器放不下。faiss 要多装 `faiss-cpu`，mem0 的 faiss 封装也没有关键词检索；chroma 自带一大串依赖。
- **路径必须显式给。** `VectorStoreConfig` 对没给 `path` 的配置填 `/tmp/qdrant`；`history_db_path` 默认 `~/.mem0/history.db`。两个都要指到数据目录，否则重启或换容器就丢。这里向量库传的是自己建的 `client`（`QdrantConfig.client` 字段，优先于 `path`），路径在建 client 时给。
- **遥测必须关。** `MEM0_TELEMETRY` 默认开：会向 PostHog 上报事件，会在 `~/.mem0/migrations_qdrant` 多开一个向量库，`notices.py` 还会去 GitHub 拉配置并往 stderr 打提示。这是孩子的数据，一律关掉。变量在 import 时读，所以要在 import 前设。
- **不装 `mem0ai[nlp]` 和 `mem0ai[extras]`。** 装了 spaCy，mem0 会在首次使用时自动下载 `en_core_web_sm` 并常驻；装了 fastembed 会加载 BM25 编码器。两者缺失时源码都有降级（`get_nlp_lemma` 返回 None、`_get_bm25_encoder` 返回 None），检索退化为纯语义，对每孩子几百条记忆足够。
- **Qdrant 客户端常开，`Memory` 现建。** key 在构造 `Memory` 时绑定，每个孩子的 key 不同、家长还会换，所以 `Memory` 每次操作现建。但 `Memory.close()` 只关它的历史库 SQLite（`main.py` 的 `close`），不关 Qdrant 客户端；本地 Qdrant 同一路径又只能被一个客户端打开。所以客户端不能跟着 `Memory` 现开现关，改为每孩子一个、进程内常开，经 `QdrantConfig.client` 传进去（mem0 自己的 entity store 也是这样共用 client 的）。常驻的只是几个孩子的向量，每孩子几 MB 以内。
- **每孩子一个目录、一把锁。** 目录级隔离比 `user_id` 过滤多一层，删孩子就是删目录；`user_id` 仍然照传。mem0 源码注释写明本地模式非线程安全，所以同一孩子的操作串行；不同孩子互不等待，A 的嵌入请求卡住不会拖住 B 开会话。
- **幂等标记读得回来。** `infer=False` 的 `add` 把调用方的 `metadata` 原样写进负载；`get_all` 把核心字段以外的负载键放在返回项的 `metadata` 里（`_get_all_from_vector_store`）。`top_k` 只校验非负，没有上限，默认 20，所以要显式传大值。
- **待验证 1：** 传入外部 `client` 这条路要实际跑通。已读到的：`QdrantConfig` 有 `client` 字段且优先于 `path`；mem0 这时把 `is_local` 记为 False，会尝试建负载索引，这段在 try 里。没读到的：`Memory.from_config` 对配置字典的处理是否容得下一个 client 对象。跑不通就退回「每次操作新建 client，用完显式 `client.close()`」，同样取决于待验证 2。
- **待验证 2：** `QdrantClient.close()` 是否释放本地路径锁（`erase` 删目录前要用）。`qdrant-client` 的源码不在这次的只读范围里。
- **同步 API 放线程里。** mem0 的 OpenAI 客户端和本地 Qdrant 都是同步的，直接在事件循环上调用会卡住其他孩子的实时音频。

`requirements`：`mem0ai>=2.2,<3`，不带 extras。

### 8.3 内存估计

| 项 | 估计 | 依据 |
| --- | --- | --- |
| 向量数据 | 每条约 6 KB（1536 维 × 4 字节）+ 负载不到 1 KB。每孩子 500 条约 3.5 MB，常驻 | 计算。个位数孩子合计十几到几十 MB 以内 |
| mem0 + qdrant-client 导入后的常驻内存 | **未实测。** 预计几十 MB | `openai`、`numpy`、`grpc`、`pydantic`、`httpx` 已被 pipecat 载入，新增的主要是 `qdrant_client` 的模型定义、`posthog`、`sqlalchemy`、mem0 自身 |
| 分析调用 | 可忽略 | 复用已载入的 `openai` 包，一次 HTTP 请求 |

导入后的常驻内存读源码得不出来，上表第二行是推测，不是测量。S4 第一步在韩国服务器上实测：进程启动后记一次 RSS，`ChildMemory.apply` 写 50 条、`recall` 一次后再记一次，取差值。**差值超过 100 MB 就改为在短命子进程里做记忆操作**（操作完进程退出、内存归还）；`ChildMemory` 的四个方法签名不变，改动只在 `memory.py` 内。

---

## 9. 理由

### Problem

要把「会话结束 → 分析 → 下次会话用上」做成闭环，难点不在任何一步，而在它们之间的时序：会话有四种结束方式，分析要十几秒且会失败，孩子可能在分析完成前就开了新会话，结果要写进两个存储（SQLite 和 mem0）。同时有几条现有约束必须守住：转写只留 30 天（打卡、周报不能靠它）；记忆不挂实时管线（决策记录）；同一孩子的新会话会顶掉旧会话；每个孩子自己的 key；服务器可用内存约 460 MB；周报不能出现聊天原文；仓库里没有调度器，也没有库迁移机制。mem0 2.2.1 的抽取管线只会新增，不会改、删，这一点决定了记忆操作必须由我们的分析给出。

### Usage (caller's view)

见第 1 节。调用方要记住的只有：会话结束喊 `learning.kick()`；开会话前 `await learning.brief(child)`；结算页 `learning.settlement(child)`；周报 `learning.weekly_report(child, week_of)`。

### Shape

- **数据结构先行：一次会话一份不可变复盘。** 三态证据、复测结果、新表达、趣事卡、悬念、定级都是这份复盘的字段。待复测队列、技能现状、微目标、周报是对复盘序列的折叠（`fold_progress`）；打卡、连续天数、补签是对会话序列的折叠（`checkin`）。主要访问路径都走得通：会前 = 一次 `reviews(child)` + 一次 `last_session`；结算 = 一次 `sessions_of` + 一次 `review_record`；周报 = 同样两次读。个位数孩子、每人每年几百行，全量读进内存折叠比维护索引便宜。per derive-instead-of-sync。
- **幂等落在主键上，不落在流程上。** `session_reviews.session_id` 是主键，写入是单事务，复盘写后不改。因此「跑两次」「跑一半」都不需要补偿逻辑。待复测的「复测次数」不是被自增的列，是折叠时数出来的，重复执行不会多加。per make-operations-idempotent。
- **「待分析」是推导出来的。** 已结束且无复盘行即待分析。四条结束路径不用各自记得入队，`kick()` 无参数。per single-source-of-truth。
- **两个存储之间用发件箱。** 记忆操作和复盘在同一个事务里落库，之后再应用到 mem0，应用带标记可重放。
- **记忆闸门把时序问题变成一条读规则。** 有未结清的工作就不带记忆、悬念不回溯，比「开会话前等分析」简单，也不让孩子等。
- **类型承载不变量。** 「首次」是 `PlacementGoal` 而不是布尔值；结算的「还在分析」是 `RecapPending`；周报类型里没有自由文本字段；高光句只能来自转写行号；`Review | NoReview` 让折叠函数拿不到失败的复盘。per encode-lessons-in-structure。
- **边界解析两处。** 模型 JSON 只在 `parse_analysis` 被认识；库里的复盘 JSON 只在 `db.py` 被认识。往里全是域类型。per boundary-discipline。
- **纯函数。** `progress.py` 和 `checkin.py` 不碰库、不碰时钟，「今天」由参数传入。外壳 `LearningLoop` 只做读库、调纯函数、写库。
- **接口深度。** 公开面是 `LearningLoop` 的 6 个业务方法加 `kick`。藏在后面的有：提示词与 JSON Schema、引用校验、重试与终态、发件箱、mem0 的全部配置陷阱、复测间隔、掌握判定、补签算法、接着聊的判定、记忆闸门。调用方不用协调多步：没有「先分析再保存再写记忆」这种要按顺序调的方法。暴露给调用方的只有域类型和「`brief` 是 async」这一点。
- **刻意不做的事。** 不建证据表、复测表、趣事卡表、打卡表、周报表、任务表；不做定时任务；不做实时记忆工具调用；不做自动升降级；不给 Gemini 孩子做分析和记忆；周报不调用模型。

### Synthesis decision

（由 arena 填写。）

### Tradeoffs accepted

- 我们接受**复盘是一列 JSON、不能用 SQL 直接查证据**，换来幂等只靠一个主键、派生数据永不失步、改规则不用迁移数据。
- 我们接受**每次读都全量折叠**（每孩子每年几百行），换来不维护任何物化状态。用户量上升到几十个孩子之前不成问题。
- 我们接受**规则改了以后，历史周报和补签结果会跟着变**，换来不存周报和补签状态。
- 我们接受**分析期间开的新会话不带记忆**（只有刚才的转写尾巴），换来删除生效前那条记忆进不了新会话、孩子不用等分析。
- 我们接受**复盘写后不可重做**（换了提示词也不重跑旧会话），换来趣事卡编号和复测项 id 稳定。
- 我们接受**每次记忆操作都重新构造 `Memory`**（每次会话 2 到 3 次），换来不缓存 key；Qdrant 客户端每孩子常开一个，换来不依赖关闭时的锁释放。
- 我们接受**偏离设计文档 8.5 的三张实体表**，它们变成投影。
- 我们接受**崩溃的会话丢失开口时长**（现状如此），用转写行数补回轮数来保住打卡。
- 我们接受**分析三次都失败的会话里若有「别再提了」，这次删除会丢，那条记忆之后可能再被提起**，换来不做第二条删除通道；失败会记错误日志。这是「别再提了」唯一没被挡住的路径。
- `review_attempts` 落库看起来像过度设计。它是为了防止「分析本身把进程搞崩 → 每次启动都重跑 → 服务起不来」。

### Alternatives considered

- **规范化表 + 状态机**（`skill_evidence`、`retest_items`、`fun_cards`、`checkins`、`weekly_reports` 各一张表，`sessions.analysis_status` 走 pending → running → done）。接口可以一样浅，但藏在后面的是多表同步：复测次数原地自增、打卡行和补签行要与会话行保持一致、周报要定时生成。每张表都是一处「改了一个写入者，另一处没跟上」的机会，状态列还要处理卡在 running 的行。它换来的是 SQL 可查，而这里没有需要 SQL 才能答的问题。输在幂等和单一事实源上。
- **实时记忆工具**（给实时模型注册 `forget` / `remember` 函数，会话中直接改 mem0）。删除即时生效，不需要闸门。但它把记忆写入放回实时管线，要在 OpenAI 和 Gemini 两套服务上各做一遍，语音回合里多一次嵌入请求，而且记忆有了两个写入者（实时工具和会后分析）。输在分裂的所有权和调用链上。
- **用 mem0 自带的抽取**（`infer=True`，把转写直接喂给它）。我们少写一段提示词。但它只增不改不删，多一次 LLM 调用，还会在自己的库里留一份原始消息。输在做不到 4.3 要求的纠正和忘掉。
- **开会话前等分析完成**（在 `claim` 的锁里等到分析结束或超时）。能让接着聊的会话也带上记忆。但孩子刷新页面后要多等十几秒，超时后仍然需要闸门兜底。既然闸门必须有，等待就是多余的。

### Open questions and risks

- Gemini 孩子首版没有定级、记忆、趣事卡和三态，只有打卡和时长，这样可以吗？还是首版要求孩子都用 OpenAI？
- 家长在建账户时显式选了等级，就跳过定级闲聊，这符合预期吗？
- 补签规则里，补签日不给连续天数加一，只是不让它断；每月的卡按「缺的那天所在月份」算。这是孩子能理解的规则吗？
- 「掌握」定为至少 2 个不同日子独立说出且最近一条是独立说出，复测间隔 2 / 4 / 7 天。这些默认值要不要调？
- 分析三次失败后，是放开记忆（现方案，可能漏掉一次「别再提了」），还是让该孩子的记忆一直关着直到家长处理？
- 周报改为读时现算后，「每周日晚生成」变成「随时可看最近一个完整周」。家长需要「新周报已出」的提示吗？
- mem0 导入后的常驻内存没有实测。如果超过 100 MB，是否接受改为子进程执行？
- 明日悬念由分析生成并显示在结算页，伙伴在会话里未必说出口（会话常被直接关掉）。可以吗？
- 风险：三态判定完全依赖小型文本模型读转写。`line` 校验只能挡住凭空编造，挡不住判错状态。需要用附录 A3 的样例做一组回归。
- 风险：转写 30 天清理还没有实现。它该只删已有复盘行的会话的转写，这一条归 `db.py`，不在本模块里。

### Next implementation step

先写 `learning/checkin.py`、`learning/progress.py` 和它们的测试（不依赖任何外部服务），同时在韩国服务器上跑第 8.3 节的 mem0 内存实测。

---

## 10. 与最可能的替代方案的核心差异

1. 替代方案大概率是「分析结果拆进证据、复测、趣事卡、打卡、周报几张表，加一个分析状态列」。本方案只存一份不可变复盘，其余全部读时折叠。
2. 幂等：对方靠状态机和逐表的去重；本方案靠 `session_id` 主键 + 单事务 + 记忆发件箱。
3. 复测次数、连续天数、补签在对方那里是被更新的列；在这里是数出来的，重跑不会多加。
4. 触发：对方多半各结束路径入队；本方案「已结束且无复盘行」即待办，`kick()` 无参数。
5. 「别再提了」：会后删，加记忆闸门（有未结清工作就不带记忆、悬念不回溯），不碰实时管线。
6. 分析没跑完又开新会话：不等，按「接着聊」带转写尾巴和原目标。
7. mem0 只当存储和检索（`infer=False`），增改删由分析 JSON 给出；每孩子一个本地 Qdrant 目录，`Memory` 现建。
8. 周报和打卡没有表也没有定时任务；周报类型里放不进聊天原文。
9. 「首次」「还在分析」「分析失败」都是类型分支，不是布尔值或可空字段。
10. 代价：不能用 SQL 查证据，改规则会改写历史视图，分析期间的新会话没有记忆。
