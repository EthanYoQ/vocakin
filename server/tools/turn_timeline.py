"""只读查看一场通话的轮次时间线，找伙伴迟迟不接话卡在哪一步。只用标准库，以只读方式打开数据库。

数据来自 turn_events 表（事件种类和 detail 的含义见 vocakin/voice/timeline.py），表里没有任何文字内容。

用法：
    容器里：docker exec <容器名> python /app/server/tools/turn_timeline.py /data/vocakin.db [会话 id]
    本机：  server/.venv/Scripts/python.exe server/tools/turn_timeline.py data/vocakin.db [会话 id]
不给会话 id 时看最近一场有时间线的会话。

每轮从孩子开口算起（OpenAI 自然对话以先到的服务端 vad_speech_started 为准，其余用 user_speech_started），
开口前伙伴的话算"开场"。几个间隔：
    停嘴→转写：管线判定孩子说完，到孩子这段话的转写到达
    停嘴→出声：管线判定孩子说完，到伙伴声音开始播出
    判停晚于说完：OpenAI 服务端判定说完时，离它认定的说话结束点（audio_end_ms）过了多久，
        用同一轮开口事件校准两边时钟，再减去开口判定本身的延迟。只是估计，见 turn_lag 的说明。
        audio_end_ms 本身比真实说完晚约 0.5 到 0.9 秒（实测片段按音量目测），所以这一列偏小、不会偏大
    说完→出声（估）：判停晚于说完 + 停嘴→出声，孩子实际感到的等待。服务端迟迟不判停时，停嘴→出声看着正常，
        这一列才会变大
    回复：这一轮里开始的每次回复的结局。取消的写出从开始到取消的秒数，以及取消前伙伴有没有出声
"""

import argparse
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

STATUS_KINDS = {
    "response_completed": "完成",
    "response_cancelled": "取消",
    "response_incomplete": "不完整",
    "response_failed": "失败",
}
# OpenAI 服务端听到开口要攒一段语音才发 speech_started。2026-12-05 实测（gpt-realtime-2.1，semantic_vad low，
# TTS 语音按实时节奏送）：到达比 audio_start_ms 晚，150 次中位数 0.69 秒、5% 到 95% 分位 0.66 到 0.74 秒；
# 立刻判停时 speech_stopped 到达比 audio_end_ms 晚，93 次中位数 0.15 秒、分位 0.11 到 0.22 秒
START_DETECT_SECONDS = 0.7
STOP_ARRIVAL_SECONDS = 0.15


@dataclass(frozen=True)
class Event:
    t: float  # 距会话开始的秒数
    kind: str
    detail: int | None


@dataclass
class Response:
    opened: float
    outcome: str = "未结束"
    closed: float | None = None
    voiced: bool = False

    def describe(self) -> str:
        if self.outcome in ("完成", "未结束") or self.closed is None:
            return self.outcome
        return f"{self.outcome} {self.closed - self.opened:.2f}s（{'已' if self.voiced else '未'}出声）"


@dataclass
class Turn:
    label: str
    events: list[Event]
    responses: list[Response] = field(default_factory=list)

    def first(self, kind: str, after: float | None = None) -> Event | None:
        return next((e for e in self.events if e.kind == kind and (after is None or e.t >= after)), None)

    def stop(self) -> Event | None:
        """孩子说完：伙伴出声前最后一次判停；伙伴没出声就取这轮最后一次判停。"""
        voice = self.first("bot_audio_started")
        stops = [e for e in self.events if e.kind == "user_speech_stopped" and (voice is None or e.t <= voice.t)]
        return stops[-1] if stops else None

    def transcript_chars(self) -> int | None:
        counts = [e.detail or 0 for e in self.events if e.kind == "user_transcript"]
        return sum(counts) if counts else None

    def turn_lag(self) -> float | None:
        """服务端判定说完比它认定的说话结束点晚多少秒。

        audio_*_ms 是输入音频里的位置，和墙钟差一个偏移（音频从连上那刻开始送，丢包时还会慢慢错开），
        所以用同一轮的开口事件求偏移：偏移 ≈ 开口到达 − audio_start_ms − 开口判定延迟。
        """
        started = self.first("vad_speech_started")
        stopped = [e for e in self.events if e.kind == "vad_speech_stopped"]
        if started is None or not stopped or started.detail is None or stopped[-1].detail is None:
            return None
        offset = started.t - started.detail / 1000 - START_DETECT_SECONDS
        return stopped[-1].t - stopped[-1].detail / 1000 - offset - STOP_ARRIVAL_SECONDS


def open_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load(conn: sqlite3.Connection, session_id: int | None) -> tuple[int, datetime, list[Event]] | None:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'turn_events'").fetchone() is None:
        return None
    if session_id is None:
        row = conn.execute("SELECT MAX(session_id) AS id FROM turn_events").fetchone()
        if row["id"] is None:
            return None
        session_id = row["id"]
    session = conn.execute("SELECT started_at FROM sessions WHERE id = ?", (session_id,)).fetchone()
    rows = conn.execute(
        "SELECT at, kind, detail FROM turn_events WHERE session_id = ? ORDER BY at, id", (session_id,)
    ).fetchall()
    if session is None or not rows:
        return None
    started = datetime.fromisoformat(session["started_at"])
    events = [Event((datetime.fromisoformat(r["at"]) - started).total_seconds(), r["kind"], r["detail"])
              for r in rows]
    return session_id, started, events


def split_turns(events: list[Event]) -> list[Turn]:
    turns = [Turn("开场", [])]
    # OpenAI 服务端的开口事件先到，管线的开口帧随后才到，两者属于同一轮
    awaiting_pipeline_start = False
    for e in events:
        if e.kind == "vad_speech_started" or (e.kind == "user_speech_started" and not awaiting_pipeline_start):
            turns.append(Turn(str(len(turns)), []))
        awaiting_pipeline_start = e.kind == "vad_speech_started" or (
            awaiting_pipeline_start and e.kind != "user_speech_started")
        turns[-1].events.append(e)
    _attach_responses(turns, has_status=any(e.kind in STATUS_KINDS for e in events))
    return turns


def _attach_responses(turns: list[Turn], has_status: bool) -> None:
    """OpenAI 用 response_created 到 response.done 的状态界定一次回复；Gemini 没有状态，
    用 response_started 到 response_ended，期间有打断就算取消。回复归到它开始时所在的那一轮。"""
    opener, closer = ("response_created", None) if has_status else ("response_started", "response_ended")
    current: Response | None = None
    for turn in turns:
        for e in turn.events:
            if e.kind == opener and current is None:
                current = Response(e.t)
                turn.responses.append(current)
            elif current is None:
                continue
            elif e.kind == "bot_audio_started":
                current.voiced = True
            elif e.kind == "interruption" and not has_status:
                current.outcome = "取消"
            elif e.kind in STATUS_KINDS or e.kind == closer:
                if e.kind in STATUS_KINDS:
                    current.outcome = STATUS_KINDS[e.kind]
                elif current.outcome == "未结束":
                    current.outcome = "完成"
                current.closed = e.t
                current = None


def _gap(a: Event | None, b: Event | None) -> str:
    return f"{b.t - a.t:.2f}" if a and b else "-"


def report(session_id: int, started: datetime, events: list[Event]) -> str:
    lines = [f"会话 {session_id}，开始于 {started.isoformat()}，{len(events)} 个事件", "", "  秒数  事件  细节"]
    lines += [f"{e.t:8.2f}  {e.kind}" + (f"  {e.detail}" if e.detail is not None else "") for e in events]
    lines += ["", "轮次（秒，- 表示这轮没有对应事件）",
              "轮  开口  停嘴→转写  字数  判停晚于说完  停嘴→出声  说完→出声（估）  回复"]
    for turn in split_turns(events):
        start = turn.first("user_speech_started")
        stop = turn.stop()
        transcript = turn.first("user_transcript", after=stop.t) if stop else None
        voice = turn.first("bot_audio_started", after=stop.t) if stop else None
        chars = turn.transcript_chars()
        lag = turn.turn_lag()
        replies = "；".join(r.describe() for r in turn.responses) or "-"
        felt = f"{lag + voice.t - stop.t:.2f}" if lag is not None and voice and stop else "-"
        lines.append(
            f"{turn.label}  {f'{start.t:.2f}' if start else '-'}  {_gap(stop, transcript)}  "
            f"{chars if chars is not None else '-'}  {f'{lag:.2f}' if lag is not None else '-'}  "
            f"{_gap(stop, voice)}  {felt}  {replies}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读查看一场通话的轮次时间线")
    ap.add_argument("db", type=Path)
    ap.add_argument("session_id", type=int, nargs="?")
    args = ap.parse_args(argv)
    if not args.db.exists():
        print(f"找不到数据库 {args.db}", file=sys.stderr)
        return 2
    conn = open_readonly(args.db)
    try:
        loaded = load(conn, args.session_id)
    finally:
        conn.close()
    if loaded is None:
        print("没有时间线：库里还没有 turn_events，或这场会话没有记录", file=sys.stderr)
        return 1
    print(report(*loaded))
    return 0


if __name__ == "__main__":
    sys.exit(main())
