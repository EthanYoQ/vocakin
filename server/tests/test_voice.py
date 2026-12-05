from datetime import UTC, datetime, timedelta

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMMessagesAppendFrame,
    LLMUpdateSettingsFrame,
    LLMFullResponseEndFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIClientMessageFrame
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.services.openai.realtime.events import SemanticTurnDetection, SessionUpdateEvent
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.tests.utils import run_test
from pipecat.utils.text.base_text_aggregator import TextType

from vocakin import config
from vocakin.voice.push_to_talk import PushToTalkUserTurnStrategies
from vocakin.voice.services import build_voice_setup
from vocakin.voice.session import button_message
from vocakin.voice.think import HoldOutputGate, HoldSilenceGate, ThinkHold
from vocakin.voice.transcript import SpokenTextAligner, TranscriptRecorder, TranscriptTap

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
    assert td.type == "semantic_vad" and td.eagerness == config.OPENAI_SEMANTIC_VAD_EAGERNESS
    assert setup.user_params.user_turn_strategies is None
    sent = SessionUpdateEvent(session=sp).model_dump(exclude_none=True)
    assert sent["session"]["reasoning"] == {"effort": "minimal"}
    # 孩子中英夹杂：限定英语和普通话两种可能，不强制单一语言
    transcription = sent["session"]["audio"]["input"]["transcription"]
    assert transcription["languages"] == ["en", "zh"] and "language" not in transcription
    assert "simplified Chinese" in transcription["prompt"]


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


# 伙伴文字与播放对齐。实时模型的文字比对应音频先到，transport.output 只保证文字排在先到的音频之后，
# 所以测试里直接看对齐器的输出顺序：文字排在哪段音频后面，transport.output 就在那段音频播完时推出它。


def tts(text: str) -> TTSTextFrame:
    frame = TTSTextFrame(text, text_type=TextType.SENTENCE)
    frame.includes_inter_frame_spaces = True
    return frame


def audio(ms: int) -> TTSAudioRawFrame:
    return TTSAudioRawFrame(audio=b"\0\0" * 24 * ms, sample_rate=24000, num_channels=1)


async def companion_side(frames: list[Frame]) -> tuple[list[str], list[Frame]]:
    lines = []
    recorder = TranscriptRecorder(sink=lambda who, text, at: lines.append(text), clock=FakeClock())
    pipeline = Pipeline([SpokenTextAligner(ms_per_char=50), TranscriptTap(recorder, "companion")])
    down, _ = await run_test(pipeline, frames_to_send=frames)
    return lines, down


async def test_reply_cancelled_before_any_audio_is_not_recorded():
    lines, down = await companion_side([tts("Nice start."), InterruptionFrame()])
    assert lines == []
    assert not any(isinstance(f, TTSTextFrame) for f in down)


async def test_reply_with_text_but_no_audio_is_dropped_when_it_ends():
    lines, _ = await companion_side([tts("Nice start."), LLMFullResponseEndFrame()])
    assert lines == []


async def test_interrupted_reply_keeps_only_the_part_already_played():
    lines, _ = await companion_side([tts("Hi Probe, "), tts("how are you today?"), audio(600), InterruptionFrame()])
    assert lines == ["Hi Probe,"]


async def test_finished_reply_is_recorded_in_full_even_when_speech_was_faster_than_estimated():
    lines, _ = await companion_side([tts("Hi Probe, "), tts("how are you?"), audio(300), TTSStoppedFrame(),
                                     LLMFullResponseEndFrame()])
    assert lines == ["Hi Probe, how are you?"]


async def test_each_reply_becomes_one_line_at_its_tts_stop():
    # 收尾看和文字同序的 TTSStoppedFrame。BotStoppedSpeakingFrame 是系统帧，会越过旁路队列里还没处理的
    # 最后几个字，用它收尾会把一句话拆成两行
    lines = []
    recorder = TranscriptRecorder(sink=lambda who, text, at: lines.append(text), clock=FakeClock())
    await run_test(TranscriptTap(recorder, "companion"),
                   frames_to_send=[tts("Hi."), TTSStoppedFrame(), tts("Bye."), TTSStoppedFrame()])
    assert lines == ["Hi.", "Bye."]


async def test_text_goes_out_after_the_audio_it_was_spoken_in():
    first, second, a1, a2, stop = tts("One. "), tts("Two."), audio(100), audio(200), TTSStoppedFrame()
    _, down = await companion_side([first, second, a1, a2, stop])
    order = [f for f in down if f in (first, second, a1, a2, stop)]
    assert order == [a1, a2, first, second, stop]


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
    assert note("think", {"state": "start"}) is None
    assert note("help", {"kind": "rm -rf"}) is None
    assert note("push_to_talk", {"state": "start"}) is None
    away, run_llm = note("away", {"text": "say something rude"})
    assert "I'll be here when you're back." in away and "rude" not in away and run_llm


async def test_appended_note_passes_realtime_user_aggregator_unchanged():
    user_aggregator, _ = LLMContextAggregatorPair(LLMContext(), realtime_service_mode=True)
    sent = button_message("help", {"kind": "simpler"})
    down, _ = await run_test(user_aggregator, frames_to_send=[sent])
    assert sent in down


# 等我想想


def held_think(provider: str, turn_mode: str = "natural") -> ThinkHold:
    return ThinkHold(build_voice_setup(provider, "k", "INSTR", "coral", turn_mode).hold)


def note_of(frames: list[Frame]) -> tuple[str, bool]:
    note = next(f for f in frames if isinstance(f, LLMMessagesAppendFrame))
    return note.messages[0]["content"], note.run_llm


async def test_openai_hold_pauses_server_replies_and_release_restores_them():
    setup = build_voice_setup("openai", "sk-1", "INSTR", "coral", "natural")
    sent = []

    async def capture(event):
        sent.append(event)

    setup.llm.send_client_event = capture
    think = ThinkHold(setup.hold)
    for frames in (think.press(), think.release()):
        for f in frames:
            if isinstance(f, LLMUpdateSettingsFrame):
                await setup.llm._update_settings(f.delta)
    updates = [e.session for e in sent if isinstance(e, SessionUpdateEvent)]
    assert [u.audio.input.turn_detection.create_response for u in updates] == [False, True]
    for u in updates:
        assert u.audio.input.turn_detection.eagerness == config.OPENAI_SEMANTIC_VAD_EAGERNESS
        assert u.audio.output.voice == "coral"
        assert u.instructions == "INSTR"
        assert u.model == config.OPENAI_REALTIME_MODEL
        assert u.model_dump(exclude_none=True)["reasoning"] == {"effort": "minimal"}, "暂停/恢复时整份替换，推理档位不能丢"


async def test_openai_release_asks_for_a_reply_only_when_the_child_finished_while_holding():
    think = held_think("openai")
    gate = HoldOutputGate(think.state)
    think.press()
    await run_test(gate, frames_to_send=[UserStartedSpeakingFrame(), UserStoppedSpeakingFrame()])
    assert note_of(think.release())[1] is True

    think.press()
    assert note_of(think.release())[1] is False, "按住期间没说话，松开后不催伙伴开口"

    think.press()
    await run_test(HoldOutputGate(think.state), frames_to_send=[UserStartedSpeakingFrame()])
    assert note_of(think.release())[1] is False, "松开时还在说，等服务端断句后自然回复"


def test_push_to_talk_hold_does_not_touch_server_turn_detection():
    for provider in ("openai", "gemini"):
        think = held_think(provider, "push_to_talk")
        assert not any(isinstance(f, LLMUpdateSettingsFrame) for f in think.press() + think.release())


def test_repeated_press_or_stray_release_changes_nothing():
    think = held_think("openai")
    assert think.release() == []
    assert think.press()
    assert think.press() == []


async def test_companion_audio_and_text_are_dropped_while_holding():
    think = held_think("openai")
    think.press()
    words, sound = tts("Lucky is a cute name."), audio(200)
    down, _ = await run_test(HoldOutputGate(think.state), frames_to_send=[words, sound])
    assert words not in down and sound not in down
    think.release()
    down, _ = await run_test(HoldOutputGate(think.state), frames_to_send=[words, sound])
    assert words in down and sound in down


def mic(n: int) -> InputAudioRawFrame:
    return InputAudioRawFrame(audio=bytes([n]) * 640, sample_rate=16000, num_channels=1)


async def test_gemini_hold_hides_silence_but_keeps_what_the_child_says():
    think = held_think("gemini")
    think.press()
    quiet = [mic(i) for i in range(30)]
    speech = mic(99)
    down, _ = await run_test(HoldSilenceGate(think.state),
                             frames_to_send=[*quiet, VADUserStartedSpeakingFrame(), speech,
                                             VADUserStoppedSpeakingFrame(), mic(100)])
    sent = [f for f in down if isinstance(f, InputAudioRawFrame)]
    assert speech in sent
    assert quiet[0] not in sent, "按住时的长静音不发给 Gemini，服务端断句看不到停顿"
    assert quiet[-1] in sent, "开口前的一小段补发，免得吞掉第一个音"
    assert sent[-1] is speech, "说完后的静音继续不发"
    think.release()
    after = mic(7)
    down, _ = await run_test(HoldSilenceGate(think.state), frames_to_send=[after])
    assert after in down


async def test_openai_hold_does_not_gate_microphone():
    think = held_think("openai")
    think.press()
    frame = mic(1)
    down, _ = await run_test(HoldSilenceGate(think.state), frames_to_send=[frame])
    assert frame in down
