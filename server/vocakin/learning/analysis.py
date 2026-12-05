"""会后分析：渲染提示词、调一次文本模型、在边界上把模型 JSON 解析成域类型。

线上格式只由私有的 _Wire* pydantic 模型定义，OpenAI 的 strict schema 和 Gemini 的 response_schema 都从它生成。
parse_analysis 是纯函数：行号、引文、技能 id、复测和记忆编号逐条校验，不合格的条目丢掉，结构错误才整份拒收。
"""

import asyncio
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import tzinfo
from typing import Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError

from .. import config
from ..models import (
    AddMemory,
    AnalysisResult,
    clean_call_name,
    DeleteMemory,
    EvidenceState,
    FunCard,
    Goal,
    GoalOutcome,
    Level,
    MemoryOp,
    MemoryRecord,
    MicroSkill,
    NewReview,
    PlacementGoal,
    Provider,
    ReviewCheck,
    ReviewGoal,
    ReviewItem,
    Session,
    SessionMetrics,
    SessionReport,
    SkillEvidence,
    SkillGoal,
    TITLE_ZH_MAX,
    TranscriptLine,
    UpdateMemory,
)
from .progress import EVIDENCE_RANK, english_counts, review_key
from .stars import long_sentence

MAX_EXPRESSION_WORDS = 8
MAX_MEMORY_ADDS = 5
MAX_NEW_REVIEWS = 2  # 纠错原则：每个故事至多纠一处
MIN_CHILD_LINES = 2


class AnalysisRejected(Exception):
    """模型输出整体不合格（JSON 坏、缺字段）。"""


class TransientAnalysisError(Exception):
    """网络错误、限流、服务端 5xx。"""


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _WireGoalOutcome(_Wire):
    state: Literal["independent", "prompted", "modelled", "no_opportunity", "not_produced"]
    line: int | None
    quote: str | None


class _WireSkillEvidence(_Wire):
    skill_id: str
    state: Literal["independent", "prompted", "modelled"]
    line: int
    quote: str


class _WireReviewCheck(_Wire):
    ref: str
    state: Literal["independent", "prompted", "modelled"]
    line: int
    quote: str


class _WireNewReview(_Wire):
    expression: str
    skill_id: str | None
    child_line: int


class _WireRef(_Wire):
    ref: str


class _WireFunCard(_Wire):
    title: str
    summary: str


class _WireQuote(_Wire):
    line: int
    quote: str


class _WirePlacement(_Wire):
    level: Literal["L1", "L2", "L3"]
    reason: str


class _WireMemoryAdd(_Wire):
    text: str
    kind: Literal["interest", "upcoming", "unfinished_story", "person", "other"]


class _WireMemoryUpdate(_Wire):
    ref: str
    text: str


class _WireMemory(_Wire):
    add: list[_WireMemoryAdd]
    update: list[_WireMemoryUpdate]
    delete: list[_WireRef]


class _WireAnalysis(_Wire):
    goal_outcome: _WireGoalOutcome | None
    skill_evidence: list[_WireSkillEvidence]
    review_checks: list[_WireReviewCheck]
    new_reviews: list[_WireNewReview]
    drop_reviews: list[_WireRef]
    fun_card: _WireFunCard | None
    highlight: _WireQuote | None
    tomorrow_hook: str | None
    hook_zh: str | None
    child_questions: list[_WireQuote]
    placement: _WirePlacement | None
    memory: _WireMemory
    call_name: str | None
    long_sentence: _WireQuote | None
    own_question: _WireQuote | None


@dataclass(frozen=True)
class AnalysisInput:
    """渲染提示词和校验输出共用同一份输入，ref 的映射只存在这里。"""

    nickname: str
    level: Level
    goal: Goal | None
    skills: tuple[MicroSkill, ...]
    reviews: tuple[tuple[str, ReviewItem], ...]  # ("r1", item) …
    memories: tuple[tuple[str, MemoryRecord], ...]  # ("m1", record) …
    lines: tuple[TranscriptLine, ...]  # 渲染时行号从 1 开始


def number_refs(prefix: str, items: Sequence) -> tuple[tuple[str, object], ...]:
    return tuple((f"{prefix}{i}", item) for i, item in enumerate(items, start=1))


def _goal_text(goal: Goal | None, skills: Sequence[MicroSkill]) -> str:
    by_id = {s.id: s for s in skills}
    match goal:
        case None:
            return "none"
        case PlacementGoal():
            return "placement (first chat: find out the child's level)"
        case SkillGoal(skill_id):
            s = by_id.get(skill_id)
            return f"skill {skill_id}" + (f" ({s.name_zh}; e.g. \"{s.example}\")" if s else "")
        case ReviewGoal(expression=expression):
            return f"review: use \"{expression}\" again in a new topic"


def render_prompt(inp: AnalysisInput, session_day: str) -> tuple[str, str]:
    system = config.ANALYSIS_PROMPT_PATH.read_text(encoding="utf-8")
    parts = [
        f"Child: {inp.nickname}, level {inp.level}",
        f"Session date: {session_day}",
        f"Today's goal: {_goal_text(inp.goal, inp.skills)}",
        "Micro-skills:\n" + "\n".join(f"- {s.id}: {s.name_zh} (e.g. \"{s.example}\")" for s in inp.skills),
        "Open review items:\n" + ("\n".join(f"- {ref}: \"{r.expression}\"" for ref, r in inp.reviews) or "(none)"),
        "Existing memories:\n" + ("\n".join(f"- {ref}: {m.text}" for ref, m in inp.memories) or "(none)"),
        "Transcript:\n" + "\n".join(f"#{i} {ln.speaker}: {ln.text}" for i, ln in enumerate(inp.lines, start=1)),
    ]
    return system, "\n\n".join(parts)


async def call_model(provider: Provider, api_key: str, system: str, user: str) -> str:
    """一次结构化输出调用，返回原始 JSON 文本。"""
    if provider == "openai":
        import openai

        client = openai.AsyncOpenAI(api_key=api_key, timeout=config.ANALYSIS_TIMEOUT_SECONDS, max_retries=0)
        try:
            completion = await client.chat.completions.parse(
                model=config.ANALYSIS_MODEL_OPENAI, response_format=_WireAnalysis,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            )
        except (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError) as e:
            raise TransientAnalysisError(type(e).__name__) from e
        except openai.LengthFinishReasonError as e:
            raise AnalysisRejected("输出被截断") from e
        finally:
            await client.close()
        content = completion.choices[0].message.content
        if not content:
            raise AnalysisRejected("模型没有返回内容")
        return content
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=config.ANALYSIS_MODEL_GEMINI, contents=user,
            config=types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                               response_schema=_WireAnalysis),
        ),
        config.ANALYSIS_TIMEOUT_SECONDS,
    )
    if not response.text:
        raise AnalysisRejected("模型没有返回内容")
    return response.text


def worth_analyzing(lines: Sequence[TranscriptLine]) -> bool:
    """孩子转写少于 2 行就不调模型：key 失效、秒断的会话不消耗定级，也不顶掉上一次的悬念。"""
    return sum(1 for ln in lines if ln.speaker == "child") >= MIN_CHILD_LINES


def session_metrics(session: Session, lines: Sequence[TranscriptLine], questions: int = 0) -> SessionMetrics:
    child = [ln.text for ln in lines if ln.speaker == "child"]
    en, zh = english_counts(child)
    return SessionMetrics(speaking_ms=session.child_speaking_ms, turns=len(child), en_words=en, zh_words=zh,
                          questions=questions)


def too_short_report(session: Session, lines: Sequence[TranscriptLine], tz: tzinfo) -> SessionReport:
    return SessionReport(
        session_id=session.id, child_id=session.child_id, day=session.started_at.astimezone(tz).date(),
        status="too_short", goal=session.goal, goal_outcome=None, evidence=(), review_checks=(), new_reviews=(),
        dropped_reviews=(), fun_card=None, highlight=None, hook=None, placement=None,
        metrics=session_metrics(session, lines),
    )


_SPACE = re.compile(r"\s+")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return _SPACE.sub(" ", text).strip().strip(".!?,;:。！？，\"'")


def _best[K](entries: Sequence[tuple[K, EvidenceState]]) -> dict[K, EvidenceState]:
    best: dict[K, EvidenceState] = {}
    for key, state in entries:
        if key not in best or EVIDENCE_RANK[state] > EVIDENCE_RANK[best[key]]:
            best[key] = state
    return best


def parse_analysis(raw: str, inp: AnalysisInput, session: Session, tz: tzinfo) -> AnalysisResult:
    try:
        wire = _WireAnalysis.model_validate_json(raw)
    except ValidationError as e:
        raise AnalysisRejected(f"结构不合格：{e.error_count()} 处") from e

    numbered = {i: ln for i, ln in enumerate(inp.lines, start=1)}
    skill_ids = {s.id for s in inp.skills}
    reviews = dict(inp.reviews)
    memories = dict(inp.memories)
    dropped_count = 0

    def child_line(n: int | None) -> TranscriptLine | None:
        ln = numbered.get(n) if n is not None else None
        return ln if ln and ln.speaker == "child" else None

    def quoted(n: int | None, quote: str | None) -> bool:
        nonlocal dropped_count
        ln = child_line(n)
        ok = bool(ln and quote and _norm(quote) and _norm(quote) in _norm(ln.text))
        dropped_count += not ok
        return ok

    evidence: list[tuple[str, EvidenceState]] = [
        (e.skill_id, e.state) for e in wire.skill_evidence if e.skill_id in skill_ids and quoted(e.line, e.quote)
    ]
    checks: list[tuple[str, EvidenceState]] = [
        (reviews[c.ref].review_key, c.state) for c in wire.review_checks if c.ref in reviews and quoted(c.line, c.quote)
    ]

    outcome: GoalOutcome | None = None
    goal = inp.goal
    if wire.goal_outcome and isinstance(goal, SkillGoal | ReviewGoal):
        g = wire.goal_outcome
        if g.state in ("no_opportunity", "not_produced"):
            outcome = g.state
        elif quoted(g.line, g.quote):
            outcome = g.state
            if isinstance(goal, SkillGoal) and goal.skill_id in skill_ids:
                evidence.append((goal.skill_id, g.state))
            elif isinstance(goal, ReviewGoal):
                checks.append((goal.review_key, g.state))

    new_reviews: dict[str, NewReview] = {}
    for n in wire.new_reviews:
        expression = " ".join(n.expression.split())
        if (not expression or len(expression.split()) > MAX_EXPRESSION_WORDS or not child_line(n.child_line)
                or (n.skill_id is not None and n.skill_id not in skill_ids)):
            dropped_count += 1
            continue
        key = review_key(expression)
        if len(new_reviews) < MAX_NEW_REVIEWS:
            new_reviews.setdefault(key, NewReview(key, expression, n.skill_id))

    dropped_reviews = tuple(dict.fromkeys(reviews[d.ref].review_key for d in wire.drop_reviews if d.ref in reviews))
    fun_card = None
    if wire.fun_card and wire.fun_card.title.strip() and wire.fun_card.summary.strip():
        fun_card = FunCard(title=wire.fun_card.title.strip()[:80], summary=wire.fun_card.summary.strip()[:300])
    highlight = None
    if wire.highlight and quoted(wire.highlight.line, wire.highlight.quote):
        highlight = wire.highlight.quote.strip()
    hook = (wire.tomorrow_hook or "").strip()[:200] or None
    # 中文卡面超长就整句不用（截断会截出半句话），首页退回通用卡面
    hook_zh = (wire.hook_zh or "").strip() if hook else ""
    hook_zh = hook_zh if 0 < len(hook_zh) <= TITLE_ZH_MAX else None
    questions = len({q.line for q in wire.child_questions if quoted(q.line, q.quote)})
    long = None
    if wire.long_sentence and quoted(wire.long_sentence.line, wire.long_sentence.quote):
        long = long_sentence(inp.lines, wire.long_sentence.line - 1, wire.long_sentence.quote, inp.level)
    own_question = None
    if wire.own_question and quoted(wire.own_question.line, wire.own_question.quote):
        own_question = wire.own_question.quote.strip()
    placement: Level | None = wire.placement.level if wire.placement and isinstance(goal, PlacementGoal) else None

    deletes = list(dict.fromkeys(memories[d.ref].id for d in wire.memory.delete if d.ref in memories))
    ops: list[MemoryOp] = [DeleteMemory(i) for i in deletes]
    ops += [UpdateMemory(memories[u.ref].id, u.text.strip()) for u in wire.memory.update
            if u.ref in memories and memories[u.ref].id not in deletes and u.text.strip()]
    # 实测模型会把已有的记忆原样再加一遍；mem0 用 infer=False 不会合并，这里按文字去重
    known = {_norm(m.text) for m in memories.values() if m.id not in deletes}
    adds: list[AddMemory] = []
    for a in wire.memory.add:
        text = a.text.strip()[:300]
        if text and _norm(text) not in known and len(adds) < MAX_MEMORY_ADDS:
            known.add(_norm(text))
            adds.append(AddMemory(text, a.kind))
    ops += adds
    dropped_count += sum(1 for d in wire.memory.delete if d.ref not in memories)
    dropped_count += sum(1 for u in wire.memory.update if u.ref not in memories)
    dropped_count += sum(1 for c in wire.review_checks if c.ref not in reviews)
    dropped_count += sum(1 for e in wire.skill_evidence if e.skill_id not in skill_ids)
    if dropped_count:
        logger.info(f"会话 {session.id} 的分析丢掉了 {dropped_count} 个不合格条目")

    report = SessionReport(
        session_id=session.id, child_id=session.child_id, day=session.started_at.astimezone(tz).date(),
        status="analyzed", goal=goal, goal_outcome=outcome,
        evidence=tuple(SkillEvidence(k, s) for k, s in _best(evidence).items()),
        review_checks=tuple(ReviewCheck(k, s) for k, s in _best(checks).items()),
        new_reviews=tuple(new_reviews.values()), dropped_reviews=dropped_reviews,
        fun_card=fun_card, highlight=highlight, hook=hook, hook_zh=hook_zh, placement=placement,
        metrics=session_metrics(session, inp.lines, questions),
    )
    return AnalysisResult(report=report, memory_ops=tuple(ops), call_name=clean_call_name(wire.call_name),
                          long_sentence=long, own_question=own_question)

