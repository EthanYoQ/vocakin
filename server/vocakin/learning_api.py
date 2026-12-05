"""学习闭环的接口：孩子的结算页、打卡、趣事集、星星和好友等级，家长的周报、打卡日历和星星。

接口模型只在这里，域类型不直接出网。家长的周报和打卡（WeeklyView、CheckinView）里没有任何来自转写的字段。
唯一的例外是家长端的星星（ParentStarsView）：设计稿第 10 节要求家长看到每颗星对应的那句话，
所以长句星、好奇星带孩子的原句，其余转写仍然不出网。
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .learning import LearningLoop
from .learning.progress import load_micro_skills
from .models import (
    STAR_KINDS,
    CalendarKind,
    CheckinStatus,
    Child,
    EvidenceState,
    Friendship,
    Settlement,
    Star,
    StarKind,
    WeeklyReport,
)
from .personas import personas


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


class LevelView(BaseModel):
    level: int
    points: int
    floor: int  # 本级起点
    next_at: int | None  # 下一级门槛，满级 null

    @classmethod
    def of(cls, f: Friendship) -> "LevelView":
        return cls(level=f.level, points=f.points, floor=f.floor, next_at=f.next_at)


class StoryView(BaseModel):
    level: int
    en: str
    zh: str


class FriendView(LevelView):
    """一位伙伴的好友等级和已解锁的小故事（没解锁的不下发）。"""

    persona_id: str
    name: str
    story_total: int
    stories: list[StoryView]


class StarView(BaseModel):
    kind: StarKind
    earned: bool
    new: bool  # 这次会话拿到的
    quote: str | None
    count: int | None


class FriendshipChangeView(BaseModel):
    persona_id: str
    name: str
    before: LevelView
    after: LevelView


class SettlementView(BaseModel):
    session_id: int
    checkin: CheckinView
    analysis: Literal["pending", "ready", "too_short"]
    fun_card: FunCardView | None
    highlight: str | None
    hook: str | None
    persona_id: str | None
    english_turns: int
    stars: list[StarView]  # 固定三颗，按开口、长句、好奇的顺序；分析还没完成时都是没拿到
    stars_full_before: bool  # 这次聊天之前当天三颗就已经齐了
    friendship: FriendshipChangeView | None

    @classmethod
    def of(cls, s: Settlement, name: str | None) -> "SettlementView":
        card = None
        if s.fun_card:
            card = FunCardView(title=s.fun_card_title or s.fun_card.title, summary=s.fun_card.summary,
                               kept=s.fun_card_kept)
        by_kind = {star.kind: star for star in s.day_stars}
        stars = [StarView(kind=k, earned=k in by_kind, new=k in by_kind and by_kind[k].session_id == s.session_id,
                          quote=by_kind[k].quote if k in by_kind else None,
                          count=by_kind[k].count if k in by_kind else None) for k in STAR_KINDS]
        change = None
        if s.persona_id and s.friendship and s.friendship_before:
            change = FriendshipChangeView(persona_id=s.persona_id, name=name or s.persona_id,
                                          before=LevelView.of(s.friendship_before), after=LevelView.of(s.friendship))
        return cls(session_id=s.session_id, checkin=CheckinView.of(s.checkin), analysis=s.analysis,
                   fun_card=card, highlight=s.highlight, hook=s.hook, persona_id=s.persona_id,
                   english_turns=s.english_turns, stars=stars,
                   stars_full_before=sum(1 for star in s.day_stars if star.session_id != s.session_id) == len(STAR_KINDS),
                   friendship=change)


class MyStarsView(BaseModel):
    """首页和「我的」用：今天拿到的星星种类，和每位伙伴的好友等级。"""

    today: list[StarKind]
    friends: list[FriendView]


class ParentStarView(BaseModel):
    kind: StarKind
    persona_name: str | None
    quote: str | None
    count: int | None


class ParentStarDay(BaseModel):
    day: date
    stars: list[ParentStarView]


class ParentStarsView(BaseModel):
    days: list[ParentStarDay]  # 最近的在前，只列拿到过星星的日子
    friends: list[FriendView]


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


PARENT_STAR_DAYS = 14


def learning_router(learning: LearningLoop, require_child: Callable[..., Child],
                    owned_child: Callable[..., Child]) -> APIRouter:
    router = APIRouter()
    ChildDep = Annotated[Child, Depends(require_child)]
    OwnedDep = Annotated[Child, Depends(owned_child)]

    def friends(child: Child) -> list[FriendView]:
        views = []
        for persona in personas().values():
            f = learning.friendship(child, persona.id)
            views.append(FriendView(
                **LevelView.of(f).model_dump(), persona_id=persona.id, name=learning.companion_name(child, persona.id),
                story_total=len(persona.stories),
                stories=[StoryView(level=st.level, en=st.en, zh=st.zh) for st in persona.stories if st.level <= f.level],
            ))
        return views

    @router.get("/api/me/settlement")
    def settlement(child: ChildDep) -> SettlementView:
        if learning.session_closing(child):
            raise HTTPException(409, "这次聊天还在收尾")
        view = learning.settlement(child)
        if view is None:
            raise HTTPException(404, "还没有练习记录")
        return SettlementView.of(view, learning.companion_name(child, view.persona_id) if view.persona_id else None)

    @router.get("/api/me/stars")
    def my_stars(child: ChildDep) -> MyStarsView:
        today = learning.today()
        earned = {s.kind for s in learning.stars(child, since=today) if s.day == today}
        return MyStarsView(today=[k for k in STAR_KINDS if k in earned], friends=friends(child))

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

    @router.get("/api/children/{child_id}/stars")
    def child_stars(child: OwnedDep) -> ParentStarsView:
        """最近 14 天每天的星星和对应的那句话，每位伙伴的等级和已解锁小故事的全文。"""
        since = learning.today() - timedelta(days=PARENT_STAR_DAYS - 1)
        by_day: dict[date, list[Star]] = {}
        for s in learning.stars(child, since=since):
            by_day.setdefault(s.day, []).append(s)
        order = {k: i for i, k in enumerate(STAR_KINDS)}
        days = [ParentStarDay(day=d, stars=[
            ParentStarView(kind=s.kind, quote=s.quote, count=s.count,
                           persona_name=learning.companion_name(child, s.persona_id) if s.persona_id else None)
            for s in sorted(stars, key=lambda s: order[s.kind])]) for d, stars in sorted(by_day.items(), reverse=True)]
        return ParentStarsView(days=days, friends=friends(child))

    return router
