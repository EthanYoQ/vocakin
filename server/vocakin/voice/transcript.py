"""转写旁路：把双方说的话聚合成整句交给落库回调，并统计孩子开口时长。

实时服务的帧流向（pipecat 1.17 源码确认）：
- 用户转写 TranscriptionFrame 由 LLM 服务向上游推（OpenAI 每段话一帧，Gemini 每句一帧）。
- 伙伴转写 TTSTextFrame 由 LLM 服务向下游推，是逐段的增量。
所以单个处理器放在哪都收不全。管线里放两个 TranscriptTap 共用一个 TranscriptRecorder：
一个夹在 user_aggregator 和 llm 之间（收用户转写和用户说话帧），一个放在 transport.output 之后
（收已播出的伙伴文字）。字幕不在这里推：worker 默认的 RTVIObserver 已经把这两类帧
作为 user-transcription / bot-output 发给前端。
"""

from collections.abc import Callable
from datetime import datetime

from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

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
                case (BotStoppedSpeakingFrame() | InterruptionFrame() | LLMFullResponseEndFrame()
                      | EndFrame() | CancelFrame()):
                    # Gemini 被打断时不发 LLMFullResponseEndFrame，所以打断也要收尾
                    r.flush_companion()
        await self.push_frame(frame, direction)
