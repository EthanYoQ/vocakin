"""每日时长计算。纯函数，当前时间由调用方传入。"""

from collections.abc import Iterable
from datetime import datetime, time, tzinfo

from .models import Session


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
