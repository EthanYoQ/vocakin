import asyncio
import base64
import json
import sys
from pathlib import Path

import httpx
import pytest
import websockets
from openai import AsyncOpenAI
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    ErrorFrame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.turns.user_start import VADUserTurnStartStrategy

from vocakin import config
from vocakin.config import DoubaoKeys
from vocakin.voice.doubao import DoubaoSTTService
from vocakin.voice.seed_realtime import (
    CHUNK_BYTES,
    AudioPacer,
    SeedRealtimeLLMService,
    ark_messages,
)
from vocakin.voice.services import RealtimeVoice, build_voice_setup
from vocakin.voice.timeline import TurnTimeline

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import usage_cost

KEYS = DoubaoKeys(speech="speech-key-1", ark="ark-key-2")


# 纯函数


def test_pacer_sends_one_chunk_per_tick_and_silence_when_the_mic_is_short():
    pacer = AudioPacer()
    assert pacer.take() == [bytes(CHUNK_BYTES)]
    pacer.feed(b"\x01" * (CHUNK_BYTES + 10))
    assert pacer.take() == [b"\x01" * CHUNK_BYTES]
    # 剩下不够一包：先补静音，等后面的音频接上
    assert pacer.take() == [bytes(CHUNK_BYTES)]
    pacer.feed(b"\x02" * (CHUNK_BYTES - 10))
    assert pacer.take() == [b"\x01" * 10 + b"\x02" * (CHUNK_BYTES - 10)]


def test_pacer_catches_up_when_audio_piles_up():
    pacer = AudioPacer()
    pacer.feed(b"\x01" * (CHUNK_BYTES * 8))
    # 积压超过 5 包时每拍交两包，回到 5 包以内就一拍一包
    assert [len(pacer.take()) for _ in range(6)] == [2, 2, 1, 1, 1, 1]
    assert pacer.take() == [bytes(CHUNK_BYTES)]


def test_ark_messages_keep_only_spoken_lines_after_the_instructions():
    msgs = ark_messages("INSTR", [
        {"role": "user", "content": "[Help button: slower]"},
        {"role": "assistant", "content": [{"type": "text", "text": "Sure, I'll go slow."}]},
        {"role": "user", "content": "  "},
        {"role": "tool", "content": "x"},
    ])
    assert msgs == [{"role": "system", "content": "INSTR"}, {"role": "user", "content": "[Help button: slower]"},
                    {"role": "assistant", "content": "Sure, I'll go slow."}]


# 构造


def test_seed_builds_a_realtime_voice_whose_local_vad_never_interrupts():
    setup = build_voice_setup("seed", KEYS, "INSTR", "en_male_tim_uranus_bigtts", "natural")
    assert isinstance(setup.engine, RealtimeVoice)
    llm = setup.engine.llm
    assert isinstance(llm, SeedRealtimeLLMService) and llm._voice == "en_male_tim_uranus_bigtts"
    transcriber = setup.engine.transcriber
    assert isinstance(transcriber, DoubaoSTTService) and transcriber._api_key == "speech-key-1"
    assert llm._ark.api_key == "ark-key-2" and str(llm._ark.base_url).rstrip("/") == config.DOUBAO_LLM_URL
    assert isinstance(setup.user_params.vad_analyzer, SileroVADAnalyzer)
    [start] = setup.user_params.user_turn_strategies.start
    assert isinstance(start, VADUserTurnStartStrategy) and not start._enable_interruptions
    assert setup.hold.reply_if_turn_ended and setup.hold.cancel_reply is not None
    with pytest.raises(ValueError):
        build_voice_setup("seed", KEYS, "INSTR", "en_male_tim_uranus_bigtts", "push_to_talk")
    with pytest.raises(TypeError):
        build_voice_setup("seed", "sk-one-key", "INSTR", "en_male_tim_uranus_bigtts", "natural")


async def test_a_reply_that_starts_while_held_is_cancelled():
    async def script(ws, received):
        await child_speaks(received)
        await ws.send(ev("response.created"))
        await wait_for(received, "response.cancel")

    r = await run_seed(script, [SleepFrame(0.8)], hold=True)
    assert [m["type"] for m in r["received"]].count("response.cancel") == 1


# 服务行为（Seed 用本机假服务端，方舟用假 HTTP）


def recorded_timeline() -> tuple[TurnTimeline, list[tuple[str, int]]]:
    events: list[tuple[str, int]] = []
    return TurnTimeline(sink=lambda kind, _at, detail: events.append((kind, detail)), clock=lambda: None), events


def fake_ark(reply: str, seen: list[dict]) -> AsyncOpenAI:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": config.DOUBAO_LLM_MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": reply}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 12, "total_tokens": 1212,
                      "prompt_tokens_details": {"cached_tokens": 1024}},
        })

    return AsyncOpenAI(api_key="ark-key-2", base_url=config.DOUBAO_LLM_URL,
                       http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def setup_hold(llm: SeedRealtimeLLMService) -> None:
    llm.hold(True)


class AssistantAggregatorStandIn(FrameProcessor):
    """替身：真管线里助手聚合器收到要回复的追加消息后，把上下文往上游推回模型。"""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, LLMMessagesAppendFrame) and frame.run_llm:
            await self.push_frame(LLMContextFrame(LLMContext(messages=[
                {"role": "user", "content": "[Opening]"}, {"role": "assistant", "content": "Hi!"}, *frame.messages])),
                FrameDirection.UPSTREAM)


class Received(list):
    """假服务端收到的消息；llm 让脚本能模拟孩子开口（本地 VAD 帧）。"""

    llm: SeedRealtimeLLMService


async def child_speaks(received: Received) -> None:
    await received.llm.queue_frame(VADUserStartedSpeakingFrame())
    await asyncio.sleep(0.05)


def ev(kind: str, **fields) -> str:
    return json.dumps({"type": kind, "event_id": "s1", **fields})


async def run_seed(server_script, frames, ark_reply="Hi Kiki! How was school?", hold=False):
    """server_script(ws, received)：假 Seed 服务端在 session.created 之后做的事。"""
    received = Received()
    headers: list[dict] = []
    ark_seen: list[dict] = []

    async def fake_seed(ws):
        headers.append(dict(ws.request.headers))
        received.append(json.loads(await ws.recv()))
        await ws.send(ev("session.created", session={"id": "sess"}))

        async def collect():
            async for message in ws:
                received.append(json.loads(message))

        collector = asyncio.create_task(collect())
        await server_script(ws, received)
        await collector

    timeline, events = recorded_timeline()
    async with websockets.serve(fake_seed, "127.0.0.1", 0) as server:
        llm = SeedRealtimeLLMService(keys=KEYS, instructions="INSTR", voice="en_male_tim_uranus_bigtts",
                                     timeline=timeline, url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                                     ark=fake_ark(ark_reply, ark_seen))
        received.llm = llm
        if hold:
            setup_hold(llm)
        down, up = await run_test(Pipeline([llm, AssistantAggregatorStandIn()]), frames_to_send=frames)
    return {"received": received, "headers": headers, "ark": ark_seen, "events": events, "down": down, "up": up}


async def wait_for(received: list[dict], kind: str, timeout: float = 3.0) -> dict:
    for _ in range(int(timeout / 0.02)):
        found = [m for m in received if m.get("type") == kind]
        if found:
            return found[-1]
        await asyncio.sleep(0.02)
    raise AssertionError(f"没等到 {kind}")


def opening_context() -> LLMContext:
    return LLMContext(messages=[{"role": "user", "content": "[Opening] Greet Kiki."}])


async def test_opening_is_written_by_ark_spoken_by_seed_and_shown_as_companion_text():
    pcm = base64.b64encode(bytes(2400)).decode()

    async def script(ws, received):
        commit = await wait_for(received, "speech_text_buffer.commit")
        assert commit["text"] == "Hi Kiki! How was school?"
        await ws.send(ev("response.created", question_id="q"))
        await ws.send(ev("response.output_audio.started", tts_type="chat_tts_text"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.output_audio.done"))
        await ws.send(ev("response.done", response={"usage": {}}))

    audio = InputAudioRawFrame(audio=b"\x07" * (CHUNK_BYTES * 3), sample_rate=16000, num_channels=1)
    r = await run_seed(script, [SleepFrame(0.3), audio, LLMContextFrame(opening_context()), SleepFrame(1.0)])

    create = r["received"][0]
    assert create["type"] == "session.create"
    assert create["session"]["instructions"] == "INSTR" and create["session"]["model"] == config.SEED_REALTIME_MODEL
    assert create["session"]["audio"]["output"]["voice"] == "en_male_tim_uranus_bigtts"
    assert r["headers"][0]["x-api-key"] == "speech-key-1"
    appended = [base64.b64decode(m["audio"]) for m in r["received"] if m["type"] == "input_audio_buffer.append"]
    assert all(len(a) == CHUNK_BYTES for a in appended)
    assert appended.count(b"\x07" * CHUNK_BYTES) == 3  # 麦克风音频一包不少，其余是静音
    assert r["ark"][0]["headers"]["authorization"] == "Bearer ark-key-2"
    assert r["ark"][0]["body"]["messages"] == [{"role": "system", "content": "INSTR"},
                                               {"role": "user", "content": "[Opening] Greet Kiki."}]
    assert r["ark"][0]["body"]["thinking"] == {"type": "disabled"}

    kinds = [type(f) for f in r["down"] if isinstance(f, (LLMFullResponseStartFrame, TTSTextFrame, TTSStartedFrame,
                                                          TTSAudioRawFrame, TTSStoppedFrame, LLMFullResponseEndFrame))]
    assert kinds == [LLMFullResponseStartFrame, *[TTSTextFrame] * 5, TTSStartedFrame, TTSAudioRawFrame,
                     TTSStoppedFrame, LLMFullResponseEndFrame]
    assert "".join(f.text for f in r["down"] if isinstance(f, TTSTextFrame)) == "Hi Kiki! How was school?"
    assert len([f for f in r["down"] if isinstance(f, TTSTextFrame)]) == 5  # 按词推
    assert [f.sample_rate for f in r["down"] if isinstance(f, TTSAudioRawFrame)] == [24000]
    usage = {k: v for k, v in r["events"] if k.startswith("usage_llm")}
    assert usage == {"usage_llm_input": 1200, "usage_llm_cached": 1024, "usage_llm_output": 12}
    assert [k for k, _ in r["events"] if k == "usage_seed_connected_ms"] == ["usage_seed_connected_ms"]
    assert r["received"][-1]["type"] == "session.close"


async def test_a_cancel_after_the_reply_finished_still_clears_queued_audio():
    """音频比实时快，服务端常常先发 response.done，孩子插话时才发 response.canceled。"""
    async def script(ws, received):
        await child_speaks(received)
        await ws.send(ev("response.created"))
        await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(48000)).decode()))
        await ws.send(ev("response.done", response={"usage": {}}))
        await asyncio.sleep(0.2)
        await ws.send(ev("response.canceled"))

    r = await run_seed(script, [SleepFrame(0.8)])
    assert any(isinstance(f, InterruptionFrame) for f in r["down"])
    assert [type(f) for f in r["down"] if isinstance(f, (TTSStoppedFrame, LLMFullResponseEndFrame))] == [
        TTSStoppedFrame, LLMFullResponseEndFrame]


async def test_a_new_reply_closes_one_that_never_got_its_done():
    async def script(ws, received):
        for n, text in enumerate(("Hi there.", "What's up?")):
            await child_speaks(received)
            await ws.send(ev("response.created"))
            await ws.send(ev("response.output_text.delta", response_id=f"r{n}", delta=text))
            await ws.send(ev("response.output_audio.started", response_id=f"r{n}", tts_type="default"))
            await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(480)).decode()))
        await ws.send(ev("response.done", response={"usage": {}}))

    r = await run_seed(script, [SleepFrame(0.8)])
    order = [type(f).__name__ for f in r["down"] if isinstance(f, (LLMFullResponseStartFrame, LLMFullResponseEndFrame))]
    assert order == ["LLMFullResponseStartFrame", "LLMFullResponseEndFrame"] * 2


async def test_seeds_own_transcript_is_not_recorded_and_model_text_comes_with_its_audio():
    async def script(ws, received):
        await child_speaks(received)
        await ws.send(ev("conversation.item.input_audio_transcription.delta", delta="I go"))
        await ws.send(ev("conversation.item.input_audio_transcription.completed", text="I go park."))
        await ws.send(ev("response.created"))
        await ws.send(ev("response.output_text.delta", delta="You went to the park!"))
        await ws.send(ev("response.output_audio.started", tts_type="default"))
        await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(480)).decode()))
        await ws.send(ev("response.done", response={"usage": {}}))

    r = await run_seed(script, [SleepFrame(0.8)])
    assert not [f for f in r["up"] if isinstance(f, TranscriptionFrame)]  # 孩子的话由单独的识别转写
    assert [f.text for f in r["down"] if isinstance(f, TTSTextFrame)] == ["You went to the park!"]
    assert ("response_created", None) in r["events"] and ("response_completed", None) in r["events"]


async def test_server_cancel_interrupts_playback_and_drops_late_audio():
    async def script(ws, received):
        await child_speaks(received)
        await ws.send(ev("response.created"))
        await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(480)).decode()))
        await ws.send(ev("response.canceled"))
        await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(480)).decode()))

    r = await run_seed(script, [SleepFrame(0.8)])
    assert any(isinstance(f, InterruptionFrame) for f in r["down"])
    assert len([f for f in r["down"] if isinstance(f, TTSAudioRawFrame)]) == 1
    assert ("response_cancelled", None) in r["events"]
    assert [type(f) for f in r["down"] if isinstance(f, (TTSStoppedFrame, LLMFullResponseEndFrame))] == [
        TTSStoppedFrame, LLMFullResponseEndFrame]


async def test_seed_speaking_up_when_nobody_spoke_is_dropped_without_cutting_the_opening():
    """完整伙伴指令下 Seed 会在开场白还没收完时就自己接着说，沿用开场白的 question_id（2026-12-07 实测）。
    那条不播，等开场白音频收完再取消，否则开场白会被一起掐掉。"""
    pcm = base64.b64encode(bytes(480)).decode()

    async def script(ws, received):
        await wait_for(received, "speech_text_buffer.commit")
        await ws.send(ev("response.created", question_id="q1"))
        await ws.send(ev("response.output_audio.started", question_id="q2", response_id="say", tts_type="chat_tts_text"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.output_text.delta", question_id="q1", response_id="own", delta="Tell me something!"))
        await asyncio.sleep(0.2)
        assert not [m for m in received if m["type"] == "response.cancel"]
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.output_audio.done", question_id="q2", response_id="say"))
        await wait_for(received, "response.cancel")
        await ws.send(ev("response.output_audio.started", question_id="q1", response_id="own", tts_type="default"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.canceled", question_id="q1"))
        await ws.send(ev("response.done", response={"usage": {}}))
        await child_speaks(received)
        await ws.send(ev("response.created", question_id="q3"))
        await ws.send(ev("response.output_text.delta", question_id="q3", response_id="reply", delta="Cool!"))
        await ws.send(ev("response.output_audio.started", question_id="q3", response_id="reply", tts_type="default"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.done", response={"usage": {}}))

    r = await run_seed(script, [LLMContextFrame(opening_context()), SleepFrame(1.2)])
    assert [m["type"] for m in r["received"]].count("response.cancel") == 1
    assert not any(isinstance(f, InterruptionFrame) for f in r["down"])
    assert "".join(f.text for f in r["down"] if isinstance(f, TTSTextFrame)) == "Hi Kiki! How was school?Cool!"
    assert len([f for f in r["down"] if isinstance(f, TTSAudioRawFrame)]) == 3


async def test_a_reply_cut_off_because_the_child_kept_talking_does_not_use_up_the_childs_turn():
    """孩子句中停顿，Seed 抢先回复，孩子接着说被取消；孩子说完后的回复照样要播（2026-12-07 服务器实测漏过一句）。"""
    pcm = base64.b64encode(bytes(480)).decode()

    async def script(ws, received):
        await child_speaks(received)
        for n in range(2):
            await ws.send(ev("response.created", question_id=f"q{n}"))
            await ws.send(ev("response.output_text.delta", response_id=f"r{n}", delta=f"Reply {n}."))
            await ws.send(ev("response.output_audio.started", response_id=f"r{n}", tts_type="default"))
            await ws.send(ev("response.output_audio.delta", delta=pcm))
            if n == 0:
                await ws.send(ev("response.canceled", question_id="q0"))
        await ws.send(ev("response.done", response={"usage": {}}))

    r = await run_seed(script, [SleepFrame(0.8)])
    assert [f.text for f in r["down"] if isinstance(f, TTSTextFrame)] == ["Reply 0.", "Reply 1."]
    assert not [m for m in r["received"] if m["type"] == "response.cancel"]


async def test_a_reply_seed_starts_right_after_the_opening_is_cancelled_at_once():
    """开场白说完 Seed 马上用同一个 question_id 再起一条、迟迟不出字；挂到孩子开口，那句孩子的话就没有转写了
    （2026-12-07 服务器实测）。所以一起就取消，回执也不能当成孩子插话。"""
    pcm = base64.b64encode(bytes(480)).decode()

    async def script(ws, received):
        await wait_for(received, "speech_text_buffer.commit")
        await ws.send(ev("response.created", question_id="q1"))
        await ws.send(ev("response.output_audio.started", question_id="q2", response_id="say", tts_type="chat_tts_text"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await ws.send(ev("response.output_audio.done", question_id="q2", response_id="say"))
        await ws.send(ev("response.created", question_id="q1"))
        await wait_for(received, "response.cancel")
        await ws.send(ev("response.output_text.delta", question_id="q1", response_id="own", delta="Tell me!"))
        await ws.send(ev("response.canceled", question_id="q1"))
        await ws.send(ev("response.done", response={"usage": {}}))

    r = await run_seed(script, [LLMContextFrame(opening_context()), SleepFrame(1.0)])
    assert [m["type"] for m in r["received"]].count("response.cancel") == 1
    assert not any(isinstance(f, InterruptionFrame) for f in r["down"])
    assert "".join(f.text for f in r["down"] if isinstance(f, TTSTextFrame)) == "Hi Kiki! How was school?"


async def test_seed_starting_on_its_own_as_the_opening_is_sent_does_not_cost_the_opening():
    """会话刚开始 Seed 自己起的那条和开场白的 response.created 几乎同时到，分不清哪个是开场白的
    （2026-12-07 服务器实测，开场白被当成自发回复取消）。等开场白音频收完再取消。"""
    pcm = base64.b64encode(bytes(480)).decode()

    async def script(ws, received):
        await wait_for(received, "speech_text_buffer.commit")
        await ws.send(ev("response.created", question_id="own"))
        await ws.send(ev("response.output_text.delta", question_id="own", response_id="r0", delta="Hello!"))
        await ws.send(ev("response.created", question_id="q1"))
        await ws.send(ev("response.output_audio.started", question_id="q2", response_id="say", tts_type="chat_tts_text"))
        await ws.send(ev("response.output_audio.delta", delta=pcm))
        await asyncio.sleep(0.2)
        assert not [m for m in received if m["type"] == "response.cancel"]
        await ws.send(ev("response.output_audio.done", question_id="q2", response_id="say"))
        await wait_for(received, "response.cancel")
        await ws.send(ev("response.canceled", question_id="own"))

    r = await run_seed(script, [LLMContextFrame(opening_context()), SleepFrame(1.0)])
    assert [m["type"] for m in r["received"]].count("response.cancel") == 1
    assert not any(isinstance(f, InterruptionFrame) for f in r["down"])
    assert "".join(f.text for f in r["down"] if isinstance(f, TTSTextFrame)) == "Hi Kiki! How was school?"
    assert len([f for f in r["down"] if isinstance(f, TTSAudioRawFrame)]) == 1


async def test_when_seed_cuts_the_opening_short_the_cancel_goes_out_once_it_has_played():
    """Seed 自己起新回复时会截断还没发完的开场白，开场白再也收不到 output_audio.done（2026-12-07 实测）。"""
    async def script(ws, received):
        await wait_for(received, "speech_text_buffer.commit")
        await ws.send(ev("response.created", question_id="q1"))
        await ws.send(ev("response.output_audio.started", question_id="q2", response_id="say", tts_type="chat_tts_text"))
        await ws.send(ev("response.output_audio.delta", delta=base64.b64encode(bytes(480)).decode()))
        await ws.send(ev("response.created", question_id="q1"))
        await asyncio.sleep(0.2)
        assert not [m for m in received if m["type"] == "response.cancel"]
        await received.llm.queue_frame(BotStoppedSpeakingFrame())
        await wait_for(received, "response.cancel")

    r = await run_seed(script, [LLMContextFrame(opening_context()), SleepFrame(1.0)])
    assert [m["type"] for m in r["received"]].count("response.cancel") == 1


async def say_then_child_speaks(bot_frames):
    async def script(ws, received):
        await ws.send(ev("response.created", question_id="q1"))
        await ws.send(ev("response.output_audio.started", response_id="say", tts_type="chat_tts_text"))
        await asyncio.sleep(0.3)
        await child_speaks(received)

    return await run_seed(script, [*bot_frames, SleepFrame(0.8)])


async def test_child_talking_over_an_app_initiated_line_stops_it_locally():
    """应用发起的话音频一下就收完，服务端没有回复可取消，只能本地停播。"""
    r = await say_then_child_speaks([BotStartedSpeakingFrame()])
    assert any(isinstance(f, InterruptionFrame) for f in r["down"])


async def test_child_talking_after_the_companion_went_quiet_interrupts_nothing():
    r = await say_then_child_speaks([BotStartedSpeakingFrame(), BotStoppedSpeakingFrame()])
    assert not any(isinstance(f, InterruptionFrame) for f in r["down"])


async def test_appended_note_is_answered_only_when_the_context_comes_back_upstream():
    async def script(_ws, _received):
        await asyncio.sleep(1.2)

    note = LLMMessagesAppendFrame(messages=[{"role": "user", "content": "[Help button: slower]"}], run_llm=True)
    silent_note = LLMMessagesAppendFrame(messages=[{"role": "user", "content": "[Let me think]"}], run_llm=False)
    context = LLMContext(messages=[{"role": "user", "content": "[Opening]"}])
    r = await run_seed(script, [LLMContextFrame(context), SleepFrame(0.3), silent_note, LLMContextFrame(context),
                                SleepFrame(0.3), note, SleepFrame(0.5)], ark_reply="Okay, slower.")
    # 开场一次；不要回复的追加和往下游的上下文都不触发；要回复的追加在上下文推回来时触发
    assert len(r["ark"]) == 2
    assert r["ark"][1]["body"]["messages"][-1] == {"role": "user", "content": "[Help button: slower]"}
    assert [m["text"] for m in r["received"] if m["type"] == "speech_text_buffer.commit"] == ["Okay, slower."] * 2


async def test_a_rejected_key_is_reported_to_the_pipeline():
    async def never(_ws):
        pass

    async with websockets.serve(never, "127.0.0.1", 0, process_request=lambda conn, _req: conn.respond(401, "bad")) as server:
        llm = SeedRealtimeLLMService(keys=KEYS, instructions="I", voice="v",
                                     url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", ark=fake_ark("x", []))
        _, up = await run_test(llm, frames_to_send=[SleepFrame(0.5)])
    errors = [f for f in up if isinstance(f, ErrorFrame)]
    assert len(errors) == 1 and "豆包实时语音连接失败" in errors[0].error and "speech-key-1" not in errors[0].error


# 计费


def test_seed_cost_is_connection_minutes_plus_ark_tokens_and_transcription():
    u = {"usage_seed_connected_ms": 600_000, "usage_llm_input": 1_000_000, "usage_llm_cached": 500_000,
         "usage_llm_output": 100_000, "usage_asr_audio_ms": 1_800_000}
    c = usage_cost.seed_cost(u)
    # 10 分钟 × 0.2 元；新输入 50 万 × 0.2、缓存 50 万 × 0.04、输出 10 万 × 2.0（元/百万）；识别半小时 × 1 元；7.2 元/美元
    assert c == pytest.approx({"连接": 2 / 7.2, "识别": 0.5 / 7.2, "文本输入": 0.1 / 7.2, "缓存输入": 0.02 / 7.2,
                               "文本输出": 0.2 / 7.2})
