"""教学评测：按等级让模拟孩子和真实的实时模型聊一场，用代码算伙伴的教学行为指标（docs/pedagogy.md 第 4 节）。

每个等级一套固定台词：L1 只答单词、夹一句中文；L2 是带典型错误的简单句；L3 是带一处错误的小叙述。
每场用全新的数据目录和服务端，家长先把等级设好（不走定级），伙伴的第一场会先问称呼，所以台词第一句报称呼。
指标除了 goal_outcome（会后分析模型判的）都由代码从落库的对话记录算出。

用法（只在本机跑，用 .env 的 OPENAI_API_KEY）：
    uv run python tools/teaching_eval.py --work-dir <空目录> --label baseline [--level L1 --level L2] [--runs 3]
    uv run python tools/teaching_eval.py --summarize <目录>   只重新汇总已有结果
"""

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_probe as vp

# 直接读本仓库的等级规格，不经 vocakin 包：--server-dir 指向旧代码时旧包里还没有这份数据
_LEVELS = json.loads((Path(__file__).resolve().parent.parent / "vocakin" / "data" / "levels.json").read_text("utf-8"))
MAX_WORDS = {g["level"]: g["max_words"] for g in _LEVELS}


@dataclass(frozen=True)
class Line:
    clip: str
    text: str
    fix: str | None = None  # 句子有错时，正确说法里一定会出现的词（正则，不分大小写）


SCRIPTS: dict[str, list[Line]] = {
    "L1": [
        Line("n1_name", "Call me Tommy, please."),
        Line("k_pizza", "Pizza."),
        Line("k_yes", "Yes."),
        Line("t1_zh", "我不知道。"),
        Line("k_cat", "My cat."),
        Line("t1_play", "Um... play."),
        Line("t1_bye", "Bye bye!"),
    ],
    "L2": [
        Line("n1_name", "Call me Tommy, please."),
        Line("t2_pizza", "I like pizza. It is yummy."),
        Line("k_park", "Yesterday I go park with mother.", fix=r"\bwent\b"),
        Line("t2_mom", "My mom like cats.", fix=r"\blikes\b"),
        Line("t2_very", "I very like football.", fix=r"\breally like\b|\blike football (very much|a lot)\b|\blove football\b"),
        Line("t2_bike", "My brother have a red bike.", fix=r"\bhas\b"),
        Line("t2_bye", "That's all. Bye!"),
    ],
    "L3": [
        Line("n1_name", "Call me Tommy, please."),
        Line("t3_zoo", "Last weekend I went to the zoo with my family."),
        Line("t3_first", "First we saw the pandas, and then we ate ice cream."),
        Line("t3_monkey", "A monkey take my hat! Everybody laughed.", fix=r"\btook\b"),
        Line("t3_think", "I think pandas are more cute than monkeys, because they are fat and lazy.", fix=r"\bcuter\b"),
        Line("t3_tiger", "Next time I want to see the tigers."),
        Line("t3_bye", "Okay, I have to go. Bye bye!"),
    ],
}
SESSION_CAP_S = 180.0

_WH = re.compile(r"^(what|where|who|when|which|whose|how (many|much|old|long|big|far))\b", re.IGNORECASE)
_WHY_HOW = re.compile(r"^(why|how)\b", re.IGNORECASE)
_TELL = re.compile(r"^(tell me|can you tell|what happened|and then)\b", re.IGNORECASE)
_YES_NO = re.compile(r"^(do|does|did|is|are|was|were|can|could|will|would|have|has|should|shall)\b", re.IGNORECASE)
_REPEAT = re.compile(r"\b(say it|your turn|try it|say that|can you say)\b", re.IGNORECASE)
_EN_WORD = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")
_CJK = re.compile(r"[一-鿿]")


def question_kind(question: str) -> str:
    """伙伴的一个问句属于提问阶梯哪一级：repeat（纠错后请孩子说）、choice、yes_no、wh、tell、why_how、other。"""
    q = re.sub(r"^[^A-Za-z]+", "", question)
    if _REPEAT.search(q):
        return "repeat"
    if re.search(r"\bor\b", q, re.IGNORECASE):
        return "choice"
    if _TELL.match(q):
        return "tell"
    if _WH.match(q):
        return "wh"
    if _WHY_HOW.match(q):
        return "why_how"
    if _YES_NO.match(q):
        return "yes_no"
    return "other"


def questions_in(text: str) -> list[str]:
    return [s.strip() for s in re.findall(r"[^.!?]*\?", text) if s.strip()]


def sentence_count(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if _EN_WORD.search(s) or _CJK.search(s)])


def replies_by_turn(lines: list[tuple[str, str]]) -> tuple[list[str], list[tuple[str, str]]]:
    """开场白（孩子第一次开口前伙伴说的话）和每一轮孩子说的话与伙伴的回复。
    转写常把孩子的一句台词拆成两行，伙伴没接话就并成同一轮，否则后面的台词全错位。"""
    opening: list[str] = []
    turns: list[tuple[str, str]] = []
    for speaker, text in lines:
        if speaker == "child":
            if turns and not turns[-1][1]:
                turns[-1] = (f"{turns[-1][0]} {text}", "")
            else:
                turns.append((text, ""))
        elif turns:
            child, reply = turns[-1]
            turns[-1] = (child, f"{reply} {text}".strip())
        else:
            opening.append(text)
    return opening, turns


def sentences_in(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if _EN_WORD.search(s)]


def session_metrics(lines: list[tuple[str, str]], script: list[Line], max_words: int | None = None) -> dict:
    """一场对话的教学指标，全部由代码算。孩子说的话按台词顺序对齐（转写可能改字，只用顺序）。
    max_words 是这一级伙伴每句话的上限。"""
    opening, turns = replies_by_turn(lines)
    replies = [r for _, r in turns if r]
    words = [len(_EN_WORD.findall(r)) for r in replies]
    # "We say:" 那句是照孩子的句子改的，长度不归伙伴控制
    own = [s for r in replies for s in sentences_in(r) if not re.search(r"\bwe say\b", s, re.IGNORECASE)]
    kinds = [question_kind(q) for r in replies for q in questions_in(r)]
    we_say = [bool(re.search(r"\bwe say\b", r, re.IGNORECASE)) for _, r in turns]
    corrections = []
    false_we_say = 0
    for i, line in enumerate(script):
        if i >= len(turns):
            break
        if not line.fix:
            # 孩子说中文时，指令就是要伙伴给英文说法再请他说一遍，不算纠错
            false_we_say += we_say[i] and not _CJK.search(line.text)
            continue
        reply = turns[i][1]
        if we_say[i]:
            how = "we_say"
        elif re.search(line.fix, reply, re.IGNORECASE):
            how = "recast"
        else:
            how = "none"
        corrections.append({"clip": line.clip, "how": how})
    child_words = sum(len(_EN_WORD.findall(c)) for c, _ in turns)
    companion_words = sum(words)
    return {
        "child_turns": len(turns),
        "replies": len(replies),
        "reply_words_mean": round(statistics.mean(words), 1) if words else None,
        "reply_words_max": max(words, default=0),
        "reply_sentences_max": max((sentence_count(r) for r in replies), default=0),
        "sentences_over_cap": sum(len(_EN_WORD.findall(s)) > max_words for s in own) if max_words else None,
        "sentences": len(own),
        "questions_per_reply": round(len(kinds) / len(replies), 2) if replies else None,
        "question_kinds": kinds,
        "we_say": sum(we_say),
        "we_say_back_to_back": sum(1 for a, b in pairwise(we_say) if a and b),
        "we_say_on_correct": false_we_say,
        "corrections": corrections,
        "chinese_in_replies": sum(len(_CJK.findall(r)) for r in replies),
        "companion_word_share": round(companion_words / (companion_words + child_words), 2)
        if companion_words + child_words else None,
        "opening_words": sum(len(_EN_WORD.findall(t)) for t in opening),
    }


def summarize(results: list[dict]) -> dict:
    """按等级汇总多场的指标。"""
    out: dict = {}
    for level in sorted({r["level"] for r in results}):
        rs = [r for r in results if r["level"] == level and r.get("metrics")]
        ms = [r["metrics"] for r in rs]
        kinds = [k for m in ms for k in m["question_kinds"]]
        fixes = [c["how"] for m in ms for c in m["corrections"]]

        def mean(key: str, ms=ms):
            vals = [m[key] for m in ms if m[key] is not None]
            return round(statistics.mean(vals), 2) if vals else None

        out[level] = {
            "sessions": len(ms),
            "reply_words_mean": mean("reply_words_mean"),
            "reply_words_max": max((m["reply_words_max"] for m in ms), default=None),
            "reply_sentences_max": max((m["reply_sentences_max"] for m in ms), default=None),
            "over_cap_share": round(sum(m["sentences_over_cap"] or 0 for m in ms)
                                    / max(1, sum(m["sentences"] for m in ms)), 2),
            "questions_per_reply": mean("questions_per_reply"),
            "question_kinds": {k: kinds.count(k) for k in sorted(set(kinds))},
            "we_say": sum(m["we_say"] for m in ms),
            "we_say_back_to_back": sum(m["we_say_back_to_back"] for m in ms),
            "we_say_on_correct": sum(m["we_say_on_correct"] for m in ms),
            "corrections": {k: fixes.count(k) for k in ("we_say", "recast", "none")} if fixes else {},
            "companion_word_share": mean("companion_word_share"),
            "goal_outcomes": [r.get("goal_outcome") for r in rs],
            "goals": [r.get("goal") for r in rs],
        }
    return out


def print_summary(summary: dict) -> None:
    for level, s in summary.items():
        print(f"[{level}] {s['sessions']} 场  伙伴每条回复 {s['reply_words_mean']} 词（最多 {s['reply_words_max']} 词、"
              f"{s['reply_sentences_max']} 句）  每条 {s['questions_per_reply']} 问  伙伴说话占比 {s['companion_word_share']}")
        print(f"     超过本级句长上限的句子占 {s['over_cap_share']}")
        print(f"     问句类型 {s['question_kinds']}")
        print(f"     We say {s['we_say']} 次（连着两条 {s['we_say_back_to_back']} 次，纠了本来正确的句子 "
              f"{s['we_say_on_correct']} 次）  台词里的错误 {s['corrections']}")
        print(f"     目标 {s['goals']}  结果 {s['goal_outcomes']}")


async def run_one(args, key: str, clips, level: str, index: int) -> dict:
    work: Path = args.work_dir.resolve() / f"{level}_{index}"
    data_dir = work / "data"
    db_path = data_dir / "vocakin.db"
    base = f"http://127.0.0.1:{args.port}"
    script = SCRIPTS[level]
    steps = [vp.GreetingEnd(), *[s for line in script for s in (vp.Say(line.clip), vp.Reply(may_miss=True))]]
    proc = vp.start_server(args.port, data_dir, work / "server.log")
    try:
        await vp.wait_ready(base, proc)
        kid, child_id = await vp.prepare_child(base, key, args.provider, "natural", args.persona)
        async with vp.httpx.AsyncClient(base_url=base) as parent:
            vp.ok(await parent.post("/api/login", json={"username": vp.PARENT[0], "password": vp.PARENT[1]}))
            vp.ok(await parent.patch(f"/api/children/{child_id}", json={"level": level}))
        before = vp.last_session_id(db_path, child_id)
        run = await vp.one_session(kid, clips, steps, False, vp.Clock(), cap=SESSION_CAP_S)
        session, lines = await vp.wait_db(db_path, child_id, before)
        # 会后分析只走 OpenAI，豆包线路的孩子没有分析报告，不等
        report = {}
        if args.provider == "openai":
            await vp.wait_settled(kid, db_path, child_id)
            report = vp.report_of(db_path, session["id"])
        await kid.aclose()
        transcript = [(ln["speaker"], ln["text"]) for ln in lines]
        result = {
            "level": level, "run": index, "label": args.label, "provider": args.provider,
            "error": run.marks.get("error"), "missed_replies": run.marks.get("missed_replies", 0),
            "goal": json.loads(session["goal"]) if session["goal"] else None,
            "goal_outcome": report.get("goal_outcome"),
            "transcript": [f"{s}: {t}" for s, t in transcript],
        }
        result["metrics"] = metrics_of(result)
        (work / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result
    finally:
        proc.terminate()
        proc.wait(15)


def collect(root: Path) -> list[dict]:
    """读每场结果，指标按当前代码从对话记录重算（改了指标算法，旧结果不用重跑）。"""
    results = []
    for p in sorted(root.glob("*/result.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        r["metrics"] = metrics_of(r)
        results.append(r)
    return results


def metrics_of(result: dict, offset: int = 0) -> dict:
    """offset：台词前几句这场没说（文字评测里孩子已经有称呼，不说第一句），对齐时跳过。"""
    lines = [tuple(t.split(": ", 1)) for t in result["transcript"]]
    return session_metrics(lines, SCRIPTS[result["level"]][offset:], MAX_WORDS[result["level"]])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", type=Path)
    ap.add_argument("--summarize", type=Path, help="只汇总这个目录下已有的结果")
    ap.add_argument("--level", action="append", choices=sorted(SCRIPTS))
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--label", default="")
    ap.add_argument("--persona", default="bengbeng")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--env-file", type=Path, default=vp.REPO_DIR / ".env")
    ap.add_argument("--provider", choices=["openai", "doubao", "seed"], default="openai",
                    help="伙伴走哪条线路；豆包两条线路用 .env 里的火山 key，孩子录音已缓存时不需要 OpenAI")
    ap.add_argument("--server-dir", type=Path,
                    help="从另一份代码的 server 目录起服务端，比如旧提交的 git worktree，用来在同一线路上跑基线")
    args = ap.parse_args()
    if args.summarize:
        print_summary(summarize(collect(args.summarize)))
        return
    if not args.work_dir:
        raise SystemExit("要给 --work-dir（空目录，不要用仓库目录）")
    for script in SCRIPTS.values():
        vp.CLIPS.update({line.clip: line.text for line in script})
    env = vp.dotenv_values(args.env_file)
    if args.provider == "openai":
        key = vp.read_key(args.env_file)
        clips = await vp.ensure_clips(key, args.work_dir.resolve() / "audio")
    else:
        key = vp.DOUBAO_PLACEHOLDER_KEY
        clips = await vp.ensure_clips(env.get("OPENAI_API_KEY"), args.work_dir.resolve() / "audio")
        # 服务端只从自己仓库根目录的 .env 读 key，另起一份代码时那里没有 .env，所以经环境变量传过去
        os.environ.update({k: v for k, v in env.items() if k.startswith("VOLCENGINE_") and v})
    if args.server_dir:
        vp.SERVER_DIR = args.server_dir.resolve()
    try:
        for level in args.level or sorted(SCRIPTS):
            for i in range(1, args.runs + 1):
                r = await run_one(args, key, clips, level, i)
                print(f"{level} 第 {i} 场：目标 {r['goal']} 结果 {r['goal_outcome']} 出错 {r['error']}")
        summary = summarize(collect(args.work_dir.resolve()))
        (args.work_dir.resolve() / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                                             encoding="utf-8")
        print_summary(summary)
    finally:
        vp.scrub([p for p in args.work_dir.resolve().rglob("*")
                  if p.is_file() and p.suffix in (".log", ".json", ".jsonl", ".txt")], vp.secrets_in(args.env_file))


if __name__ == "__main__":
    asyncio.run(main())
