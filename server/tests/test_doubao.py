import base64
import gzip
import json
import struct
import sys
from pathlib import Path

import httpx
import pytest
import websockets
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    ErrorFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
)
from pipecat.metrics.metrics import LLMTokenUsage
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy

from vocakin import config
from vocakin.config import DoubaoKeys
from vocakin.voice.doubao import (
    ASR_CHUNK_BYTES,
    AsrError,
    AsrResult,
    DoubaoLLMService,
    DoubaoSTTService,
    DoubaoTTSService,
    PcmAligner,
    TtsAudio,
    TtsDone,
    TtsFailed,
    Utterance,
    asr_audio,
    asr_start_request,
    parse_asr_message,
    parse_tts2_line,
    parse_tts3_line,
    tts3_request,
)
from vocakin.voice.push_to_talk import PushToTalkUserTurnStrategies
from vocakin.voice.services import CascadeVoice, RealtimeVoice, build_voice_setup
from vocakin.voice.session import voice_processors
from vocakin.voice.think import HoldState
from vocakin.voice.timeline import TurnTimeline
from vocakin.voice.transcript import TranscriptRecorder, TranscriptTap

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import usage_cost  # noqa: E402

KEYS = DoubaoKeys(speech="speech-key-1", ark="ark-key-2")


def unpack_client_frame(data: bytes) -> tuple[int, int, bytes]:
    """按豆包协议拆客户端帧：返回消息类型、标志位、载荷。"""
    assert data[0] == 0x11
    size = struct.unpack(">I", data[4:8])[0]
    return data[1] >> 4, data[1] & 0x0F, data[8:8 + size]


def server_response(body: dict, sequence: int = 1) -> bytes:
    """服务端完整响应：类型 0x9、带序号、JSON、gzip。"""
    payload = gzip.compress(json.dumps(body).encode())
    return bytes([0x11, 0x91, 0x11, 0]) + struct.pack(">i", sequence) + struct.pack(">I", len(payload)) + payload


def server_error(code: int, message: str) -> bytes:
    payload = message.encode()
    return bytes([0x11, 0xF0, 0x10, 0]) + struct.pack(">I", code) + struct.pack(">I", len(payload)) + payload


def utterances(*items: tuple[str, bool, int]) -> dict:
    return {"result": {"text": items[-1][0], "utterances": [
        {"text": t, "definite": d, "start_time": s, "end_time": s + 500} for t, d, s in items]}}


# 识别协议


def test_start_request_keeps_um_and_asks_for_per_sentence_results():
    message_type, flags, payload = unpack_client_frame(asr_start_request(800))
    assert (message_type, flags) == (0x1, 0)
    request = json.loads(payload)["request"]
    assert request["enable_ddc"] is False
    assert request["result_type"] == "single" and request["show_utterances"] is True
    assert request["end_window_size"] == 800
    assert json.loads(payload)["audio"]["rate"] == 16000


def test_audio_frames_carry_pcm_and_mark_the_last_packet():
    assert unpack_client_frame(asr_audio(b"\x01\x02")) == (0x2, 0, b"\x01\x02")
    assert unpack_client_frame(asr_audio(b"", last=True))[:2] == (0x2, 0x2)


def test_server_response_is_parsed_into_utterances():
    msg = parse_asr_message(server_response(utterances(("I like cats.", True, 120), ("Um", False, 2000))))
    assert msg == AsrResult((Utterance("I like cats.", True, 120), Utterance("Um", False, 2000)))


def test_response_without_utterances_and_server_error():
    assert parse_asr_message(server_response({})) == AsrResult(())
    err = parse_asr_message(server_error(45000001, "bad key"))
    assert isinstance(err, AsrError) and "45000001" in err.message and "bad key" in err.message


# 合成协议


def test_tts2_lines_map_to_audio_done_and_failure():
    pcm = b"\x00\x01\x02"
    assert parse_tts2_line(json.dumps({"code": 0, "data": base64.b64encode(pcm).decode()})) == TtsAudio(pcm)
    assert parse_tts2_line('{"code": 20000000, "message": "OK", "data": null, "usage": {"text_words": 32}}') == TtsDone(32)
    assert parse_tts2_line('{"code": 20000000, "message": "OK", "data": null}') == TtsDone(None)
    assert parse_tts2_line('{"code": 45000000, "message": "quota"}') == TtsFailed("45000000", "quota")
    assert parse_tts2_line('{"code": 0, "data": null, "sentence": {"text": "Hi"}}') is None
    assert parse_tts2_line("   ") is None


def test_tts3_events_map_to_audio_done_and_failure():
    pcm = b"\x00\x01\x02"
    assert parse_tts3_line('{"session_id": "s", "event": "ready"}') is None
    assert parse_tts3_line(json.dumps({"event": "audio", "audio": base64.b64encode(pcm).decode()})) == TtsAudio(pcm)
    assert parse_tts3_line('{"event": "final", "reason": "TTS_STREAM_FINAL_REASON_CLOSED", "is_final": true}') == TtsDone(None)
    failed = parse_tts3_line('{"event": "error", "code": "403", "message": "resource mismatched"}')
    assert failed == TtsFailed("403", "resource mismatched")


def test_tts3_request_puts_voice_in_path_and_asks_for_english_pcm():
    req = tts3_request("speech", "Hi.", "multi_female_tuanzi_v3_uranus_bigtts", 24000)
    assert req.url.endswith("/text-to-speech/multi_female_tuanzi_v3_uranus_bigtts/streaming")
    assert req.headers["X-Api-Key"] == "speech" and "X-Api-Resource-Id" not in req.headers
    assert req.body == {"text": "Hi.", "model_id": "doubao-seed-tts-3.0", "language_code": "en",
                        "output_format": {"format": "pcm", "sample_rate": 24000}}


def test_pcm_aligner_never_splits_a_sample_and_loses_no_bytes():
    pieces = [b"\x01\x02\x03", b"\x04", b"\x05\x06\x07\x08\x09", b"\x0a"]
    aligner = PcmAligner()
    out = [aligner.feed(p) for p in pieces]
    assert all(len(o) % 2 == 0 for o in out)
    assert b"".join(out) == b"".join(pieces)


# 构造服务


def test_doubao_natural_builds_cascade_with_server_keys_and_local_turn_detection():
    setup = build_voice_setup("doubao", KEYS, "INSTR", "en_male_tim_uranus_bigtts", "natural")
    engine = setup.engine
    assert isinstance(engine, CascadeVoice)
    assert engine.stt._api_key == "speech-key-1"
    # 3.0 默认，所有伙伴先共用一个 3.0 音色
    assert engine.tts._api_key == "speech-key-1" and engine.tts._settings.voice == config.DOUBAO_TTS3_VOICE
    llm = engine.llm
    assert llm._client.api_key == "ark-key-2"
    assert str(llm._client.base_url).rstrip("/") == config.DOUBAO_LLM_URL
    assert llm._settings.model == config.DOUBAO_LLM_MODEL
    assert llm._settings.system_instruction == "INSTR"
    assert llm._settings.extra == {"extra_body": {"thinking": {"type": "disabled"}}}
    assert isinstance(setup.user_params.vad_analyzer, SileroVADAnalyzer)
    [stop] = setup.user_params.user_turn_strategies.stop
    assert isinstance(stop, TurnAnalyzerUserTurnStopStrategy)
    assert isinstance(stop._turn_analyzer, LocalSmartTurnAnalyzerV3)
    assert stop._turn_analyzer.params.stop_secs == config.DOUBAO_SMART_TURN_STOP_SECS
    assert setup.hold.reply_if_turn_ended and not setup.hold.hide_silence and setup.hold.cancel_reply is None


def test_doubao_push_to_talk_and_credential_mismatch():
    setup = build_voice_setup("doubao", KEYS, "INSTR", "en_male_tim_uranus_bigtts", "push_to_talk")
    assert isinstance(setup.user_params.user_turn_strategies, PushToTalkUserTurnStrategies)
    assert not setup.hold.reply_if_turn_ended
    with pytest.raises(TypeError):
        build_voice_setup("doubao", "sk-one-key", "INSTR", "en_male_tim_uranus_bigtts", "natural")
    with pytest.raises(TypeError):
        build_voice_setup("openai", KEYS, "INSTR", "coral", "natural")


# 服务行为（识别连接用本机假服务端，合成用假 HTTP）


def recorded_timeline() -> tuple[TurnTimeline, list[tuple[str, int]]]:
    events: list[tuple[str, int]] = []
    return TurnTimeline(sink=lambda kind, _at, detail: events.append((kind, detail)), clock=lambda: None), events


async def test_stt_pushes_interim_then_one_final_per_sentence_and_records_audio():
    received: list[bytes] = []

    async def fake_doubao(ws):
        received.append(await ws.recv())
        received.append(await ws.recv())  # 第一包音频到了再回
        await ws.send(server_response(utterances(("I like", False, 100))))
        await ws.send(server_response(utterances(("I like cats.", True, 100))))
        # 同一句 definite 重复出现，不能再推一次
        await ws.send(server_response(utterances(("I like cats.", True, 100), ("", False, 3000))))
        await ws.send(server_response(utterances(("", True, 3000))))  # 噪声：definite 但没有字
        async for message in ws:
            received.append(message)

    timeline, events = recorded_timeline()
    async with websockets.serve(fake_doubao, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        stt = DoubaoSTTService(api_key="k", timeline=timeline, url=f"ws://127.0.0.1:{port}")
        audio = InputAudioRawFrame(audio=b"\x00\x00" * 1600 * 3, sample_rate=16000, num_channels=1)  # 300ms
        down, _ = await run_test(stt, frames_to_send=[SleepFrame(1.0), audio, SleepFrame(0.5)])

    kind, _flags, payload = unpack_client_frame(received[0])
    assert kind == 0x1 and json.loads(payload)["request"]["enable_ddc"] is False
    audio_packets = [unpack_client_frame(m) for m in received[1:]]
    assert [len(p) for _k, _f, p in audio_packets] == [ASR_CHUNK_BYTES] * 3
    texts = [(type(f).__name__, f.text, getattr(f, "finalized", None)) for f in down
             if isinstance(f, (TranscriptionFrame, InterimTranscriptionFrame))]
    assert texts == [("InterimTranscriptionFrame", "I like", None), ("TranscriptionFrame", "I like cats.", True)]
    assert sum(ms for kind, ms in events if kind == "usage_asr_audio_ms") == 300


def tts_server(lines: list[str], seen: list[dict]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": request.url, "headers": dict(request.headers), "body": json.loads(request.content)})
        return httpx.Response(200, content="\n".join(lines).encode())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def b64_line(pcm: bytes) -> str:
    return json.dumps({"code": 0, "data": base64.b64encode(pcm).decode()})


async def test_tts_streams_whole_samples_and_records_billed_chars():
    seen: list[dict] = []
    client = tts_server([b64_line(b"\x01\x02\x03"), b64_line(b"\x04\x05"), b64_line(b"\x06"),
                         '{"code": 20000000, "message": "OK", "usage": {"text_words": 11}}'], seen)
    timeline, events = recorded_timeline()
    tts = DoubaoTTSService(api_key="speech", voice="en_male_tim_uranus_bigtts", version="2.0", timeline=timeline,
                           http_client=client, sample_rate=24000)
    down, _ = await run_test(tts, frames_to_send=[TTSSpeakFrame("Hi friend.")])

    audio = b"".join(f.audio for f in down if isinstance(f, TTSAudioRawFrame))
    assert audio == b"\x01\x02\x03\x04\x05\x06"
    assert seen[0]["headers"]["x-api-key"] == "speech"
    assert seen[0]["headers"]["x-api-resource-id"] == "seed-tts-2.0"
    assert seen[0]["body"]["req_params"]["speaker"] == "en_male_tim_uranus_bigtts"
    assert seen[0]["body"]["req_params"]["audio_params"] == {"format": "pcm", "sample_rate": 24000}
    assert events == [("usage_tts_chars", 11)]


async def test_tts3_streams_audio_and_records_the_text_length():
    """3.0 的 final 不带用量，按送出的字数记。"""
    seen: list[dict] = []
    audio = json.dumps({"event": "audio", "audio": base64.b64encode(b"\x01\x02\x03\x04").decode()})
    client = tts_server(['{"event": "ready"}', audio, '{"event": "final", "is_final": true}'], seen)
    timeline, events = recorded_timeline()
    tts = DoubaoTTSService(api_key="s", voice="v3voice", version="3.0", timeline=timeline, http_client=client,
                           sample_rate=24000)
    down, _ = await run_test(tts, frames_to_send=[TTSSpeakFrame("Hi friend.")])
    assert b"".join(f.audio for f in down if isinstance(f, TTSAudioRawFrame)) == b"\x01\x02\x03\x04"
    assert seen[0]["body"]["text"] == "Hi friend." and "/v3voice/" in str(seen[0]["url"])
    assert events == [("usage_tts_chars", len("Hi friend."))]


async def test_llm_usage_goes_to_timeline_with_cache_hits():
    timeline, events = recorded_timeline()
    llm = DoubaoLLMService(timeline=timeline, api_key="ark", base_url=config.DOUBAO_LLM_URL,
                           settings=DoubaoLLMService.Settings(model=config.DOUBAO_LLM_MODEL))
    await llm.start_llm_usage_metrics(LLMTokenUsage(prompt_tokens=1200, completion_tokens=30, total_tokens=1230,
                                                    cache_read_input_tokens=1024))
    await llm.start_llm_usage_metrics(LLMTokenUsage(prompt_tokens=900, completion_tokens=20, total_tokens=920))
    assert events == [("usage_llm_input", 1200), ("usage_llm_cached", 1024), ("usage_llm_output", 30),
                      ("usage_llm_input", 900), ("usage_llm_cached", 0), ("usage_llm_output", 20)]


# 计费


def test_cascade_cost_uses_doubao_yuan_prices_converted_to_dollars():
    u = {"usage_asr_audio_ms": 3_600_000, "usage_llm_input": 1_000_000, "usage_llm_cached": 500_000,
         "usage_llm_output": 1_000_000, "usage_tts_chars": 10_000}
    c = usage_cost.cascade_cost(u, "2.0")
    # 识别 1 元/小时；新输入 50 万 × 0.2、缓存 50 万 × 0.04、输出 100 万 × 2.0（元/百万）；合成 2.0 版 3 元/万字符；7.2 元/美元
    assert c == pytest.approx({"识别": 1 / 7.2, "文本输入": 0.1 / 7.2, "缓存输入": 0.02 / 7.2,
                               "文本输出": 2 / 7.2, "合成": 3 / 7.2})
    assert usage_cost.cascade_cost(u)["合成"] == pytest.approx(1.5 / 7.2)  # 默认按 3.0


def test_scheme_is_told_apart_by_event_kinds():
    assert usage_cost.is_cascade({"usage_llm_input": 10})
    assert usage_cost.is_cascade({"usage_asr_audio_ms": 10})
    assert not usage_cost.is_cascade({"usage_input_audio": 10, "usage_output_audio": 5})


async def test_stt_reports_a_rejected_key_to_the_pipeline():
    async def never(_ws):
        pass

    async with websockets.serve(never, "127.0.0.1", 0, process_request=lambda conn, _req: conn.respond(401, "bad key")) as server:
        stt = DoubaoSTTService(api_key="k", url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        _, up = await run_test(stt, frames_to_send=[SleepFrame(1.0)])
    errors = [f for f in up if isinstance(f, ErrorFrame)]
    assert len(errors) == 1 and "豆包识别连接失败" in errors[0].error


# 级联管线


class Passthrough(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


async def test_cascade_pipeline_records_the_childs_transcript():
    """级联里用户聚合器会吃掉往下游的转写，孩子侧旁路必须在它前面，否则孩子的话不落库。"""
    lines = []
    recorder = TranscriptRecorder(sink=lambda speaker, text, _at: lines.append((speaker, text)), clock=lambda: None)
    user_aggregator, _ = LLMContextAggregatorPair(LLMContext(), user_params=LLMUserAggregatorParams())
    engine = CascadeVoice(stt=Passthrough(), llm=Passthrough(), tts=Passthrough())
    pipeline = Pipeline(voice_processors(engine, user_aggregator, TranscriptTap(recorder, side="child"),
                                         HoldState(hide_silence=False)))
    await run_test(pipeline, frames_to_send=[TranscriptionFrame("I go park with mother.", "", "t")])
    assert lines == [("child", "I go park with mother.")]


class Seen(Passthrough):
    def __init__(self):
        super().__init__()
        self.frames = []

    async def process_frame(self, frame, direction):
        self.frames.append(frame)
        await super().process_frame(frame, direction)


async def test_realtime_pipeline_with_its_own_transcriber_records_the_child_without_asking_for_a_reply():
    """Seed 线路孩子的话由单独的识别转写：旁路在用户聚合器前面才落得了库，转写到聚合器为止。"""
    lines = []
    recorder = TranscriptRecorder(sink=lambda speaker, text, _at: lines.append((speaker, text)), clock=lambda: None)
    user_aggregator, _ = LLMContextAggregatorPair(LLMContext(), realtime_service_mode=True,
                                                  user_params=LLMUserAggregatorParams())
    model = Seen()
    engine = RealtimeVoice(llm=model, transcriber=Passthrough())
    pipeline = Pipeline(voice_processors(engine, user_aggregator, TranscriptTap(recorder, side="child"),
                                         HoldState(hide_silence=False)))
    await run_test(pipeline, frames_to_send=[TranscriptionFrame("I played basketball.", "", "t"), SleepFrame(0.3)])
    assert lines == [("child", "I played basketball.")]
    # 往下游的上下文帧 Seed 只拿来更新记录，不回复（见 test_seed_realtime 的追加说明测试）
    assert not [f for f in model.frames if isinstance(f, TranscriptionFrame)]
