"""SQLite 业务库。只用标准库 sqlite3，行在这里转换成 models 里的类型。"""

import sqlite3
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import Child, Parent, Role, Session, Speaker, TranscriptLine

SCHEMA = """
CREATE TABLE IF NOT EXISTS parents (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS children (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER NOT NULL REFERENCES parents(id),
    nickname TEXT NOT NULL,
    grade TEXT NOT NULL,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'L1',
    persona_id TEXT,
    persona_name TEXT,
    provider TEXT NOT NULL DEFAULT 'openai',
    api_key_encrypted BLOB,
    daily_minutes_limit INTEGER NOT NULL DEFAULT 30,
    turn_mode TEXT NOT NULL DEFAULT 'natural'
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    child_id INTEGER NOT NULL REFERENCES children(id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    child_speaking_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS transcript_lines (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token_hash TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL
);
"""

USERNAME_TAKEN = "用户名已被占用"


def now_utc() -> datetime:
    return datetime.now(UTC)


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _row_to(cls: type, row: sqlite3.Row) -> Any:
    return cls(**{f.name: row[f.name] for f in fields(cls)})


class Database:
    def __init__(self, path: Path | str):
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def _username_taken(self, username: str, *, except_child: int | None = None) -> bool:
        parent = self._conn.execute("SELECT 1 FROM parents WHERE username = ?", (username,)).fetchone()
        child = self._conn.execute(
            "SELECT 1 FROM children WHERE username = ? AND id IS NOT ?", (username, except_child)
        ).fetchone()
        return bool(parent or child)

    # 家长

    def ensure_parent(self, username: str, password_hash: str) -> Parent:
        """首次启动按环境变量建家长；已存在则不动，避免每次重启覆盖家长改过的密码。"""
        existing = self.get_parent_by_username(username)
        if existing:
            return existing
        cur = self._conn.execute(
            "INSERT INTO parents (username, password_hash) VALUES (?, ?)", (username, password_hash)
        )
        return Parent(id=cur.lastrowid, username=username, password_hash=password_hash)

    def get_parent(self, parent_id: int) -> Parent | None:
        row = self._conn.execute("SELECT * FROM parents WHERE id = ?", (parent_id,)).fetchone()
        return _row_to(Parent, row) if row else None

    def get_parent_by_username(self, username: str) -> Parent | None:
        row = self._conn.execute("SELECT * FROM parents WHERE username = ?", (username,)).fetchone()
        return _row_to(Parent, row) if row else None

    # 孩子

    def create_child(self, parent_id: int, *, nickname: str, grade: str, username: str,
                     password_hash: str, level: str, daily_minutes_limit: int, turn_mode: str) -> Child:
        if self._username_taken(username):
            raise ValueError(USERNAME_TAKEN)
        cur = self._conn.execute(
            """INSERT INTO children (parent_id, nickname, grade, username, password_hash, level,
                                     daily_minutes_limit, turn_mode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (parent_id, nickname, grade, username, password_hash, level, daily_minutes_limit, turn_mode),
        )
        child = self.get_child(cur.lastrowid)
        assert child
        return child

    def get_child(self, child_id: int) -> Child | None:
        row = self._conn.execute("SELECT * FROM children WHERE id = ?", (child_id,)).fetchone()
        return _row_to(Child, row) if row else None

    def get_child_by_username(self, username: str) -> Child | None:
        row = self._conn.execute("SELECT * FROM children WHERE username = ?", (username,)).fetchone()
        return _row_to(Child, row) if row else None

    def get_child_of_parent(self, parent_id: int, child_id: int) -> Child | None:
        row = self._conn.execute(
            "SELECT * FROM children WHERE id = ? AND parent_id = ?", (child_id, parent_id)
        ).fetchone()
        return _row_to(Child, row) if row else None

    def list_children(self, parent_id: int) -> list[Child]:
        rows = self._conn.execute(
            "SELECT * FROM children WHERE parent_id = ? ORDER BY id", (parent_id,)
        ).fetchall()
        return [_row_to(Child, r) for r in rows]

    def update_child(self, child_id: int, **changes: Any) -> Child:
        allowed = {f.name for f in fields(Child)} - {"id"}
        unknown = set(changes) - allowed
        if unknown:
            raise KeyError(f"不能修改的字段：{unknown}")
        if "username" in changes and self._username_taken(changes["username"], except_child=child_id):
            raise ValueError(USERNAME_TAKEN)
        if changes:
            assignments = ", ".join(f"{name} = ?" for name in changes)
            self._conn.execute(
                f"UPDATE children SET {assignments} WHERE id = ?", (*changes.values(), child_id)
            )
        child = self.get_child(child_id)
        assert child
        return child

    # 练习会话与转写

    def start_session(self, child_id: int, started_at: datetime) -> Session:
        cur = self._conn.execute(
            "INSERT INTO sessions (child_id, started_at) VALUES (?, ?)", (child_id, _ts(started_at))
        )
        return Session(id=cur.lastrowid, child_id=child_id, started_at=started_at.astimezone(UTC),
                       ended_at=None, child_speaking_ms=0)

    def end_session(self, session_id: int, ended_at: datetime, child_speaking_ms: int) -> None:
        self._conn.execute(
            "UPDATE sessions SET ended_at = ?, child_speaking_ms = ? WHERE id = ? AND ended_at IS NULL",
            (_ts(ended_at), child_speaking_ms, session_id),
        )

    def close_dangling_sessions(self) -> None:
        """进程崩溃留下的未结束会话，按最后一句转写的时间收尾，没有转写就记为零时长。"""
        self._conn.execute(
            """UPDATE sessions SET ended_at = COALESCE(
                   (SELECT MAX(at) FROM transcript_lines WHERE session_id = sessions.id), started_at)
               WHERE ended_at IS NULL"""
        )

    def sessions_since(self, child_id: int, since: datetime) -> list[Session]:
        """开始时间或结束时间落在 since 之后的会话，跨零点的会话也会被取到。"""
        rows = self._conn.execute(
            """SELECT * FROM sessions WHERE child_id = ?
               AND (started_at >= ? OR ended_at IS NULL OR ended_at >= ?) ORDER BY id""",
            (child_id, _ts(since), _ts(since)),
        ).fetchall()
        return [
            Session(id=r["id"], child_id=r["child_id"], started_at=_dt(r["started_at"]),
                    ended_at=_dt(r["ended_at"]), child_speaking_ms=r["child_speaking_ms"])
            for r in rows
        ]

    def add_transcript_line(self, session_id: int, speaker: Speaker, text: str, at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO transcript_lines (session_id, speaker, text, at) VALUES (?, ?, ?, ?)",
            (session_id, speaker, text, _ts(at)),
        )

    def transcript(self, session_id: int) -> list[TranscriptLine]:
        rows = self._conn.execute(
            "SELECT * FROM transcript_lines WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()
        return [
            TranscriptLine(id=r["id"], session_id=r["session_id"], speaker=r["speaker"],
                           text=r["text"], at=_dt(r["at"]))
            for r in rows
        ]

    # 登录令牌

    def save_token(self, token_hash: str, role: Role, user_id: int, ttl: timedelta) -> None:
        self._conn.execute(
            "INSERT INTO auth_tokens (token_hash, role, user_id, expires_at) VALUES (?, ?, ?, ?)",
            (token_hash, role, user_id, _ts(now_utc() + ttl)),
        )

    def lookup_token(self, token_hash: str) -> tuple[Role, int] | None:
        row = self._conn.execute(
            "SELECT role, user_id, expires_at FROM auth_tokens WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        if not row or _dt(row["expires_at"]) < now_utc():
            return None
        return row["role"], row["user_id"]

    def delete_token(self, token_hash: str) -> None:
        self._conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?", (token_hash,))
