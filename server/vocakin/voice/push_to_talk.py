"""按住说话：用户轮次完全由前端按钮发来的 push_to_talk 消息决定。

改写自 pipecat-examples/push-to-talk（BSD-2-Clause）。那个示例是 STT 级联，按下时不发用户说话帧；
实时服务要靠 UserStartedSpeakingFrame / UserStoppedSpeakingFrame 驱动（Gemini 发 activity_start/end，
OpenAI 在关闭断句时提交音频并请求回复），所以这里两头都发帧。
"""

from pipecat.frames.frames import Frame
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy
from pipecat.turns.user_stop.external_user_turn_stop_strategy import ExternalUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

PUSH_TO_TALK_MESSAGE = "push_to_talk"


def _ptt_state(frame: Frame) -> str | None:
    if isinstance(frame, RTVIClientMessageFrame) and frame.type == PUSH_TO_TALK_MESSAGE:
        return (frame.data or {}).get("state")
    return None


class PushToTalkUserTurnStartStrategy(BaseUserTurnStartStrategy):
    """按下即开始用户轮次；伙伴正在说话时按下会打断它。"""

    def __init__(self, **kwargs):
        super().__init__(enable_interruptions=True, **kwargs)

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        await super().process_frame(frame)
        if _ptt_state(frame) == "start":
            await self.report_user_turn_started()
            return ProcessFrameResult.STOP
        return ProcessFrameResult.CONTINUE


class PushToTalkUserTurnStopStrategy(ExternalUserTurnStopStrategy):
    """松开即结束用户轮次。不等转写：OpenAI 的转写要在提交音频之后才到。"""

    def __init__(self, **kwargs):
        super().__init__(wait_for_transcript=False, **kwargs)

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        state = _ptt_state(frame)
        if state == "start":
            await self._handle_user_started_speaking(announced_elsewhere=False)
            return ProcessFrameResult.CONTINUE
        if state == "stop":
            await self._handle_user_stopped_speaking(announced_elsewhere=False)
            return ProcessFrameResult.CONTINUE
        return await super().process_frame(frame)


class PushToTalkUserTurnStrategies(UserTurnStrategies):
    def __init__(self):
        super().__init__(start=[PushToTalkUserTurnStartStrategy()], stop=[PushToTalkUserTurnStopStrategy()])
