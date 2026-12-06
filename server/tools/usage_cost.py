"""只读汇总通话的 OpenAI Realtime token 用量和估算费用。只用标准库，以只读方式打开数据库。

数据来自 turn_events 表里的 usage_* 事件（每次回复一组，见 vocakin/voice/timeline.py）。
不含孩子语音转写（gpt-transcribe 按分钟计）和会后分析、记忆的费用。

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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("sessions", nargs="*", type=int)
    ap.add_argument("--model", choices=sorted(PRICES), default="gpt-realtime-2.1", help="按哪个模型的价格算")
    args = ap.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    where = f"and session_id in ({','.join('?' * len(args.sessions))})" if args.sessions else ""
    rows = db.execute(f"select session_id, kind, detail from turn_events where kind like 'usage_%' {where}",
                      args.sessions).fetchall()
    responses = dict(db.execute("select session_id, count(*) from turn_events where kind = 'usage_input_audio' "
                                f"{where} group by session_id", args.sessions).fetchall())
    minutes = {sid: (julian_b - julian_a) * 1440 for sid, julian_a, julian_b in db.execute(
        "select id, julianday(started_at), julianday(ended_at) from sessions where ended_at is not null")}
    usage: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for sid, kind, detail in rows:
        usage[sid][kind] += detail or 0
    total = defaultdict(float)
    for sid in sorted(usage):
        u = usage[sid]
        c = cost(u, PRICES[args.model])
        dollars = sum(c.values())
        cache_rate = (u["usage_cached_audio"] + u["usage_cached_text"]) / max(
            1, u["usage_input_audio"] + u["usage_input_text"])
        mins = minutes.get(sid, 0)
        per_min = f"{dollars / mins:.3f}/分钟" if mins else "-"
        print(f"会话 {sid}：{responses.get(sid, 0)} 次回复，{mins:.1f} 分钟，${dollars:.3f}（{per_min}），"
              f"输入缓存命中 {cache_rate:.0%}，"
              + "，".join(f"{k} ${v:.3f}" for k, v in c.items()))
        for k, v in c.items():
            total[k] += v
    if len(usage) > 1:
        print(f"合计 ${sum(total.values()):.3f}：" + "，".join(f"{k} ${v:.3f}" for k, v in total.items()))


if __name__ == "__main__":
    main()
