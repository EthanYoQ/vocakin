"""按孩子的厂商和对话模式构造语音服务。只构造对象，不联网，便于测试。

OpenAI、Gemini、豆包 Seed-Realtime 是一个实时模型包办听、想、说（RealtimeVoice）；
豆包级联原型是识别、文本模型、合成三段（CascadeVoice）。
session.py 按这两种形态组管线。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from google.genai.types import EndSensitivity, StartSensitivity
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import Frame, LLMUpdateSettingsFrame
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameProcessor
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
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.turns.user_start import VADUserTurnStartStrategy
from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy, TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from .. import config
from ..config import DoubaoKeys
from ..models import Provider, RealtimeTier, TurnMode
from .doubao import DoubaoLLMService, DoubaoSTTService, DoubaoTTSService
from .push_to_talk import PushToTalkUserTurnStrategies
from .seed_realtime import SeedRealtimeLLMService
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


# OpenAI、Gemini 用孩子档案里的一个 key；豆包两条线路用服务端环境变量里的两个 key
Credentials = str | DoubaoKeys


@dataclass(frozen=True)
class RealtimeVoice:
    """一个实时模型包办听、想、说：收孩子的音频，出伙伴的音频和文字。

    transcriber 给自带转写不可靠的模型单独转写孩子的话，只用来落库和写进上下文。
    """

    llm: LLMService
    transcriber: STTService | None = None

    @property
    def services(self) -> tuple[FrameProcessor, ...]:
        return (self.llm,) if self.transcriber is None else (self.transcriber, self.llm)


@dataclass(frozen=True)
class CascadeVoice:
    """识别 → 文本模型 → 合成。断句在本地的用户聚合器里做。"""

    stt: STTService
    llm: LLMService
    tts: TTSService

    @property
    def services(self) -> tuple[FrameProcessor, ...]:
        return (self.stt, self.llm, self.tts)


VoiceEngine = RealtimeVoice | CascadeVoice


@dataclass(frozen=True)
class VoiceSetup:
    engine: VoiceEngine
    user_params: LLMUserAggregatorParams
    hold: HoldBehavior

    @property
    def llm(self) -> LLMService:
        return self.engine.llm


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
            timeline: TurnTimeline | None, tier: RealtimeTier = "standard") -> OpenAIRealtimeLLMService:
    return TimelineOpenAIRealtimeLLMService(
        timeline=timeline,
        api_key=api_key,
        base_url=config.OPENAI_REALTIME_URL,
        settings=OpenAIRealtimeLLMService.Settings(
            model=config.OPENAI_REALTIME_MODELS[tier],
            system_instruction=instructions,
            session_properties=_openai_session(voice, turn_mode),
        ),
    )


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


def _openai_hold(llm: OpenAIRealtimeLLMService, voice: str, turn_mode: TurnMode) -> HoldBehavior:
    async def cancel_reply() -> None:
        await llm.send_client_event(ResponseCancelEvent())

    if turn_mode != "natural":
        return HoldBehavior(server_frames=_no_frames, cancel_reply=cancel_reply)

    def server_frames(held: bool) -> list[Frame]:
        # pipecat 收到 session_properties 会整份替换再发 session.update，所以每次都给完整配置
        delta = OpenAIRealtimeLLMService.Settings(session_properties=_openai_session(voice, turn_mode, not held))
        return [LLMUpdateSettingsFrame(delta=delta, service=llm)]

    return HoldBehavior(server_frames=server_frames, reply_if_turn_ended=True, cancel_reply=cancel_reply)


def _doubao(keys: DoubaoKeys, instructions: str, voice: str, timeline: TurnTimeline | None) -> CascadeVoice:
    return CascadeVoice(
        stt=DoubaoSTTService(api_key=keys.speech, timeline=timeline),
        llm=DoubaoLLMService(
            timeline=timeline,
            api_key=keys.ark,
            base_url=config.DOUBAO_LLM_URL,
            settings=DoubaoLLMService.Settings(
                model=config.DOUBAO_LLM_MODEL,
                system_instruction=instructions,
                # 方舟扩展字段，关掉深度思考，否则首字要多等好几秒
                extra={"extra_body": {"thinking": {"type": "disabled"}}},
            ),
        ),
        tts=DoubaoTTSService(api_key=keys.speech, version=config.DOUBAO_TTS_VERSION,
                             voice=voice if config.DOUBAO_TTS_VERSION == "2.0" else config.DOUBAO_TTS3_VOICE,
                             timeline=timeline),
    )


def _doubao_user_params(turn_mode: TurnMode) -> LLMUserAggregatorParams:
    if turn_mode == "push_to_talk":
        return LLMUserAggregatorParams(user_turn_strategies=PushToTalkUserTurnStrategies())
    # 断句在本地：Silero 判开口和停顿，smart turn 看语调判这句是否说完，判"没说完"就等静音满 stop_secs
    smart_turn = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=config.DOUBAO_SMART_TURN_STOP_SECS))
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=smart_turn)]),
    )


def _seed_hold(llm: SeedRealtimeLLMService) -> HoldBehavior:
    """Seed 的断句关不掉：按住期间它一开口就取消（服务里做），松开时孩子说完过一轮就请模型回复。"""

    def server_frames(held: bool) -> list[Frame]:
        llm.hold(held)
        return []

    return HoldBehavior(server_frames=server_frames, reply_if_turn_ended=True, cancel_reply=llm.cancel_response)


def _seed_user_params() -> LLMUserAggregatorParams:
    # 断句和打断都由 Seed 服务端做。本地 VAD 给形象状态、开口时长、"等我想想"判断孩子是否说完，以及给 Seed
    # 自己的回复放行；不打断伙伴：本地误判打断而服务端没取消时，后面的音频会接着播出半句。
    # 停口只按静音超时判，不用默认的 smart turn：它每场会话让进程多占约 25 MB 且不释放（2026-12-07 本地实测）
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(
            start=[VADUserTurnStartStrategy(enable_interruptions=False)],
            stop=[SpeechTimeoutUserTurnStopStrategy(wait_for_transcript=False)]),
    )


def _realtime_key(provider: Provider, credentials: Credentials) -> str:
    if not isinstance(credentials, str):
        raise TypeError(f"{provider} 用孩子档案里的一个 key")
    return credentials


def build_voice_setup(
    provider: Provider, credentials: Credentials, instructions: str, voice: str, turn_mode: TurnMode,
    timeline: TurnTimeline | None = None, tier: RealtimeTier = "standard",
) -> VoiceSetup:
    match provider:
        case "openai":
            llm = _openai(_realtime_key(provider, credentials), instructions, voice, turn_mode, timeline, tier)
            user_params = (LLMUserAggregatorParams(user_turn_strategies=PushToTalkUserTurnStrategies())
                           if turn_mode == "push_to_talk" else LLMUserAggregatorParams())
            return VoiceSetup(RealtimeVoice(llm), user_params, _openai_hold(llm, voice, turn_mode))
        case "gemini":
            llm = _gemini(_realtime_key(provider, credentials), instructions, voice, turn_mode, timeline)
            # Gemini 服务端断句不发用户说话帧。本地 VAD 只补发这些帧给形象状态和开口时长用，
            # 断句仍由 Gemini 服务端决定（参考 pipecat 的 realtime-gemini-live.py 注释）。
            # 按住"等我想想"时不把静音发给 Gemini，它的断句就看不到停顿
            user_params = (LLMUserAggregatorParams(user_turn_strategies=PushToTalkUserTurnStrategies())
                           if turn_mode == "push_to_talk" else LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
            return VoiceSetup(RealtimeVoice(llm), user_params,
                              HoldBehavior(server_frames=_no_frames, hide_silence=turn_mode == "natural"))
        case "doubao":
            if not isinstance(credentials, DoubaoKeys):
                raise TypeError("doubao 用服务端环境变量里的识别合成 key 和方舟 key")
            # 断句在本地，按住期间孩子说完一轮也会生成回复，被 HoldOutputGate 丢掉；松开时再请模型回复
            hold = HoldBehavior(server_frames=_no_frames, reply_if_turn_ended=turn_mode == "natural")
            return VoiceSetup(_doubao(credentials, instructions, voice, timeline), _doubao_user_params(turn_mode), hold)
        case "seed":
            if not isinstance(credentials, DoubaoKeys):
                raise TypeError("seed 用服务端环境变量里的语音 key 和方舟 key")
            if turn_mode != "natural":
                raise ValueError("seed 只支持自然对话")
            llm = SeedRealtimeLLMService(keys=credentials, instructions=instructions, voice=voice, timeline=timeline)
            # Seed 自己的转写在回复被取消前后常常只给半句或整句不给（2026-12-07 本地 8 场丢 2 场），孩子的话改用火山流式识别记
            transcriber = DoubaoSTTService(api_key=credentials.speech, timeline=timeline)
            return VoiceSetup(RealtimeVoice(llm, transcriber), _seed_user_params(), _seed_hold(llm))
