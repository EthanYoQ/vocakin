"""实测 mem0 的常驻内存开销：服务端空闲、import mem0 之后、一次记忆写入和检索之后的 RSS。

用法（在 server 目录）：
    uv run --with psutil python tools/memory_rss.py --work-dir <空目录>

写入和检索要调 OpenAI 嵌入接口，key 从仓库根 .env 的 OPENAI_API_KEY 读进内存，不打印、不落盘。
结论规则见 docs/architecture/learning-loop.md：import 后增量超过 100 MB 就改为短命子进程执行记忆操作。
"""

import argparse
import gc
import json
import os
import sys
import time
from pathlib import Path

import psutil

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))


def rss_mb() -> float:
    gc.collect()
    return round(psutil.Process().memory_info().rss / 2**20, 1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--points", type=int, default=0, help="额外写入多少个随机 512 维点，估算数据量的影响")
    args = ap.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    rows: dict[str, float] = {"python": rss_mb()}

    from vocakin.app import create_app
    from vocakin.config import Settings

    create_app(Settings(secret_key="rss-probe-secret-123456", admin_username=None, admin_password=None,
                        data_dir=work, cookie_secure=False))
    rows["server_idle"] = rss_mb()

    from dotenv import dotenv_values

    key = dotenv_values(SERVER_DIR.parent / ".env").get("OPENAI_API_KEY")
    print("OPENAI_API_KEY 已读取" if key else "没有 OPENAI_API_KEY，跳过写入和检索")

    from vocakin.learning.memory import MemoryBank

    bank = MemoryBank(work)
    bank._ensure_loaded()
    import mem0  # noqa: F401  Memory 实例在第一次写入时才建，这里先把模块本身算进来
    import mem0.memory.telemetry as telemetry

    rows["after_import_mem0"] = rss_mb()
    checks: dict[str, object] = {"telemetry_off": telemetry.MEM0_TELEMETRY is False}

    if key:
        from vocakin.models import AddMemory

        t = time.perf_counter()
        bank._apply_sync(1, key, AddMemory("Has a school show next Friday and plays the dragon.", "upcoming"), "rss-0")
        rows["add_seconds"] = round(time.perf_counter() - t, 2)
        t = time.perf_counter()
        bank._search_sync(1, key, "How did the show go?", 5)
        rows["search_seconds"] = round(time.perf_counter() - t, 2)
        bank._apply_sync(1, key, AddMemory("Has a school show next Friday and plays the dragon.", "upcoming"), "rss-0")
        checks["same_op_key_twice_rows"] = len(bank._list_sync(1, key))
        checks["collections"] = sorted(c.name for c in bank._qdrant.get_collections().collections)
        rows["after_add_and_search"] = rss_mb()

    if args.points:
        import numpy as np
        from qdrant_client.models import PointStruct

        rng = np.random.default_rng(0)
        bank._qdrant.upsert(bank.COLLECTION, points=[
            PointStruct(id=i + 10_000, vector=rng.random(512).tolist(), payload={"user_id": "child-999", "data": "x" * 60})
            for i in range(args.points)])
        rows[f"after_{args.points}_points"] = rss_mb()

    rows["delta_import"] = round(rows["after_import_mem0"] - rows["server_idle"], 1)
    if "after_add_and_search" in rows:
        rows["delta_total"] = round(rows["after_add_and_search"] - rows["server_idle"], 1)
    checks["home_mem0_dir_created"] = (Path.home() / ".mem0").exists()
    bank.close()
    print(json.dumps({"platform": sys.platform, **rows, "checks": checks}, ensure_ascii=False))


if __name__ == "__main__":
    main()
