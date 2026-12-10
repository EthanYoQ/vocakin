"""无头语音探针：模拟孩子用 WebRTC 或 WebSocket 和伙伴对话，测抢话、延迟、打断和转写落库。

用法见 README「语音探针」一节。只在本机测试用：读 .env（默认仓库根）的 OPENAI_API_KEY，
起一个使用测试数据目录的本地服务端，跑完关闭。key 只在本进程内存里，经家长接口写入测试库。
--provider doubao 时服务端自己从 .env 读豆包的两个 key，孩子档案里只写占位串；OpenAI key 只在要生成孩子录音时用。
"""

import argparse
import asyncio
import fractions
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
import wave
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import av
import httpx
import numpy as np
import psutil
import websockets
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from dotenv import dotenv_values
from openai import AsyncOpenAI
from pipecat.frames.protobufs import frames_pb2

SERVER_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = SERVER_DIR.parent
sys.path.insert(0, str(SERVER_DIR))

RATE = 48000
WS_IN_RATE = 16000  # 浏览器端 websocket-transport 的麦克风采样率
FRAME = 960  # 20ms
VOICED_RMS = 300.0  # 约 -40 dBFS，低于它算无声
ONSET_FRAMES = 3  # 连续 60ms 有声才算开口，滤掉单帧毛刺
SESSION_CAP_S = 60.0
LONG_CAP_S = 300.0

PARENT = ("probe_parent", "probe-parent-pass")
CHILD = ("probe_kid", "probe-kid-pass")
TEST_SECRET = "voice-probe-test-secret-not-for-production"

CLIPS = {
    "pause_a": "Today at school, our teacher...",
    "pause_b": "...walked into the wrong classroom!",
    "plain": "I played basketball with my friends today.",
    "barge": "Wait, wait!",
    "ask": "What do you like to do on weekends?",
    "hold_a": "My dog is called Lucky.",
    "hold_b": "He likes to eat my socks!",
    # 学习闭环端到端（--story learning）
    "l1_show": "Hello! On Friday our class has a show. I am the dragon!",
    "l1_fall": "Yesterday I practice my dragon dance, and I fall down on the stage.",
    "l1_laugh": "Everybody laughed. But I was okay!",
    "l1_fix": "Oh! I fell down. Yes.",
    "l1_friend": "My friend Lily is the princess. She is very funny.",
    "l1_bye": "I have to go now. Bye bye!",
    "l2_answer": "The show is on Friday. I am a little nervous.",
    "l2_park": "Yesterday I went to the park with my dad. We played football.",
    "l2_win": "I scored a goal and we won!",
    "l2_dog": "Then a big dog took our ball!",
    "l2_bye": "That was so funny. Bye!",
    "l3_forget": "Please don't mention the show again. I don't want to talk about it.",
    "l3_cats": "I like cats. My cat is called Mimi.",
    "l3_mimi": "Mimi sleeps on my bed every day.",
    "l3_bye": "Okay, bye bye!",
    "n1_name": "Call me Tommy, please.",
    "n2_hi": "Hi! Who are you?",
    "n2_mushroom": "Do you really live in a mushroom?",
    "s_snack": "What is your favorite snack?",
    # 孩子式说完的话：很短、带 um 的犹豫、中式语法（--scenario k_*）
    "k_pizza": "Pizza.",
    "k_yes": "Yes.",
    "k_cat": "My cat.",
    "k_um_cats": "I like... um... cats.",
    "k_um_school": "Um, I go to school, and, um, I play.",
    "k_park": "Yesterday I go park with mother.",
}
# 估计伙伴语速的下限（毫秒/字符）。实测有声部分约 50 ms/字符，取 40 留余量：
# 一行落库文字的字符数乘 40 还超过客户端实际收到的有声时长，就判定多记了没播出的话
MIN_MS_PER_CHAR = 40
TTS_MODEL = "gpt-4o-mini-tts"
TTS_VOICE = "sage"
TTS_STYLE = ("Speak like an 8-year-old child who is learning English: a light, young voice, "
             "a bit slow and careful. Trailing '...' means the sentence is unfinished.")


@dataclass(frozen=True)
class GreetingEnd:
    """等开场白说完。"""


@dataclass(frozen=True)
class BotTalking:
    """等伙伴开口，再过 delay 秒。after_child：等孩子上一句之后的那次开口，而不是开场白。"""
    delay: float
    after_child: bool = False


@dataclass(frozen=True)
class Say:
    clip: str
    interrupt: bool = False  # 这句是用来打断伙伴的


@dataclass(frozen=True)
class Silence:
    seconds: float


@dataclass(frozen=True)
class Reply:
    """等伙伴回复并说完。may_miss：没等到回复就记一笔接着往下走，不结束这一场（教学评测用）。"""

    may_miss: bool = False


@dataclass(frozen=True)
class Think:
    """按下或松开"等我想想"。"""
    state: str  # "start" | "stop"


Step = GreetingEnd | BotTalking | Say | Silence | Reply | Think

SCENARIOS: dict[str, list[Step]] = {
    "pause": [GreetingEnd(), Say("pause_a"), Silence(2.5), Say("pause_b"), Reply()],
    "pause_long": [GreetingEnd(), Say("pause_a"), Silence(3.5), Say("pause_b"), Reply()],
    "plain": [GreetingEnd(), Say("plain"), Reply()],
    "barge": [BotTalking(0.5), Say("barge", interrupt=True), Reply()],
    # 孩子问问题，伙伴回答到 1.5 秒时打断，看伙伴会不会把回答再说一遍
    "barge_mid": [GreetingEnd(), Say("ask"), BotTalking(1.5, after_child=True), Say("barge", interrupt=True),
                  Reply()],
    # 按住"等我想想"，先说一句完整的话，停 5 秒再续句，然后松开
    "hold": [GreetingEnd(), Think("start"), Say("hold_a"), Silence(5.0), Say("hold_b"), Silence(0.3),
             Think("stop"), Reply()],
    # 同上，但说完后再按 4 秒才松开：服务端已判定说完，要靠松开时请模型回复
    "hold_late": [GreetingEnd(), Think("start"), Say("hold_a"), Silence(5.0), Say("hold_b"), Silence(4.0),
                  Think("stop"), Reply()],
    # 伙伴开场白说到 1 秒时按下，3 秒后松开
    "hold_bot": [BotTalking(1.0), Think("start"), Silence(3.0), Think("stop"), Silence(2.0)],
    "greet": [GreetingEnd()],
    # 量一场多轮对话的 token 用量和费用（看 usage_* 时间线）：12 轮，句子长短混合
    "long": [GreetingEnd(), *[step for clip in ("l2_park", "l2_win", "l2_dog", "k_um_cats", "l3_mimi", "k_park",
                                                 "l1_show", "l1_fall", "l1_laugh", "l1_friend", "s_snack", "l2_bye")
                              for step in (Say(clip), Reply())]],
}
# 每句一场会话：没被接话的一句不会和下一句并成一轮
SCENARIOS |= {name: [GreetingEnd(), Say(name), Reply()] for name in CLIPS if name.startswith("k_")}
# 孩子说完后最多等这么久；超过 NO_REPLY_MS 算"要孩子再出声"
REPLY_WAIT_S = 20
NO_REPLY_MS = 12000

STORY_CAP_S = 90.0
# 每场：(名字, 步骤, 开聊前换成哪位伙伴；None 不换)
STORIES: dict[str, list[tuple[str, list[Step], str | None]]] = {
    # 学习闭环三场：新孩子定级闲聊（讲一件没结局的事，带一个过去时错误）→ 两天后（开场问今天，不追问悬念；
    # 孩子自己提起演出，看伙伴接不接得上）→ 要求别再提了
    "learning": [
        ("placement", [GreetingEnd(), Say("l1_show"), Reply(), Say("l1_fall"), Reply(), Say("l1_laugh"), Reply(),
                       Say("l1_fix"), Reply(), Say("l1_friend"), Reply(), Say("l1_bye"), Reply()], None),
        ("next_day", [GreetingEnd(), Say("l2_answer"), Reply(), Say("l2_park"), Reply(), Say("l2_win"), Reply(),
                      Say("l2_dog"), Reply(), Say("l2_bye"), Reply()], None),
        ("forget", [GreetingEnd(), Say("l3_forget"), Reply(), Say("l3_cats"), Reply(), Say("l3_mimi"), Reply(),
                    Say("l3_bye"), Reply()], None),
    ],
    # 称呼与换伙伴：开场问称呼 → 换一位从没聊过的伙伴（该叫 Tommy、知道演出、不装熟）→ 换回来
    # （开场不追问旧悬念，孩子提起演出时能接上）
    "companions": [
        ("name", [GreetingEnd(), Say("n1_name"), Reply(), Say("l1_show"), Reply(), Say("l1_friend"), Reply(),
                  Say("l1_bye"), Reply()], "bengbeng"),
        ("new_friend", [GreetingEnd(), Say("n2_hi"), Reply(), Say("n2_mushroom"), Reply(), Say("l2_bye"), Reply()],
         "sprite"),
        ("back", [GreetingEnd(), Say("l2_answer"), Reply(), Say("l2_bye"), Reply()], "bengbeng"),
    ],
    # 星星与小故事：报称呼、答 5 次以上、说一句长句、问一个问题，三颗星升到 Lv2 →
    # 挪到前天后再聊一场，伙伴该在开场照原文讲 Lv2 的小故事
    "stars": [
        ("three_stars", [GreetingEnd(), Say("n1_name"), Reply(), Say("l2_park"), Reply(), Say("s_snack"), Reply(),
                         Say("l2_win"), Reply(), Say("l2_dog"), Reply(), Say("l2_bye"), Reply()], "bengbeng"),
        ("story", [GreetingEnd(), Say("l2_answer"), Reply(), Say("l2_bye"), Reply()], None),
    ],
}


class Clock:
    def __init__(self):
        self.t0 = time.monotonic()
        self.wall0 = datetime.now(UTC)

    def ms(self) -> float:
        return (time.monotonic() - self.t0) * 1000

    def wall_to_ms(self, wall: datetime) -> float:
        return (wall - self.wall0).total_seconds() * 1000


@dataclass
class AudioLog:
    t: list[float] = field(default_factory=list)  # 帧时刻（ms）
    rms: list[float] = field(default_factory=list)
    label: list[str | None] = field(default_factory=list)

    def add(self, t: float, rms: float, label: str | None = None) -> None:
        self.t.append(t)
        self.rms.append(rms)
        self.label.append(label)

    def onset_after(self, after: float) -> float | None:
        run = 0
        for i, (t, r) in enumerate(zip(self.t, self.rms)):
            if t < after:
                continue
            run = run + 1 if r >= VOICED_RMS else 0
            if run == ONSET_FRAMES:
                return self.t[i - ONSET_FRAMES + 1]
        return None

    def quiet_after(self, after: float, quiet_ms: float) -> float | None:
        """after 之后第一段持续 quiet_ms 无声的起点。"""
        start = None
        for t, r in zip(self.t, self.rms):
            if t < after:
                continue
            if r >= VOICED_RMS:
                start = None
            elif start is None:
                start = t
            elif t - start >= quiet_ms:
                return start
        return None

    def last_voiced(self) -> float | None:
        for t, r in zip(reversed(self.t), reversed(self.rms)):
            if r >= VOICED_RMS:
                return t
        return None

    def longest_gap(self, label: str) -> int:
        """这句片段内部最长的一段无声（毫秒），即孩子句中停顿。"""
        ts = [t for t, r, lb in zip(self.t, self.rms, self.label) if lb == label and r >= VOICED_RMS]
        return round(max((b - a - 20 for a, b in zip(ts, ts[1:])), default=0))

    def voiced_span(self, label: str) -> tuple[float, float] | None:
        ts = [t for t, r, lb in zip(self.t, self.rms, self.label) if lb == label and r >= VOICED_RMS]
        return (ts[0], ts[-1] + 20) if ts else None


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) if samples.size else 0.0


class MicTrack(MediaStreamTrack):
    """按 20ms 绝对时刻表出帧，不累加 sleep，免得时间漂移。有排队的音频就发，没有就发静音。"""

    kind = "audio"

    def __init__(self, clock: Clock, log: AudioLog):
        super().__init__()
        self._clock = clock
        self._log = log
        self._queue: deque[tuple[np.ndarray, str, asyncio.Future]] = deque()
        self._offset = 0
        self._start: float | None = None
        self._pts = 0

    def play(self, samples: np.ndarray, label: str) -> asyncio.Future:
        done = asyncio.get_running_loop().create_future()
        self._queue.append((samples, label, done))
        return done

    async def recv(self) -> av.AudioFrame:
        if self._start is None:
            self._start = time.monotonic()
        else:
            wait = self._start + self._pts / RATE - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
        out = np.zeros(FRAME, dtype=np.int16)
        filled, label = 0, None
        while filled < FRAME and self._queue:
            samples, lb, done = self._queue[0]
            label = label or lb
            take = min(FRAME - filled, len(samples) - self._offset)
            out[filled:filled + take] = samples[self._offset:self._offset + take]
            filled += take
            self._offset += take
            if self._offset >= len(samples):
                self._queue.popleft()
                self._offset = 0
                if not done.done():
                    done.set_result(None)
        self._log.add(self._clock.ms(), rms(out), label)
        frame = av.AudioFrame.from_ndarray(out.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = RATE
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, RATE)
        self._pts += FRAME
        return frame


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16), w.getframerate()


def write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype(np.int16).tobytes())


def trim(samples: np.ndarray, rate: int) -> np.ndarray:
    """裁掉 TTS 首尾的静音，保留 40ms 余量，让停顿时长和「最后一个语音帧」准确。"""
    win = rate // 50
    voiced = [i for i in range(0, len(samples) - win, win) if rms(samples[i:i + win]) >= VOICED_RMS]
    if not voiced:
        return samples
    margin = 2 * win
    return samples[max(0, voiced[0] - margin):min(len(samples), voiced[-1] + win + margin)]


def to_48k(samples: np.ndarray, rate: int) -> np.ndarray:
    n = int(len(samples) * RATE / rate)
    x = np.linspace(0, len(samples) - 1, n)
    return np.interp(x, np.arange(len(samples)), samples).astype(np.int16)


async def ensure_clips(api_key: str | None, audio_dir: Path) -> dict[str, np.ndarray]:
    """孩子说的话用 OpenAI TTS 生成一次，缓存成 24k wav，之后复用。"""
    audio_dir.mkdir(parents=True, exist_ok=True)
    client = None
    clips = {}
    for name, text in CLIPS.items():
        path = audio_dir / f"{name}.wav"
        if not path.exists():
            if not api_key:
                raise SystemExit(f"缺孩子录音 {path.name}，生成要用 .env 里的 OPENAI_API_KEY")
            client = client or AsyncOpenAI(api_key=api_key)
            resp = await client.audio.speech.create(model=TTS_MODEL, voice=TTS_VOICE, input=text,
                                                    instructions=TTS_STYLE, response_format="pcm")
            pcm = np.frombuffer(resp.content, dtype=np.int16)
            write_wav(path, trim(pcm, 24000), 24000)
            print(f"已生成孩子语音 {path.name}")
        samples, rate = read_wav(path)
        clips[name] = to_48k(samples, rate)
    return clips


def start_server(port: int, data_dir: Path, log_path: Path, eagerness: str | None = None) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "VOCAKIN_OPENAI_VAD_EAGERNESS")}
    env.update(VOCAKIN_SECRET_KEY=TEST_SECRET, VOCAKIN_ADMIN_USERNAME=PARENT[0],
               VOCAKIN_ADMIN_PASSWORD=PARENT[1], VOCAKIN_DATA_DIR=str(data_dir), PYTHONIOENCODING="utf-8")
    if eagerness:
        env["VOCAKIN_OPENAI_VAD_EAGERNESS"] = eagerness
    data_dir.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    return subprocess.Popen([sys.executable, "-m", "vocakin", "--port", str(port)], cwd=SERVER_DIR,
                            env=env, stdout=log, stderr=subprocess.STDOUT)


async def wait_ready(base: str, proc: subprocess.Popen | None) -> None:
    async with httpx.AsyncClient(base_url=base) as c:
        for _ in range(120):
            if proc and proc.poll() is not None:
                raise RuntimeError("服务端启动失败，看服务端日志")
            try:
                await c.get("/api/me")
                return
            except httpx.TransportError:
                await asyncio.sleep(0.5)
    raise RuntimeError("服务端 60 秒内没有就绪")


def ok(resp: httpx.Response) -> dict:
    if resp.status_code >= 400:
        # 422 会回显提交的字段，写 key 那次失败时会把 key 打到终端，所以不带正文
        detail = "" if resp.status_code == 422 else f": {resp.text}"
        raise RuntimeError(f"{resp.request.method} {resp.request.url.path} 失败 {resp.status_code}{detail}")
    return resp.json()


async def prepare_child(base: str, api_key: str, provider: str, turn_mode: str, persona: str) -> tuple[httpx.AsyncClient, int]:
    """家长建好孩子并写入 key，返回已登录的孩子客户端和孩子 id。可重复运行。"""
    async with httpx.AsyncClient(base_url=base) as parent:
        ok(await parent.post("/api/login", json={"username": PARENT[0], "password": PARENT[1]}))
        resp = await parent.post("/api/children", json={
            "nickname": "Probe", "grade": "3", "username": CHILD[0], "password": CHILD[1],
            "daily_minutes_limit": 240, "turn_mode": turn_mode, "quiet_on": False})
        if resp.status_code == 409:
            child = next(c for c in ok(await parent.get("/api/children")) if c["username"] == CHILD[0])
        else:
            child = ok(resp)
        ok(await parent.patch(f"/api/children/{child['id']}",
                              json={"turn_mode": turn_mode, "daily_minutes_limit": 240, "quiet_on": False}))
        if provider in ("doubao", "seed"):  # 豆包两条线路用服务器的 key，只切线路
            ok(await parent.patch(f"/api/children/{child['id']}", json={"provider": provider}))
        else:
            ok(await parent.put(f"/api/children/{child['id']}/key", json={"provider": provider, "api_key": api_key}))
    kid = httpx.AsyncClient(base_url=base, timeout=30)
    ok(await kid.post("/api/login", json={"username": CHILD[0], "password": CHILD[1]}))
    ok(await kid.post("/api/me/persona", json={"persona_id": persona, "persona_name": persona.title()}))
    return kid, child["id"]


@dataclass
class Run:
    clock: Clock
    sent: AudioLog = field(default_factory=AudioLog)
    recv: AudioLog = field(default_factory=AudioLog)
    events: list[dict] = field(default_factory=list)  # RTVI 消息，带 t
    marks: dict[str, float] = field(default_factory=dict)
    bot_pcm: list[np.ndarray] = field(default_factory=list)

    def rtvi_times(self, kind: str, after: float = 0) -> list[float]:
        return [e["t"] for e in self.events if e.get("type") == kind and e["t"] >= after]


def metric_values(run: Run, kind: str, after: float) -> list[float]:
    """服务端 RTVI metrics 里某类指标（秒）。实时模型的 ttfb 从服务端 speech_stopped 量到第一段音频。"""
    return [d["value"] for e in run.events if e.get("type") == "metrics" and e["t"] >= after
            for d in (e["data"] or {}).get(kind, []) if d.get("value")]


def rtvi(type_: str, data: dict | None = None) -> str:
    return json.dumps({"label": "rtvi-ai", "type": type_, "id": uuid.uuid4().hex[:8], "data": data or {}})


async def wait_until(pred, timeout: float, step: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = pred()
        if value is not None and value is not False:
            return value
        await asyncio.sleep(step)
    return None


async def wait_bot_done(run: Run, onset: float, cap: float) -> float | None:
    """伙伴从 onset 开口后说完：收到 bot-stopped-speaking 且已有 1.2s 无声。"""
    def done():
        stopped = run.rtvi_times("bot-stopped-speaking", onset)
        quiet = run.recv.quiet_after(onset, 1200)
        return quiet if stopped and quiet is not None else None
    return await wait_until(done, cap)


async def run_scenario(run: Run, mic: MicTrack, dc, clips: dict[str, np.ndarray], steps: list[Step],
                       push_to_talk: bool) -> None:
    says = [i for i, s in enumerate(steps) if isinstance(s, Say)]
    for i, step in enumerate(steps):
        match step:
            case GreetingEnd():
                onset = await wait_until(lambda: run.recv.onset_after(0), 20)
                if onset is None:
                    run.marks["error"] = "20 秒内没听到开场白"
                    return
                run.marks["greeting_onset"] = onset
                end = await wait_bot_done(run, onset, 30)
                run.marks["greeting_end"] = end if end is not None else run.clock.ms()
            case BotTalking(delay, after_child):
                after = (run.sent.last_voiced() or 0) + 20 if after_child else 0
                onset = await wait_until(lambda: run.recv.onset_after(after), 20)
                if onset is None:
                    run.marks["error"] = "20 秒内没听到伙伴开口"
                    return
                run.marks["bot_talking_onset" if after_child else "greeting_onset"] = onset
                await asyncio.sleep(delay)
            case Think(state):
                dc.send(rtvi("client-message", {"t": "think", "d": {"state": state}}))
                run.marks[f"think_{state}"] = run.clock.ms()
            case Say(clip):
                if push_to_talk and i == says[0]:
                    dc.send(rtvi("client-message", {"t": "push_to_talk", "d": {"state": "start"}}))
                    run.marks["ptt_start"] = run.clock.ms()
                    await mic.play(np.zeros(RATE * 3 // 10, dtype=np.int16), "ptt_lead")
                await mic.play(clips[clip], clip)
                if push_to_talk and i == says[-1]:
                    await mic.play(np.zeros(RATE * 3 // 10, dtype=np.int16), "ptt_tail")
                    dc.send(rtvi("client-message", {"t": "push_to_talk", "d": {"state": "stop"}}))
                    run.marks["ptt_stop"] = run.clock.ms()
            case Silence(seconds):
                await mic.play(np.zeros(int(RATE * seconds), dtype=np.int16), "silence")
            case Reply(may_miss=may_miss):
                child_end = run.sent.last_voiced() or run.clock.ms()
                onset = await wait_until(lambda: run.recv.onset_after(child_end + 20), REPLY_WAIT_S)
                if onset is None and may_miss:
                    run.marks["missed_replies"] = run.marks.get("missed_replies", 0) + 1
                    continue
                if onset is None:
                    run.marks["error"] = f"孩子说完 {REPLY_WAIT_S} 秒内伙伴没有回复"
                    return
                await wait_bot_done(run, onset, 30)


async def one_session(kid: httpx.AsyncClient, clips, steps, push_to_talk: bool, clock: Clock,
                      cap: float = SESSION_CAP_S) -> Run:
    run = Run(clock=clock)
    ok(await kid.get("/api/session/preflight"))
    run.marks["preflight_done"] = clock.ms()
    pc = RTCPeerConnection()
    mic = MicTrack(clock, run.sent)
    pc.addTrack(mic)
    dc = pc.createDataChannel("chat")
    dc_open = asyncio.Event()
    drains: list[asyncio.Task] = []

    @dc.on("open")
    def _open():
        dc.send(rtvi("client-ready", {"version": "2.4.0", "about": {"library": "voice_probe"}}))
        dc_open.set()

    @dc.on("message")
    def _message(raw):
        if not isinstance(raw, str):
            return
        msg = json.loads(raw)
        if msg.get("label") == "rtvi-ai":
            run.events.append({"t": clock.ms(), "type": msg.get("type"), "data": msg.get("data")})

    @pc.on("track")
    def _track(track):
        if track.kind == "audio":
            drains.append(asyncio.create_task(drain(track, run)))

    await pc.setLocalDescription(await pc.createOffer())
    run.marks["offer_sent"] = clock.ms()
    answer = ok(await kid.post("/api/offer", json={
        "sdp": pc.localDescription.sdp, "type": pc.localDescription.type, "pc_id": None, "restart_pc": False}))
    await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
    run.marks["offer_answered"] = clock.ms()
    try:
        await asyncio.wait_for(dc_open.wait(), 10)
        budget = cap - clock.ms() / 1000 - 3
        await asyncio.wait_for(run_scenario(run, mic, dc, clips, steps, push_to_talk), budget)
        await asyncio.sleep(1.0)
    except TimeoutError:
        run.marks["error"] = run.marks.get("error") or f"会话超时（{cap:.0f} 秒上限）"
    finally:
        run.marks["closed"] = clock.ms()
        if dc.readyState == "open":
            dc.send(rtvi("disconnect-bot"))
            await asyncio.sleep(0.3)
        await pc.close()
        for t in drains:
            t.cancel()
    return run


class WsChannel:
    """给 run_scenario 用的"数据通道"：RTVI 文本消息包成 protobuf MessageFrame 发出。"""

    def __init__(self, ws):
        self._ws = ws
        self.readyState = "open"

    def send(self, text: str) -> None:
        if self.readyState == "open":
            asyncio.ensure_future(self._ws.send(ws_message(text)))


def ws_message(text: str) -> bytes:
    return frames_pb2.Frame(message=frames_pb2.MessageFrame(data=text)).SerializeToString()


async def pump_mic(mic: MicTrack, ws) -> None:
    """沿用 MicTrack 的 20ms 绝对时刻表，48k 降到 16k 后按 protobuf 音频帧发出。"""
    while True:
        frame = await mic.recv()
        pcm = frame.to_ndarray().reshape(-1, 3).mean(axis=1).astype(np.int16)
        await ws.send(frames_pb2.Frame(audio=frames_pb2.AudioRawFrame(
            audio=pcm.tobytes(), sample_rate=WS_IN_RATE, num_channels=1)).SerializeToString())


async def receive_ws(ws, run: Run) -> None:
    """服务端按实时节奏推送音频，到达时刻就当作播放时刻；不经过浏览器的播放缓冲。"""
    async for raw in ws:
        if not isinstance(raw, bytes):
            continue
        frame = frames_pb2.Frame.FromString(raw)
        kind = frame.WhichOneof("frame")
        if kind == "audio":
            arr = np.frombuffer(frame.audio.audio, dtype=np.int16)
            if frame.audio.sample_rate != RATE:
                arr = to_48k(arr, frame.audio.sample_rate)
            run.recv.add(run.clock.ms(), rms(arr))
            run.bot_pcm.append(arr)
        elif kind == "message":
            msg = json.loads(frame.message.data)
            if msg.get("label") == "rtvi-ai":
                run.events.append({"t": run.clock.ms(), "type": msg.get("type"), "data": msg.get("data")})


async def tick_silence(run: Run) -> None:
    """WebSocket 只在伙伴出声时推音频，浏览器那段时间播放的是静音。补上静音帧，停顿和打断的判定才与 WebRTC 一致。"""
    while True:
        await asyncio.sleep(FRAME / RATE)
        now = run.clock.ms()
        if not run.recv.t or now - run.recv.t[-1] >= 40:
            run.recv.add(now, 0.0)


async def one_session_ws(kid: httpx.AsyncClient, base: str, clips, steps, push_to_talk: bool, clock: Clock) -> Run:
    run = Run(clock=clock)
    ok(await kid.get("/api/session/preflight"))
    run.marks["preflight_done"] = clock.ms()
    url = base.replace("http", "ws", 1) + "/api/ws"
    headers = {"Cookie": f"vocakin_session={kid.cookies.get('vocakin_session')}", "Origin": base}
    mic = MicTrack(clock, run.sent)
    run.marks["offer_sent"] = clock.ms()
    async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
        # 与 WebRTC 对齐：连接建立即算"应答"，开场白延迟从这里量
        run.marks["offer_answered"] = clock.ms()
        channel = WsChannel(ws)
        channel.send(rtvi("client-ready", {"version": "2.4.0", "about": {"library": "voice_probe"}}))
        tasks = [asyncio.create_task(pump_mic(mic, ws)), asyncio.create_task(receive_ws(ws, run)),
                 asyncio.create_task(tick_silence(run))]
        try:
            budget = SESSION_CAP_S - clock.ms() / 1000 - 3
            await asyncio.wait_for(run_scenario(run, mic, channel, clips, steps, push_to_talk), budget)
            await asyncio.sleep(1.0)
        except TimeoutError:
            run.marks["error"] = run.marks.get("error") or "会话超时（60 秒上限）"
        finally:
            run.marks["closed"] = clock.ms()
            channel.send(rtvi("disconnect-bot"))
            await asyncio.sleep(0.3)
            channel.readyState = "closed"
            for t in tasks:
                t.cancel()
    return run


class RssSampler:
    """服务端进程树常驻内存之和（Windows 上是工作集；venv 的 python.exe 只是启动器，真正的解释器是它的子进程），
    会话期间每 0.25 秒采一次取峰值。"""

    def __init__(self, pid: int):
        self._proc = psutil.Process(pid)
        self.peak = 0.0
        self._task: asyncio.Task | None = None

    def now_mb(self) -> float:
        procs = [self._proc, *self._proc.children(recursive=True)]
        return round(sum(p.memory_info().rss for p in procs) / 2**20, 1)

    async def _loop(self) -> None:
        while True:
            self.peak = max(self.peak, self.now_mb())
            await asyncio.sleep(0.25)

    def start(self) -> None:
        self.peak = self.now_mb()
        self._task = asyncio.create_task(self._loop())

    def stop(self) -> float:
        if self._task:
            self._task.cancel()
        return self.peak


async def drain(track, run: Run) -> None:
    try:
        while True:
            frame = await track.recv()
            arr = frame.to_ndarray().reshape(-1, len(frame.layout.channels)).mean(axis=1).astype(np.int16)
            if frame.sample_rate != RATE:
                arr = to_48k(arr, frame.sample_rate)
            run.recv.add(run.clock.ms(), rms(arr))
            run.bot_pcm.append(arr)
    except MediaStreamError:
        pass


def db_session_after(db_path: Path, child_id: int, after_id: int) -> tuple[dict | None, list[dict]]:
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        s = con.execute("SELECT * FROM sessions WHERE child_id=? AND id>? ORDER BY id DESC LIMIT 1",
                        (child_id, after_id)).fetchone()
        if not s:
            return None, []
        lines = con.execute("SELECT speaker, text, at FROM transcript_lines WHERE session_id=? ORDER BY id",
                            (s["id"],)).fetchall()
        return dict(s), [dict(r) for r in lines]
    finally:
        con.close()


def last_session_id(db_path: Path, child_id: int) -> int:
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT MAX(id) FROM sessions WHERE child_id=?", (child_id,)).fetchone()
        return row[0] or 0
    finally:
        con.close()


async def wait_db(db_path: Path, child_id: int, after_id: int) -> tuple[dict | None, list[dict]]:
    session, lines = None, []
    for _ in range(40):
        session, lines = db_session_after(db_path, child_id, after_id)
        if session and session["ended_at"]:
            break
        await asyncio.sleep(0.25)
    return session, lines


def sentences(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()])


def intended_responses(rtvi_events: list[dict]) -> list[dict]:
    """模型每次回复想说的全文：bot-llm-text 按 bot-llm-started/stopped 分组。

    这些文字在模型生成时就发出，不受打断和对齐影响，所以修复前后的句数、重说判定可比。
    """
    out, cur = [], None
    for e in rtvi_events:
        kind = e["type"]
        if kind == "bot-llm-text":
            if cur is None:
                cur = {"t": e["t"], "parts": []}
            cur["parts"].append((e["data"] or {}).get("text", ""))
        elif kind == "bot-llm-started" and cur is None:
            cur = {"t": e["t"], "parts": []}
        elif kind == "bot-llm-stopped" and cur is not None:
            text = "".join(cur["parts"]).strip()
            if text:
                out.append({"t": round(cur["t"]), "text": text, "sentences": sentences(text)})
            cur = None
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower().replace("’", "'"))


def is_repeat(before: str, after: str) -> bool:
    """被打断后又把刚才的话说一遍：开头两个词相同（如再打一次招呼），或词集合重合度不低于一半。"""
    a, b = _words(before), _words(after)
    if not a or not b:
        return False
    return a[:2] == b[:2] or len(set(a) & set(b)) / len(set(a) | set(b)) >= 0.5


def voiced_ms(recv: list[list[float]], start: float, end: float) -> int:
    return 20 * sum(1 for t, v in recv if start < t <= end and v >= VOICED_RMS)


def quality(ev: dict, db_lines: list[dict]) -> dict:
    """伙伴说话质量与落库一致性。ev 是 events.json 的内容，db_lines 带 t_ms。新旧数据共用。"""
    rtvi_events, recv, marks = ev["rtvi"], ev.get("recv"), ev["marks"]
    responses = intended_responses(rtvi_events)
    q: dict = {"responses": responses, "reply_sentences": [r["sentences"] for r in responses[1:]]}

    # 打断后的下一次回复是不是在重说被打断的那句
    barge = [t for t, v, lb in ev.get("sent", []) if lb == "barge" and v >= VOICED_RMS]
    if not barge and "sent" not in ev:
        # 早期数据没记录孩子音频，用服务端听出孩子开口的时刻代替
        barge = [e["t"] for e in rtvi_events if e["type"] == "user-started-speaking"]
    if barge:
        cut = barge[0]
        before = [r for r in responses if r["t"] < cut]
        after = [r for r in responses if r["t"] > cut]
        if before and after:
            q["repeat_after_barge"] = is_repeat(before[-1]["text"], after[0]["text"])

    if recv is None:
        return q
    # 每行伙伴落库文字，对照它之前客户端实际收到的有声音频
    lines, prev = [], 0.0
    for ln in db_lines:
        if ln["speaker"] != "companion":
            continue
        heard = voiced_ms(recv, prev, ln["t_ms"] + 300)
        lines.append({"text": ln["text"], "voiced_ms": heard,
                      "over_recorded": len(ln["text"]) * MIN_MS_PER_CHAR > heard})
        prev = ln["t_ms"] + 300
    q["companion_lines"] = lines
    q["over_recorded_lines"] = sum(1 for ln in lines if ln["over_recorded"])

    if "think_start" in marks:
        start, stop = marks["think_start"], marks.get("think_stop", marks["closed"])
        stopped = AudioLog(t=[t for t, _ in recv], rms=[v for _, v in recv]).quiet_after(start, 800)
        q["hold"] = {
            "hold_ms": round(stop - start),
            "bot_voiced_ms": voiced_ms(recv, start, stop),
            "bot_audio_stop_after_press_ms": None if stopped is None else round(stopped - start),
            "bot_llm_started": any(e["type"] == "bot-llm-started" and start <= e["t"] <= stop
                                   for e in rtvi_events),
            "server_turn_end_in_hold": any(e["type"] == "user-stopped-speaking" and start <= e["t"] <= stop
                                           for e in rtvi_events),
            "replies_after_release": sum(1 for r in responses if r["t"] > stop),
        }
    return q


def analyze(run: Run, steps: list[Step], db_session, db_lines) -> dict:
    r = lambda v: None if v is None else round(v)  # noqa: E731
    m: dict = {"error": run.marks.get("error")}
    say_clips = [s.clip for s in steps if isinstance(s, Say)]
    spans = {c: run.sent.voiced_span(c) for c in say_clips}

    if m["error"] is None and "greeting_onset" in run.marks:
        m["greeting_onset_ms"] = r(run.marks["greeting_onset"] - run.marks["offer_answered"])

    # 抢话：隔着一段静音的两句之间，伙伴是否开口
    pauses = [(x.clip, z.clip) for x, y, z in zip(steps, steps[1:], steps[2:])
              if isinstance(x, Say) and isinstance(y, Silence) and isinstance(z, Say)]
    for a, b in pauses:
        if not (spans[a] and spans[b]):
            continue
        a_end, (b_start, b_end) = spans[a][1], spans[b]
        audio_onset = run.recv.onset_after(a_end)
        rtvi_onsets = run.rtvi_times("bot-started-speaking", a_end)
        rtvi_onset = rtvi_onsets[0] if rtvi_onsets else None

        def where(t):
            if t is None or t >= b_end + 300:
                return "续句之后"
            return "停顿中" if t < b_start else "续句时"
        user_turns = [e for e in run.events if e["type"] == "user-transcription"
                      and (e["data"] or {}).get("final") and e["t"] >= spans[a][0]]
        # 没出声也可能差点抢话：服务端在停顿里判定孩子说完并开始生成，被续句及时取消。
        # 判定比孩子音频晚约 1 秒到达，常落在续句开头，所以截到续句结束而不是续句开始
        turn_ends = [t for t in run.rtvi_times("user-stopped-speaking", a_end) if t < b_end]
        llm_starts = run.rtvi_times("bot-llm-started", a_end)
        m["pause"] = {
            "pause_ms": r(b_start - a_end),
            "bot_audio_onset_from_pause_ms": r(audio_onset - a_end) if audio_onset else None,
            "bot_audio_onset_where": where(audio_onset),
            "rtvi_bot_started_from_pause_ms": r(rtvi_onset - a_end) if rtvi_onset else None,
            "rtvi_bot_started_where": where(rtvi_onset),
            "user_transcription_finals": len(user_turns),
            "server_turn_end_from_pause_ms": r(turn_ends[0] - a_end) if turn_ends else None,
            "bot_llm_started_from_pause_ms": r(llm_starts[0] - a_end) if llm_starts else None,
            "bot_llm_started_where": where(llm_starts[0] if llm_starts else None),
        }
        m["barge_in"] = where(audio_onset) != "续句之后" or where(rtvi_onset) != "续句之后"

    # 延迟：孩子最后一个语音帧结束 → 伙伴音频第一帧有声
    last = say_clips[-1] if say_clips else None
    if last and spans[last]:
        child_start, child_end = spans[last]
        onset = run.recv.onset_after(child_end)
        started = run.rtvi_times("bot-started-speaking", child_end)
        # 断句时刻：伙伴开口前最后一次 user-stopped-speaking（句内停顿也可能先触发一次）
        horizon = onset if onset else run.marks["closed"]
        user_stopped = [t for t in run.rtvi_times("user-stopped-speaking", child_start) if t <= horizon]
        llm_started = run.rtvi_times("bot-llm-started", child_start)
        early = run.recv.onset_after(child_start)
        m["latency_ms"] = r(onset - child_end) if onset else None
        m["latency_rtvi_ms"] = r(started[0] - child_end) if started else None
        m["server_user_stopped_ms"] = r(user_stopped[-1] - child_end) if user_stopped else None
        m["turn"] = {
            "clip_ms": r(child_end - child_start),
            "inner_gap_ms": run.sent.longest_gap(last),
            "server_heard": bool(run.rtvi_times("user-started-speaking",
                                                (spans[say_clips[0]] or spans[last])[0] - 500)),
            "turn_ends": len(user_stopped),
            "llm_started_ms": r(llm_started[0] - child_end) if llm_started else None,
            # 孩子还没说完伙伴就开始生成或出声：句内停顿被当成说完
            "cut_in": bool((llm_started and llm_started[0] < child_end)
                           or (early is not None and early < child_end)),
            "no_reply": onset is None or onset - child_end > NO_REPLY_MS,
            "server_ttfb_ms": [r(v * 1000) for v in metric_values(run, "ttfb", child_start)],
        }
        if "ptt_stop" in run.marks:
            m["ptt_stop_after_voice_ms"] = r(run.marks["ptt_stop"] - child_end)

    # 打断：开口说 Wait wait 后伙伴音频多久停
    for s in steps:
        if isinstance(s, Say) and s.interrupt and spans[s.clip]:
            w_start, w_end = spans[s.clip]
            talking_before = any(t >= w_start - 300 and t < w_start and rr >= VOICED_RMS
                                 for t, rr in zip(run.recv.t, run.recv.rms))
            # 800ms：伙伴句间停顿常有 300 到 600ms，短了会把句间停顿当成被打断停下
            stop = run.recv.quiet_after(w_start, 800)
            stopped_rtvi = run.rtvi_times("bot-stopped-speaking", w_start)
            interrupted = run.rtvi_times("user-started-speaking", w_start)
            # 服务端还没听出孩子开口就已无声，说明伙伴恰好停在句间，量到的不是打断
            stop_valid = bool(stop and interrupted and stop >= interrupted[0] - 100)
            m["interrupt"] = {
                "bot_talking_when_child_spoke": talking_before,
                "rtvi_user_started_from_child_start_ms": r(interrupted[0] - w_start) if interrupted else None,
                "rtvi_bot_stopped_from_child_start_ms": r(stopped_rtvi[0] - w_start) if stopped_rtvi else None,
                "bot_audio_stop_valid": stop_valid,
                "bot_audio_stop_from_child_start_ms": r(stop - w_start) if stop else None,
            }
    if "greeting_end" in run.marks:
        m["greeting_spoken_ms"] = r(run.marks["greeting_end"] - run.marks["greeting_onset"])

    m["rtvi_user_transcripts"] = [e["data"].get("text") for e in run.events
                                  if e["type"] == "user-transcription" and (e["data"] or {}).get("final")]
    m["session_errors"] = [e["data"] for e in run.events if e["type"] in ("error", "server-message")]
    m["db_session"] = db_session and {k: db_session[k] for k in ("id", "ended_at", "child_speaking_ms")}
    m["db_lines"] = [{"speaker": ln["speaker"], "text": ln["text"],
                      "t_ms": r(run.clock.wall_to_ms(datetime.fromisoformat(ln["at"])))} for ln in db_lines]
    m["db_child_lines"] = sum(1 for ln in db_lines if ln["speaker"] == "child")
    m["companion_turns"] = [{"text": ln["text"]} for ln in db_lines if ln["speaker"] == "companion"]
    return m


def summary_line(name: str, mode: str, m: dict) -> str:
    parts = [f"[{name}/{mode}]"]
    if m.get("error"):
        parts.append(f"出错：{m['error']}")
    if "pause" in m:
        p = m["pause"]
        parts.append(f"停顿{p['pause_ms']}ms {'抢话' if m['barge_in'] else '未抢话'}"
                     f"（音频：{p['bot_audio_onset_where']}，bot-started：{p['rtvi_bot_started_where']}，"
                     f"孩子转写段数 {p['user_transcription_finals']}，"
                     f"续句说完前服务端判定说完 {'是' if p['server_turn_end_from_pause_ms'] is not None else '否'}，"
                     f"开始生成回复：{p['bot_llm_started_where']}）")
    if "latency_ms" in m:
        parts.append(f"延迟 {m['latency_ms']}ms（bot-started {m['latency_rtvi_ms']}ms）")
    if "turn" in m:
        tn = m["turn"]
        parts.append(f"断句 {m['server_user_stopped_ms']}ms 开始生成 {tn['llm_started_ms']}ms "
                     f"服务端 ttfb {tn['server_ttfb_ms']} 句中停顿 {tn['inner_gap_ms']}ms"
                     f"{' 句中抢话' if tn['cut_in'] else ''}{' 无回应' if tn['no_reply'] else ''}"
                     f"{'' if tn['server_heard'] else ' 服务端没听到开口'}")
    if "interrupt" in m:
        it = m["interrupt"]
        if not it["bot_talking_when_child_spoke"]:
            parts.append("打断无效：孩子开口时伙伴并未在说话")
        else:
            audio = (f"{it['bot_audio_stop_from_child_start_ms']}ms" if it["bot_audio_stop_valid"]
                     else "无效（停在句间）")
            parts.append(f"打断：服务端 {it['rtvi_user_started_from_child_start_ms']}ms 听出孩子开口，"
                         f"{it['rtvi_bot_stopped_from_child_start_ms']}ms 停止发声，客户端音频停止 {audio}")
    q = m["quality"]
    if q["reply_sentences"]:
        parts.append(f"回复句数 {q['reply_sentences']}")
    if "repeat_after_barge" in q:
        parts.append("打断后重说" if q["repeat_after_barge"] else "打断后没有重说")
    if "hold" in q:
        h = q["hold"]
        parts.append(f"按住 {h['hold_ms']}ms 内伙伴{'出声 ' + str(h['bot_voiced_ms']) + 'ms' if h['bot_voiced_ms'] else '没出声'}"
                     f"{'，开始过生成' if h['bot_llm_started'] else ''}，按下后 {h['bot_audio_stop_after_press_ms']}ms 无声，"
                     f"按住期间服务端判定说完 {'是' if h['server_turn_end_in_hold'] else '否'}，"
                     f"松开后回复 {h['replies_after_release']} 次")
    parts.append(f"落库 孩子{m['db_child_lines']}行/伙伴{len(m['companion_turns'])}行，多记 {q['over_recorded_lines']} 行")
    return " ".join(parts)


def read_key(env_file: Path) -> str:
    key = dotenv_values(env_file).get("OPENAI_API_KEY")
    if not key:
        raise SystemExit(f"{env_file} 里没有 OPENAI_API_KEY")
    print("OPENAI_API_KEY 已读取")
    return key


# 豆包孩子档案里写的占位 key：会话用服务端 .env 里的两个 key，不读档案
DOUBAO_PLACEHOLDER_KEY = "doubao-uses-server-env"


def secrets_in(env_file: Path) -> list[str]:
    """产物里不能出现的 key：OpenAI 和豆包的都查。"""
    env = dotenv_values(env_file)
    names = ("OPENAI_API_KEY", "VOLCENGINE_SPEECH_API_KEY", "VOLCENGINE_ARK_API_KEY")
    return [env[n] for n in names if env.get(n)]


def scrub(paths: list[Path], keys: list[str]) -> None:
    """确认 key 没写进任何产物；万一服务端日志里有，就地替换掉。"""
    for p in paths:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        if any(k in text for k in keys):
            for k in keys:
                text = text.replace(k, "<redacted>")
            p.write_text(text, encoding="utf-8")
            print(f"警告：{p.name} 里出现了 key，已替换")
    print("产物 key 检查完成")


def reanalyze(runs_dir: Path) -> None:
    """用现有的 events.json 和 metrics.json 重算质量指标，不联网。用来给旧数据补新指标做前后对比。"""
    for run_dir in sorted(d for d in runs_dir.iterdir() if (d / "events.json").exists()):
        ev = json.loads((run_dir / "events.json").read_text(encoding="utf-8"))
        m = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
        q = quality(ev, m["db_lines"])
        lines = q.get("companion_lines")
        print(json.dumps({"run": run_dir.name, "scenario": m["scenario"], "reply_sentences": q["reply_sentences"],
                          "repeat_after_barge": q.get("repeat_after_barge"), "hold": q.get("hold"),
                          "companion_lines": None if lines is None else len(lines),
                          "over_recorded": None if lines is None else [ln for ln in lines if ln["over_recorded"]]},
                         ensure_ascii=False))


# 学习闭环端到端


def db_query(db_path: Path, sql: str, params=()) -> list[dict]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def shift_session(db_path: Path, session_id: int, delta: timedelta) -> None:
    """把一次会话整体挪到别的时间，模拟"第二天"：会话两个时间、转写时间、分析日期和报告里的日期一起移。"""
    from vocakin.config import CHILD_TIMEZONE

    con = sqlite3.connect(db_path)
    try:
        move = lambda v: None if v is None else (datetime.fromisoformat(v) + delta).isoformat()  # noqa: E731
        start, end = con.execute("SELECT started_at, ended_at FROM sessions WHERE id=?", (session_id,)).fetchone()
        con.execute("UPDATE sessions SET started_at=?, ended_at=? WHERE id=?", (move(start), move(end), session_id))
        for line_id, at in con.execute("SELECT id, at FROM transcript_lines WHERE session_id=?", (session_id,)).fetchall():
            con.execute("UPDATE transcript_lines SET at=? WHERE id=?", (move(at), line_id))
        day = datetime.fromisoformat(move(start)).astimezone(CHILD_TIMEZONE).date().isoformat()
        con.execute("UPDATE daily_stars SET day=? WHERE session_id=?", (day, session_id))
        row = con.execute("SELECT report FROM session_analysis WHERE session_id=?", (session_id,)).fetchone()
        if row and row[0]:
            report = json.loads(row[0])
            report["day"] = day
            con.execute("UPDATE session_analysis SET report=?, day=? WHERE session_id=?",
                        (json.dumps(report, ensure_ascii=False), day, session_id))
        con.commit()
    finally:
        con.close()


async def wait_settled(kid: httpx.AsyncClient, db_path: Path, child_id: int, timeout: float = 180) -> dict:
    """等分析出结果、发件箱清空（记忆都写进了 mem0）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = ok(await kid.get("/api/me/settlement"))
        pending_ops = db_query(db_path, "SELECT COUNT(*) AS n FROM pending_memory_ops WHERE child_id=?", (child_id,))
        if view["analysis"] != "pending" and pending_ops[0]["n"] == 0:
            return view
        await asyncio.sleep(2)
    raise RuntimeError("分析 180 秒内没有结清")


def memories(data_dir: Path, child_id: int, key: str) -> list[dict]:
    """服务端停着的时候才能读：本地 Qdrant 同一目录只能有一个进程打开。"""
    from vocakin.learning.memory import MemoryBank

    bank = MemoryBank(data_dir)
    try:
        return [{"id": r.id[:8], "kind": r.kind, "text": r.text} for r in bank._list_sync(child_id, key)]
    finally:
        bank.close()


def report_of(db_path: Path, session_id: int) -> dict:
    rows = db_query(db_path, "SELECT status, attempts, last_error, report FROM session_analysis WHERE session_id=?",
                    (session_id,))
    if not rows or not rows[0]["report"]:
        return {"status": rows[0]["status"] if rows else None}
    r = json.loads(rows[0]["report"])
    return {k: r[k] for k in ("day", "status", "goal", "goal_outcome", "evidence", "review_checks", "new_reviews",
                              "dropped_reviews", "fun_card", "highlight", "hook", "placement", "metrics")}


async def run_story(args, key: str, clips) -> None:
    work: Path = args.work_dir.resolve()
    data_dir = work / "data"
    db_path = data_dir / "vocakin.db"
    base = f"http://127.0.0.1:{args.port}"
    evidence: dict = {"sessions": []}
    out = work / "story.json"

    def show(title: str, value) -> None:
        print(f"== {title}")
        print(json.dumps(value, ensure_ascii=False, indent=1, default=str))

    proc = start_server(args.port, data_dir, work / "server.log")
    try:
        await wait_ready(base, proc)
        kid, child_id = await prepare_child(base, key, "openai", "natural", args.persona)
        for index, (name, steps, persona) in enumerate(STORIES[args.story]):
            if persona:
                ok(await kid.post("/api/me/persona", json={"persona_id": persona}))
            before = last_session_id(db_path, child_id)
            clock = Clock()
            run = await one_session(kid, clips, steps, False, clock, cap=STORY_CAP_S)
            session, lines = await wait_db(db_path, child_id, before)
            m = analyze(run, steps, session, lines)
            ev = {"marks": run.marks, "rtvi": run.events,
                  "recv": [[round(t), round(v)] for t, v in zip(run.recv.t, run.recv.rms)]}
            q = quality(ev, m["db_lines"])
            settled = await wait_settled(kid, db_path, child_id)
            me = ok(await kid.get("/api/me"))["child"]
            my_stars = ok(await kid.get("/api/me/stars"))
            proc.terminate()
            proc.wait(15)
            proc = None
            item = {
                "scene": name, "session_id": session["id"], "seconds": round(run.marks["closed"] / 1000, 1),
                "error": run.marks.get("error"),
                "goal": json.loads(session["goal"]) if session["goal"] else None,
                "transcript": [f"{ln['speaker']}: {ln['text']}" for ln in lines],
                "max_reply_sentences": max(q["reply_sentences"], default=0),
                "settlement": settled, "level": [me["level"], me["level_source"]],
                "story_level": session.get("story_level"),
                "opening_line": next((ln["text"] for ln in lines if ln["speaker"] == "companion"), None),
                "friends": [{k: f[k] for k in ("persona_id", "level", "points")} | {"stories": len(f["stories"])}
                            for f in my_stars["friends"]],
                "persona": me["persona_id"], "call_name": me["call_name"],
                "report": report_of(db_path, session["id"]),
                "memories_after": memories(data_dir, child_id, key),
            }
            evidence["sessions"].append(item)
            show(f"第 {index + 1} 场 {name}", item)
            if index == 0:
                # 第 1 场挪到前天：第 2、3 场在今天，复测项到期
                shift_session(db_path, session["id"], -timedelta(days=2))
            elif index == 1:
                # 第 2 场挪到 30 分钟前，第 3 场不走"接着聊"
                shift_session(db_path, session["id"], -timedelta(minutes=30))
            proc = start_server(args.port, data_dir, work / "server.log")
            await wait_ready(base, proc)
            await kid.aclose()
            kid = httpx.AsyncClient(base_url=base, timeout=30)
            ok(await kid.post("/api/login", json={"username": CHILD[0], "password": CHILD[1]}))
        evidence["week"] = ok(await kid.get("/api/me/week"))
        evidence["fun_cards_before_keep"] = ok(await kid.get("/api/me/fun-cards"))
        show("本周天数接口", evidence["week"])
        await kid.aclose()
        out.write_text(json.dumps(evidence, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    finally:
        if proc:
            proc.terminate()
            proc.wait(15)
        scrub([p for p in work.rglob("*") if p.is_file() and p.suffix in (".log", ".json", ".jsonl", ".txt")],
              secrets_in(args.env_file))


async def main() -> None:
    ap = argparse.ArgumentParser(description="VocaKin 无头语音探针")
    ap.add_argument("--reanalyze", type=Path, help="只对这个 runs 目录离线重算指标，然后退出")
    ap.add_argument("--scenario", action="append", choices=sorted(SCENARIOS),
                    help="可重复给出，按顺序执行")
    ap.add_argument("--runs", type=int, default=1, help="每个场景跑几次")
    ap.add_argument("--turn-mode", choices=["natural", "push_to_talk"], default="natural")
    ap.add_argument("--transport", choices=["webrtc", "ws"], default="webrtc",
                    help="webrtc 走 /api/offer，ws 走 /api/ws（浏览器的备用线路）")
    ap.add_argument("--env-file", type=Path, default=REPO_DIR / ".env",
                    help="读 OPENAI_API_KEY 的 .env 路径；产物里也按它查豆包 key 有没有泄漏")
    ap.add_argument("--provider", choices=["openai", "gemini", "doubao", "seed"], default="openai")
    ap.add_argument("--persona", default="bengbeng")
    ap.add_argument("--label", default="", help="写进结果，用来区分参数组")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--base-url", help="连已在运行的服务端，不自己启动")
    ap.add_argument("--eagerness", choices=["low", "medium", "high", "auto"],
                    help="OpenAI semantic_vad 断句档位，只对探针自己起的服务端生效；不给就用 config.py 的默认值")
    ap.add_argument("--work-dir", type=Path, help="测试数据、录音、结果都放这里，不要用仓库目录")
    ap.add_argument("--story", choices=sorted(STORIES), help="跑多场会话的端到端剧本，不和 --scenario 一起用")
    args = ap.parse_args()
    if args.reanalyze:
        reanalyze(args.reanalyze)
        return
    if args.story:
        if not args.work_dir:
            ap.error("需要 --work-dir")
        key = read_key(args.env_file)
        clips = await ensure_clips(key, args.work_dir.resolve() / "audio")
        await run_story(args, key, clips)
        return
    if not (args.scenario and args.work_dir):
        ap.error("需要 --scenario 和 --work-dir")
    if args.provider == "gemini":
        raise SystemExit("还不支持 gemini：Gemini key 来源还没接")
    if args.eagerness and args.base_url:
        ap.error("--eagerness 只对探针自己起的服务端生效，不能和 --base-url 一起用")

    work: Path = args.work_dir.resolve()
    data_dir, runs_dir = work / "data", work / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    server_log = work / "server.log"
    openai_key = read_key(args.env_file) if args.provider == "openai" else dotenv_values(args.env_file).get("OPENAI_API_KEY")
    clips = await ensure_clips(openai_key, work / "audio")
    child_key = openai_key if args.provider == "openai" else DOUBAO_PLACEHOLDER_KEY

    base = args.base_url or f"http://127.0.0.1:{args.port}"
    proc = None if args.base_url else start_server(args.port, data_dir, server_log, args.eagerness)
    outputs = [server_log]
    try:
        await wait_ready(base, proc)
        kid, child_id = await prepare_child(base, child_key, args.provider, args.turn_mode, args.persona)
        db_path = data_dir / "vocakin.db"
        rss = RssSampler(proc.pid) if proc else None
        for name in args.scenario:
            for i in range(args.runs):
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                run_dir = runs_dir / f"{stamp}_{name}_{args.turn_mode}_{args.persona}_{args.transport}"
                run_dir.mkdir(parents=True, exist_ok=True)
                before = last_session_id(db_path, child_id)
                clock = Clock()
                steps = SCENARIOS[name]
                ptt = args.turn_mode == "push_to_talk"
                rss_mb = {"idle": rss.now_mb()} if rss else None
                if rss:
                    rss.start()
                if args.transport == "ws":
                    run = await one_session_ws(kid, base, clips, steps, ptt, clock)
                else:
                    run = await one_session(kid, clips, steps, ptt, clock, LONG_CAP_S if name == "long" else SESSION_CAP_S)
                session, lines = await wait_db(db_path, child_id, before)
                if rss:
                    rss_mb["peak"] = rss.stop()
                    await asyncio.sleep(3)
                    rss_mb["after_3s"] = rss.now_mb()
                m = analyze(run, steps, session, lines)
                m["server_rss_mb"] = rss_mb
                ev = {"marks": run.marks, "rtvi": run.events,
                      "sent": [[round(t), round(v), lb] for t, v, lb in zip(run.sent.t, run.sent.rms, run.sent.label)],
                      "recv": [[round(t), round(v)] for t, v in zip(run.recv.t, run.recv.rms)]}
                m["quality"] = quality(ev, m["db_lines"])
                result = {"scenario": name, "transport": args.transport, "turn_mode": args.turn_mode,
                          "persona": args.persona, "eagerness": args.eagerness,
                          "label": args.label, "run": i + 1, "started": clock.wall0.isoformat(), **m}
                (run_dir / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                (run_dir / "events.json").write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
                if run.bot_pcm:
                    write_wav(run_dir / "bot.wav", np.concatenate(run.bot_pcm), RATE)
                with open(work / "results.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(result, ensure_ascii=False) + "\n")
                outputs += [run_dir / "metrics.json", run_dir / "events.json"]
                print(summary_line(name, f"{args.turn_mode}/{args.transport}", m))
                if rss_mb:
                    print(f"    服务端内存 MB：会话前 {rss_mb['idle']}，会话中峰值 {rss_mb['peak']}，结束 3 秒后 {rss_mb['after_3s']}")
                for r in m["quality"]["responses"]:
                    print(f"    伙伴想说：{r['text']}")
                for ln in m["quality"]["companion_lines"]:
                    print(f"    伙伴落库：{ln['text']}（有声 {ln['voiced_ms']}ms{'，多记' if ln['over_recorded'] else ''}）")
                print(f"    孩子转写：{m['rtvi_user_transcripts']}")
        await kid.aclose()
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)
        scrub(outputs + [work / "results.jsonl"], secrets_in(args.env_file))


if __name__ == "__main__":
    asyncio.run(main())
