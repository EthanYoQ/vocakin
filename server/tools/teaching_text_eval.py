"""教学评测的纯文字版：不走语音，把伙伴指令和评测台词直接发给三段式线路用的文本模型。

豆包三段式是"识别 → 方舟文本模型 → 合成"，伙伴怎么说话只取决于文本模型和指令，所以用文字就能测指令改动，
几分钟跑几十场，没有识别丢字。测不了 OpenAI 实时和豆包实时（它们是语音到语音的模型），结论要在那两条线路上再确认。

  uv run python tools/teaching_text_eval.py --model ark --out <结果.json>
  uv run python tools/teaching_text_eval.py --model ark --server-dir <旧提交 worktree>/server --out <基线.json>
  uv run python tools/teaching_text_eval.py --summarize <结果.json>
  uv run python tools/teaching_text_eval.py --model ark --child sim --out <结果.json>   孩子由另一个模型扮演

--child sim：孩子不念固定台词，由 --child-model（默认是另一家模型）按等级扮演、会接伙伴的话，
看伙伴有没有给出当天句型的机会、自己示范、给句头，卡住时有没有退到二选一（tools/sim_child.py）。

--server-dir 让指令从另一份代码渲染（比如旧提交的 git worktree），同一个模型上对比新旧指令。
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--model", choices=["ark", "deepseek"], default="ark")
ap.add_argument("--server-dir", type=Path, help="从这份代码渲染伙伴指令，默认用当前代码")
ap.add_argument("--child", choices=["script", "sim"], default="script")
ap.add_argument("--coach", action="store_true", help="模拟孩子模式下，伙伴每次回复前按 learning/coach.py 附逐轮提示")
ap.add_argument("--child-model", choices=["ark", "deepseek"], help="模拟孩子用的模型，默认和伙伴不同家")
ap.add_argument("--runs", type=int, default=20, help="每级几场")
ap.add_argument("--level", action="append", choices=["L1", "L2", "L3"])
ap.add_argument("--out", type=Path)
ap.add_argument("--summarize", type=Path, help="只汇总已有的结果文件")
ap.add_argument("--env-file", type=Path, default=TOOLS_DIR.parent.parent / ".env")
args = ap.parse_args()
# 必须在导入 vocakin 之前：--server-dir 的旧代码要排在前面
sys.path.insert(0, str((args.server_dir or TOOLS_DIR.parent).resolve()))
sys.path.insert(1, str(TOOLS_DIR))

from dotenv import dotenv_values
from openai import AsyncOpenAI
from sim_child import (
    BYE,
    SIM_GOALS,
    TURNS,
    child_persona,
    child_states,
    child_view,
    hint_metrics,
    sim_metrics,
    stuck_line,
)
from teaching_eval import MAX_WORDS, SCRIPTS, metrics_of, print_summary, summarize

from vocakin.instructions import build_instructions, opening_message
from vocakin.learning.coach import next_hint
from vocakin.learning.progress import load_micro_skills
from vocakin.models import Child, SessionBrief, SkillGoal
from vocakin.personas import personas

# 和语音评测一样的当天目标（新孩子按各级第一个技能）
GOALS = {"L1": "L1-02", "L2": "L2-01", "L3": "L3-01"}
MODELS = {
    # 与 vocakin/config.py 的豆包三段式一致：方舟 doubao-seed-2-0-mini，关深度思考
    "ark": ("VOLCENGINE_ARK_API_KEY", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-0-mini-260428"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com", "deepseek-flash"),
}
CONCURRENCY = 6
COMPANION_MAX_TOKENS = 300  # 模拟评测里挡住偶发的上千词失控回复，免得一场拉偏均值


def instructions_for(level: str, skill_id: str) -> list[dict]:
    """伙伴指令和开场消息，和豆包三段式线上发给文本模型的一样。"""
    brief = SessionBrief(goal=SkillGoal(skill_id), memories=(), hook=None, resume=(), first_today=True)
    child = child_at(level)
    return [{"role": "system", "content": build_instructions(child, personas()["bengbeng"], brief,
                                                             load_micro_skills())},
            {"role": "user", "content": opening_message(brief, child)}]


def child_at(level: str) -> Child:
    """已经叫过名字的孩子：开场走"今天第一次聊"，和线上最常见的开场一样。"""
    return Child(id=1, nickname="Probe", grade="4", username="probe", password_hash="x", level=level,
                 persona_id="bengbeng", persona_name=None, provider="doubao", api_key_encrypted=None,
                 daily_minutes_limit=30, turn_mode="natural", call_name="Tommy")


def client_for(name: str) -> tuple[AsyncOpenAI, str]:
    key_name, base_url, model = MODELS[name]
    key = dotenv_values(args.env_file).get(key_name)
    if not key:
        raise SystemExit(f".env 里没有 {key_name}")
    return AsyncOpenAI(api_key=key.strip(), base_url=base_url, max_retries=2), model


async def one_session(client: AsyncOpenAI, model: str, level: str, run: int, sem: asyncio.Semaphore) -> dict:
    messages = instructions_for(level, GOALS[level])
    transcript = []
    lines = SCRIPTS[level][1:]  # 第一句是告诉伙伴怎么称呼，这里孩子已经有称呼
    async with sem:
        for line in [None, *lines]:
            if line:
                messages.append({"role": "user", "content": line.text})
                transcript.append(f"child: {line.text}")
            resp = await client.chat.completions.create(
                model=model, messages=messages, extra_body={"thinking": {"type": "disabled"}})
            reply = (resp.choices[0].message.content or "").strip()
            messages.append({"role": "assistant", "content": reply})
            transcript.append(f"companion: {reply}")
    return {"level": level, "run": run, "goal": {"kind": "skill", "skill_id": GOALS[level]}, "goal_outcome": None,
            "transcript": transcript}


async def ask(client: AsyncOpenAI, model: str, messages: list[dict], max_tokens: int) -> str:
    resp = await client.chat.completions.create(model=model, messages=messages, max_tokens=max_tokens,
                                                extra_body={"thinking": {"type": "disabled"}})
    return (resp.choices[0].message.content or "").strip()


async def one_sim_session(companion: tuple[AsyncOpenAI, str], kid: tuple[AsyncOpenAI, str], level: str, run: int,
                          sem: asyncio.Semaphore) -> dict:
    skill_id = SIM_GOALS[level]
    messages = instructions_for(level, skill_id)
    skill = load_micro_skills()[skill_id] if args.coach else None
    hinted: list[int] = []
    states = child_states(level, run)
    persona = child_persona(level, run)
    transcript: list[str] = []
    hints: list[dict] = []
    async with sem:
        for turn in range(TURNS + 2):
            if turn:
                state = states[turn - 1] if turn <= TURNS else "bye"
                if state == "bye":
                    said = BYE
                elif state == "stuck":
                    said = stuck_line(level, run, turn - 1)
                else:
                    said = await ask(*kid, child_view(persona, state, transcript), 80)
                messages.append({"role": "user", "content": said})
                transcript.append(f"child: {said}")
            # 和线上一样：提示只跟着这一次请求，不进对话记录
            hint = next_hint(skill, [tuple(t.split(": ", 1)) for t in transcript], hinted) if turn else None
            if hint:
                hinted.append(turn)
                hints.append({"turn": turn, "kind": hint.kind})
            note = [{"role": "system", "content": hint.text}] if hint else []
            reply = await ask(*companion, messages + note, COMPANION_MAX_TOKENS)
            messages.append({"role": "assistant", "content": reply})
            transcript.append(f"companion: {reply}")
    return {"level": level, "run": run, "child": "sim", "goal": {"kind": "skill", "skill_id": skill_id},
            "child_states": states, "coach": args.coach, "hints": hints, "transcript": transcript}


def sim_summary(results: list[dict]) -> None:
    keys = ("offers", "modeled", "starters", "child_uses")
    for level in sorted({r["level"] for r in results}):
        ms = [sim_metrics(r["transcript"], r["child_states"], r["goal"]["skill_id"], MAX_WORDS[level])
              for r in results if r["level"] == level]
        n = len(ms)
        per = {k: round(sum(m[k] for m in ms) / n, 2) for k in keys}
        share = {k: round(sum(m[k] > 0 for m in ms) / n, 2) for k in keys}
        words = sorted(m["reply_words_mean"] for m in ms if m["reply_words_mean"] is not None)
        stuck = sum(m["stuck"] for m in ms)
        print(f"[{level}] {n} 场  目标 {SIM_GOALS[level]}  伙伴每条回复词数中位 {words[len(words) // 2]}  "
              f"超句长上限 {round(sum(m['sentences_over_cap'] for m in ms) / max(1, sum(m['sentences'] for m in ms)), 2)}  "
              f"孩子每轮 {round(sum(m['child_words_per_turn'] or 0 for m in ms) / n, 1)} 词")
        print(f"     每场平均  给机会 {per['offers']}  自己示范 {per['modeled']}  给句头 {per['starters']}  "
              f"孩子用上 {per['child_uses']}")
        print(f"     至少一次的场次占比  给机会 {share['offers']}  示范 {share['modeled']}  句头 {share['starters']}  "
              f"孩子用上 {share['child_uses']}")
        print(f"     卡住 {stuck} 次，下一句退到二选一 {sum(m['choice_after_stuck'] for m in ms)} 次  "
              f"回复里的汉字 {sum(m['chinese_in_replies'] for m in ms)}")
        hs = [hint_metrics(r["transcript"], r.get("hints", []), r["goal"]["skill_id"], MAX_WORDS[level])
              for r in results if r["level"] == level]
        given = {k: sum(h["hints_given"][k] for h in hs) for k in ("model", "starter")}
        done = {k: sum(h["hints_done"][k] for h in hs) for k in ("model", "starter")}
        hw = sorted(w for h in hs for w in h["hinted_words"])
        print(f"     逐轮提示  示范照做 {done['model']}/{given['model']}  句头照做 {done['starter']}/{given['starter']}  "
              f"提示那条回复词数中位 {hw[len(hw) // 2] if hw else None}  "
              f"泄漏 {sum(h['leaks'] for h in hs)}  跟读式说法 {sum(h['drills'] for h in hs)}")


async def main() -> None:
    if args.summarize:
        results = json.loads(args.summarize.read_text(encoding="utf-8"))
        if results and results[0].get("child") == "sim":
            sim_summary(results)
            return
        print_summary(summarize([{**r, "metrics": metrics_of(r, offset=1)} for r in results]))
        return
    if not args.out:
        raise SystemExit("要给 --out")
    client, model = client_for(args.model)
    sem = asyncio.Semaphore(CONCURRENCY)
    if args.child == "sim":
        kid = client_for(args.child_model or ("deepseek" if args.model == "ark" else "ark"))
        jobs = [one_sim_session((client, model), kid, lv, i, sem)
                for lv in args.level or SIM_GOALS for i in range(1, args.runs + 1)]
        results = await asyncio.gather(*jobs)
        args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        sim_summary(results)
        return
    jobs = [one_session(client, model, lv, i, sem) for lv in args.level or GOALS for i in range(1, args.runs + 1)]
    results = await asyncio.gather(*jobs)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print_summary(summarize([{**r, "metrics": metrics_of(r, offset=1)} for r in results]))


if __name__ == "__main__":
    asyncio.run(main())
