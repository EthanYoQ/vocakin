"""只读汇总通话的计费用量和估算费用。只用标准库，以只读方式打开数据库。

数据来自 turn_events 表里的 usage_* 事件（见 vocakin/voice/timeline.py），按事件种类判断一场会话是哪种方案：
- OpenAI 实时：usage_input_audio 等六项，每次回复一组。不含孩子语音转写（gpt-transcribe 按分钟计）。
- 豆包级联：usage_llm_* 三项（每次回复一组）、usage_tts_chars（每句）、usage_asr_audio_ms（每句说完和会话结束）。
- 豆包 Seed-Realtime：usage_seed_connected_ms（会话结束一条），开场白和按钮触发的话另有 usage_llm_* 三项，
  孩子的话单独转写另有 usage_asr_audio_ms。
都不含会后分析和记忆的费用。

用法：
    容器里：docker exec <容器名> python /app/server/tools/usage_cost.py /data/vocakin.db [会话 id ...]
    本机：  server/.venv/Scripts/python.exe server/tools/usage_cost.py data/vocakin.db [会话 id ...]
不给会话 id 时列出所有有用量记录的会话。
"""

import argparse
import sqlite3
from collections import defaultdict

# 每百万 token 的美元价格（2026-12-06 developers.openai.com/api/docs/pricing）。缓存价音频、文字分开
PRICES = {
    "gpt-realtime-2.1": {"audio_in": 32.0, "text_in": 4.0, "audio_cached": 0.40, "text_cached": 0.40,
                         "audio_out": 64.0, "text_out": 24.0},
    "gpt-realtime-2.1-mini": {"audio_in": 10.0, "text_in": 0.60, "audio_cached": 0.30, "text_cached": 0.06,
                              "audio_out": 20.0, "text_out": 2.40},
}

# 豆包人民币价格（发起人 2026-12-06 提供）：识别按送去识别的音频时长，文本模型每百万 token，合成每万字符
CNY_PER_USD = 7.2
DOUBAO_PRICES = {"asr_per_hour": 1.0, "llm_in": 0.2, "llm_cached": 0.04, "llm_out": 2.0}
DOUBAO_TTS_PER_10K_CHARS = {"2.0": 3.0, "3.0": 1.5}
# Seed-Realtime 按连接时长计费，每分钟 0.2 元（2026-12-07 豆包语音模型价格页）
SEED_PER_MINUTE = 0.2

CASCADE_KINDS = {"usage_llm_input", "usage_llm_cached", "usage_llm_output", "usage_tts_chars", "usage_asr_audio_ms"}


def cost(u: dict[str, int], price: dict[str, float]) -> dict[str, float]:
    audio_fresh = u["usage_input_audio"] - u["usage_cached_audio"]
    text_fresh = u["usage_input_text"] - u["usage_cached_text"]
    parts = {
        "音频输入": audio_fresh * price["audio_in"],
        "文字输入": text_fresh * price["text_in"],
        "缓存输入": u["usage_cached_audio"] * price["audio_cached"] + u["usage_cached_text"] * price["text_cached"],
        "音频输出": u["usage_output_audio"] * price["audio_out"],
        "文字输出": u["usage_output_text"] * price["text_out"],
    }
    return {k: v / 1e6 for k, v in parts.items()}


def cascade_cost(u: dict[str, int], tts_version: str = "3.0") -> dict[str, float]:
    """豆包级联一场的美元费用，分项。输入 token 含缓存命中部分。"""
    p = DOUBAO_PRICES
    yuan = {
        "识别": u["usage_asr_audio_ms"] / 3_600_000 * p["asr_per_hour"],
        "文本输入": (u["usage_llm_input"] - u["usage_llm_cached"]) * p["llm_in"] / 1e6,
        "缓存输入": u["usage_llm_cached"] * p["llm_cached"] / 1e6,
        "文本输出": u["usage_llm_output"] * p["llm_out"] / 1e6,
        "合成": u["usage_tts_chars"] / 10_000 * DOUBAO_TTS_PER_10K_CHARS[tts_version],
    }
    return {k: v / CNY_PER_USD for k, v in yuan.items()}


def seed_cost(u: dict[str, int]) -> dict[str, float]:
    """Seed-Realtime 一场的美元费用：连接时长，加上方舟写应用发起的话的 token 和单独转写孩子的话。"""
    p = DOUBAO_PRICES
    yuan = {
        "连接": u["usage_seed_connected_ms"] / 60_000 * SEED_PER_MINUTE,
        "识别": u.get("usage_asr_audio_ms", 0) / 3_600_000 * p["asr_per_hour"],
        "文本输入": (u["usage_llm_input"] - u["usage_llm_cached"]) * p["llm_in"] / 1e6,
        "缓存输入": u["usage_llm_cached"] * p["llm_cached"] / 1e6,
        "文本输出": u["usage_llm_output"] * p["llm_out"] / 1e6,
    }
    return {k: v / CNY_PER_USD for k, v in yuan.items()}


def is_cascade(u: dict[str, int]) -> bool:
    return any(k in CASCADE_KINDS for k in u)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("sessions", nargs="*", type=int)
    ap.add_argument("--model", choices=sorted(PRICES), default="gpt-realtime-2.1", help="OpenAI 实时会话按哪个模型的价格算")
    ap.add_argument("--tts", choices=sorted(DOUBAO_TTS_PER_10K_CHARS), default="3.0",
                    help="豆包会话按哪一版合成的价格算（原型默认 3.0，见 config.DOUBAO_TTS_VERSION）")
    args = ap.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    where = f"and session_id in ({','.join('?' * len(args.sessions))})" if args.sessions else ""
    rows = db.execute(f"select session_id, kind, detail from turn_events where kind like 'usage_%' {where}",
                      args.sessions).fetchall()
    minutes = {sid: (julian_b - julian_a) * 1440 for sid, julian_a, julian_b in db.execute(
        "select id, julianday(started_at), julianday(ended_at) from sessions where ended_at is not null")}
    usage: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    replies: dict[int, int] = defaultdict(int)
    for sid, kind, detail in rows:
        usage[sid][kind] += detail or 0
        if kind in ("usage_input_audio", "usage_llm_input"):
            replies[sid] += 1
    totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for sid in sorted(usage):
        u = usage[sid]
        counted = f"{replies[sid]} 次回复"
        if "usage_seed_connected_ms" in u:
            counted = f"方舟写 {replies[sid]} 句"  # Seed 自己的回复不单独计费，这里只数方舟写的应用发起的话
            scheme, c = "豆包实时", seed_cost(u)
            cache_rate = u["usage_llm_cached"] / max(1, u["usage_llm_input"])
            extra = f"，连接 {u['usage_seed_connected_ms'] / 60000:.1f} 分钟"
        elif is_cascade(u):
            scheme, c = "豆包级联", cascade_cost(u, args.tts)
            fresh_in = u["usage_llm_input"]
            cache_rate = u["usage_llm_cached"] / max(1, fresh_in)
            extra = f"，识别 {u['usage_asr_audio_ms'] / 60000:.1f} 分钟音频，合成 {u['usage_tts_chars']} 字"
        else:
            scheme, c = "OpenAI 实时", cost(u, PRICES[args.model])
            cache_rate = (u["usage_cached_audio"] + u["usage_cached_text"]) / max(
                1, u["usage_input_audio"] + u["usage_input_text"])
            extra = ""
        dollars = sum(c.values())
        mins = minutes.get(sid, 0)
        per_min = f"{dollars / mins:.4f}/分钟" if mins else "-"
        print(f"会话 {sid}（{scheme}）：{counted}，{mins:.1f} 分钟，${dollars:.4f}（{per_min}），"
              f"输入缓存命中 {cache_rate:.0%}{extra}，"
              + "，".join(f"{k} ${v:.4f}" for k, v in c.items()))
        for k, v in c.items():
            totals[scheme][k] += v
    if len(usage) > 1:
        for scheme, t in totals.items():
            print(f"{scheme} 合计 ${sum(t.values()):.4f}：" + "，".join(f"{k} ${v:.4f}" for k, v in t.items()))


if __name__ == "__main__":
    main()
