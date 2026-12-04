"""转写旁路：把双方说的话聚合成整句交给落库回调，并统计孩子开口时长。

实时服务的帧流向（pipecat 1.17 源码确认）：
- 用户转写 TranscriptionFrame 由 LLM 服务向上游推（OpenAI 每段话一帧，Gemini 每句一帧）。
- 伙伴转写 TTSTextFrame 由 LLM 服务向下游推，是逐段的增量。
所以单个处理器放在哪都收不全。管线里放两个 TranscriptTap 共用一个 TranscriptRecorder：
一个夹在 user_aggregator 和 llm 之间（收用户转写和用户说话帧），一个放在 transport.output 之后
（收已播出的伙伴文字）。字幕不在这里推：worker 默认的 RTVIObserver 已经把这两类帧
作为 user-transcription / bot-output 发给前端。

伙伴文字要先经过 SpokenTextAligner 才进 transport.output，原因见该类说明。
"""

from collections import deque
from collections.abc import Callable
from datetime import datetime

from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from .. import config
from ..models import Speaker

LineSink = Callable[[Speaker, str, datetime], None]


class TranscriptRecorder:
    def __init__(self, sink: LineSink, clock: Callable[[], datetime]):
        self._sink = sink
        self._clock = clock
        self._companion_parts: list[str] = []
        self._user_speaking_since: datetime | None = None
        self.child_speaking_ms = 0
        self.companion_spoke = False

    def user_text(self, text: str) -> None:
        text = text.strip()
        if text:
            self._sink("child", text, self._clock())

    def companion_text(self, text: str, includes_spaces: bool) -> None:
        if self._companion_parts and not includes_spaces:
            self._companion_parts.append(" ")
        self._companion_parts.append(text)

    def flush_companion(self) -> None:
        text = "".join(self._companion_parts).strip()
        self._companion_parts.clear()
        if text:
            self.companion_spoke = True
            self._sink("companion", text, self._clock())

    def user_started(self) -> None:
        if self._user_speaking_since is None:
            self._user_speaking_since = self._clock()

    def user_stopped(self) -> None:
        if self._user_speaking_since is not None:
            elapsed = self._clock() - self._user_speaking_since
            self.child_speaking_ms += int(elapsed.total_seconds() * 1000)
            self._user_speaking_since = None

    def close(self) -> None:
        self.user_stopped()
        self.flush_companion()


class TranscriptTap(FrameProcessor):
    """只读旁路，所有帧原样往原方向传。

    side="child" 的放在 llm 之前，只管用户转写和用户说话帧；side="companion" 的放在
    transport.output 之后，只管伙伴文字。两边都能看到对方那类帧，分工避免重复计数。
    """

    def __init__(self, recorder: TranscriptRecorder, side: Speaker, **kwargs):
        super().__init__(**kwargs)
        self._recorder = recorder
        self._side = side

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        r = self._recorder
        if self._side == "child":
            match frame:
                case TranscriptionFrame():
                    r.user_text(frame.text)
                case UserStartedSpeakingFrame():
                    r.user_started()
                case UserStoppedSpeakingFrame() | EndFrame() | CancelFrame():
                    r.user_stopped()
        else:
            match frame:
                case TTSTextFrame():
                    r.companion_text(frame.text, frame.includes_inter_frame_spaces)
                case (TTSStoppedFrame() | LLMFullResponseEndFrame() | InterruptionFrame()
                      | EndFrame() | CancelFrame()):
                    # 不用 BotStoppedSpeakingFrame：它是系统帧，会越过队列里还没处理的最后几个字。
                    # Gemini 被打断时不发 LLMFullResponseEndFrame，所以打断也要收尾
                    r.flush_companion()
        await self.push_frame(frame, direction)


class SpokenTextAligner(FrameProcessor):
    """把伙伴文字排到它对应的音频后面，放在 llm 和 transport.output 之间。

    实时模型的文字增量比对应音频先到（OpenAI 实测领先约 1 秒，回复被取消时甚至只有文字没有音频）。
    transport.output 对没有时间戳的文字帧只保证排在先到的音频之后，于是没播出的话也会被推到下游，
    落库和字幕都拿到了孩子没听到的内容。厂商不给词级时间戳，这里按语速估计每段文字在音频里的位置：
    一段文字估计已经说完，才把它排进音频之后，transport.output 播到那里才推出它。
    打断时，还没放行的文字直接丢掉；已放行但排在未播音频后面的，由 transport.output 的打断清队列丢掉。
    一次回复里没有任何音频，文字一律不放行。
    """

    def __init__(self, ms_per_char: float = config.SPOKEN_MS_PER_CHAR, **kwargs):
        super().__init__(**kwargs)
        self._ms_per_char = ms_per_char
        self._held: deque[TTSTextFrame] = deque()
        self._audio_ms = 0.0
        self._released_chars = 0
        self._total_chars = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return
        match frame:
            case TTSTextFrame():
                self._held.append(frame)
                self._total_chars += len(frame.text)
                await self._release(until_ms=self._audio_ms)
            case TTSAudioRawFrame():
                await self.push_frame(frame, direction)
                self._audio_ms += len(frame.audio) / (2 * frame.num_channels * frame.sample_rate) * 1000
                await self._release(until_ms=self._audio_ms)
            case InterruptionFrame():
                self._reset()
                await self.push_frame(frame, direction)
            case TTSStoppedFrame() | LLMFullResponseEndFrame():
                await self._finish_reply()
                await self.push_frame(frame, direction)
            case _:
                await self.push_frame(frame, direction)

    async def _release(self, until_ms: float) -> None:
        while self._held and (self._released_chars + len(self._held[0].text)) * self._ms_per_char <= until_ms:
            frame = self._held.popleft()
            self._released_chars += len(frame.text)
            await self.push_frame(frame)

    async def _finish_reply(self) -> None:
        """一次回复结束。说完了的，剩下的文字排在最后一段音频之后；从没出声的，文字丢掉。"""
        if self._audio_ms > 0 and self._total_chars:
            await self._release(until_ms=float("inf"))
            # 用说完整的回复校准语速，下次估计更准
            measured = self._audio_ms / self._total_chars
            self._ms_per_char = min(max((self._ms_per_char + measured) / 2, 40.0), 120.0)
        self._reset()

    def _reset(self) -> None:
        self._held.clear()
        self._audio_ms = 0.0
        self._released_chars = 0
        self._total_chars = 0
