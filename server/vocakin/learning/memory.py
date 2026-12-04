"""MemoryBank：mem0 只在这个文件里出现。

mem0 当作嵌入 + 本地向量库 + 按孩子隔离来用（add 时 infer=False），增改删由我们自己的会后分析决定。
所有 mem0 调用都在一个单线程执行器里串行执行：本地 Qdrant 不是线程安全的，同一路径也只能有一个 client。
每个孩子用自己的 OpenAI key，所以按 (child_id, key 指纹) 缓存 mem0.Memory，所有实例共享一个 QdrantClient。
"""

import asyncio
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from .. import config
from ..models import AddMemory, DeleteMemory, MemoryOp, MemoryRecord, UpdateMemory

MAX_RECORDS = 300


class MemoryBank:
    COLLECTION = "vocakin_memories"

    def __init__(self, data_dir: Path):
        # 只记住路径。第一次调用时才 import mem0，现有测试和不用记忆的路径都不碰它
        self._data_dir = data_dir
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mem0")
        self._qdrant: Any = None
        self._memories: dict[tuple[int, str], Any] = {}

    def _ensure_loaded(self) -> None:
        if self._qdrant is not None:
            return
        # 这两行必须在第一次 import mem0 之前：遥测在 import 时读取，默认开启会向外上报；
        # mem0 在 import 时就会建 ~/.mem0 目录
        os.environ["MEM0_TELEMETRY"] = "False"
        os.environ["MEM0_DIR"] = str(self._data_dir / "mem0")
        from qdrant_client import QdrantClient

        self._qdrant = QdrantClient(path=str(self._data_dir / "memory_qdrant"))

    def _memory_for(self, child_id: int, api_key: str) -> Any:
        self._ensure_loaded()
        fingerprint = hashlib.sha256(api_key.encode()).hexdigest()[:12]
        key = (child_id, fingerprint)
        if key in self._memories:
            return self._memories[key]
        # 家长换了 key：丢掉这个孩子的旧实例
        for old in [k for k in self._memories if k[0] == child_id]:
            del self._memories[old]
        from mem0 import Memory

        memory = Memory.from_config({
            "vector_store": {"provider": "qdrant", "config": {
                "client": self._qdrant,
                "path": str(self._data_dir / "memory_qdrant"),  # 只为通过配置校验，传了 client 时不使用
                "collection_name": self.COLLECTION,
                "embedding_model_dims": config.MEMORY_DIMS,
            }},
            "embedder": {"provider": "openai", "config": {
                "api_key": api_key, "model": config.MEMORY_EMBEDDING_MODEL, "embedding_dims": config.MEMORY_DIMS,
            }},
            "llm": {"provider": "openai", "config": {"api_key": api_key, "model": config.ANALYSIS_MODEL_OPENAI}},
            # 不落盘：mem0 的历史表会保留被删记忆的原文，落盘就违背了"别再提了"
            "history_db_path": ":memory:",
        })
        # mem0 的 OpenAI 客户端默认超时很长，一次挂起的嵌入请求会让所有孩子的记忆操作一起排队
        memory.embedding_model.client = memory.embedding_model.client.with_options(
            timeout=config.MEMORY_REQUEST_TIMEOUT_SECONDS, max_retries=1)
        self._memories[key] = memory
        return memory

    @staticmethod
    def _user(child_id: int) -> str:
        return f"child-{child_id}"

    # 同步实现，只在执行器线程里调用

    def _list_sync(self, child_id: int, api_key: str) -> list[MemoryRecord]:
        memory = self._memory_for(child_id, api_key)
        found = memory.get_all(filters={"user_id": self._user(child_id)}, top_k=MAX_RECORDS)
        return [_record(item) for item in found.get("results", [])]

    def _search_sync(self, child_id: int, api_key: str, query: str, limit: int) -> list[str]:
        memory = self._memory_for(child_id, api_key)
        found = memory.search(query, filters={"user_id": self._user(child_id)}, top_k=limit)
        return [item["id"] for item in found.get("results", [])]

    def _apply_sync(self, child_id: int, api_key: str, op: MemoryOp, op_key: str) -> None:
        memory = self._memory_for(child_id, api_key)
        user = self._user(child_id)
        match op:
            case AddMemory(text, kind):
                # 发件箱重放时用 op_key 查回，避免重复写入
                existing = memory.get_all(filters={"user_id": user, "op_key": op_key}, top_k=1)
                if existing.get("results"):
                    return
                memory.add(text, user_id=user, infer=False, metadata={"kind": kind, "op_key": op_key})
            case UpdateMemory(memory_id, text):
                try:
                    memory.update(memory_id, text=text)
                except ValueError:
                    logger.info(f"记忆 {memory_id} 已不存在，更新当作已完成")
            case DeleteMemory(memory_id):
                try:
                    memory.delete(memory_id)
                except ValueError:
                    logger.info(f"记忆 {memory_id} 已不存在，删除当作已完成")

    # 对外的异步接口

    async def _run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    async def records(self, child_id: int, api_key: str) -> list[MemoryRecord]:
        return await self._run(self._list_sync, child_id, api_key)

    async def search(self, child_id: int, api_key: str, query: str, limit: int) -> list[str]:
        """语义检索，返回按相关度排好的记忆 id。要发一次嵌入请求。"""
        return await self._run(self._search_sync, child_id, api_key, query, limit)

    async def apply(self, child_id: int, api_key: str, op: MemoryOp, op_key: str) -> None:
        await self._run(self._apply_sync, child_id, api_key, op, op_key)

    def close(self) -> None:
        self._executor.shutdown(wait=True)
        if self._qdrant is not None:
            self._qdrant.close()
            self._qdrant = None
        self._memories.clear()


def _record(item: dict) -> MemoryRecord:
    metadata = item.get("metadata") or {}
    stamp = item.get("updated_at") or item.get("created_at")
    updated = datetime.fromisoformat(stamp) if stamp else datetime.now(UTC)
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    kind = metadata.get("kind") or item.get("kind") or "other"
    return MemoryRecord(id=item["id"], text=item["memory"], kind=kind, updated_at=updated)
