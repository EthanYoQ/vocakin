"""按孩子的厂商和对话模式构造实时语音服务。只构造对象，不联网，便于测试。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from google.genai.types import EndSensitivity, StartSensitivity
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import Frame, LLMUpdateSettingsFrame
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService, GeminiVADParams
from pipecat.services.llm_service import LLMService
from pipecat.services.openai.realtime.events import (
    AudioConfiguration,
    AudioInput,
    AudioOutput,
    InputAudioNoiseReduction,
    InputAudioTranscription,
    Reasoning,
    ResponseCancelEvent,
    SemanticTurnDetection,
    SessionProperties,
)
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

from .. import config
from ..models import Provider, TurnMode
from .push_to_talk import PushToTalkUserTurnStrategies
from .timeline import RESPONSE_STATUS_KINDS, TurnTimeline


@dataclass(frozen=True)
class HoldBehavior:
    """按住"等我想想"时这个厂商和模式要做的事，用法见 think.py。

    server_frames(held)：按下（True）或松开（False）时发给模型的设置帧。
    hide_silence：按住期间不把静音发给模型。
    reply_if_turn_ended：孩子在按住期间说完了一轮，松开时请模型回复。
    cancel_reply：按下时取消模型正在生成的回复。
    """

    server_frames: Callable[[bool], list[Frame]]
    hide_silence: bool = False
    reply_if_turn_ended: bool = False
    cancel_reply: Callable[[], Awaitable[None]] | None = None


def _no_frames(_held: bool) -> list[Frame]:
    return []


@dataclass(frozen=True)
class VoiceSetup:
    llm: LLMService
    user_params: LLMUserAggregatorParams
    hold: HoldBehavior


def _openai_session(voice: str, turn_mode: TurnMode, respond: bool = True) -> SessionProperties:
    # 按住说话时关掉服务端断句，由按钮发出的用户轮次帧提交音频并请求回复。
    # respond=False 用于"等我想想"：照常断句，但不自动回复。
    turn_detection = (
        SemanticTurnDetection(eagerness=config.OPENAI_SEMANTIC_VAD_EAGERNESS, create_response=respond)
        if turn_mode == "natural"
        else False
    )
    return SessionProperties(
        audio=AudioConfiguration(
            input=AudioInput(
                transcription=InputAudioTranscription(**config.OPENAI_TRANSCRIPTION),
                turn_detection=turn_detection,
                noise_reduction=InputAudioNoiseReduction(type="near_field"),
            ),
            output=AudioOutput(voice=voice),
        ),
        reasoning=Reasoning(effort=config.OPENAI_REASONING_EFFORT),
    )


class TimelineOpenAIRealtimeLLMService(OpenAIRealtimeLLMService):
    """服务端断句和回复状态 pipecat 不转成帧，在事件处理里先记进时间线，再交给原实现。"""

    def __init__(self, *, timeline: TurnTimeline | None, **kwargs):
        super().__init__(**kwargs)
        self._timeline = timeline

    def _record(self, kind, detail: int | None = None) -> None:
        if self._timeline:
            self._timeline.record(kind, detail)

    async def _handle_evt_speech_started(self, evt):
        self._record("vad_speech_started", evt.audio_start_ms)
        await super()._handle_evt_speech_started(evt)

    async def _handle_evt_speech_stopped(self, evt):
        self._record("vad_speech_stopped", evt.audio_end_ms)
        await super()._handle_evt_speech_stopped(evt)

    async def _handle_evt_response_created(self, evt):
        self._record("response_created")
        await super()._handle_evt_response_created(evt)

    async def _handle_evt_response_done(self, evt):
        kind = RESPONSE_STATUS_KINDS.get(evt.response.status)
        if kind:
            self._record(kind)
        self._record_usage(evt.response.usage)
        await super()._handle_evt_response_done(evt)

    def _record_usage(self, usage) -> None:
        if not usage:
            return
        for side, details in (("input", usage.input_token_details), ("output", usage.output_token_details)):
            if details:
                self._record(f"usage_{side}_audio", details.audio_tokens or 0)
                self._record(f"usage_{side}_text", details.text_tokens or 0)
        cached = usage.input_token_details and usage.input_token_details.cached_tokens_details
        if cached:
            self._record("usage_cached_audio", cached.audio_tokens or 0)
            self._record("usage_cached_text", cached.text_tokens or 0)


def _openai(api_key: str, instructions: str, voice: str, turn_mode: TurnMode,
            timeline: TurnTimeline | None) -> OpenAIRealtimeLLMService:
    return TimelineOpenAIRealtimeLLMService(
        timeline=timeline,
        api_key=api_key,
        base_url=config.OPENAI_REALTIME_URL,
        settings=OpenAIRealtimeLLMService.Settings(
            model=config.OPENAI_REALTIME_MODEL,
            system_instruction=instructions,
            session_properties=_openai_session(voice, turn_mode),
        ),
    )


def _hold_behavior(llm: LLMService, voice: str, turn_mode: TurnMode) -> HoldBehavior:
    if not isinstance(llm, OpenAIRealtimeLLMService):
        return HoldBehavior(server_frames=_no_frames, hide_silence=turn_mode == "natural")

    async def cancel_reply() -> None:
        await llm.send_client_event(ResponseCancelEvent())

    if turn_mode != "natural":
        return HoldBehavior(server_frames=_no_frames, cancel_reply=cancel_reply)

    def server_frames(held: bool) -> list[Frame]:
        # pipecat 收到 session_properties 会整份替换再发 session.update，所以每次都给完整配置
        delta = OpenAIRealtimeLLMService.Settings(session_properties=_openai_session(voice, turn_mode, not held))
        return [LLMUpdateSettingsFrame(delta=delta, service=llm)]

    return HoldBehavior(server_frames=server_frames, reply_if_turn_ended=True, cancel_reply=cancel_reply)


def _gemini(api_key: str, instructions: str, voice: str, turn_mode: TurnMode,
            _timeline: TurnTimeline | None) -> GeminiLiveLLMService:
    vad = (
        GeminiVADParams(
            start_sensitivity=StartSensitivity(config.GEMINI_START_SENSITIVITY),
            end_sensitivity=EndSensitivity(config.GEMINI_END_SENSITIVITY),
            prefix_padding_ms=config.GEMINI_PREFIX_PADDING_MS,
            silence_duration_ms=config.GEMINI_SILENCE_DURATION_MS,
        )
        if turn_mode == "natural"
        else GeminiVADParams(disabled=True)
    )
    return GeminiLiveLLMService(
        api_key=api_key,
        settings=GeminiLiveLLMService.Settings(
            model=config.GEMINI_LIVE_MODEL,
            system_instruction=instructions,
            voice=voice,
            vad=vad,
        ),
    )


def _user_params(provider: Provider, turn_mode: TurnMode) -> LLMUserAggregatorParams:
    if turn_mode == "push_to_talk":
        return LLMUserAggregatorParams(user_turn_strategies=PushToTalkUserTurnStrategies())
    if provider == "gemini":
        # Gemini 服务端断句不发用户说话帧。本地 VAD 只补发这些帧给形象状态和开口时长用，
        # 断句仍由 Gemini 服务端决定（参考 pipecat 的 realtime-gemini-live.py 注释）。
        return LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
    return LLMUserAggregatorParams()


def build_voice_setup(
    provider: Provider, api_key: str, instructions: str, voice: str, turn_mode: TurnMode,
    timeline: TurnTimeline | None = None,
) -> VoiceSetup:
    factory = _openai if provider == "openai" else _gemini
    llm = factory(api_key, instructions, voice, turn_mode, timeline)
    return VoiceSetup(
        llm=llm,
        user_params=_user_params(provider, turn_mode),
        hold=_hold_behavior(llm, voice, turn_mode),
    )
