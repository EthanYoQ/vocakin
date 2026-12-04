from datetime import UTC, datetime, timedelta

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    TranscriptionFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.services.openai.realtime.events import SemanticTurnDetection
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.tests.utils import run_test
from pipecat.utils.text.base_text_aggregator import TextType

from vocakin import config
from vocakin.voice.push_to_talk import PushToTalkUserTurnStrategies
from vocakin.voice.services import build_voice_setup
from vocakin.voice.session import button_message
from vocakin.voice.transcript import TranscriptRecorder, TranscriptTap

# 构造服务对象


def test_openai_natural_mode_uses_childs_key_model_voice_and_patient_semantic_vad():
    setup = build_voice_setup("openai", "sk-child-1", "INSTR", "coral", "natural")
    llm = setup.llm
    assert isinstance(llm, OpenAIRealtimeLLMService)
    assert llm.api_key == "sk-child-1"
    assert llm._settings.model == config.OPENAI_REALTIME_MODEL
    sp = llm._settings.session_properties
    assert sp.instructions == "INSTR"
    assert sp.audio.output.voice == "coral"
    td = sp.audio.input.turn_detection
    assert isinstance(td, SemanticTurnDetection)
    assert td.type == "semantic_vad" and td.eagerness == "low"
    assert setup.user_params.user_turn_strategies is None


def test_openai_push_to_talk_disables_server_turn_detection():
    setup = build_voice_setup("openai", "sk-child-1", "INSTR", "coral", "push_to_talk")
    assert setup.llm._settings.session_properties.audio.input.turn_detection is False
    assert setup.llm._is_turn_detection_disabled()
    assert isinstance(setup.user_params.user_turn_strategies, PushToTalkUserTurnStrategies)


def test_gemini_natural_mode_uses_low_end_sensitivity_and_long_silence():
    setup = build_voice_setup("gemini", "AIza-child-2", "INSTR", "Puck", "natural")
    llm = setup.llm
    assert isinstance(llm, GeminiLiveLLMService)
    assert llm._api_key == "AIza-child-2"
    s = llm._settings
    assert s.model == config.GEMINI_LIVE_MODEL
    assert s.voice == "Puck"
    assert s.system_instruction == "INSTR"
    assert s.vad.end_sensitivity.value == "END_SENSITIVITY_LOW"
    assert s.vad.silence_duration_ms == config.GEMINI_SILENCE_DURATION_MS >= 1000
    assert not s.vad.disabled
    assert isinstance(setup.user_params.vad_analyzer, SileroVADAnalyzer)


def test_gemini_push_to_talk_disables_server_vad():
    setup = build_voice_setup("gemini", "AIza-child-2", "INSTR", "Puck", "push_to_talk")
    assert setup.llm._settings.vad.disabled is True
    assert isinstance(setup.user_params.user_turn_strategies, PushToTalkUserTurnStrategies)
    assert setup.user_params.vad_analyzer is None


# 转写旁路


class FakeRealtimeLLM(FrameProcessor):
    """模仿实时服务：收到用户停止说话就向上游推用户转写、向下游推两段伙伴文字。"""

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, UserStoppedSpeakingFrame):
            await self.push_frame(TranscriptionFrame("I went to the zoo.", "", "t"), FrameDirection.UPSTREAM)
            for part in ("Wow, ", "what did you see?"):
                tts = TTSTextFrame(part, text_type=TextType.SENTENCE)
                tts.includes_inter_frame_spaces = True
                await self.push_frame(tts)
            await self.push_frame(BotStoppedSpeakingFrame())


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 12, 4, 12, tzinfo=UTC)

    def __call__(self):
        self.now += timedelta(milliseconds=500)
        return self.now


async def test_taps_before_and_after_llm_capture_both_speakers_and_speaking_time():
    lines = []
    recorder = TranscriptRecorder(sink=lambda who, text, at: lines.append((who, text)), clock=FakeClock())
    assert not recorder.companion_spoke
    pipeline = Pipeline([TranscriptTap(recorder, "child"), FakeRealtimeLLM(), TranscriptTap(recorder, "companion")])
    await run_test(pipeline, frames_to_send=[UserStartedSpeakingFrame(), UserStoppedSpeakingFrame()])
    assert lines == [("child", "I went to the zoo."), ("companion", "Wow, what did you see?")]
    assert recorder.child_speaking_ms == 500
    assert recorder.companion_spoke


def test_interrupted_companion_text_is_flushed_once():
    lines = []
    recorder = TranscriptRecorder(sink=lambda who, text, at: lines.append(text), clock=FakeClock())
    recorder.companion_text("Hello", includes_spaces=False)
    recorder.companion_text("there", includes_spaces=False)
    recorder.flush_companion()
    recorder.flush_companion()
    assert lines == ["Hello there"]


async def test_interruption_frame_flushes_partial_companion_text():
    lines = []
    recorder = TranscriptRecorder(sink=lambda who, text, at: lines.append(text), clock=FakeClock())
    tts = TTSTextFrame("Once upon", text_type=TextType.SENTENCE)
    await run_test(TranscriptTap(recorder, "companion"), frames_to_send=[tts, InterruptionFrame()])
    assert lines == ["Once upon"]


# 按住说话


async def test_push_to_talk_button_emits_user_turn_frames_for_realtime_service():
    user_aggregator, _ = LLMContextAggregatorPair(
        LLMContext(), realtime_service_mode=True,
        user_params=build_voice_setup("gemini", "k", "i", "Puck", "push_to_talk").user_params,
    )
    down, _ = await run_test(
        user_aggregator,
        frames_to_send=[
            RTVIClientMessageFrame(msg_id="1", type="push_to_talk", data={"state": "start"}),
            RTVIClientMessageFrame(msg_id="2", type="push_to_talk", data={"state": "stop"}),
        ],
    )
    kinds = [type(f) for f in down]
    assert UserStartedSpeakingFrame in kinds
    assert UserStoppedSpeakingFrame in kinds
    assert kinds.index(UserStartedSpeakingFrame) < kinds.index(UserStoppedSpeakingFrame)


# 按钮消息


def test_button_messages_map_to_model_notes():
    def note(msg_type, data):
        frame = button_message(msg_type, data)
        return frame and (frame.messages[0]["content"], frame.run_llm)

    assert note("help", {"kind": "slower"}) == ("[Help button: slower]", True)
    assert note("help", {"kind": "start_for_me"}) == ("[Help button: start for me]", True)
    assert note("think", {"state": "start"}) == ("[Let me think]", False)
    assert note("think", {"state": "stop"})[1] is False
    assert note("help", {"kind": "rm -rf"}) is None
    assert note("push_to_talk", {"state": "start"}) is None


async def test_appended_note_passes_realtime_user_aggregator_unchanged():
    user_aggregator, _ = LLMContextAggregatorPair(LLMContext(), realtime_service_mode=True)
    sent = button_message("help", {"kind": "simpler"})
    down, _ = await run_test(user_aggregator, frames_to_send=[sent])
    assert sent in down
