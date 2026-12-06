import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TextFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import run_test

from vocakin.db import Database
from vocakin.voice.services import build_voice_setup
from vocakin.voice.timeline import TurnTimeline, TurnTimelineObserver

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import turn_timeline  # noqa: E402

START = datetime(2026, 12, 5, 12, tzinfo=UTC)


def new_session(path: Path) -> tuple[Database, int]:
    db = Database(path)
    parent = db.ensure_parent("mom", "x")
    child = db.create_child(parent.id, nickname="Kiki", grade="4", username="kiki", password_hash="x",
                            level="L2", daily_minutes_limit=30, turn_mode="natural")
    return db, db.start_session(child.id, START).id


def timeline_into(db: Database, session_id: int) -> TurnTimeline:
    return TurnTimeline(sink=lambda kind, at, detail: db.add_turn_event(session_id, kind, at, detail),
                        clock=lambda: START)


def stored(db_path: Path) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT kind, detail FROM turn_events ORDER BY id").fetchall()
    finally:
        conn.close()


class FakeTurn(FrameProcessor):
    """模仿一轮真实对话里各方推出的帧：聚合器广播用户轮次和打断，实时服务往上游推转写、往下游推回复，
    传输输出广播伙伴说话。"""

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not isinstance(frame, TextFrame):
            await self.push_frame(frame, direction)
            return
        await self.broadcast_frame(UserStartedSpeakingFrame)
        await self.broadcast_interruption()
        await self.broadcast_frame(UserStoppedSpeakingFrame)
        await self.push_frame(TranscriptionFrame(" I like dogs. ", "", "t"), FrameDirection.UPSTREAM)
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(TTSStartedFrame())
        await self.broadcast_frame(BotStartedSpeakingFrame)
        await self.push_frame(LLMFullResponseEndFrame())
        await self.broadcast_frame(BotStoppedSpeakingFrame)


async def test_one_turn_is_recorded_once_per_event_in_order_without_any_words(tmp_path):
    db, session_id = new_session(tmp_path / "vocakin.db")
    observer = TurnTimelineObserver(timeline_into(db, session_id))
    await run_test(FakeTurn(), frames_to_send=[TextFrame("go")], observers=[observer])
    rows = stored(tmp_path / "vocakin.db")
    assert rows == [
        ("user_speech_started", None),
        ("interruption", None),
        ("user_speech_stopped", None),
        ("user_transcript", 12),
        ("response_started", None),
        ("model_audio_started", None),
        ("bot_audio_started", None),
        ("response_ended", None),
        ("bot_audio_stopped", None),
    ]
    conn = sqlite3.connect(tmp_path / "vocakin.db")
    dump = "\n".join(conn.iterdump())
    conn.close()
    assert "dogs" not in dump


class FakeServer:
    """OpenAI 服务端事件流，交给 pipecat 自己的事件分发去处理。"""

    def __init__(self, events: list[dict]):
        self._events = events

    async def __aiter__(self):
        for e in self._events:
            yield json.dumps(e)


def response(status: str) -> dict:
    return {"id": "r1", "object": "realtime.response", "status": status, "output": []}


async def test_openai_turn_detection_positions_and_cancelled_reply_are_recorded(tmp_path):
    db, session_id = new_session(tmp_path / "vocakin.db")
    llm = build_voice_setup("openai", "sk", "I", "ash", "natural", timeline_into(db, session_id)).llm
    llm._websocket = FakeServer([
        {"type": "input_audio_buffer.speech_started", "event_id": "e1", "audio_start_ms": 1200, "item_id": "i1"},
        {"type": "input_audio_buffer.speech_stopped", "event_id": "e2", "audio_end_ms": 3400, "item_id": "i1"},
        {"type": "response.created", "event_id": "e3", "response": response("in_progress")},
        {"type": "response.done", "event_id": "e4", "response": response("cancelled")},
        {"type": "response.created", "event_id": "e5", "response": response("in_progress")},
        {"type": "response.done", "event_id": "e6", "response": response("completed")},
    ])
    await llm._receive_task_handler()
    assert stored(tmp_path / "vocakin.db") == [
        ("vad_speech_started", 1200),
        ("vad_speech_stopped", 3400),
        ("response_created", None),
        ("response_cancelled", None),
        ("response_created", None),
        ("response_completed", None),
    ]


async def test_openai_response_usage_is_recorded_as_token_counts(tmp_path):
    db, session_id = new_session(tmp_path / "vocakin.db")
    llm = build_voice_setup("openai", "sk", "I", "ash", "natural", timeline_into(db, session_id)).llm
    done = response("completed") | {"usage": {
        "total_tokens": 4300, "input_tokens": 4000, "output_tokens": 300,
        "input_token_details": {"audio_tokens": 900, "text_tokens": 3100, "cached_tokens": 3500,
                                "cached_tokens_details": {"audio_tokens": 600, "text_tokens": 2900}},
        "output_token_details": {"audio_tokens": 260, "text_tokens": 40}}}
    llm._websocket = FakeServer([{"type": "response.done", "event_id": "e1", "response": done}])
    await llm._receive_task_handler()
    assert stored(tmp_path / "vocakin.db") == [
        ("response_completed", None),
        ("usage_input_audio", 900), ("usage_input_text", 3100),
        ("usage_output_audio", 260), ("usage_output_text", 40),
        ("usage_cached_audio", 600), ("usage_cached_text", 2900),
    ]


def test_timeline_write_failure_does_not_raise():
    def broken(*_):
        raise sqlite3.OperationalError("database is locked")

    TurnTimeline(sink=broken, clock=lambda: START).record("response_created")


# 只读工具

EVENTS = [
    # 开场
    (0.5, "response_created", None), (0.6, "response_started", None), (0.9, "model_audio_started", None),
    (1.0, "bot_audio_started", None), (3.0, "response_completed", None), (3.0, "response_ended", None),
    (4.0, "bot_audio_stopped", None),
    # 第 1 轮：正常接话。开口到达 5.0、audio_start 4.3 秒，按 0.7 秒开口判定延迟两边时钟对齐；
    # 判停 7.2 到达、audio_end 6.0 秒，减去 0.15 秒到达延迟，服务端晚判 1.05 秒
    (5.0, "vad_speech_started", 4300), (5.0, "user_speech_started", None), (5.0, "interruption", None),
    (7.2, "vad_speech_stopped", 6000), (7.2, "user_speech_stopped", None), (7.7, "user_transcript", 12),
    (7.8, "response_created", None), (7.9, "response_started", None), (8.5, "model_audio_started", None),
    (8.6, "bot_audio_started", None), (9.0, "response_completed", None), (9.0, "response_ended", None),
    (10.0, "bot_audio_stopped", None),
    # 第 2 轮：回复刚开始就被一声噪声取消
    (12.0, "vad_speech_started", 11300), (12.0, "user_speech_started", None), (12.0, "interruption", None),
    (13.0, "vad_speech_stopped", 12100), (13.0, "user_speech_stopped", None),
    (13.2, "response_created", None), (13.3, "response_started", None), (13.4, "user_transcript", 5),
    # 第 3 轮：噪声，转写是空的，没有回复
    (13.5, "vad_speech_started", 12800), (13.5, "user_speech_started", None), (13.5, "interruption", None),
    (13.6, "response_cancelled", None), (13.6, "response_ended", None),
    (14.0, "vad_speech_stopped", 13200), (14.0, "user_speech_stopped", None), (14.3, "user_transcript", 0),
]


def fill(db: Database, session_id: int) -> None:
    for t, kind, detail in EVENTS:
        db.add_turn_event(session_id, kind, START + timedelta(seconds=t), detail)


def turn_rows(out: str) -> list[str]:
    return out.split("轮  开口")[1].splitlines()[1:]


def test_tool_reports_intervals_per_turn_while_the_server_holds_the_db_open(tmp_path, capsys):
    path = tmp_path / "data dir" / "vocakin.db"
    path.parent.mkdir()
    db, session_id = new_session(path)
    fill(db, session_id)

    assert turn_timeline.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert f"会话 {session_id}" in out
    assert "    7.70  user_transcript  12" in out
    assert turn_rows(out) == [
        "开场  -  -  -  -  -  -  完成",
        "1  5.00  0.50  12  1.05  1.40  2.45  完成",
        "2  12.00  0.40  5  0.75  -  -  取消 0.40s（未出声）",
        "3  13.50  0.30  0  0.65  -  -  -",
    ]
    db.close()


def test_gemini_reply_cut_by_interruption_counts_as_cancelled(tmp_path, capsys):
    db, session_id = new_session(tmp_path / "vocakin.db")
    for t, kind in [(1.0, "user_speech_started"), (2.0, "user_speech_stopped"), (2.5, "response_started"),
                    (2.8, "bot_audio_started"), (3.0, "user_speech_started"), (3.0, "interruption"),
                    (3.0, "response_ended")]:
        db.add_turn_event(session_id, kind, START + timedelta(seconds=t), None)
    assert turn_timeline.main([str(tmp_path / "vocakin.db"), str(session_id)]) == 0
    assert turn_rows(capsys.readouterr().out)[1] == "1  1.00  -  -  -  0.80  -  取消 0.50s（已出声）"


def test_tool_on_db_from_before_the_timeline_says_so(tmp_path, capsys):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, started_at TEXT)")
    conn.close()
    assert turn_timeline.main([str(path)]) == 1
    assert "没有时间线" in capsys.readouterr().err
