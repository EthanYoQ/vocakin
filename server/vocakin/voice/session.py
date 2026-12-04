"""一次语音练习：SmallWebRTC 传输 → 用户聚合 → 实时模型 → 文字对齐 → 传输输出，外加转写旁路和时长闸门。"""

import asyncio
from dataclasses import dataclass

from loguru import logger
from pipecat.frames.frames import LLMMessagesAppendFrame, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frameworks.rtvi import RTVIProcessor
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from .. import config
from ..db import Database, now_utc
from ..instructions import (
    HELP_MESSAGES,
    OPENING_MESSAGE,
    THINK_START_MESSAGE,
    THINK_STOP_MESSAGE,
    WRAP_UP_MESSAGE,
)
from ..models import Provider, TurnMode
from .transcript import SpokenTextAligner, TranscriptRecorder, TranscriptTap
from .services import build_voice_setup

HELP_MESSAGE_TYPE = "help"
THINK_MESSAGE_TYPE = "think"
SESSION_ERROR_KIND = "session_error"


@dataclass(frozen=True)
class SessionPlan:
    """开会话前在 HTTP 层准备好的一切，会话内不再读孩子档案。"""

    child_id: int
    provider: Provider
    api_key: str
    instructions: str
    voice: str
    turn_mode: TurnMode
    remaining_seconds: int


def button_message(msg_type: str, data: dict | None) -> LLMMessagesAppendFrame | None:
    """前端按钮消息转成追加给模型的文本，不认识的返回 None。

    求助要模型马上回应；"等我想想"只让模型知道，不触发回复，否则按下按钮反而逼伙伴开口。
    """
    data = data or {}
    if msg_type == HELP_MESSAGE_TYPE:
        text = HELP_MESSAGES.get(data.get("kind"))
        return user_note(text) if text else None
    if msg_type == THINK_MESSAGE_TYPE:
        text = {"start": THINK_START_MESSAGE, "stop": THINK_STOP_MESSAGE}.get(data.get("state"))
        return user_note(text, run_llm=False) if text else None
    return None


def llm_failure_text(provider: Provider) -> str:
    name = "OpenAI" if provider == "openai" else "Gemini"
    return f"连不上 {name} 语音服务，这次没能开始。请让家长在家长页点「测试 key」检查 key 和网络。"


def user_note(text: str, run_llm: bool = True) -> LLMMessagesAppendFrame:
    return LLMMessagesAppendFrame(messages=[{"role": "user", "content": text}], run_llm=run_llm)


async def run_session(connection: SmallWebRTCConnection, plan: SessionPlan, db: Database) -> None:
    session = db.start_session(plan.child_id, now_utc())
    recorder = TranscriptRecorder(
        sink=lambda speaker, text, at: db.add_transcript_line(session.id, speaker, text, at),
        clock=now_utc,
    )
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True, audio_out_10ms_chunks=2),
    )
    setup = build_voice_setup(plan.provider, plan.api_key, plan.instructions, plan.voice, plan.turn_mode)
    context = LLMContext()
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context, realtime_service_mode=True, user_params=setup.user_params
    )
    pipeline = Pipeline([
        transport.input(),
        user_aggregator,
        TranscriptTap(recorder, side="child"),
        setup.llm,
        SpokenTextAligner(),
        transport.output(),
        TranscriptTap(recorder, side="companion"),
        assistant_aggregator,
    ])
    rtvi = RTVIProcessor()
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        rtvi_processor=rtvi,
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    async def daily_limit_guard() -> None:
        await asyncio.sleep(max(0, plan.remaining_seconds - config.WRAP_UP_GRACE_SECONDS))
        logger.info(f"孩子 {plan.child_id} 到达今日时长上限，开始收尾")
        await worker.queue_frames([user_note(WRAP_UP_MESSAGE)])
        await asyncio.sleep(config.WRAP_UP_GRACE_SECONDS)
        await worker.end(reason="daily_limit")

    guard: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _client):
        nonlocal guard
        guard = asyncio.create_task(daily_limit_guard())
        context.add_message({"role": "user", "content": OPENING_MESSAGE})
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _client):
        await runner.cancel()

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(_worker, frame):
        # 伙伴还没开过口就出错，基本是 key 无效或连不上厂商，留着会话只会让孩子对着空气说话
        if frame.processor is not setup.llm or recorder.companion_spoke:
            return
        logger.warning(f"孩子 {plan.child_id} 的实时模型启动失败：{frame.error}")
        await rtvi.send_server_message({"kind": SESSION_ERROR_KIND, "message": llm_failure_text(plan.provider)})
        await worker.end(reason="llm_failed")

    @rtvi.event_handler("on_client_message")
    async def on_client_message(_rtvi, message):
        note = button_message(message.type, message.data)
        if note:
            await worker.queue_frames([note])

    try:
        await runner.run()
    finally:
        if guard:
            guard.cancel()
        recorder.close()
        db.end_session(session.id, now_utc(), recorder.child_speaking_ms)
        logger.info(f"会话 {session.id} 结束，孩子开口 {recorder.child_speaking_ms} ms")
