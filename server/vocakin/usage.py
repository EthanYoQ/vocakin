"""每日时长和深夜时段。纯函数，当前时间由调用方传入。"""

from collections.abc import Iterable
from datetime import datetime, time, timedelta, tzinfo

from .models import QuietHours, Session


def start_of_day(now: datetime, tz: tzinfo) -> datetime:
    return datetime.combine(now.astimezone(tz).date(), time.min, tzinfo=tz)


def used_seconds_today(sessions: Iterable[Session], now: datetime, tz: tzinfo) -> float:
    """今日已用秒数。进行中的会话算到 now；跨零点的会话只算零点之后的部分。"""
    day_start = start_of_day(now, tz)
    total = 0.0
    for s in sessions:
        begin = max(s.started_at, day_start)
        end = min(s.ended_at or now, now)
        total += max(0.0, (end - begin).total_seconds())
    return total


def remaining_seconds_today(
    sessions: Iterable[Session], daily_minutes_limit: int, now: datetime, tz: tzinfo
) -> int:
    left = daily_minutes_limit * 60 - used_seconds_today(sessions, now, tz)
    return max(0, int(left))


def _next(now: datetime, at: time, tz: tzinfo) -> datetime:
    """now 之后（不含 now）孩子时区里下一次到 at 的时刻。"""
    candidate = datetime.combine(now.astimezone(tz).date(), at, tzinfo=tz)
    return candidate if candidate > now else candidate + timedelta(days=1)


def in_quiet_hours(quiet: QuietHours, now: datetime, tz: tzinfo) -> bool:
    t = now.astimezone(tz).time()
    if quiet.start < quiet.end:
        return quiet.start <= t < quiet.end
    return t >= quiet.start or t < quiet.end


def seconds_until_quiet(quiet: QuietHours, now: datetime, tz: tzinfo) -> int:
    return int((_next(now, quiet.start, tz) - now).total_seconds())


def _clock_zh(at: time) -> str:
    period = ("凌晨" if at.hour < 5 else "早上" if at.hour < 12 else "中午" if at.hour < 13
              else "下午" if at.hour < 18 else "晚上")
    hour = at.hour - 12 if at.hour > 12 else at.hour
    minute = "" if at.minute == 0 else "半" if at.minute == 30 else f" {at.minute} 分"
    return f"{period} {hour} 点{minute}"


def quiet_reason(quiet: QuietHours, now: datetime, tz: tzinfo, companion: str) -> str:
    """深夜时段里开聊被拦下时给孩子看的话。只说什么时候能再来，不说让伙伴难过之类的话。"""
    ends = _next(now, quiet.end, tz)
    day = "明天" if ends.date() > now.astimezone(tz).date() else ""
    when = f"{day}{_clock_zh(quiet.end)}"
    # 家长也可能把时段设在白天，那时说"去睡觉了"不对
    if quiet.start.hour >= 18 or quiet.start.hour < 5:
        return f"太晚啦，{companion} 也去睡觉了，{when}见"
    return f"现在是休息时间，{companion} 也在休息，{when}见"
