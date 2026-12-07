"""每轮对话的时间线：只记事件种类、发生时刻和一个整数细节，不记任何文字，用来查伙伴为什么迟迟不接话。

事件有两个来源：
- TurnTimelineObserver：pipecat observer，在每个帧第一次被推出时记一次，两家厂商都适用。
  这些帧分别由用户聚合器、实时服务和传输输出发出，转写只往上游走，放一个旁路处理器收不全；
  observer 不占管线位置，也不改帧流。
- services.py 里 OpenAI 服务的子类：服务端断句的音频位置（audio_start_ms / audio_end_ms）和
  response.done 的状态（完成还是被取消），pipecat 不转成帧，只能在事件处理里拿到。
"""

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection

TurnEventKind = Literal[
    "user_speech_started",  # 管线判定孩子开始说话（用户轮次开始）
    "user_speech_stopped",  # 管线判定孩子说完（用户轮次结束）
    "user_transcript",  # 孩子这段话的转写到达。detail：去掉首尾空白后的字数，0 多半是噪声或回声
    "vad_speech_started",  # OpenAI 服务端听到开口。detail：audio_start_ms，在输入音频里的毫秒位置
    "vad_speech_stopped",  # OpenAI 服务端判定说完。detail：audio_end_ms
    "response_created",  # OpenAI 开始生成一次回复
    "response_started",  # 回复的第一条消息出现
    "model_audio_started",  # 模型的第一个音频包到达服务端
    "bot_audio_started",  # 伙伴的声音开始播出
    "bot_audio_stopped",
    "interruption",  # 管线打断：孩子开口时每轮都有，按下"等我想想"也有
    "response_ended",  # 回复结束或被打断
    # OpenAI response.done 的状态
    "response_completed",
    "response_cancelled",
    "response_incomplete",
    "response_failed",
    # OpenAI response.done 里的计费用量，每次回复各记一条，detail 是 token 数。缓存那两项是输入里命中缓存的部分
    "usage_input_audio",
    "usage_input_text",
    "usage_cached_audio",
    "usage_cached_text",
    "usage_output_audio",
    "usage_output_text",
    # 豆包级联的计费用量，各服务自己记（voice/doubao.py）。文本模型每次回复一组，detail 是 token 数，
    # 输入含缓存命中部分；合成每句一条，detail 是计费字数；识别每句说完一条、会话结束补一条，detail 是送去识别的音频毫秒数
    "usage_llm_input",
    "usage_llm_cached",
    "usage_llm_output",
    "usage_tts_chars",
    "usage_asr_audio_ms",
    # Seed-Realtime 按连接时长计费，会话结束记一条，detail 是连接毫秒数。开场白和按钮触发的话另记 usage_llm_* 三项
    "usage_seed_connected_ms",
]

TurnEventSink = Callable[[TurnEventKind, datetime, int | None], None]

FRAME_KINDS: dict[type[Frame], TurnEventKind] = {
    UserStartedSpeakingFrame: "user_speech_started",
    UserStoppedSpeakingFrame: "user_speech_stopped",
    TranscriptionFrame: "user_transcript",
    LLMFullResponseStartFrame: "response_started",
    TTSStartedFrame: "model_audio_started",
    BotStartedSpeakingFrame: "bot_audio_started",
    BotStoppedSpeakingFrame: "bot_audio_stopped",
    InterruptionFrame: "interruption",
    LLMFullResponseEndFrame: "response_ended",
}

RESPONSE_STATUS_KINDS: dict[str, TurnEventKind] = {
    "completed": "response_completed",
    "cancelled": "response_cancelled",
    "incomplete": "response_incomplete",
    "failed": "response_failed",
}


class TurnTimeline:
    def __init__(self, sink: TurnEventSink, clock: Callable[[], datetime]):
        self._sink = sink
        self._clock = clock

    def record(self, kind: TurnEventKind, detail: int | None = None) -> None:
        try:
            self._sink(kind, self._clock(), detail)
        except Exception:
            # 诊断记录失败不能打断通话：OpenAI 的钩子跑在接收循环里，抛出去整场就断了
            logger.exception(f"时间线事件 {kind} 没记上")


class TurnTimelineObserver(BaseObserver):
    def __init__(self, timeline: TurnTimeline):
        super().__init__(observe_every_push=False)
        self._timeline = timeline

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        # 广播的帧上下游各一份，只记下游那份；孩子的转写只往上游走
        if data.direction == FrameDirection.UPSTREAM and not isinstance(frame, TranscriptionFrame):
            return
        kind = next((k for cls, k in FRAME_KINDS.items() if isinstance(frame, cls)), None)
        if kind is None:
            return
        detail = len(frame.text.strip()) if isinstance(frame, TranscriptionFrame) else None
        self._timeline.record(kind, detail)
