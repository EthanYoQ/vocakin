"""配置常量与环境变量。模型名、断句参数都在这里改，业务代码不写死。"""

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent
SERVER_DIR = PACKAGE_DIR.parent
REPO_DIR = SERVER_DIR.parent
WEB_DIST_DIR = REPO_DIR / "web" / "dist"
PERSONAS_PATH = PACKAGE_DIR / "data" / "personas.json"
TOPICS_PATH = PACKAGE_DIR / "data" / "topics.json"
VOICES_PATH = PACKAGE_DIR / "data" / "voices.json"
COMPANION_PROMPT_PATH = PACKAGE_DIR / "prompts" / "companion.md"
ANALYSIS_PROMPT_PATH = PACKAGE_DIR / "prompts" / "analysis.md"

# 实时模型，默认值取自 pipecat 1.17.0 各服务的构造默认值。
# 环境变量只给本机实测用（voice_probe.py 对比 gpt-realtime-2.1-mini 的费用和表现，见 docs/decisions.md）
OPENAI_REALTIME_MODEL = os.environ.get("VOCAKIN_OPENAI_REALTIME_MODEL", "gpt-realtime-2.1")
# 家长页按账户选的档位。mini 实测见 docs/decisions.md 2026-12-06：约省七成，但安全话题回中文和连续纠错不如 2.1
OPENAI_REALTIME_MODELS = {"standard": OPENAI_REALTIME_MODEL, "mini": "gpt-realtime-2.1-mini"}
GEMINI_LIVE_MODEL = "models/gemini-3.8-live"
# 走代理或本地联调时可改，默认是 OpenAI 官方地址（pipecat 默认值）
OPENAI_REALTIME_URL = os.environ.get("VOCAKIN_OPENAI_REALTIME_URL", "wss://api.openai.com/v1/realtime")
# 推理强度。纯口语陪伴要的是接话快，用不上推理；gpt-realtime-2.1 的推理关不掉，minimal 是最低一档。
OPENAI_REASONING_EFFORT = "minimal"
# 孩子语音的转写。pipecat 默认的 gpt-realtime-whisper 不收提示，2026-12-05 实测把孩子的"啊"转成韩文"아"或日文"あ"。
# gpt-transcribe 限定可能的语言并提示写简体字，不用 language 强制单一语言，否则普通话会被硬转成英文
OPENAI_TRANSCRIPTION = {
    "model": "gpt-transcribe",
    "languages": ["en", "zh"],
    "prompt": "A Chinese child (6 to 12) practising spoken English with a pet friend; sometimes says words or "
              "short sentences in Mandarin Chinese. Write English in English and Mandarin in simplified Chinese characters.",
}

# 自然对话模式的断句参数。孩子想词时停顿长，不能抢话；但孩子说完后也不能晾着。
# semantic_vad 每次要么判"说完了"（约 1 秒），要么判"没说完"一直等到档位上限（low/medium/high 为 8/4/2 秒）。
# 孩子的短答、带 um 的话约三分之一被判没说完，三档误判率相同，档位只决定每次误判要等多久。
# 2026-12-05 voice_probe.py 实测（gpt-realtime-2.1，孩子式短答/犹豫/中式语法片段各档 18 次，想词停顿各档 2 次）：
#   low：说完到出声最长 9.9 秒，超过 4 秒 7 次；2.5 秒停顿 0 次抢话
#   medium：最长 5.7 秒，超过 4 秒 4 次；2.5 秒和 3.5 秒停顿都 0 次抢话
#   high：最长 3.8 秒；但 3.5 秒停顿 2/2 抢话，2.5 秒停顿 2/2 在停顿里判定说完
# 所以用 medium。线上发起人遇到伙伴久不接话、要再出声提醒，就是 low 的 8 秒上限。
# 环境变量只给本机实测用（voice_probe.py --eagerness），取值 low、medium、high、auto
OPENAI_SEMANTIC_VAD_EAGERNESS = os.environ.get("VOCAKIN_OPENAI_VAD_EAGERNESS", "medium")
GEMINI_END_SENSITIVITY = "END_SENSITIVITY_LOW"
GEMINI_START_SENSITIVITY = "START_SENSITIVITY_LOW"
GEMINI_SILENCE_DURATION_MS = 1500  # 待实测：太短会抢话，太长孩子会以为伙伴掉线
GEMINI_PREFIX_PADDING_MS = 300

# 豆包级联原型（识别 + 文本模型 + 合成）。key 读服务端环境变量，不用孩子档案里的 key。
# 断句和合成版本的环境变量只给实测调参用
DOUBAO_ASR_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
DOUBAO_ASR_RESOURCE = "volc.seedasr.sauc.duration"
# 服务端静音多久判定一句话说完（definite）。2026-12-06 韩国服务器实测：800 时说完到转写中位 1.06 秒，400 时 0.77 秒
DOUBAO_ASR_END_WINDOW_MS = int(os.environ.get("VOCAKIN_DOUBAO_END_WINDOW_MS", 400))
# 说完到 definite 转写到达的墙钟上限，smart turn 判完后最多等这么久转写。服务器实测 0.7 到 1.0 秒
DOUBAO_ASR_TTFS_P99_SECONDS = float(os.environ.get("VOCAKIN_DOUBAO_TTFS_SECONDS", 1.5))
# 合成版本："3.0" 单价是 2.0 的一半，默认用它；环境变量只给本机对比用
DOUBAO_TTS_VERSION = os.environ.get("VOCAKIN_DOUBAO_TTS", "3.0")
DOUBAO_TTS2_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
DOUBAO_TTS2_RESOURCE = "seed-tts-2.0"
DOUBAO_TTS3_URL = "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice}/streaming"
DOUBAO_TTS3_MODEL = "doubao-seed-tts-3.0"
# 2.0 的 en_*_uranus_bigtts 音色在 3.0 用不了（403 resource mismatched），3.0 目前只确认这一个能用，
# 所有伙伴先共用它（伙伴各自的音色在 personas.json 的 voice_doubao，只对 2.0 生效）
DOUBAO_TTS3_VOICE = os.environ.get("VOCAKIN_DOUBAO_TTS3_VOICE", "multi_female_tuanzi_v3_uranus_bigtts")
# 一句话送去合成后等音频的上限，超时 pipecat 就当这句没声音、提前发 TTSStoppedFrame 并报错。
# pipecat 默认 3 秒；2026-12-06 本机走代理首包实测有 3.5 秒的，开场那句因此被判失败、整场结束
DOUBAO_TTS_FIRST_AUDIO_TIMEOUT_SECONDS = 10.0
DOUBAO_LLM_URL = "https://ark.cn-beijing.volces.com/api/v3"
DOUBAO_LLM_MODEL = "doubao-seed-2-0-mini-260428"
# smart turn 判"没说完"时，静音满这么久也算说完。pipecat 默认 3 秒；12 句里约 4 句完整的话被判没说完，
# 2026-12-06 服务器实测改 2 秒后这些句子说完到判停从 3.4 秒降到 2.4 秒。想词停顿会不会被抢话还没在服务器上测
DOUBAO_SMART_TURN_STOP_SECS = float(os.environ.get("VOCAKIN_DOUBAO_STOP_SECS", 2.0))

# 豆包端到端实时语音 Doubao-Seed-Realtime-1.0，key 用服务端环境变量里的语音 key（DoubaoKeys.speech），
# 开场白和按钮触发的话由方舟文本模型（DOUBAO_LLM_MODEL）写，见 voice/seed_realtime.py
SEED_REALTIME_URL = "wss://openspeech.bytedance.com/api/v3/realtime"
SEED_REALTIME_MODEL = "1.3.0.0"  # 文档里的固定值
# 应用发起的一句话交给方舟写的上限，超时就不说了
SEED_SAY_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class DoubaoKeys:
    speech: str  # 豆包语音：流式识别和语音合成共用
    ark: str  # 火山方舟文本模型


def doubao_keys() -> DoubaoKeys | None:
    speech = os.environ.get("VOLCENGINE_SPEECH_API_KEY", "")
    ark = os.environ.get("VOLCENGINE_ARK_API_KEY", "")
    return DoubaoKeys(speech, ark) if speech and ark else None

# 伙伴语速初值（毫秒/字符，含句间停顿），用来估计伙伴文字在音频里的位置，每说完一次回复就校准。
# 2026-12-04 OpenAI 三次完整回复实测 64 到 83。取偏慢的一侧：估计偏慢时字幕略晚，偏快时会记下没播出的字。
SPOKEN_MS_PER_CHAR = 75.0

# "等我想想"按住超过这个时长就自动松开，免得按钮卡住（触屏丢了松手事件）让伙伴一直不说话
THINK_HOLD_MAX_SECONDS = 60

# "今日"按孩子所在时区计算，服务器在韩国但孩子在大陆。
CHILD_TIMEZONE = ZoneInfo("Asia/Shanghai")
DEFAULT_DAILY_MINUTES = 30
WRAP_UP_GRACE_SECONDS = 30
# 一次会话聊满这么久，伙伴提议休息一下（只提一次）。环境变量只给本机实测用短阈值
REST_SUGGEST_SECONDS = int(os.environ.get("VOCAKIN_REST_SUGGEST_SECONDS", 20 * 60))
# 提议离到点收尾不到这么久就不提了，免得刚说完休息又说再见
REST_SUGGEST_MIN_LEAD_SECONDS = 120

SESSION_COOKIE = "vocakin_session"
# 同一账号名在这段时间内输错这么多次，就先拒绝登录，直到最早那次失败过了这段时间
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 600
SESSION_TTL_DAYS = 30

KEY_TEST_TIMEOUT_SECONDS = 10

# 学习闭环：会后分析与记忆
ANALYSIS_MODEL_OPENAI = "gpt-5.4-mini"
ANALYSIS_MODEL_GEMINI = "gemini-2.5-flash"  # 未实测：首版只上 OpenAI，Gemini 孩子标"实验中"
ANALYSIS_TIMEOUT_SECONDS = 60
MEMORY_EMBEDDING_MODEL = "text-embedding-3-small"
MEMORY_DIMS = 512  # 建集合后固定，改维度要重建
MEMORY_REQUEST_TIMEOUT_SECONDS = 15
BRIEF_TIMEOUT_SECONDS = 2.5  # 会前读记忆的上限，超时就本次不带记忆


@dataclass(frozen=True)
class Settings:
    secret_key: str
    admin_username: str | None
    admin_password: str | None
    data_dir: Path
    cookie_secure: bool
    # 服务器网卡只有内网地址时，WebRTC 应答里通告的公网 IPv4；本机开发留空
    public_ip: str | None = None
    # WebRTC 只用这段 UDP 端口，服务器防火墙放行同一段
    rtc_port_min: int = 40000
    rtc_port_max: int = 40100

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vocakin.db"


def load_settings() -> Settings:
    load_dotenv(REPO_DIR / ".env")
    secret = os.environ.get("VOCAKIN_SECRET_KEY", "")
    if len(secret) < 16:
        raise RuntimeError("VOCAKIN_SECRET_KEY 未设置或太短（至少 16 个字符），请参考 .env.example")
    data_dir = Path(os.environ.get("VOCAKIN_DATA_DIR") or REPO_DIR / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        secret_key=secret,
        admin_username=os.environ.get("VOCAKIN_ADMIN_USERNAME") or None,
        admin_password=os.environ.get("VOCAKIN_ADMIN_PASSWORD") or None,
        data_dir=data_dir,
        cookie_secure=os.environ.get("VOCAKIN_COOKIE_SECURE", "") == "1",
        public_ip=_public_ip(os.environ.get("VOCAKIN_PUBLIC_IP", "").strip()),
        rtc_port_min=int(os.environ.get("VOCAKIN_RTC_PORT_MIN") or 40000),
        rtc_port_max=int(os.environ.get("VOCAKIN_RTC_PORT_MAX") or 40100),
    )


def _public_ip(value: str) -> str | None:
    if not value:
        return None
    if ipaddress.ip_address(value).version != 4:
        raise RuntimeError("VOCAKIN_PUBLIC_IP 只支持 IPv4 地址")
    return value
