"""LearningLoop：学习闭环对外唯一的对象。

会话结束 → wake() → 后台 worker 按会话顺序逐个分析（一个孩子只处理最旧的未结清会话）→ 报告和记忆操作
在一个事务里落库 → 发件箱逐条写进 mem0。会前 brief() 选微目标、挑记忆和悬念；孩子还没结清时不带记忆和悬念，
宁可少一次熟人式开场，也不能把"别再提了"的事又说出来。
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path

from cryptography.fernet import InvalidToken
from loguru import logger

from .. import config
from ..db import Database, UnsettledSession, now_utc
from ..models import (
    STAR_KINDS,
    Child,
    CompanionStory,
    DeleteMemory,
    Friendship,
    Goal,
    KeptCard,
    PlacementGoal,
    Provider,
    ReviewGoal,
    SessionBrief,
    Session,
    SessionReport,
    Settlement,
    SkillGoal,
    Star,
    WeekStatus,
    WeeklyReport,
)
from ..personas import personas
from ..security import KeyCipher
from .analysis import AnalysisInput, call_model, number_refs, parse_analysis, render_prompt, too_short_report, worth_analyzing
from .memory import MemoryBank
from .progress import (
    catalog_level,
    choose_goal,
    day_practices,
    latest_meaningful,
    load_micro_skills,
    pick_hook,
    pick_memories,
    review_queue,
    skill_standings,
    week_status,
    weekly_report,
)
from .stars import Earned, answers, english_turns, friendship, stars_for

RESUME_WINDOW = timedelta(minutes=10)  # 上次会话结束不到这么久就算"接着聊"（多半是刷新页面或断线）
RESUME_TAIL_LINES = 8
RECENT_GOALS = 6
MAX_MEMORY_REFS = 150
MEMORY_PICK = 5
RETRY_CAP = timedelta(hours=6)  # 分析不设失败终态，退避到最长 6 小时一次
MAX_OP_ATTEMPTS = 5  # 新增和更新记忆失败这么多次就放弃；删除不放弃
# mem0 的 delete 不发网络请求，但构造 Memory 需要一个 key。孩子的 key 解不开时用它，删除照样执行
_NO_KEY = "sk-unavailable"

Complete = Callable[[Provider, str, str, str], Awaitable[str]]


def _backoff(attempts: int) -> timedelta:
    return min(timedelta(minutes=2 ** attempts), RETRY_CAP)


class LearningLoop:
    def __init__(self, db: Database, cipher: KeyCipher, data_dir: Path, *, bank: MemoryBank | None = None,
                 complete: Complete = call_model, clock: Callable[[], datetime] = now_utc,
                 tz: tzinfo = config.CHILD_TIMEZONE):
        """bank、complete、clock 是测试替身的接缝。"""
        self._db = db
        self._cipher = cipher
        self._bank = bank or MemoryBank(data_dir)
        self._complete = complete
        self._clock = clock
        self._tz = tz
        self._catalog = load_micro_skills()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    # 生命周期

    async def start(self) -> None:
        """启动后台 worker。它先扫一遍积压，所以崩溃前没分析完的会话会在这里接上。"""
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        self._bank.close()

    def wake(self) -> None:
        """任何会话结束后调用：非阻塞，可重复调用，worker 没启动时也安全。"""
        self._wake.set()

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.process_due()
            except Exception:
                logger.exception("学习闭环 worker 出错，继续运行")
            next_at = self._db.next_retry_at()
            timeout = max(1.0, (next_at - self._clock()).total_seconds()) if next_at else None
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                pass

    async def process_due(self) -> None:
        """处理所有到期的积压。worker 每次醒来调用它；同一时刻只有它写 mem0 和报告。"""
        for child_id in self._db.children_needing_work():
            try:
                while await self._drain(child_id):
                    unsettled = self._db.oldest_unsettled_session(child_id)
                    if not unsettled or (unsettled.retry_at and unsettled.retry_at > self._clock()):
                        break
                    if not await self._settle(unsettled):
                        break
            except Exception:
                logger.exception(f"孩子 {child_id} 的学习记录处理出错")

    # 会后分析

    def _key(self, child: Child) -> str | None:
        if not child.api_key_encrypted:
            return None
        try:
            return self._cipher.decrypt(child.api_key_encrypted)
        except InvalidToken:
            return None

    async def _settle(self, unsettled: UnsettledSession) -> bool:
        """分析一个会话。成功落库返回 True；任何失败都记一次并退避，返回 False。"""
        session = unsettled.session
        try:
            lines = self._db.transcript(session.id)
            if not worth_analyzing(lines):
                # 太短的会话也可能凑够当天的开口星：前一场答了 4 次，这一场再答 1 次
                stars = self._stars(session, Earned(self._answers_today(session), None, None))
                self._db.commit_analysis(too_short_report(session, lines, self._tz), (), self._clock(), stars)
                return True
            child = self._db.get_child(session.child_id)
            key = self._key(child) if child else None
            if not child or not key:
                raise LookupError("孩子或 key 不可用")
            reports = self._db.reports(child.id)
            reviews = sorted((r for r in review_queue(reports).values() if not r.retired), key=lambda r: r.created_on)
            memories = []
            if child.provider == "openai":
                records = await self._bank.records(child.id, key)
                memories = sorted(records, key=lambda m: m.updated_at, reverse=True)[:MAX_MEMORY_REFS]
            levels = ("L1", "L2", "L3") if isinstance(session.goal, PlacementGoal) else (catalog_level(child.level),)
            inp = AnalysisInput(
                nickname=child.nickname, level=child.level, goal=session.goal,
                skills=tuple(s for s in self._catalog.values() if s.level in levels),
                reviews=number_refs("r", reviews), memories=number_refs("m", memories), lines=tuple(lines),
            )
            day = session.started_at.astimezone(self._tz)
            system, user = render_prompt(inp, f"{day.date().isoformat()} ({day.strftime('%A')})")
            raw = await self._complete(child.provider, key, system, user)
            result = parse_analysis(raw, inp, session, self._tz)
            ops = result.memory_ops if child.provider == "openai" else ()
            stars = self._stars(session, Earned(self._answers_today(session), result.long_sentence,
                                                result.own_question))
            self._db.commit_analysis(result.report, ops, self._clock(), stars)
            if result.call_name:
                self._db.update_child(child.id, call_name=result.call_name)
            logger.info(f"会话 {session.id} 分析完成：{len(result.report.evidence)} 条证据，{len(ops)} 个记忆操作")
            return True
        except Exception as e:
            now = self._clock()
            retry_at = now + _backoff(unsettled.attempts + 1)
            # 只记错误类别，不记模型输出和转写
            self._db.record_attempt(session.id, session.child_id, type(e).__name__, retry_at, now)
            logger.warning(f"会话 {session.id} 分析失败（{type(e).__name__}），{retry_at.isoformat()} 再试")
            return False

    def _day(self, session: Session) -> date:
        """会话归属的日期：按开始时间在孩子时区算，跨零点的会话算开始那天。"""
        return session.started_at.astimezone(self._tz).date()

    def _answers_today(self, session: Session) -> int:
        """当天到这次会话为止的累计回答次数。会话按 id 顺序结清，所以重放时结果不变。"""
        day = self._day(session)
        same_day = [s for s in self._db.sessions(session.child_id)
                    if s.id <= session.id and s.ended_at is not None and self._day(s) == day]
        return sum(answers(self._db.transcript(s.id)) for s in same_day)

    def _stars(self, session: Session, earned: Earned) -> tuple[Star, ...]:
        return stars_for(earned, day=self._day(session), session_id=session.id, persona_id=session.persona_id)

    async def _drain(self, child_id: int) -> bool:
        """按顺序把发件箱写进 mem0，写一条删一条。返回发件箱是否已清空。"""
        child = self._db.get_child(child_id)
        key = self._key(child) if child else None
        for pending in self._db.pending_memory_ops(child_id, due_at=self._clock()):
            is_delete = isinstance(pending.op, DeleteMemory)
            if not is_delete and (not child or child.provider != "openai" or not key):
                logger.info(f"孩子 {child_id} 不能写记忆（不是 OpenAI 或 key 不可用），放弃一个新增或更新")
                self._db.delete_memory_op(pending.session_id, pending.seq)
                continue
            try:
                await self._bank.apply(child_id, key or _NO_KEY, pending.op, f"s{pending.session_id}-{pending.seq}")
            except Exception as e:
                if not is_delete and pending.attempts + 1 >= MAX_OP_ATTEMPTS:
                    logger.warning(f"孩子 {child_id} 的记忆写入失败 {MAX_OP_ATTEMPTS} 次，放弃（{type(e).__name__}）")
                    self._db.delete_memory_op(pending.session_id, pending.seq)
                    continue
                self._db.record_op_failure(pending.session_id, pending.seq,
                                           self._clock() + _backoff(pending.attempts + 1))
                logger.warning(f"孩子 {child_id} 的记忆写入失败（{type(e).__name__}），稍后重试")
                return False  # 保持顺序：前一条没写成，后面的都等着
            self._db.delete_memory_op(pending.session_id, pending.seq)
        return not self._db.has_pending_memory_ops(child_id)

    # 会前

    async def brief(self, child: Child) -> SessionBrief:
        outline = self.outline(child)
        if child.provider != "openai" or not self._db.child_is_settled(child.id):
            return outline
        memories = await self._recall(child, self._db.reports(child.id), outline.hook, outline.goal)
        return replace(outline, memories=memories)

    def outline(self, child: Child) -> SessionBrief:
        """会前除记忆以外的一切，不碰 mem0。首页话题卡也用它，悬念卡和开场走同一道"已结清"闸门。"""
        now = self._clock()
        today = now.astimezone(self._tz).date()
        reports = self._db.reports(child.id)
        goal: Goal = choose_goal(
            level=child.level, needs_placement=child.level_source == "default", catalog=self._catalog,
            reviews=review_queue(reports), standings=skill_standings(reports),
            recent=self._db.recent_goals(child.id, RECENT_GOALS), today=today,
        )
        # 关于孩子的记忆所有伙伴共享；"接着聊"和上次留的问题只属于当时那位伙伴
        ended = [s for s in self._db.sessions(child.id) if s.ended_at is not None]
        mine = {s.id for s in ended if s.persona_id is not None and s.persona_id == child.persona_id}
        first_meeting = not mine
        resume: tuple = ()
        last = ended[-1] if ended else None
        if last and last.id in mine and last.goal is not None and now - last.ended_at < RESUME_WINDOW:
            tail = self._db.transcript(last.id)[-RESUME_TAIL_LINES:]
            if tail:
                goal, resume = last.goal, tuple((ln.speaker, ln.text) for ln in tail)
        hooked = None
        if not resume and self._db.child_is_settled(child.id):
            hooked = pick_hook([r for r in reports if r.session_id in mine], today)
        # 还没问到称呼时开场要先问名字，小故事留到下一次
        story = self.pending_story(child) if not resume and child.call_name else None
        # 伙伴开过口才算聊过：连上就断、一句没说的那场不算
        first_today = not resume and not self._db.companion_spoke_since(
            child.id, datetime.combine(today, time.min, tzinfo=self._tz))
        return SessionBrief(goal=goal, memories=(), hook=hooked.hook if hooked else None, resume=resume,
                            first_meeting=first_meeting, hook_zh=hooked.hook_zh if hooked else None, story=story,
                            stars_yesterday=first_today and self._all_stars_yesterday(child, today),
                            first_today=first_today)

    def _all_stars_yesterday(self, child: Child, today: date) -> bool:
        """昨天三颗星拿满。只在今天的第一场夸一次；昨天最后一场的分析还没结清时星星还没落库，这句就错过了。"""
        yesterday = today - timedelta(days=1)
        kinds = {s.kind for s in self._db.stars(child.id, since=yesterday) if s.day == yesterday}
        return len(kinds) == len(STAR_KINDS)

    def pending_story(self, child: Child) -> CompanionStory | None:
        """当前伙伴已解锁、还没讲过的小故事里等级最低的一个，一次只讲一个。"""
        persona = personas().get(child.persona_id or "")
        if not persona:
            return None
        level = self.friendship(child, persona.id).level
        told = self._db.told_stories(child.id, persona.id)
        return next((s for s in persona.stories if s.level <= level and s.level not in told), None)

    async def _recall(self, child: Child, reports: list[SessionReport], hook: str | None, goal: Goal) -> tuple[str, ...]:
        """语义检索：以明日悬念和上次的话题为查询取前 5 条，检索不到或超时就按类型和时间补足。"""
        last = latest_meaningful(reports)
        key = self._key(child)
        if not last or not key:  # 没有分析过的会话就不可能有记忆，不碰 mem0
            return ()
        cue = " ".join(filter(None, [hook, last.fun_card.summary if last.fun_card else None])) or self._goal_cue(goal)
        records, ranked = [], []
        try:
            async with asyncio.timeout(config.BRIEF_TIMEOUT_SECONDS):
                records = await self._bank.records(child.id, key)
                if records:
                    ranked = await self._bank.search(child.id, key, cue, MEMORY_PICK)
        except Exception as e:
            logger.warning(f"孩子 {child.id} 会前读记忆没完成（{type(e).__name__}），按已取到的记录挑选")
        return pick_memories(records, ranked, limit=MEMORY_PICK)

    def _goal_cue(self, goal: Goal) -> str:
        match goal:
            case SkillGoal(skill_id) if skill_id in self._catalog:
                return self._catalog[skill_id].opportunity_en
            case ReviewGoal(expression=expression):
                return expression
        return "school friends hobbies weekend"

    # 结算、本周天数、周报、趣事集

    def week(self, child: Child, week_start: date | None = None) -> WeekStatus:
        """不给 week_start 就是本周。"""
        days = day_practices(self._db.sessions(child.id), self._tz)
        return week_status(days, self.today(), week_start)

    def session_closing(self, child: Child) -> bool:
        """刚挂断时服务端还要一两秒才把会话记为结束，这段时间结算还拿不到这一次。"""
        return self._db.has_open_session(child.id)

    def settlement(self, child: Child) -> Settlement | None:
        """孩子最近一次已结束的会话：本周天数立即可用，分析部分可能还在 pending。"""
        session = self._db.latest_ended_session(child.id)
        if not session:
            return None
        view, report = self._db.analysis_state(session.id)
        keeps = self._db.fun_card_keeps(child.id)
        day = self._day(session)
        day_stars = tuple(s for s in self._db.stars(child.id, since=day) if s.day == day)
        before = after = None
        if session.persona_id:
            after = self.friendship(child, session.persona_id)
            gained = sum(1 for s in day_stars if s.session_id == session.id and s.persona_id == session.persona_id)
            before = friendship(session.persona_id, after.points - gained)
        return Settlement(
            session_id=session.id, week=self.week(child), analysis=view,
            fun_card=report.fun_card if report else None, fun_card_title=keeps.get(session.id),
            fun_card_kept=session.id in keeps, highlight=report.highlight if report else None,
            hook=report.hook if report else None, persona_id=session.persona_id,
            english_turns=english_turns(self._db.transcript(session.id)), day_stars=day_stars,
            friendship_before=before, friendship=after,
        )

    # 星星与好友等级

    def friendship(self, child: Child, persona_id: str) -> Friendship:
        return friendship(persona_id, self._db.star_points(child.id).get(persona_id, 0))

    def stars(self, child: Child, since: date | None = None) -> list[Star]:
        return self._db.stars(child.id, since)

    def companion_name(self, child: Child, persona_id: str) -> str:
        """孩子给这位伙伴起的名字；没起过或伙伴已下线就用默认名或 id。"""
        persona = personas().get(persona_id)
        return self._db.companion_names(child.id).get(persona_id) or (persona.default_name if persona else persona_id)

    def keep_fun_card(self, child: Child, session_id: int, title: str | None = None) -> None:
        """收进《趣事集》，可改标题。幂等；不是这个孩子的会话或没有趣事卡就抛 LookupError。"""
        report = next((r for r in self._db.reports(child.id) if r.session_id == session_id), None)
        if not report or not report.fun_card:
            raise LookupError(session_id)
        self._db.keep_fun_card(child.id, session_id, title, self._clock())

    def fun_cards(self, child: Child) -> list[KeptCard]:
        keeps = self._db.fun_card_keeps(child.id)
        return [
            KeptCard(session_id=r.session_id, day=r.day, title=keeps[r.session_id] or r.fun_card.title,
                     summary=r.fun_card.summary)
            for r in reversed(self._db.reports(child.id)) if r.session_id in keeps and r.fun_card
        ]

    def weekly(self, child: Child, week_start: date) -> WeeklyReport:
        return weekly_report(
            week_start=week_start, now_local=self._clock().astimezone(self._tz), level=child.level,
            catalog=self._catalog, reports=self._db.reports(child.id), sessions=self._db.sessions(child.id),
            tz=self._tz,
        )

    def today(self) -> date:
        return self._clock().astimezone(self._tz).date()
