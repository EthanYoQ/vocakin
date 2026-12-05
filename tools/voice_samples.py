"""给家长页「伙伴声音」生成 OpenAI 音色试听样本，写到 web/public/voices/openai/<音色>.mp3。

音色列表读 server/vocakin/data/voices.json，和服务端校验用的是同一份。已有的文件跳过，--force 全部重生成。
密钥从 .env 的 OPENAI_API_KEY 读，只交给 SDK，不打印。本机有 ffmpeg 就压成单声道低码率，每个几十 KB。

用法（在仓库根目录）：
    server/.venv/Scripts/python.exe tools/voice_samples.py [--env 路径/.env] [--force] [--only marin]
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from openai import OpenAI

REPO = Path(__file__).resolve().parent.parent
VOICES_PATH = REPO / "server" / "vocakin" / "data" / "voices.json"
OUT_DIR = REPO / "web" / "public" / "voices" / "openai"
# gpt-4o-mini-tts 是文档里唯一接受全部 13 个内置音色（含 marin、cedar）的 TTS 模型；2027-01-06 下线，样本是静态文件不受影响
MODEL = "gpt-4o-mini-tts"
LINE = "Hi! I'm so happy to see you. Want to play a word game with me?"
STYLE = "You are talking to a young child. Sound warm, friendly and playful, at a relaxed pace."


def compress(raw: Path, out: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-ac", "1", "-b:a", "48k", str(out)],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path, default=REPO / ".env")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--only", nargs="*", help="只生成这些音色")
    args = parser.parse_args()

    key = dotenv_values(args.env).get("OPENAI_API_KEY")
    if not key:
        print(f"{args.env} 里没有 OPENAI_API_KEY", file=sys.stderr)
        return 1
    client = OpenAI(api_key=key)
    voices = [v["id"] for v in json.loads(VOICES_PATH.read_text(encoding="utf-8"))["openai"]]
    if args.only:
        voices = [v for v in voices if v in args.only]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    has_ffmpeg = shutil.which("ffmpeg") is not None

    for voice in voices:
        out = OUT_DIR / f"{voice}.mp3"
        if out.exists() and not args.force:
            print(f"跳过 {voice}（已有）")
            continue
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw.mp3"
            with client.audio.speech.with_streaming_response.create(
                model=MODEL, voice=voice, input=LINE, instructions=STYLE, response_format="mp3",
            ) as response:
                response.stream_to_file(raw)
            if has_ffmpeg:
                compress(raw, out)
            else:
                shutil.copyfile(raw, out)
        print(f"{voice}: {out.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
