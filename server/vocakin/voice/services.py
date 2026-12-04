"""按孩子的厂商和对话模式构造实时语音服务。只构造对象，不联网，便于测试。"""

from dataclasses import dataclass

from google.genai.types import EndSensitivity, StartSensitivity
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService, GeminiVADParams
from pipecat.services.llm_service import LLMService
from pipecat.services.openai.realtime.events import (
    AudioConfiguration,
    AudioInput,
    AudioOutput,
    InputAudioNoiseReduction,
    InputAudioTranscription,
    SemanticTurnDetection,
    SessionProperties,
)
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

from .. import config
from ..models import Provider, TurnMode
from .push_to_talk import PushToTalkUserTurnStrategies


@dataclass(frozen=True)
class VoiceSetup:
    llm: LLMService
    user_params: LLMUserAggregatorParams


def _openai(api_key: str, instructions: str, voice: str, turn_mode: TurnMode) -> OpenAIRealtimeLLMService:
    # 按住说话时关掉服务端断句，由按钮发出的用户轮次帧提交音频并请求回复
    turn_detection = (
        SemanticTurnDetection(eagerness=config.OPENAI_SEMANTIC_VAD_EAGERNESS)
        if turn_mode == "natural"
        else False
    )
    return OpenAIRealtimeLLMService(
        api_key=api_key,
        base_url=config.OPENAI_REALTIME_URL,
        settings=OpenAIRealtimeLLMService.Settings(
            model=config.OPENAI_REALTIME_MODEL,
            system_instruction=instructions,
            session_properties=SessionProperties(
                audio=AudioConfiguration(
                    input=AudioInput(
                        transcription=InputAudioTranscription(),
                        turn_detection=turn_detection,
                        noise_reduction=InputAudioNoiseReduction(type="near_field"),
                    ),
                    output=AudioOutput(voice=voice),
                ),
            ),
        ),
    )


def _gemini(api_key: str, instructions: str, voice: str, turn_mode: TurnMode) -> GeminiLiveLLMService:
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
    provider: Provider, api_key: str, instructions: str, voice: str, turn_mode: TurnMode
) -> VoiceSetup:
    factory = _openai if provider == "openai" else _gemini
    return VoiceSetup(
        llm=factory(api_key, instructions, voice, turn_mode),
        user_params=_user_params(provider, turn_mode),
    )
