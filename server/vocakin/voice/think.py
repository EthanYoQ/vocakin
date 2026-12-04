"""“等我想想”：按住期间伙伴不开口，松开后恢复。

各厂商挡住接话的办法不同，由 services.HoldBehavior 描述：
- OpenAI 自然对话：会话中途把 turn_detection.create_response 改成 false，服务端照常断句但不回复。
  孩子在按住期间已经说完一轮，松开时没有新事件会触发回复，所以松开时主动请模型回复。
- Gemini 自然对话：pipecat 不把设置更新发给已建立的连接，手动 activity 又要求建连时就关掉自动断句。
  改为按住期间孩子不说话时不把静音发给 Gemini，服务端断句看不到停顿，也就不会判定说完。
- 按住说话模式：本来就由按钮决定轮次，只需要打断。
所有模式下按住期间都丢掉伙伴的音频和文字，兜住设置生效前的竞态。
"""

from collections import deque
from dataclasses import dataclass

from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    LLMMessagesAppendFrame,
    TTSAudioRawFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ..instructions import THINK_REPLY_MESSAGE, THINK_START_MESSAGE, THINK_STOP_MESSAGE
from .services import HoldBehavior

PREROLL_MS = 500


@dataclass
class HoldState:
    hide_silence: bool
    held: bool = False
    user_speaking: bool = False
    turn_ended_while_held: bool = False


def _note(text: str, run_llm: bool) -> LLMMessagesAppendFrame:
    return LLMMessagesAppendFrame(messages=[{"role": "user", "content": text}], run_llm=run_llm)


class ThinkHold:
    """按钮状态。press/release 返回要排进管线的帧，重复按下或多余的松开返回空列表。"""

    def __init__(self, behavior: HoldBehavior):
        self.behavior = behavior
        self.state = HoldState(hide_silence=behavior.hide_silence)

    def press(self) -> list[Frame]:
        if self.state.held:
            return []
        self.state.held = True
        self.state.turn_ended_while_held = False
        return [*self.behavior.server_frames(True), _note(THINK_START_MESSAGE, run_llm=False)]

    def release(self) -> list[Frame]:
        if not self.state.held:
            return []
        s = self.state
        reply = self.behavior.reply_if_turn_ended and s.turn_ended_while_held and not s.user_speaking
        s.held = False
        note = _note(THINK_REPLY_MESSAGE, run_llm=True) if reply else _note(THINK_STOP_MESSAGE, run_llm=False)
        return [*self.behavior.server_frames(False), note]


class HoldOutputGate(FrameProcessor):
    """放在 llm 之后：按住期间丢掉伙伴的音频和文字，并记下孩子是否说完了一轮。"""

    def __init__(self, state: HoldState, **kwargs):
        super().__init__(**kwargs)
        self._state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        s = self._state
        if isinstance(frame, UserStartedSpeakingFrame):
            s.user_speaking = True
        elif isinstance(frame, UserStoppedSpeakingFrame):
            s.user_speaking = False
            if s.held:
                s.turn_ended_while_held = True
        elif isinstance(frame, (TTSAudioRawFrame, TTSTextFrame)) and s.held:
            return
        await self.push_frame(frame, direction)


class HoldSilenceGate(FrameProcessor):
    """放在 llm 之前：只对需要藏静音的厂商生效。按住且本地 VAD 判定没在说话时不发麦克风音频，
    但留最近 0.5 秒，孩子开口时先补发，免得吞掉第一个音。"""

    def __init__(self, state: HoldState, **kwargs):
        super().__init__(**kwargs)
        self._state = state
        self._speaking = False
        self._preroll: deque[InputAudioRawFrame] = deque()
        self._preroll_ms = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._speaking = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speaking = False
        elif isinstance(frame, InputAudioRawFrame) and self._state.hide_silence:
            if self._state.held and not self._speaking:
                self._keep(frame)
                return
            await self._flush_preroll()
        await self.push_frame(frame, direction)

    def _keep(self, frame: InputAudioRawFrame) -> None:
        self._preroll.append(frame)
        self._preroll_ms += _duration_ms(frame)
        while self._preroll_ms - _duration_ms(self._preroll[0]) >= PREROLL_MS:
            self._preroll_ms -= _duration_ms(self._preroll.popleft())

    async def _flush_preroll(self) -> None:
        while self._preroll:
            await self.push_frame(self._preroll.popleft())
        self._preroll_ms = 0.0


def _duration_ms(frame: InputAudioRawFrame) -> float:
    return len(frame.audio) / (2 * frame.num_channels * frame.sample_rate) * 1000
