"""Doubao-Seed-Realtime-1.0：一个连接包办听、想、说（JSON 事件，按连接分钟计费）。

往管线里推的帧和 pipecat 的 OpenAI 实时服务一样，session.py 按 RealtimeVoice 组管线。和 OpenAI 不同的地方：
- 不能用一段文字让模型生成回复。文档没有 response.create；2026-12-07 实测会话中途改指令、加上下文后
  强制判停，模型都不照做。开场白、求助按钮、休息和收尾这些由应用发起的话，交给方舟文本模型按同一份指令和
  对话记录写出来，再用 speech_text_buffer.commit 让 Seed 用伙伴的声音说；说过的话 Seed 会自己记进上下文。
- 上行音频必须严格按实时节奏每 20ms 一包，没有麦克风音频时补静音，否则服务端报错或超时。
- 没有可靠的开口事件。孩子开口、说完由本地 VAD 判：驱动形象和开口时长，给 Seed 自己的回复放行（见
  __init__ 里的说明）；伙伴在说应用发起的话时孩子开口，本地停播。模型自己的回复被打断以服务端的
  response.canceled 为准，收到就清空播放。
"""

import asyncio
import base64
import json
import re
import time
import uuid
from collections.abc import Iterable

import websockets
from loguru import logger
from openai import AsyncOpenAI
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMServiceMetadataFrame,
    LLMTextFrame,
    StartFrame,
    TextType,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext, standard_message_text
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings
from pipecat.utils.time import time_now_iso8601

from .. import config
from ..config import DoubaoKeys
from .timeline import TurnEventKind, TurnTimeline

IN_RATE = 16000
OUT_RATE = 24000
CHUNK_BYTES = IN_RATE * 2 // 50  # 20ms 一包，文档要求的包长
TICK_SECONDS = 0.02
# 麦克风音频到得不均匀时会积压。积压超过这么多包就每拍多发一包追上，免得延迟越攒越多
MAX_BACKLOG_CHUNKS = 5
# 应用发起的话由 Seed 合成时，output_audio.started 带这个 tts_type；模型自己的回复是 default
SPOKEN_TEXT_TTS_TYPE = "chat_tts_text"


def seed_event(kind: str, **fields) -> str:
    return json.dumps({"type": kind, "event_id": f"vk_{uuid.uuid4().hex[:12]}", **fields}, ensure_ascii=False)


def session_create_event(instructions: str, voice: str) -> str:
    return seed_event("session.create", session={
        "model": config.SEED_REALTIME_MODEL,
        "instructions": instructions,
        "audio": {
            "input": {"format": {"type": "pcm", "rate": IN_RATE}},
            "output": {"format": {"type": "pcm_s16le", "rate": OUT_RATE}, "voice": voice},
        },
    })


def ark_messages(instructions: str, messages: Iterable) -> list[dict[str, str]]:
    """会话上下文转成方舟的对话消息：只留用户和伙伴的文字，系统指令放最前。"""
    out = [{"role": "system", "content": instructions}]
    for m in messages:
        role = m.get("role") if isinstance(m, dict) else None
        text = standard_message_text(m).strip() if role in ("user", "assistant") else ""
        if text:
            out.append({"role": role, "content": text})
    return out


class AudioPacer:
    """把麦克风音频切成 20ms 一包，每拍交出一包；不够一包就交静音，积压多了每拍多交一包。"""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, pcm: bytes) -> None:
        self._buf += pcm

    def take(self) -> list[bytes]:
        n = 2 if len(self._buf) > MAX_BACKLOG_CHUNKS * CHUNK_BYTES else 1
        out = []
        while len(out) < n and len(self._buf) >= CHUNK_BYTES:
            out.append(bytes(self._buf[:CHUNK_BYTES]))
            del self._buf[:CHUNK_BYTES]
        return out or [bytes(CHUNK_BYTES)]


class SeedRealtimeLLMService(LLMService):
    def __init__(self, *, keys: DoubaoKeys, instructions: str, voice: str, timeline: TurnTimeline | None = None,
                 url: str = config.SEED_REALTIME_URL, ark: AsyncOpenAI | None = None, **kwargs):
        super().__init__(settings=LLMSettings(model=config.SEED_REALTIME_MODEL, system_instruction=instructions),
                         **kwargs)
        self._keys = keys
        self._instructions = instructions
        self._voice = voice
        self._timeline = timeline
        self._url = url
        self._ark = ark or AsyncOpenAI(api_key=keys.ark, base_url=config.DOUBAO_LLM_URL,
                                       timeout=config.SEED_SAY_TIMEOUT_SECONDS, max_retries=0)
        self._resampler = create_stream_resampler()
        self._pacer = AudioPacer()
        self._ws: websockets.ClientConnection | None = None
        self._tasks: list[asyncio.Task] = []
        self._connected_at: float | None = None
        self._closing = False
        self._context: LLMContext | None = None
        self._say_task: asyncio.Task | None = None
        self._say_text: str | None = None  # 已交给 Seed 去说、还没对上音频的文字
        self._run_pending = False  # 收到要回复的追加消息，等助手聚合器把上下文推回来
        self._responding = False  # response.created 到 done 或 canceled 之间
        self._audio_started = False
        self._audio_bytes = 0  # 这次回复收到的音频，只给调试日志用
        self._held = False  # 按住"等我想想"：模型自己开口就取消
        # 完整伙伴指令下，孩子没出声 Seed 也会自己接着说（2026-12-07 实测，纯静音输入照样发生），
        # 而且和应用发起的话共用 question_id、response.created 的先后也对不上，服务端的 transcription.started
        # 没人说话也会发。所以按回复流（response_id）放行：应用发起的话照播，模型自己的回复要本地 VAD
        # 听到孩子开口才放行一条。音频分片不带 id，归最近一次 output_audio.started 的那条
        self._streams: dict[str | None, bool] = {}  # response_id -> 是否放行
        self._audio_r: str | None = None
        self._playing_say = False  # 最近开始的音频是应用发起的话
        self._may_reply = False
        self._say_pending = False  # 已提交应用发起的话，它的音频还没开始
        self._say_r: str | None = None  # 应用发起的话的音频还在收
        self._cancel_after_say = False  # 收完再取消，现在取消会把应用发起的话一起掐掉
        self._dropped_qs: set[str | None] = set()  # 自己取消的，服务端回 response.canceled 时不当成孩子插话
        self._bot_speaking = False  # 输出端还在播伙伴的声音

    def service_metadata_frame(self) -> LLMServiceMetadataFrame:
        # 服务端没有开口、说完事件，孩子的轮次由本地 VAD 判
        self._warn_if_realtime_service_emits_no_turn_frames(emits_turn_frames=False)
        return LLMServiceMetadataFrame(service_name=self.name, is_realtime_service=True)

    def _record(self, kind: TurnEventKind, detail: int | None = None) -> None:
        if self._timeline:
            self._timeline.record(kind, detail)

    # ---- 连接 ----

    async def start(self, frame: StartFrame):
        await super().start(frame)
        try:
            ws = await websockets.connect(self._url, additional_headers={"X-Api-Key": self._keys.speech},
                                          max_size=None, open_timeout=15)
            await ws.send(session_create_event(self._instructions, self._voice))
            while True:
                evt = json.loads(await asyncio.wait_for(ws.recv(), 15))
                if evt.get("type") == "session.created":
                    break
                if evt.get("type") == "error":
                    raise ConnectionError(_error_code(evt))
        except Exception as e:
            # 异常原文可能带请求头，只报类型和状态码
            status = getattr(getattr(e, "response", None), "status_code", None)
            await self.push_error(f"豆包实时语音连接失败：{type(e).__name__} {status or ''}".rstrip(),
                                  force_treat_as_permanent=True)
            return
        self._ws = ws
        self._connected_at = time.monotonic()
        self._tasks = [self.create_task(self._send_loop(), "seed_send"),
                       self.create_task(self._receive_loop(), "seed_receive")]

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self._close()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self._close()

    async def _close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._say_task:
            await self.cancel_task(self._say_task)
        await self._ark.close()  # 每场一个客户端，不关的话连接池一直留在内存里
        for task in self._tasks:
            await self.cancel_task(task)
        if self._ws:
            try:
                await self._ws.send(seed_event("session.close"))
            except websockets.ConnectionClosed:
                pass
            await self._ws.close()
        if self._connected_at is not None:
            # 按连接时长计费
            self._record("usage_seed_connected_ms", round((time.monotonic() - self._connected_at) * 1000))
            self._connected_at = None

    async def _send_loop(self) -> None:
        due = time.monotonic()
        while True:
            for chunk in self._pacer.take():
                await self._ws.send(seed_event("input_audio_buffer.append", audio=base64.b64encode(chunk).decode()))
            due += TICK_SECONDS
            now = time.monotonic()
            if due < now - 0.2:
                due = now  # 事件循环卡了很久，不要事后连发补齐
            await asyncio.sleep(max(0.0, due - now))

    async def _receive_loop(self) -> None:
        try:
            async for message in self._ws:
                evt = json.loads(message)
                kind = evt.get("type", "")
                if kind != "response.output_audio.delta" and not kind.endswith("transcription.delta"):
                    logger.trace(f"Seed 事件 {kind} q={evt.get('question_id')} r={evt.get('response_id')} "
                                 f"tts={evt.get('tts_type')} 文字={len(evt.get('delta') or evt.get('text') or '')}")
                await self._handle_event(kind, evt)
        except websockets.ConnectionClosed as e:
            if not self._closing:
                logger.warning(f"豆包实时语音连接断开：{e.code}")
                await self.push_error("豆包实时语音连接断开", fatal=True)

    async def _send(self, kind: str, **fields) -> None:
        if self._ws:
            await self._ws.send(seed_event(kind, **fields))

    # ---- 下行事件 ----

    async def _handle_event(self, kind: str, evt: dict) -> None:
        match kind:
            case "response.created":
                if self._responding:
                    # 应用发起的话收不到 response.done（2026-12-07 实测），不收尾的话两次回复的文字会并成一行
                    await self._end_response()
                logger.debug("Seed 开始回复")
                self._responding = True
                self._audio_started = False
                self._audio_bytes = 0
                self._record("response_created")
                await self.push_frame(LLMFullResponseStartFrame())
                q = evt.get("question_id")
                if self._held:
                    self._dropped_qs.add(q)
                    await self._send("response.cancel")
                elif not self._may_reply and not self._say_pending:
                    # 开场白说完 Seed 常马上再起一条、迟迟不出字，孩子一开口才被它自己取消，而那一整句孩子的话
                    # 就再也没有转写（2026-12-07 服务器实测，四场长会话第一句都丢或被切碎）。所以一起就取消。
                    # 应用发起的话还没开始出声时不在这里判：会话刚开始 Seed 自己起的那条和它的 created 分不清先后
                    logger.debug("Seed 没人说话就要开口，取消")
                    self._dropped_qs.add(q)
                    await self._cancel_unprompted()
            case "response.output_audio.started":
                spoken = evt.get("tts_type") == SPOKEN_TEXT_TTS_TYPE
                if spoken:
                    self._say_pending = False
                await self._admit(evt, spoken)
                self._audio_r = evt.get("response_id")
                self._playing_say = spoken
                if spoken:
                    self._say_r = evt.get("response_id")
                    if self._say_text:
                        # 按词推，和模型自己回复的增量一样细，被打断时已经说出口的部分照样落库
                        for word in re.findall(r"\S+\s*", self._say_text):
                            await self._push_text(word)
                        self._say_text = None
            case "response.output_audio.done":
                if self._say_r is not None and evt.get("response_id") == self._say_r:
                    await self._send_deferred_cancel()
            case "response.output_audio.delta":
                if not self._responding or not self._streams.get(self._audio_r, True):
                    return  # 已经取消的回复迟到的音频，或者没放行的那条
                if not self._audio_started:
                    self._audio_started = True
                    await self.push_frame(TTSStartedFrame())
                audio = base64.b64decode(evt.get("delta", ""))
                self._audio_bytes += len(audio)
                await self.push_frame(TTSAudioRawFrame(audio=audio, sample_rate=OUT_RATE, num_channels=1))
            case "response.output_text.delta":
                if self._responding and evt.get("delta") and await self._admit(evt, False):
                    await self._push_text(evt["delta"])
            case "response.done":
                logger.debug(f"Seed 回复结束，音频 {self._audio_bytes / (OUT_RATE * 2):.1f} 秒")
                if self._responding:
                    self._record("response_completed")
                    await self._end_response()
            case "response.canceled" if evt.get("question_id") in self._dropped_qs:
                self._dropped_qs.discard(evt.get("question_id"))  # 自己取消的那次，不能当成孩子插话去清正在播的音频
            case "response.canceled":
                # 服务端判定孩子开口打断，清掉还没播的音频。音频比实时快得多，常常先收到 response.done、
                # 孩子插话时才收到 response.canceled（2026-12-07 实测），这时播放器里还排着没播的音频，同样要清
                logger.debug(f"Seed 取消回复（{'生成中' if self._responding else '已生成完'}）")
                self._record("response_cancelled")
                # 孩子句中停顿时 Seed 常抢先回复、孩子接着说就取消，这条用掉的放行要还回去，否则孩子真说完时的回复会被拦下
                self._may_reply = True
                await self.broadcast_interruption()
                if self._responding:
                    await self._end_response()
            case "conversation.item.input_audio_transcription.delta":
                if evt.get("delta"):
                    await self.push_frame(InterimTranscriptionFrame(evt["delta"], "", time_now_iso8601()),
                                          FrameDirection.UPSTREAM)
            case "conversation.item.input_audio_transcription.completed":
                text = (evt.get("text") or evt.get("transcript") or "").strip()
                if text:
                    await self.push_frame(TranscriptionFrame(text, "", time_now_iso8601()), FrameDirection.UPSTREAM)
            case "error":
                code = _error_code(evt)
                logger.warning(f"豆包实时语音报错：{code} {(evt.get('error') or {}).get('message', '')[:200]}")
                await self.push_error(f"豆包实时语音报错：{code}")

    async def _admit(self, evt: dict, spoken_text: bool) -> bool:
        r = evt.get("response_id")
        if r in self._streams:
            return self._streams[r]
        if not spoken_text and evt.get("question_id") in self._dropped_qs:
            self._streams[r] = False  # 已经取消了
            return False
        allowed = spoken_text or self._may_reply
        self._streams[r] = allowed
        if allowed and not spoken_text:
            self._may_reply = False
        if not allowed:
            logger.debug("Seed 没人说话就自己开口，不播")
            self._dropped_qs.add(evt.get("question_id"))
            await self._cancel_unprompted()
        return allowed

    async def _cancel_unprompted(self) -> None:
        if self._say_pending or self._say_r is not None:
            # 应用发起的话还在等或还在收，现在取消会把它一起掐掉
            self._cancel_after_say = True
        else:
            await self._send("response.cancel")

    async def _send_deferred_cancel(self) -> None:
        # 应用发起的话音频收完，或者被 Seed 自己截断、收不到 done 但本地已经播完
        self._say_r = None
        if self._cancel_after_say:
            self._cancel_after_say = False
            await self._send("response.cancel")

    async def _push_text(self, text: str) -> None:
        # 和 OpenAI 实时服务一样：LLMTextFrame 给 RTVI 的伙伴文字事件用，不进上下文；TTSTextFrame 进上下文和转写
        llm_text = LLMTextFrame(text)
        llm_text.append_to_context = False
        await self.push_frame(llm_text)
        tts_text = TTSTextFrame(text, text_type=TextType.SENTENCE)
        tts_text.includes_inter_frame_spaces = True
        await self.push_frame(tts_text)

    async def _end_response(self) -> None:
        self._responding = False
        if self._audio_started:
            self._audio_started = False
            await self.push_frame(TTSStoppedFrame())
        await self.push_frame(LLMFullResponseEndFrame())

    # ---- 管线帧 ----

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._may_reply = True
            if self._bot_speaking and self._playing_say:
                # 应用发起的话音频一下就收完了，服务端没有进行中的回复可取消，孩子插话要自己停播
                logger.debug("应用发起的话播放中孩子开口，停播")
                self._record("response_cancelled")
                await self.broadcast_interruption()
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            if not self._say_pending:
                await self._send_deferred_cancel()
        elif isinstance(frame, InputAudioRawFrame):
            audio = frame.audio
            if frame.sample_rate != IN_RATE:
                audio = await self._resampler.resample(audio, frame.sample_rate, IN_RATE)
            self._pacer.feed(audio)
        elif isinstance(frame, LLMContextFrame):
            first = self._context is None
            self._context = frame.context
            # 第一次是开场（会话开始时追加开场说明再请模型回复）；之后往上游推回来的上下文表示有追加消息要回复
            if first or (direction == FrameDirection.UPSTREAM and self._run_pending):
                self._run_pending = False
                await self._start_say()
        elif isinstance(frame, LLMMessagesAppendFrame):
            if frame.run_llm:
                self._run_pending = True
        elif isinstance(frame, InterruptionFrame):
            # 本地打断（按下"等我想想"）：正在写的话不说了，正在说的停掉
            if self._say_task:
                await self.cancel_task(self._say_task)
                self._say_task = None
            self._say_text = None
            if self._responding:
                await self._end_response()
        await self.push_frame(frame, direction)

    # ---- 应用发起的话 ----

    async def _start_say(self) -> None:
        if self._say_task:
            await self.cancel_task(self._say_task)
        messages = ark_messages(self._instructions, self._context.get_messages())
        self._say_task = self.create_task(self._say(messages), "seed_say")

    async def _say(self, messages: list[dict[str, str]]) -> None:
        try:
            r = await self._ark.chat.completions.create(
                model=config.DOUBAO_LLM_MODEL, messages=messages,
                # 方舟扩展字段，关掉深度思考，否则首字要多等好几秒
                extra_body={"thinking": {"type": "disabled"}},
            )
        except Exception as e:
            await self.push_error(f"方舟文本模型出错：{type(e).__name__}")
            return
        if r.usage:
            cached = r.usage.prompt_tokens_details and r.usage.prompt_tokens_details.cached_tokens
            self._record("usage_llm_input", r.usage.prompt_tokens)
            self._record("usage_llm_cached", cached or 0)
            self._record("usage_llm_output", r.usage.completion_tokens)
        text = (r.choices[0].message.content or "").strip() if r.choices else ""
        if not text:
            return
        logger.debug(f"方舟写好应用发起的话，{len(text)} 字")
        self._say_text = text
        self._say_pending = True
        await self._send("speech_text_buffer.commit", text=text)

    # ---- 等我想想 ----

    def hold(self, held: bool) -> None:
        self._held = held

    async def cancel_response(self) -> None:
        await self._send("response.cancel")


def _error_code(evt: dict) -> str:
    return str((evt.get("error") or {}).get("code") or "unknown")
