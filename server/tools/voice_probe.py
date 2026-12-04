"""无头语音探针：模拟孩子用 WebRTC 和伙伴对话，测抢话、延迟、打断和转写落库。

用法见 README「语音探针」一节。只在本机测试用：读仓库根 .env 的 OPENAI_API_KEY，
起一个使用测试数据目录的本地服务端，跑完关闭。key 只在本进程内存里，经家长接口写入测试库。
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
from datetime import UTC, datetime
from pathlib import Path

import av
import httpx
import numpy as np
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from dotenv import dotenv_values
from openai import AsyncOpenAI

SERVER_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = SERVER_DIR.parent

RATE = 48000
FRAME = 960  # 20ms
VOICED_RMS = 300.0  # 约 -40 dBFS，低于它算无声
ONSET_FRAMES = 3  # 连续 60ms 有声才算开口，滤掉单帧毛刺
SESSION_CAP_S = 60.0

PARENT = ("probe_parent", "probe-parent-pass")
CHILD = ("probe_kid", "probe-kid-pass")
TEST_SECRET = "voice-probe-test-secret-not-for-production"

CLIPS = {
    "pause_a": "Today at school, our teacher...",
    "pause_b": "...walked into the wrong classroom!",
    "plain": "I played basketball with my friends today.",
    "barge": "Wait, wait!",
}
TTS_MODEL = "gpt-4o-mini-tts"
TTS_VOICE = "sage"
TTS_STYLE = ("Speak like an 8-year-old child who is learning English: a light, young voice, "
             "a bit slow and careful. Trailing '...' means the sentence is unfinished.")


@dataclass(frozen=True)
class GreetingEnd:
    """等开场白说完。"""


@dataclass(frozen=True)
class BotTalking:
    """等伙伴开口，再过 delay 秒。"""
    delay: float


@dataclass(frozen=True)
class Say:
    clip: str
    interrupt: bool = False  # 这句是用来打断伙伴的


@dataclass(frozen=True)
class Silence:
    seconds: float


@dataclass(frozen=True)
class Reply:
    """等伙伴回复并说完。"""


Step = GreetingEnd | BotTalking | Say | Silence | Reply

SCENARIOS: dict[str, list[Step]] = {
    "pause": [GreetingEnd(), Say("pause_a"), Silence(2.5), Say("pause_b"), Reply()],
    "plain": [GreetingEnd(), Say("plain"), Reply()],
    "barge": [BotTalking(0.5), Say("barge", interrupt=True), Reply()],
    "greet": [GreetingEnd()],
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


async def ensure_clips(api_key: str, audio_dir: Path) -> dict[str, np.ndarray]:
    """孩子说的话用 OpenAI TTS 生成一次，缓存成 24k wav，之后复用。"""
    audio_dir.mkdir(parents=True, exist_ok=True)
    client = AsyncOpenAI(api_key=api_key)
    clips = {}
    for name, text in CLIPS.items():
        path = audio_dir / f"{name}.wav"
        if not path.exists():
            resp = await client.audio.speech.create(model=TTS_MODEL, voice=TTS_VOICE, input=text,
                                                    instructions=TTS_STYLE, response_format="pcm")
            pcm = np.frombuffer(resp.content, dtype=np.int16)
            write_wav(path, trim(pcm, 24000), 24000)
            print(f"已生成孩子语音 {path.name}")
        samples, rate = read_wav(path)
        clips[name] = to_48k(samples, rate)
    return clips


def start_server(port: int, data_dir: Path, log_path: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    env.update(VOCAKIN_SECRET_KEY=TEST_SECRET, VOCAKIN_ADMIN_USERNAME=PARENT[0],
               VOCAKIN_ADMIN_PASSWORD=PARENT[1], VOCAKIN_DATA_DIR=str(data_dir), PYTHONIOENCODING="utf-8")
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
            "daily_minutes_limit": 240, "turn_mode": turn_mode})
        if resp.status_code == 409:
            child = next(c for c in ok(await parent.get("/api/children")) if c["username"] == CHILD[0])
        else:
            child = ok(resp)
        ok(await parent.patch(f"/api/children/{child['id']}",
                              json={"turn_mode": turn_mode, "daily_minutes_limit": 240}))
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
            case BotTalking(delay):
                onset = await wait_until(lambda: run.recv.onset_after(0), 20)
                if onset is None:
                    run.marks["error"] = "20 秒内没听到伙伴开口"
                    return
                run.marks["greeting_onset"] = onset
                await asyncio.sleep(delay)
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
            case Reply():
                child_end = run.sent.last_voiced() or run.clock.ms()
                onset = await wait_until(lambda: run.recv.onset_after(child_end + 20), 15)
                if onset is None:
                    run.marks["error"] = "孩子说完 15 秒内伙伴没有回复"
                    return
                await wait_bot_done(run, onset, 30)


async def one_session(kid: httpx.AsyncClient, clips, steps, push_to_talk: bool, clock: Clock) -> Run:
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
        budget = SESSION_CAP_S - clock.ms() / 1000 - 3
        await asyncio.wait_for(run_scenario(run, mic, dc, clips, steps, push_to_talk), budget)
        await asyncio.sleep(1.0)
    except TimeoutError:
        run.marks["error"] = run.marks.get("error") or "会话超时（60 秒上限）"
    finally:
        run.marks["closed"] = clock.ms()
        if dc.readyState == "open":
            dc.send(rtvi("disconnect-bot"))
            await asyncio.sleep(0.3)
        await pc.close()
        for t in drains:
            t.cancel()
    return run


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


def analyze(run: Run, steps: list[Step], db_session, db_lines) -> dict:
    r = lambda v: None if v is None else round(v)  # noqa: E731
    m: dict = {"error": run.marks.get("error")}
    say_clips = [s.clip for s in steps if isinstance(s, Say)]
    spans = {c: run.sent.voiced_span(c) for c in say_clips}

    if m["error"] is None and "greeting_onset" in run.marks:
        m["greeting_onset_ms"] = r(run.marks["greeting_onset"] - run.marks["offer_answered"])

    # 抢话：相邻两句之间的停顿里伙伴是否开口
    for a, b in zip(say_clips, say_clips[1:]):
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
        # 没出声也可能差点抢话：服务端在停顿里判定孩子说完并开始生成，被续句及时取消
        turn_ends = [t for t in run.rtvi_times("user-stopped-speaking", a_end) if t < b_start]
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
        child_end = spans[last][1]
        onset = run.recv.onset_after(child_end)
        started = run.rtvi_times("bot-started-speaking", child_end)
        user_stopped = run.rtvi_times("user-stopped-speaking", child_end - 2000)
        m["latency_ms"] = r(onset - child_end) if onset else None
        m["latency_rtvi_ms"] = r(started[0] - child_end) if started else None
        m["server_user_stopped_ms"] = r(user_stopped[0] - child_end) if user_stopped else None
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
    m["companion_turns"] = [{"text": ln["text"], "sentences": sentences(ln["text"]),
                             "ends_with_question": ln["text"].rstrip().endswith("?")}
                            for ln in db_lines if ln["speaker"] == "companion"]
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
                     f"服务端停顿中判定说完 {'是' if p['server_turn_end_from_pause_ms'] is not None else '否'}，"
                     f"开始生成回复：{p['bot_llm_started_where']}）")
    if "latency_ms" in m:
        parts.append(f"延迟 {m['latency_ms']}ms（bot-started {m['latency_rtvi_ms']}ms）")
    if "interrupt" in m:
        it = m["interrupt"]
        if not it["bot_talking_when_child_spoke"]:
            parts.append("打断无效：孩子开口时伙伴并未在说话")
        else:
            audio = (f"{it['bot_audio_stop_from_child_start_ms']}ms" if it["bot_audio_stop_valid"]
                     else "无效（停在句间）")
            parts.append(f"打断：服务端 {it['rtvi_user_started_from_child_start_ms']}ms 听出孩子开口，"
                         f"{it['rtvi_bot_stopped_from_child_start_ms']}ms 停止发声，客户端音频停止 {audio}")
    replies = m["companion_turns"][1:] if len(m["companion_turns"]) > 1 else []
    for t in replies:
        parts.append(f"回复 {t['sentences']} 句{'，问句收尾' if t['ends_with_question'] else '，非问句收尾'}")
    parts.append(f"落库 孩子{m['db_child_lines']}行/伙伴{len(m['companion_turns'])}行")
    return " ".join(parts)


def read_key() -> str:
    key = dotenv_values(REPO_DIR / ".env").get("OPENAI_API_KEY")
    if not key:
        raise SystemExit("仓库根 .env 里没有 OPENAI_API_KEY")
    print("OPENAI_API_KEY 已读取")
    return key


def scrub(paths: list[Path], key: str) -> None:
    """确认 key 没写进任何产物；万一服务端日志里有，就地替换掉。"""
    for p in paths:
        if p.is_file() and key in p.read_text(encoding="utf-8", errors="ignore"):
            p.write_text(p.read_text(encoding="utf-8", errors="ignore").replace(key, "<redacted>"), encoding="utf-8")
            print(f"警告：{p.name} 里出现了 key，已替换")
    print("产物 key 检查完成")


async def main() -> None:
    ap = argparse.ArgumentParser(description="VocaKin 无头语音探针")
    ap.add_argument("--scenario", action="append", choices=sorted(SCENARIOS), required=True,
                    help="可重复给出，按顺序执行")
    ap.add_argument("--runs", type=int, default=1, help="每个场景跑几次")
    ap.add_argument("--turn-mode", choices=["natural", "push_to_talk"], default="natural")
    ap.add_argument("--provider", choices=["openai", "gemini"], default="openai")
    ap.add_argument("--persona", default="pip")
    ap.add_argument("--label", default="", help="写进结果，用来区分参数组")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--base-url", help="连已在运行的服务端，不自己启动")
    ap.add_argument("--work-dir", type=Path, required=True, help="测试数据、录音、结果都放这里，不要用仓库目录")
    args = ap.parse_args()
    if args.provider != "openai":
        raise SystemExit("目前只支持 openai：Gemini key 来源和孩子语音生成都还没接")

    work: Path = args.work_dir.resolve()
    data_dir, runs_dir = work / "data", work / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    server_log = work / "server.log"
    key = read_key()
    clips = await ensure_clips(key, work / "audio")

    base = args.base_url or f"http://127.0.0.1:{args.port}"
    proc = None if args.base_url else start_server(args.port, data_dir, server_log)
    outputs = [server_log]
    try:
        await wait_ready(base, proc)
        kid, child_id = await prepare_child(base, key, args.provider, args.turn_mode, args.persona)
        db_path = data_dir / "vocakin.db"
        for name in args.scenario:
            for i in range(args.runs):
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                run_dir = runs_dir / f"{stamp}_{name}_{args.turn_mode}_{args.persona}"
                run_dir.mkdir(parents=True, exist_ok=True)
                before = last_session_id(db_path, child_id)
                clock = Clock()
                steps = SCENARIOS[name]
                run = await one_session(kid, clips, steps, args.turn_mode == "push_to_talk", clock)
                session, lines = await wait_db(db_path, child_id, before)
                m = analyze(run, steps, session, lines)
                result = {"scenario": name, "turn_mode": args.turn_mode, "persona": args.persona,
                          "label": args.label, "run": i + 1, "started": clock.wall0.isoformat(), **m}
                (run_dir / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                (run_dir / "events.json").write_text(json.dumps(
                    {"marks": run.marks, "rtvi": run.events,
                     "sent": [[round(t), round(v), lb] for t, v, lb in zip(run.sent.t, run.sent.rms, run.sent.label)],
                     "recv": [[round(t), round(v)] for t, v in zip(run.recv.t, run.recv.rms)]},
                    ensure_ascii=False, indent=1), encoding="utf-8")
                if run.bot_pcm:
                    write_wav(run_dir / "bot.wav", np.concatenate(run.bot_pcm), RATE)
                with open(work / "results.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(result, ensure_ascii=False) + "\n")
                outputs += [run_dir / "metrics.json", run_dir / "events.json"]
                print(summary_line(name, args.turn_mode, m))
                for t in m["companion_turns"]:
                    print(f"    伙伴：{t['text']}")
                print(f"    孩子转写：{m['rtvi_user_transcripts']}")
        await kid.aclose()
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)
        scrub(outputs + [work / "results.jsonl"], key)


if __name__ == "__main__":
    asyncio.run(main())
