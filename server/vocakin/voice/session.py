"""一次语音练习：传输（SmallWebRTC 或 WebSocket）→ 用户聚合 → 实时模型（或识别、文本模型、合成三段）→ 传输输出，
外加转写旁路、轮次时间线和时长闸门。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from loguru import logger
from pipecat.frames.frames import InterruptionWorkerFrame, LLMMessagesAppendFrame, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregator
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIProcessor
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from starlette.websockets import WebSocket
from pipecat.workers.runner import WorkerRunner

from .. import config
from ..db import Database, now_utc
from ..instructions import AWAY_MESSAGE, HELP_MESSAGES, REST_MESSAGE, WRAP_UP_MESSAGE
from ..models import Goal, Provider, RealtimeTier, TurnMode
from .transcript import SpokenTextAligner, TranscriptRecorder, TranscriptTap
from .services import CascadeVoice, Credentials, RealtimeVoice, VoiceEngine, build_voice_setup
from .timeline import TurnTimeline, TurnTimelineObserver
from .think import HoldOutputGate, HoldSilenceGate, HoldState, ThinkHold

HELP_MESSAGE_TYPE = "help"
THINK_MESSAGE_TYPE = "think"
AWAY_MESSAGE_TYPE = "away"
SESSION_ERROR_KIND = "session_error"
SESSION_REPLACED_KIND = "session_replaced"
SESSION_REPLACED_TEXT = "你在别的页面开始了新的聊天，这里先结束啦。"
REST_SUGGESTED_KIND = "rest_suggested"

CueKind = Literal["rest", "wrap_up", "end"]


@dataclass(frozen=True)
class Cue:
    at: float  # 伙伴开场后的秒数
    kind: CueKind


def session_cues(remaining_seconds: int, *, rest_after: int = config.REST_SUGGEST_SECONDS,
                 grace: int = config.WRAP_UP_GRACE_SECONDS,
                 min_lead: int = config.REST_SUGGEST_MIN_LEAD_SECONDS) -> list[Cue]:
    """一次会话里服务端按时间主动做的事：聊满一阵提议休息（至多一次），到点收尾，再结束。
    剩余时长已经算上了每日上限和深夜时段，两种到点都走同一个收尾。"""
    wrap_at = max(0, remaining_seconds - grace)
    rest = [Cue(rest_after, "rest")] if rest_after + min_lead <= wrap_at else []
    return [*rest, Cue(wrap_at, "wrap_up"), Cue(wrap_at + grace, "end")]


async def play_cues(cues: list[Cue], act: Callable[[CueKind], Awaitable[None]],
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    elapsed = 0.0
    for cue in cues:
        await sleep(max(0.0, cue.at - elapsed))
        elapsed = cue.at
        await act(cue.kind)


@dataclass(frozen=True)
class SessionPlan:
    """开会话前在 HTTP 层准备好的一切，会话内不再读孩子档案。"""

    child_id: int
    persona_id: str
    provider: Provider
    credentials: Credentials
    instructions: str
    voice: str
    turn_mode: TurnMode
    remaining_seconds: int
    goal: Goal
    opening: str  # 开场时追加给模型的那条说明：接着聊、问称呼、小故事、话题卡或随便聊的问候
    story_level: int | None = None  # 开场讲的小故事；记在会话行上，伙伴开过口才算讲过
    realtime_tier: RealtimeTier = "standard"  # 只对 OpenAI 线路生效


class SessionHandle:
    """一个孩子正在进行的会话。新会话要开始时，通过它让旧会话收尾，并等它把时长落库。"""

    def __init__(self):
        self.stop_requested = asyncio.Event()
        self.ended = asyncio.Event()
        # 旧会话不响应收尾时用它强制断开传输；设置了就表示会话已开始
        self.disconnect: Callable[[], Awaitable[None]] | None = None

    @property
    def started(self) -> bool:
        return self.disconnect is not None


class OneSessionPerChild:
    """同一个孩子同一时间只留一个会话：新会话开始前先结束旧会话。

    用每个孩子一把锁把"结束旧会话、算剩余时长、建新连接"串起来，并发的 offer 不会同时通过检查。
    """

    STOP_TIMEOUT_SECONDS = 5

    def __init__(self, on_release: Callable[[], None] = lambda: None):
        self._locks: dict[int, asyncio.Lock] = {}
        self._live: dict[int, SessionHandle] = {}
        self._on_release = on_release

    @asynccontextmanager
    async def claim(self, child_id: int):
        async with self._locks.setdefault(child_id, asyncio.Lock()):
            old = self._live.pop(child_id, None)
            if old and old.started:
                old.stop_requested.set()
                try:
                    await asyncio.wait_for(old.ended.wait(), self.STOP_TIMEOUT_SECONDS)
                except TimeoutError:
                    # 不让新旧会话并存，否则每日上限又能被绕过
                    logger.warning(f"孩子 {child_id} 的旧会话 {self.STOP_TIMEOUT_SECONDS} 秒内没有结束，强制断开")
                    await old.disconnect()
                    try:
                        await asyncio.wait_for(old.ended.wait(), self.STOP_TIMEOUT_SECONDS)
                    except TimeoutError:
                        logger.error(f"孩子 {child_id} 的旧会话强制断开后仍未结束")
            handle = SessionHandle()
            yield handle
            if handle.started:
                self._live[child_id] = handle

    def release(self, child_id: int, handle: SessionHandle) -> None:
        """会话结束落库后调用。被顶替的会话已不在 _live 里，也要通知，所以回调放在判断外面。"""
        if self._live.get(child_id) is handle:
            del self._live[child_id]
        self._on_release()


def button_message(msg_type: str, data: dict | None) -> LLMMessagesAppendFrame | None:
    """求助按钮和"孩子走开了"消息转成追加给模型、要它马上回应的固定文本，不认识的返回 None。"等我想想"由 ThinkHold 处理。"""
    data = data or {}
    if msg_type == HELP_MESSAGE_TYPE:
        text = HELP_MESSAGES.get(data.get("kind"))
        return user_note(text) if text else None
    if msg_type == AWAY_MESSAGE_TYPE:
        return user_note(AWAY_MESSAGE)
    return None


PROVIDER_NAMES: dict[Provider, str] = {"openai": "OpenAI", "gemini": "Gemini", "doubao": "豆包", "seed": "豆包实时"}


def llm_failure_text(provider: Provider) -> str:
    name = PROVIDER_NAMES[provider]
    return f"连不上 {name} 语音服务，这次没能开始。请让家长在家长页点「测试 key」检查 key 和网络。"


def user_note(text: str, run_llm: bool = True) -> LLMMessagesAppendFrame:
    return LLMMessagesAppendFrame(messages=[{"role": "user", "content": text}], run_llm=run_llm)


def webrtc_transport(connection: SmallWebRTCConnection) -> SmallWebRTCTransport:
    return SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True, audio_out_10ms_chunks=2),
    )


def websocket_transport(websocket: WebSocket) -> FastAPIWebsocketTransport:
    """浏览器端 @pipecat-ai/websocket-transport 用 protobuf 帧，麦克风 16k 上行，24k 下行（两边默认值一致）。"""
    return FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True, audio_out_enabled=True, audio_out_10ms_chunks=2,
            serializer=ProtobufFrameSerializer(),
            # 来源已在 app.py 校验，不让 PIPECAT_ALLOWED_ORIGINS 环境变量再改变行为
            allowed_origins=[],
        ),
    )


def voice_processors(engine: VoiceEngine, user_aggregator: LLMUserAggregator, child_tap: TranscriptTap,
                     hold: HoldState) -> list[FrameProcessor]:
    """传输输入和输出之间的处理器。

    实时模型：孩子转写由模型往上游推，旁路放在用户聚合器后面；模型文字比音频先到，要 SpokenTextAligner 排到音频后面。
    单独转写的实时模型和级联：用户聚合器会吃掉往下游走的转写，旁路要放在识别和聚合器之间（聚合器往上游广播的说话帧
    旁路也收得到）。实时模式下聚合器把转写记进上下文后推往下游的上下文帧，Seed 只拿来更新对话记录，不回复。
    级联的合成按句把文字排在该句音频后面，不需要对齐。HoldSilenceGate 只对 Gemini 生效，级联不放。
    """
    match engine:
        case RealtimeVoice(llm=llm, transcriber=None):
            return [user_aggregator, child_tap, HoldSilenceGate(hold), llm, HoldOutputGate(hold), SpokenTextAligner()]
        case RealtimeVoice(llm=llm, transcriber=stt):
            return [stt, child_tap, user_aggregator, HoldSilenceGate(hold), llm, HoldOutputGate(hold),
                    SpokenTextAligner()]
        case CascadeVoice(stt=stt, llm=llm, tts=tts):
            return [stt, child_tap, user_aggregator, llm, tts, HoldOutputGate(hold)]


async def run_session(transport: BaseTransport, plan: SessionPlan, db: Database, handle: SessionHandle) -> None:
    try:
        await _run_session(transport, plan, db, handle)
    finally:
        handle.ended.set()


async def _run_session(transport: BaseTransport, plan: SessionPlan, db: Database, handle: SessionHandle) -> None:
    session = db.start_session(plan.child_id, now_utc(), plan.persona_id, plan.story_level)
    db.set_session_goal(session.id, plan.goal)
    recorder = TranscriptRecorder(
        sink=lambda speaker, text, at: db.add_transcript_line(session.id, speaker, text, at),
        clock=now_utc,
    )
    timeline = TurnTimeline(
        sink=lambda kind, at, detail: db.add_turn_event(session.id, kind, at, detail),
        clock=now_utc,
    )
    setup = build_voice_setup(plan.provider, plan.credentials, plan.instructions, plan.voice, plan.turn_mode, timeline,
                              plan.realtime_tier)
    think = ThinkHold(setup.hold)
    context = LLMContext()
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context, realtime_service_mode=isinstance(setup.engine, RealtimeVoice), user_params=setup.user_params
    )
    pipeline = Pipeline([
        transport.input(),
        *voice_processors(setup.engine, user_aggregator, TranscriptTap(recorder, side="child"), think.state),
        transport.output(),
        TranscriptTap(recorder, side="companion"),
        assistant_aggregator,
    ])
    rtvi = RTVIProcessor()
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        rtvi_processor=rtvi,
        observers=[TurnTimelineObserver(timeline)],
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    async def on_cue(kind: CueKind) -> None:
        match kind:
            case "rest":
                logger.info(f"孩子 {plan.child_id} 这次聊满 {config.REST_SUGGEST_SECONDS} 秒，伙伴提议休息")
                await worker.queue_frames([user_note(REST_MESSAGE)])
                await rtvi.send_server_message({"kind": REST_SUGGESTED_KIND})
            case "wrap_up":
                logger.info(f"孩子 {plan.child_id} 到达今日时长上限或深夜时段，开始收尾")
                await worker.queue_frames([user_note(WRAP_UP_MESSAGE)])
            case "end":
                await worker.end(reason="daily_limit")

    async def replaced_watch() -> None:
        await handle.stop_requested.wait()
        logger.info(f"孩子 {plan.child_id} 开了新会话，结束会话 {session.id}")
        try:
            # 旧页面可能已经关掉，提示发不出去也要结束
            await rtvi.send_server_message({"kind": SESSION_REPLACED_KIND, "message": SESSION_REPLACED_TEXT})
            await asyncio.sleep(0.3)
        finally:
            await runner.cancel()

    guard: asyncio.Task | None = None
    watch = asyncio.create_task(replaced_watch())

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _client):
        nonlocal guard
        guard = asyncio.create_task(play_cues(session_cues(plan.remaining_seconds), on_cue))
        context.add_message({"role": "user", "content": plan.opening})
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _client):
        await runner.cancel()

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(_worker, frame):
        # 伙伴还没开过口就出错，基本是 key 无效或连不上厂商，留着会话只会让孩子对着空气说话
        if frame.processor not in setup.engine.services or recorder.companion_spoke:
            return
        logger.warning(f"孩子 {plan.child_id} 的语音服务启动失败：{frame.error}")
        await rtvi.send_server_message({"kind": SESSION_ERROR_KIND, "message": llm_failure_text(plan.provider)})
        await worker.end(reason="llm_failed")

    auto_release: asyncio.Task | None = None

    async def press_think() -> None:
        nonlocal auto_release
        frames = think.press()
        if not frames:
            return
        # 伙伴正在说话就先停下；OpenAI 自然对话时服务端不知道这次打断，要显式取消回复
        await worker.queue_frame(InterruptionWorkerFrame(), FrameDirection.UPSTREAM)
        if setup.hold.cancel_reply:
            await setup.hold.cancel_reply()
        await worker.queue_frames(frames)
        auto_release = asyncio.create_task(release_think(after=config.THINK_HOLD_MAX_SECONDS))

    async def release_think(after: float = 0) -> None:
        nonlocal auto_release
        if after:
            await asyncio.sleep(after)
            logger.info(f"孩子 {plan.child_id} 按住等我想想超过 {after} 秒，自动松开")
        elif auto_release:
            auto_release.cancel()
        auto_release = None
        await worker.queue_frames(think.release())

    @rtvi.event_handler("on_client_message")
    async def on_client_message(_rtvi, message):
        if message.type == THINK_MESSAGE_TYPE:
            state = (message.data or {}).get("state")
            if state == "start":
                await press_think()
            elif state == "stop":
                await release_think()
            return
        note = button_message(message.type, message.data)
        if note:
            await worker.queue_frames([note])

    try:
        await runner.run()
    finally:
        watch.cancel()
        if auto_release:
            auto_release.cancel()
        if guard:
            guard.cancel()
        recorder.close()
        db.end_session(session.id, now_utc(), recorder.child_speaking_ms)
        logger.info(f"会话 {session.id} 结束，孩子开口 {recorder.child_speaking_ms} ms")
