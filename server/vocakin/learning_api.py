"""学习闭环的接口：孩子的结算页、打卡、趣事集，家长的周报和打卡日历。

接口模型只在这里，域类型不直接出网。家长能拿到的两个模型（WeeklyView、CheckinView）里没有任何来自转写的字段，
"家长看不到聊天原文"由这两个类型保证。
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .learning import LearningLoop
from .learning.progress import load_micro_skills
from .models import CalendarKind, CheckinStatus, Child, EvidenceState, Settlement, WeeklyReport


class CalendarDayView(BaseModel):
    day: date
    kind: CalendarKind


class CheckinView(BaseModel):
    today: date
    today_done: bool
    today_speaking_seconds: int
    today_turns: int
    streak: int
    streak_at_risk: bool
    total_days: int
    makeup_left_this_month: int
    days: list[CalendarDayView]

    @classmethod
    def of(cls, s: CheckinStatus) -> "CheckinView":
        return cls(today=s.today, today_done=s.today_done, today_speaking_seconds=s.today_speaking_ms // 1000,
                   today_turns=s.today_turns, streak=s.streak, streak_at_risk=s.streak_at_risk,
                   total_days=s.total_days, makeup_left_this_month=s.makeup_left_this_month,
                   days=[CalendarDayView(day=d.day, kind=d.kind) for d in s.days])


class FunCardView(BaseModel):
    title: str
    summary: str
    kept: bool


class SettlementView(BaseModel):
    session_id: int
    checkin: CheckinView
    analysis: Literal["pending", "ready", "too_short"]
    fun_card: FunCardView | None
    highlight: str | None
    hook: str | None

    @classmethod
    def of(cls, s: Settlement) -> "SettlementView":
        card = None
        if s.fun_card:
            card = FunCardView(title=s.fun_card_title or s.fun_card.title, summary=s.fun_card.summary,
                               kept=s.fun_card_kept)
        return cls(session_id=s.session_id, checkin=CheckinView.of(s.checkin), analysis=s.analysis,
                   fun_card=card, highlight=s.highlight, hook=s.hook)


class KeptCardView(BaseModel):
    session_id: int
    day: date
    title: str
    summary: str


class KeepBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)


class SkillRef(BaseModel):
    skill_id: str
    name_zh: str


class SkillChangeView(SkillRef):
    before: EvidenceState | None
    after: EvidenceState | None
    independent: int
    prompted: int
    modelled: int


class WeeklyView(BaseModel):
    week_start: date
    partial: bool
    practice_days: int
    total_minutes: int
    speaking_minutes: int
    english_ratio: float | None
    questions: int
    changes: list[SkillChangeView]
    watch: list[SkillRef]
    next_focus: list[SkillRef]
    reviews_retired: int
    reviews_open: int

    @classmethod
    def of(cls, w: WeeklyReport) -> "WeeklyView":
        catalog = load_micro_skills()

        def ref(sid: str) -> SkillRef:
            return SkillRef(skill_id=sid, name_zh=catalog[sid].name_zh)

        return cls(
            week_start=w.week_start, partial=w.partial, practice_days=w.practice_days,
            total_minutes=w.total_minutes, speaking_minutes=w.speaking_minutes, english_ratio=w.english_ratio,
            questions=w.questions,
            changes=[SkillChangeView(skill_id=c.skill_id, name_zh=c.name_zh, before=c.before, after=c.after,
                                     **dict(c.counts)) for c in w.changes],
            watch=[ref(s) for s in w.watch], next_focus=[ref(s) for s in w.next_focus],
            reviews_retired=w.reviews_retired, reviews_open=w.reviews_open,
        )


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def learning_router(learning: LearningLoop, require_child: Callable[..., Child],
                    owned_child: Callable[..., Child]) -> APIRouter:
    router = APIRouter()
    ChildDep = Annotated[Child, Depends(require_child)]
    OwnedDep = Annotated[Child, Depends(owned_child)]

    @router.get("/api/me/settlement")
    def settlement(child: ChildDep) -> SettlementView:
        if learning.session_closing(child):
            raise HTTPException(409, "这次聊天还在收尾")
        view = learning.settlement(child)
        if view is None:
            raise HTTPException(404, "还没有练习记录")
        return SettlementView.of(view)

    @router.get("/api/me/checkin")
    def my_checkin(child: ChildDep) -> CheckinView:
        return CheckinView.of(learning.checkin(child))

    @router.get("/api/me/fun-cards")
    def fun_cards(child: ChildDep) -> list[KeptCardView]:
        return [KeptCardView(session_id=c.session_id, day=c.day, title=c.title, summary=c.summary)
                for c in learning.fun_cards(child)]

    @router.put("/api/me/fun-cards/{session_id}")
    def keep_fun_card(session_id: int, body: KeepBody, child: ChildDep) -> dict:
        """收进趣事集，可同时改标题；重复调用只改标题。"""
        try:
            learning.keep_fun_card(child, session_id, body.title.strip() if body.title else None)
        except LookupError as e:
            raise HTTPException(404, "找不到这张趣事卡") from e
        return {"ok": True}

    @router.get("/api/children/{child_id}/weekly")
    def weekly(child: OwnedDep, week: date | None = None) -> WeeklyView:
        """week 是那一周的周一（孩子时区），不给就是本周。当前周在周日 20:00 之前 partial=True。"""
        start = monday_of(week or learning.today())
        return WeeklyView.of(learning.weekly(child, start))

    @router.get("/api/children/{child_id}/checkin")
    def child_checkin(child: OwnedDep) -> CheckinView:
        return CheckinView.of(learning.checkin(child))

    return router
