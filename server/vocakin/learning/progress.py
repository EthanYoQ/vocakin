"""学习进度的全部规则：微目标、三态、待复测、本周来了几天、周报、英文计数。

纯函数，不碰库、不碰时钟，"今天"由调用方传入。进度不落库，都从会话行和不可变的会话报告折叠出来。
"""

import json
import re
from dataclasses import replace
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from functools import cache
from pathlib import Path

from ..config import PACKAGE_DIR
from ..models import (
    DayPractice,
    EvidenceState,
    Goal,
    GoalOutcome,
    Level,
    MemoryRecord,
    MicroSkill,
    PlacementGoal,
    ReviewGoal,
    ReviewItem,
    Session,
    SessionReport,
    SkillChange,
    SkillCoach,
    SkillGoal,
    SkillId,
    SkillStanding,
    WeekStatus,
    WeeklyReport,
)

MICRO_SKILLS_PATH = PACKAGE_DIR / "data" / "micro_skills.json"

REVIEW_INTERVALS_DAYS = (2, 4, 7)  # 新建后 2 天到期；独立说出一次后隔 4 天；需要提示就回到 2 天
REVIEW_WINS_TO_RETIRE = 2
GOAL_MISS_LIMIT = 3  # 同一个目标连续 3 次没说出来（没机会或给了机会没说）就换一个
CHECKIN_SPEAKING_MS = 180_000  # 达标：当天开口累计 3 分钟，或 5 轮
CHECKIN_TURNS = 5
HOOK_MAX_AGE_DAYS = 7
ZH_CHARS_PER_WORD = 1.5
WEEKLY_COMPLETE_AT = time(20, 0)  # 周日 20:00 之后这一周的报告算完整
EVIDENCE_RANK: dict[EvidenceState, int] = {"independent": 3, "prompted": 2, "modelled": 1}
MEMORY_KIND_PRIORITY = ("upcoming", "unfinished_story", "interest", "person", "other")

EN_WORD = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")
_CJK = re.compile(r"[一-鿿]")


@cache
def load_micro_skills(path: Path = MICRO_SKILLS_PATH) -> dict[SkillId, MicroSkill]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {r["id"]: MicroSkill(**{**r, "coach": SkillCoach(**r["coach"]) if "coach" in r else None}) for r in rows}


def goal_key(goal: Goal) -> str:
    """"连续 3 次没说出来"按这个键计数。"""
    match goal:
        case SkillGoal(skill_id):
            return f"skill:{skill_id}"
        case ReviewGoal(review_key=key):
            return f"review:{key}"
        case PlacementGoal():
            return "placement"


def review_key(expression: str) -> str:
    """待复测项的身份：小写、折叠空白、去掉句末标点。"""
    text = " ".join(expression.casefold().split())
    return text.rstrip(".!?,;:。！？，")


def catalog_level(level: Level) -> Level:
    """目录只有 L1–L3。L4–L6 的孩子按 L3 目录选目标，是确定行为。"""
    return level if level in ("L1", "L2", "L3") else "L3"


_NEXT_CATALOG_LEVEL: dict[Level, Level | None] = {"L1": "L2", "L2": "L3", "L3": None}


def _ordered(reports: Sequence[SessionReport]) -> list[SessionReport]:
    return sorted(reports, key=lambda r: (r.day, r.session_id))


def skill_standings(reports: Sequence[SessionReport]) -> dict[SkillId, SkillStanding]:
    """状态取最近一条证据（退步也要看得出）。掌握 = 最近 2 条证据都是 independent。
    每个会话每个技能至多一条证据，所以这两条必然来自不同会话。"""
    history: dict[SkillId, list[tuple[date, EvidenceState]]] = {}
    for r in _ordered(reports):
        for ev in r.evidence:
            history.setdefault(ev.skill_id, []).append((r.day, ev.state))
    return {
        sid: SkillStanding(
            skill_id=sid, latest=items[-1][1], evidence_count=len(items),
            mastered=len(items) >= 2 and all(s == "independent" for _, s in items[-2:]),
            last_day=items[-1][0],
        )
        for sid, items in history.items()
    }


def review_queue(reports: Sequence[SessionReport]) -> dict[str, ReviewItem]:
    """按时间折叠待复测项。只读 new_reviews、review_checks、dropped_reviews，不读 goal_outcome，
    目标结果已在解析时并进 review_checks，同一事实不计两次。"""
    items: dict[str, ReviewItem] = {}
    for r in _ordered(reports):
        for check in r.review_checks:
            item = items.get(check.review_key)
            if not item or item.retired:
                continue
            if check.state == "independent":
                wins = item.wins + 1
                if wins >= REVIEW_WINS_TO_RETIRE:
                    items[item.review_key] = replace(item, wins=wins, retired_on=r.day)
                else:
                    gap = REVIEW_INTERVALS_DAYS[min(wins, len(REVIEW_INTERVALS_DAYS) - 1)]
                    items[item.review_key] = replace(item, wins=wins, due_on=r.day + timedelta(days=gap))
            else:
                items[item.review_key] = replace(item, due_on=r.day + timedelta(days=REVIEW_INTERVALS_DAYS[0]))
        for new in r.new_reviews:
            existing = items.get(new.review_key)
            if existing and not existing.retired:
                continue
            items[new.review_key] = ReviewItem(
                review_key=new.review_key, expression=new.expression, skill_id=new.skill_id,
                created_on=r.day, due_on=r.day + timedelta(days=REVIEW_INTERVALS_DAYS[0]), wins=0, retired_on=None,
            )
        for key in r.dropped_reviews:
            item = items.get(key)
            if item and not item.retired:
                items[key] = replace(item, retired_on=r.day)
    return items


def _blocked(key: str, recent: Sequence[tuple[Goal, GoalOutcome | None]]) -> bool:
    head = recent[:GOAL_MISS_LIMIT]
    return len(head) == GOAL_MISS_LIMIT and all(
        goal_key(g) == key and outcome in ("no_opportunity", "not_produced") for g, outcome in head
    )


def choose_goal(
    *, level: Level, needs_placement: bool, catalog: Mapping[SkillId, MicroSkill],
    reviews: Mapping[str, ReviewItem], standings: Mapping[SkillId, SkillStanding],
    recent: Sequence[tuple[Goal, GoalOutcome | None]], today: date,
) -> Goal:
    """design.md 5.3 与 pedagogy.md 2.2。候选依次是：到期复测、本级没掌握的技能、下一级没掌握的技能
    （本级都练过或都卡住时够一够）、本级最久没有证据的技能。连续 3 次没说出来的目标跳过。
    recent 最近的在前。"""
    if needs_placement:
        return PlacementGoal()
    due = sorted((r for r in reviews.values() if not r.retired and r.due_on <= today),
                 key=lambda r: (r.due_on, r.created_on, r.review_key))

    def goals_at(lvl: Level | None) -> list[MicroSkill]:
        return [s for s in catalog.values() if s.level == lvl and s.daily_goal]

    def unmastered(skills: list[MicroSkill]) -> list[MicroSkill]:
        return [s for s in skills if not (standings.get(s.id) and standings[s.id].mastered)]

    here = goals_at(catalog_level(level))
    stale = sorted(here, key=lambda s: standings[s.id].last_day if s.id in standings else date.min)
    candidates: list[Goal] = [ReviewGoal(r.review_key, r.expression, r.skill_id) for r in due]
    candidates += [SkillGoal(s.id) for s in
                   unmastered(here) + unmastered(goals_at(_NEXT_CATALOG_LEVEL[catalog_level(level)])) + stale]
    for goal in candidates:
        if not _blocked(goal_key(goal), recent):
            return goal
    return candidates[0]


def pick_memories(records: Sequence[MemoryRecord], ranked_ids: Sequence[str], *, limit: int = 5) -> tuple[str, ...]:
    """熟人式记忆：先取语义检索排在前面的，不够再按类型优先级和更新时间从新到旧补足。"""
    by_id = {r.id: r for r in records}
    chosen = [by_id[i] for i in dict.fromkeys(ranked_ids) if i in by_id][:limit]
    rest = sorted((r for r in records if r not in chosen),
                  key=lambda r: (MEMORY_KIND_PRIORITY.index(r.kind), -r.updated_at.timestamp()))
    chosen += rest[: limit - len(chosen)]
    return tuple(r.text for r in chosen)


def latest_meaningful(reports: Sequence[SessionReport]) -> SessionReport | None:
    """最近一份孩子真开过口的报告（too_short 不算，免得秒断的会话顶掉上一次的悬念）。"""
    analyzed = [r for r in _ordered(reports) if r.status == "analyzed"]
    return analyzed[-1] if analyzed else None


def pick_hook(reports: Sequence[SessionReport], today: date) -> SessionReport | None:
    """留下有效悬念的那份报告（悬念和它的中文卡面都在上面）；过期或最近一次没留悬念就是 None。"""
    last = latest_meaningful(reports)
    if not last or not last.hook or (today - last.day).days > HOOK_MAX_AGE_DAYS:
        return None
    return last


def day_practices(sessions: Sequence[Session], tz: tzinfo) -> list[DayPractice]:
    """会话按开始时间在孩子时区的日期归属，开口时长和轮数按天加总。"""
    totals: dict[date, list[int]] = {}
    for s in sessions:
        if s.ended_at is None:
            continue
        t = totals.setdefault(s.started_at.astimezone(tz).date(), [0, 0])
        t[0] += s.child_speaking_ms
        t[1] += s.child_turns
    return [DayPractice(day=d, speaking_ms=ms, turns=turns) for d, (ms, turns) in sorted(totals.items())]


def qualifies(p: DayPractice) -> bool:
    return p.speaking_ms >= CHECKIN_SPEAKING_MS or p.turns >= CHECKIN_TURNS


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_status(days: Sequence[DayPractice], today: date, week_start: date | None = None) -> WeekStatus:
    """week_start 不给就是 today 所在的周，未来的周按本周算。"""
    start = min(monday_of(week_start or today), monday_of(today))
    by_day = {p.day: p for p in days}
    today_p = by_day.get(today, DayPractice(today, 0, 0))
    week = [start + timedelta(days=i) for i in range(7)]
    came = tuple(d <= today and d in by_day and qualifies(by_day[d]) for d in week)
    return WeekStatus(week_start=start, today=today, came=came,
                      today_speaking_ms=today_p.speaking_ms, today_turns=today_p.turns)


def english_counts(child_lines: Sequence[str]) -> tuple[int, float]:
    text = "\n".join(child_lines)
    return len(EN_WORD.findall(text)), round(len(_CJK.findall(text)) / ZH_CHARS_PER_WORD, 2)


def weekly_report(
    *, week_start: date, now_local: datetime, level: Level, catalog: Mapping[SkillId, MicroSkill],
    reports: Sequence[SessionReport], sessions: Sequence[Session], tz: tzinfo,
) -> WeeklyReport:
    """before = 本周以前最新一条证据的状态，after = 截至本周日的最新状态。
    watch = 本周是目标或有证据、但本周证据少于 2 条的技能。
    next_focus = 下周到期的复测项对应的技能 → 最近是 prompted/modelled 的技能 → 下一个没掌握的技能，取前 2 个。"""
    week_end = week_start + timedelta(days=6)
    upto = [r for r in reports if r.day <= week_end]
    earlier = [r for r in upto if r.day < week_start]
    this_week = [r for r in upto if r.day >= week_start]
    week_sessions = [s for s in sessions if s.ended_at and week_start <= s.started_at.astimezone(tz).date() <= week_end]

    before, after = skill_standings(earlier), skill_standings(upto)
    week_counts: dict[SkillId, dict[EvidenceState, int]] = {}
    for r in this_week:
        for ev in r.evidence:
            c = week_counts.setdefault(ev.skill_id, {})
            c[ev.state] = c.get(ev.state, 0) + 1
    week_goals = {r.goal.skill_id for r in this_week if isinstance(r.goal, SkillGoal)}
    week_goals |= {r.goal.skill_id for r in this_week if isinstance(r.goal, ReviewGoal) and r.goal.skill_id}
    involved = [sid for sid in catalog if sid in week_counts or sid in week_goals]
    changes = tuple(
        SkillChange(
            skill_id=sid, name_zh=catalog[sid].name_zh,
            before=before[sid].latest if sid in before else None,
            after=after[sid].latest if sid in after else None,
            counts=tuple((s, week_counts.get(sid, {}).get(s, 0)) for s in EVIDENCE_RANK),
        )
        for sid in involved if sid in week_counts
    )
    watch = tuple(sid for sid in involved if sum(week_counts.get(sid, {}).values()) < 2)

    reviews_now = review_queue(upto)
    focus: list[SkillId] = []
    next_week = (week_end + timedelta(days=1), week_end + timedelta(days=7))
    focus += [r.skill_id for r in sorted(reviews_now.values(), key=lambda r: r.due_on)
              if not r.retired and r.skill_id in catalog and r.due_on <= next_week[1]]
    focus += [sid for sid, st in after.items() if sid in catalog and st.latest in ("prompted", "modelled")]
    focus += [s.id for s in catalog.values()
              if s.level == catalog_level(level) and s.daily_goal and not (s.id in after and after[s.id].mastered)]
    next_focus = tuple(dict.fromkeys(focus))[:2]

    days = day_practices(week_sessions, tz)
    en = sum(r.metrics.en_words for r in this_week)
    zh = sum(r.metrics.zh_words for r in this_week)
    total_seconds = sum((s.ended_at - s.started_at).total_seconds() for s in week_sessions)
    return WeeklyReport(
        week_start=week_start,
        partial=now_local < datetime.combine(week_end, WEEKLY_COMPLETE_AT, tzinfo=now_local.tzinfo),
        practice_days=sum(1 for p in days if qualifies(p)),
        total_minutes=round(total_seconds / 60),
        speaking_minutes=round(sum(s.child_speaking_ms for s in week_sessions) / 60_000),
        english_ratio=round(en / (en + zh), 3) if en + zh else None,
        questions=sum(r.metrics.questions for r in this_week),
        changes=changes, watch=watch, next_focus=next_focus,
        reviews_retired=sum(1 for r in reviews_now.values() if r.retired_on and r.retired_on >= week_start),
        reviews_open=sum(1 for r in reviews_now.values() if not r.retired),
    )
