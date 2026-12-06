"""豆包级联原型的三个服务：流式识别、方舟文本模型、语音合成。

协议编解码是纯函数，服务类只管连接和帧。每个服务把自己的计费用量直接记进轮次时间线
（和 services.py 里 OpenAI 实时服务的做法一样）；不从 MetricsFrame 统一收，因为实时服务也发
LLM 用量指标，会混进实时方案的账。
"""

import asyncio
import base64
import gzip
import json
import struct
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import Literal

import httpx
import websockets
from loguru import logger
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    InterimTranscriptionFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
)
from pipecat.metrics.metrics import LLMTokenUsage, STTUsage
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.utils.time import time_now_iso8601

from .. import config
from .timeline import TurnEventKind, TurnTimeline

ASR_SAMPLE_RATE = 16000
ASR_CHUNK_BYTES = ASR_SAMPLE_RATE * 2 // 10  # 100ms 一包，豆包推荐的包长

# 二进制帧头：版本 1、头长 4 字节；消息类型和标志位见豆包流式识别 v3 协议
_FULL_CLIENT_REQUEST = 0x1
_AUDIO_ONLY_REQUEST = 0x2
_SERVER_ERROR = 0xF
_FLAG_LAST_AUDIO = 0x2
_JSON = 0x1
_GZIP = 0x1


# ---- 识别协议 ----


def asr_frame(message_type: int, flags: int, serialization: int, payload: bytes) -> bytes:
    header = bytes([0x11, (message_type << 4) | flags, serialization << 4, 0])
    return header + struct.pack(">I", len(payload)) + payload


def asr_start_request(end_window_ms: int) -> bytes:
    request = {
        "user": {"uid": "vocakin"},
        "audio": {"format": "pcm", "codec": "raw", "rate": ASR_SAMPLE_RATE, "bits": 16, "channel": 1},
        "request": {
            "model_name": "bigmodel",
            "enable_itn": True,
            "enable_punc": True,
            # 顺滑会删掉 um 和重复，纠错要看孩子原话
            "enable_ddc": False,
            "show_utterances": True,
            # single：每条返回只带当前这句，整场一个连接时不会越来越长
            "result_type": "single",
            "end_window_size": end_window_ms,
        },
    }
    return asr_frame(_FULL_CLIENT_REQUEST, 0, _JSON, json.dumps(request).encode())


def asr_audio(pcm: bytes, last: bool = False) -> bytes:
    return asr_frame(_AUDIO_ONLY_REQUEST, _FLAG_LAST_AUDIO if last else 0, 0, pcm)


@dataclass(frozen=True)
class Utterance:
    text: str
    definite: bool  # 服务端判定这句说完了，之后不会再改
    start_ms: int  # 在这个连接收到的音频里的位置，同一连接内唯一


@dataclass(frozen=True)
class AsrResult:
    utterances: tuple[Utterance, ...]


@dataclass(frozen=True)
class AsrError:
    message: str


def parse_asr_message(data: bytes) -> AsrResult | AsrError:
    header_size = (data[0] & 0x0F) * 4
    message_type, flags = data[1] >> 4, data[1] & 0x0F
    compressed = (data[2] & 0x0F) == _GZIP
    offset = header_size
    if flags & 0x1:  # 带序号
        offset += 4
    if message_type == _SERVER_ERROR:
        code = struct.unpack(">I", data[offset:offset + 4])[0]
        offset += 4
    size = struct.unpack(">I", data[offset:offset + 4])[0]
    payload = data[offset + 4:offset + 4 + size]
    if compressed:
        payload = gzip.decompress(payload)
    if message_type == _SERVER_ERROR:
        return AsrError(f"{code} {payload[:200].decode(errors='replace')}")
    body = json.loads(payload) if payload else {}
    result = body.get("result") or {}
    if isinstance(result, list):
        result = result[0] if result else {}
    return AsrResult(tuple(
        Utterance(text=u.get("text", ""), definite=bool(u.get("definite")), start_ms=int(u.get("start_time", 0)))
        for u in result.get("utterances") or ()
    ))


# ---- 合成协议 ----


@dataclass(frozen=True)
class TtsAudio:
    pcm: bytes


@dataclass(frozen=True)
class TtsDone:
    billed_chars: int | None


@dataclass(frozen=True)
class TtsFailed:
    code: str
    message: str


TtsVersion = Literal["2.0", "3.0"]
_TTS2_OK = 20000000


@dataclass(frozen=True)
class TtsHttpRequest:
    url: str
    headers: dict[str, str]
    body: dict


def tts2_request(api_key: str, text: str, voice: str, sample_rate: int) -> TtsHttpRequest:
    return TtsHttpRequest(
        url=config.DOUBAO_TTS2_URL,
        headers={"X-Api-Key": api_key, "X-Api-Resource-Id": config.DOUBAO_TTS2_RESOURCE,
                 "X-Api-Request-Id": str(uuid.uuid4()), "X-Control-Require-Usage-Tokens-Return": "*"},
        body={"user": {"uid": "vocakin"},
              "req_params": {"text": text, "speaker": voice, "audio_params": {"format": "pcm", "sample_rate": sample_rate}}},
    )


def parse_tts2_line(line: str) -> TtsAudio | TtsDone | TtsFailed | None:
    """2.0 每行一个 JSON：code 0 的行带一段 base64 PCM 或句子信息，最后一行 code 20000000 带计费字数。"""
    line = line.strip().removeprefix("data:").strip()
    if not line:
        return None
    body = json.loads(line)
    code = body.get("code", 0)
    if code == _TTS2_OK:
        return TtsDone((body.get("usage") or {}).get("text_words"))
    if code != 0:
        return TtsFailed(str(code), str(body.get("message", "")))
    return TtsAudio(base64.b64decode(body["data"])) if body.get("data") else None


def tts3_request(api_key: str, text: str, voice: str, sample_rate: int) -> TtsHttpRequest:
    return TtsHttpRequest(
        url=config.DOUBAO_TTS3_URL.format(voice=voice),
        headers={"X-Api-Key": api_key, "X-Request-Id": str(uuid.uuid4())},
        # language_code 用 "en"，"en-US"/"en-GB" 实测报不支持或很慢
        body={"text": text, "model_id": config.DOUBAO_TTS3_MODEL, "language_code": "en",
              "output_format": {"format": "pcm", "sample_rate": sample_rate}},
    )


def parse_tts3_line(line: str) -> TtsAudio | TtsDone | TtsFailed | None:
    """3.0 每行一个事件：ready、audio（base64 PCM）、final、error。final 不带用量。"""
    line = line.strip()
    if not line:
        return None
    body = json.loads(line)
    match body.get("event"):
        case "audio":
            return TtsAudio(base64.b64decode(body["audio"])) if body.get("audio") else None
        case "final":
            return TtsDone(None)
        case "error":
            return TtsFailed(str(body.get("code", "error")), str(body.get("message", body))[:200])
    return None


@dataclass(frozen=True)
class TtsProtocol:
    request: Callable[[str, str, str, int], TtsHttpRequest]  # (api_key, text, voice, sample_rate)
    parse_line: Callable[[str], TtsAudio | TtsDone | TtsFailed | None]


TTS_PROTOCOLS: dict[TtsVersion, TtsProtocol] = {
    "2.0": TtsProtocol(tts2_request, parse_tts2_line),
    "3.0": TtsProtocol(tts3_request, parse_tts3_line),
}


class PcmAligner:
    """豆包按 base64 分段，解码出来的段可能是奇数字节。16 位采样按段直接播会错位成噪声，
    落单的那个字节留到下一段。"""

    def __init__(self):
        self._carry = b""

    def feed(self, chunk: bytes) -> bytes:
        data = self._carry + chunk
        cut = len(data) - len(data) % 2
        self._carry = data[cut:]
        return data[:cut]


# ---- 服务 ----


def _record(timeline: TurnTimeline | None, kind: TurnEventKind, value: int) -> None:
    if timeline:
        timeline.record(kind, value)


class DoubaoSTTService(STTService):
    """整场会话一个识别连接：建连本机实测 1.5 到 4 秒，不能每句重连。

    麦克风音频全部连续送出（静音也送），断句交给本地 VAD 和 smart turn；服务端按静音
    把每句话标成 definite，definite 的那句作为最终转写推出，其余作为临时转写。
    连接断了就在后台重连，重连期间的音频丢掉。
    """

    def __init__(self, *, api_key: str, timeline: TurnTimeline | None = None,
                 end_window_ms: int = config.DOUBAO_ASR_END_WINDOW_MS, url: str = config.DOUBAO_ASR_URL, **kwargs):
        super().__init__(ttfs_p99_latency=config.DOUBAO_ASR_TTFS_P99_SECONDS,
                         settings=STTSettings(model="bigmodel", language=None), **kwargs)
        self._api_key = api_key
        self._timeline = timeline
        self._end_window_ms = end_window_ms
        self._url = url
        self._ws = None
        self._pending = b""
        self._finished: set[int] = set()
        self._connection_task: asyncio.Task | None = None
        self._dropped_ms = 0

    @property
    def send_sample_rate(self) -> int:
        return ASR_SAMPLE_RATE

    def can_generate_metrics(self) -> bool:
        return True

    async def start(self, frame: StartFrame):
        await super().start(frame)
        # 建连放后台，不让 StartFrame 卡住整条管线
        self._connection_task = self.create_task(self._keep_connected())

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self._close()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self._close()

    async def _close(self) -> None:
        if self._connection_task:
            await self.cancel_task(self._connection_task)
            self._connection_task = None
        if self._dropped_ms:
            logger.warning(f"{self}: 识别连接没就绪时丢掉了 {self._dropped_ms} ms 音频")

    async def start_stt_usage_metrics(self, usage: STTUsage):
        _record(self._timeline, "usage_asr_audio_ms", round(usage.audio_seconds * 1000))
        await super().start_stt_usage_metrics(usage)

    async def _keep_connected(self) -> None:
        first = True
        while True:
            try:
                async with websockets.connect(
                    self._url, max_size=None,
                    additional_headers={"X-Api-Key": self._api_key,
                                        "X-Api-Resource-Id": config.DOUBAO_ASR_RESOURCE,
                                        "X-Api-Connect-Id": str(uuid.uuid4())},
                ) as ws:
                    await ws.send(asr_start_request(self._end_window_ms))
                    self._ws, self._pending, first = ws, b"", False
                    self._finished.clear()  # start_ms 按连接重新计
                    logger.info(f"{self}: 识别连接已建立")
                    async for message in ws:
                        if isinstance(message, bytes):
                            await self._handle(parse_asr_message(message))
                logger.warning(f"{self}: 识别连接被服务端关闭，重连")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # 第一次就连不上多半是 key 或网络问题，交给会话的出错处理结束这场。
                # 不带异常原文：websockets 的请求头错误会把 key 原样写进消息
                status = getattr(getattr(e, "response", None), "status_code", None)
                await self.push_error(f"豆包识别连接失败：{type(e).__name__} {status or ''}".rstrip(),
                                      force_treat_as_permanent=first)
                if first:
                    return
            finally:
                self._ws = None
            await asyncio.sleep(1)

    async def _handle(self, message: AsrResult | AsrError) -> None:
        if isinstance(message, AsrError):
            await self.push_error(f"豆包识别出错：{message.message}")
            return
        for u in message.utterances:
            if u.definite:
                if u.start_ms in self._finished:
                    continue
                self._finished.add(u.start_ms)
                if u.text.strip():
                    frame = TranscriptionFrame(u.text, self._user_id, time_now_iso8601())
                    frame.finalized = True
                    await self.push_frame(frame)
                await self.emit_stt_usage_metrics()
            elif u.text.strip():
                await self.push_frame(InterimTranscriptionFrame(u.text, self._user_id, time_now_iso8601()))

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        ws = self._ws
        if ws is None:
            self._dropped_ms += len(audio) * 1000 // (ASR_SAMPLE_RATE * 2)
            yield None
            return
        self._pending += audio
        while len(self._pending) >= ASR_CHUNK_BYTES:
            chunk, self._pending = self._pending[:ASR_CHUNK_BYTES], self._pending[ASR_CHUNK_BYTES:]
            try:
                await ws.send(asr_audio(chunk))
            except websockets.ConnectionClosed:
                break  # 后台任务会重连
        yield None


class DoubaoTTSService(TTSService):
    """HTTP 单向流式合成，按句请求（基类按句聚合 LLM 文字），复用一个 httpx 连接。

    基类在整句合成完后才把这句的文字排到它的音频后面，所以伙伴文字天然和音频对齐，
    不需要 SpokenTextAligner；代价是被打断的那句整句不落库。
    """

    def __init__(self, *, api_key: str, voice: str, version: TtsVersion = config.DOUBAO_TTS_VERSION,
                 timeline: TurnTimeline | None = None, http_client: httpx.AsyncClient | None = None, **kwargs):
        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            stop_frame_timeout_s=config.DOUBAO_TTS_FIRST_AUDIO_TIMEOUT_SECONDS,
            # 2.0 的英文音色遇到中文整句不出声（2026-12-06 实测三个都是），安全话题伙伴要说中文。
            # 不让连续几次无声把合成判为不可用，否则整场之后都哑了（3.0 的 tuanzi 实测能说中文）
            max_consecutive_zero_audio_contexts=0,
            settings=TTSSettings(model=f"seed-tts-{version}", voice=voice, language=None),
            **kwargs,
        )
        self._api_key = api_key
        self._protocol = TTS_PROTOCOLS[version]
        logger.info(f"豆包合成 {version}，音色 {voice}")
        self._timeline = timeline
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))

    def can_generate_metrics(self) -> bool:
        return True

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self._client.aclose()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self._client.aclose()

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        billed: int | None = None
        aligner = PcmAligner()
        await self.start_tts_usage_metrics(text)
        try:
            req = self._protocol.request(self._api_key, text, str(self._settings.voice), self.sample_rate)
            async with self._client.stream("POST", req.url, json=req.body, headers=req.headers) as r:
                if r.status_code != 200:
                    yield ErrorFrame(error=f"豆包合成 HTTP {r.status_code}")
                    return
                async for line in r.aiter_lines():
                    match self._protocol.parse_line(line):
                        case TtsAudio(pcm=pcm):
                            await self.stop_ttfb_metrics()
                            if out := aligner.feed(pcm):
                                yield TTSAudioRawFrame(out, self.sample_rate, 1, context_id=context_id)
                        case TtsDone(billed_chars=chars):
                            billed = chars
                        case TtsFailed(code=code, message=msg):
                            yield ErrorFrame(error=f"豆包合成出错：{code} {msg}")
                            return
        except httpx.HTTPError as e:
            yield ErrorFrame(error=f"豆包合成请求失败：{type(e).__name__}")
        finally:
            # 3.0 不返回用量；2.0 被打断时流没读完也拿不到。都按送出的字数记
            _record(self._timeline, "usage_tts_chars", billed if billed is not None else len(text))


class DoubaoLLMService(OpenAILLMService):
    """方舟的 OpenAI 兼容接口。用量里 prompt_tokens 含缓存命中部分（OpenAI 口径）。"""

    def __init__(self, *, timeline: TurnTimeline | None = None, **kwargs):
        super().__init__(**kwargs)
        self._timeline = timeline

    async def start_llm_usage_metrics(self, tokens: LLMTokenUsage):
        _record(self._timeline, "usage_llm_input", tokens.prompt_tokens)
        _record(self._timeline, "usage_llm_cached", tokens.cache_read_input_tokens or 0)
        _record(self._timeline, "usage_llm_output", tokens.completion_tokens)
        await super().start_llm_usage_metrics(tokens)
