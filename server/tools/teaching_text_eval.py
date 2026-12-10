"""教学评测的纯文字版：不走语音，把伙伴指令和评测台词直接发给三段式线路用的文本模型。

豆包三段式是"识别 → 方舟文本模型 → 合成"，伙伴怎么说话只取决于文本模型和指令，所以用文字就能测指令改动，
几分钟跑几十场，没有识别丢字。测不了 OpenAI 实时和豆包实时（它们是语音到语音的模型），结论要在那两条线路上再确认。

  uv run python tools/teaching_text_eval.py --model ark --out <结果.json>
  uv run python tools/teaching_text_eval.py --model ark --server-dir <旧提交 worktree>/server --out <基线.json>
  uv run python tools/teaching_text_eval.py --summarize <结果.json>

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
from teaching_eval import SCRIPTS, metrics_of, print_summary, summarize

from vocakin.instructions import build_instructions, opening_message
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


def child_at(level: str) -> Child:
    """已经叫过名字的孩子：开场走"今天第一次聊"，和线上最常见的开场一样。"""
    return Child(id=1, nickname="Probe", grade="4", username="probe", password_hash="x", level=level,
                 persona_id="bengbeng", persona_name=None, provider="doubao", api_key_encrypted=None,
                 daily_minutes_limit=30, turn_mode="natural", call_name="Tommy")


async def one_session(client: AsyncOpenAI, model: str, level: str, run: int, sem: asyncio.Semaphore) -> dict:
    child = child_at(level)
    brief = SessionBrief(goal=SkillGoal(GOALS[level]), memories=(), hook=None, resume=(), first_today=True)
    messages = [{"role": "system", "content": build_instructions(child, personas()["bengbeng"], brief,
                                                                 load_micro_skills())},
                {"role": "user", "content": opening_message(brief, child)}]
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


async def main() -> None:
    if args.summarize:
        results = json.loads(args.summarize.read_text(encoding="utf-8"))
        print_summary(summarize([{**r, "metrics": metrics_of(r, offset=1)} for r in results]))
        return
    if not args.out:
        raise SystemExit("要给 --out")
    key_name, base_url, model = MODELS[args.model]
    key = dotenv_values(args.env_file).get(key_name)
    if not key:
        raise SystemExit(f".env 里没有 {key_name}")
    client = AsyncOpenAI(api_key=key.strip(), base_url=base_url, max_retries=2)
    sem = asyncio.Semaphore(CONCURRENCY)
    jobs = [one_session(client, model, lv, i, sem) for lv in args.level or GOALS for i in range(1, args.runs + 1)]
    results = await asyncio.gather(*jobs)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print_summary(summarize([{**r, "metrics": metrics_of(r, offset=1)} for r in results]))


if __name__ == "__main__":
    asyncio.run(main())
