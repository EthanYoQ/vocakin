"""SQLite 业务库。只用标准库 sqlite3，行在这里转换成 models 里的类型。

每个线程用自己的连接，开 WAL：FastAPI 线程池里的同步接口、事件循环上的会话、学习模块的 worker
各读各的已提交数据，写事务由 SQLite 串行，busy_timeout 兜住短暂的写锁等待。
"""

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import (
    AddMemory,
    AnalysisView,
    Child,
    DeleteMemory,
    FunCard,
    Goal,
    GoalOutcome,
    MemoryOp,
    NewReview,
    Parent,
    PlacementGoal,
    ReviewCheck,
    ReviewGoal,
    Role,
    Session,
    SessionMetrics,
    SessionReport,
    SkillEvidence,
    SkillGoal,
    Speaker,
    Star,
    TranscriptLine,
    UpdateMemory,
)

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
CREATE TABLE IF NOT EXISTS session_analysis (
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
    child_id   INTEGER NOT NULL REFERENCES children(id),
    status     TEXT NOT NULL CHECK (status IN ('retry', 'analyzed', 'too_short')),
    attempts   INTEGER NOT NULL DEFAULT 0,
    retry_at   TEXT,
    last_error TEXT,
    report     TEXT,
    day        TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_analysis_child_day ON session_analysis(child_id, day);
CREATE TABLE IF NOT EXISTS pending_memory_ops (
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    seq        INTEGER NOT NULL,
    child_id   INTEGER NOT NULL,
    op         TEXT NOT NULL CHECK (op IN ('add', 'update', 'delete')),
    memory_id  TEXT,
    text       TEXT,
    kind       TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0,
    retry_at   TEXT,
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS companion_names (
    child_id   INTEGER NOT NULL REFERENCES children(id),
    persona_id TEXT NOT NULL,
    name       TEXT NOT NULL,
    PRIMARY KEY (child_id, persona_id)
);
CREATE TABLE IF NOT EXISTS companion_voices (
    child_id   INTEGER NOT NULL REFERENCES children(id),
    persona_id TEXT NOT NULL,
    provider   TEXT NOT NULL,
    voice      TEXT NOT NULL,
    PRIMARY KEY (child_id, persona_id, provider)
);
CREATE TABLE IF NOT EXISTS fun_card_keeps (
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
    child_id   INTEGER NOT NULL,
    title      TEXT,
    kept_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_stars (
    child_id   INTEGER NOT NULL REFERENCES children(id),
    day        TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('speak', 'long', 'curious')),
    persona_id TEXT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    quote      TEXT,
    count      INTEGER,
    at         TEXT NOT NULL,
    PRIMARY KEY (child_id, day, kind)
);
-- 每轮对话的时间线，只有事件种类和时刻，不存文字。种类和 detail 的含义见 voice/timeline.py
CREATE TABLE IF NOT EXISTS turn_events (
    id         INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    at         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    detail     INTEGER
);
CREATE INDEX IF NOT EXISTS turn_events_session ON turn_events(session_id);
"""

# 旧库按需加列：(表, 列, 定义)
MIGRATIONS = (
    ("children", "level_source", "TEXT NOT NULL DEFAULT 'default'"),
    ("sessions", "goal", "TEXT"),
    ("sessions", "child_turns", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "persona_id", "TEXT"),
    ("children", "call_name", "TEXT"),
    ("sessions", "story_level", "INTEGER"),  # 开场讲了哪一级的小故事
    # 深夜时段默认开启，老账户也一样
    ("children", "quiet_on", "INTEGER NOT NULL DEFAULT 1"),
    ("children", "quiet_start", "TEXT NOT NULL DEFAULT '00:00'"),
    ("children", "quiet_end", "TEXT NOT NULL DEFAULT '06:00'"),
    ("children", "realtime_tier", "TEXT NOT NULL DEFAULT 'standard'"),
    ("children", "api_key_provider", "TEXT"),
)
REPORT_SCHEMA_VERSION = 1
OP_ORDER = {"delete": 0, "update": 1, "add": 2}

USERNAME_TAKEN = "用户名已被占用"


def now_utc() -> datetime:
    return datetime.now(UTC)


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _one(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
    """取一行就关游标：WAL 下没走完的语句会让这个连接一直停在旧快照上，看不到别的线程新提交的数据。"""
    cur = conn.execute(sql, params)
    try:
        return cur.fetchone()
    finally:
        cur.close()


def _row_to(cls: type, row: sqlite3.Row) -> Any:
    return cls(**{f.name: row[f.name] for f in fields(cls)})


@dataclass(frozen=True)
class PendingOp:
    session_id: int
    seq: int
    op: MemoryOp
    attempts: int


@dataclass(frozen=True)
class UnsettledSession:
    session: Session
    attempts: int
    retry_at: datetime | None


class Database:
    def __init__(self, path: Path | str):
        self._path = str(path)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()

    @property
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 10000")
            self._local.conn = conn
            with self._all_lock:
                self._all.append(conn)
        return conn

    def _migrate(self) -> None:
        for table, column, definition in MIGRATIONS:
            existing = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # 休息时段默认值从 22:00 改成 00:00 时，线上只上线了几分钟，库里的 22:00 都是旧默认值，
            # 不是家长设的。只改一次，之后家长再设 22:00 不受影响
            self._conn.execute("UPDATE children SET quiet_start = '00:00' WHERE quiet_start = '22:00'")
            self._conn.execute("PRAGMA user_version = 1")
        if version < 2:
            # 以前 key 只能和线路一起存，OpenAI、Gemini 账户的 key 就属于当前线路；豆包线路的测试账户不知道原来的 key 属于谁，
            # 切回去时重填
            self._conn.execute("UPDATE children SET api_key_provider = provider "
                               "WHERE api_key_encrypted IS NOT NULL AND provider IN ('openai', 'gemini')")
            self._conn.execute("PRAGMA user_version = 2")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def close(self) -> None:
        with self._all_lock:
            for conn in self._all:
                conn.close()
            self._all.clear()
        self._local = threading.local()

    def _username_taken(self, username: str, *, except_child: int | None = None) -> bool:
        parent = _one(self._conn, "SELECT 1 FROM parents WHERE username = ?", (username,))
        child = _one(
            self._conn,
            "SELECT 1 FROM children WHERE username = ? AND id IS NOT ?", (username, except_child)
        )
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

    def set_parent_password(self, parent_id: int, password_hash: str) -> None:
        self._conn.execute("UPDATE parents SET password_hash = ? WHERE id = ?", (password_hash, parent_id))

    def get_parent(self, parent_id: int) -> Parent | None:
        row = _one(self._conn, "SELECT * FROM parents WHERE id = ?", (parent_id,))
        return _row_to(Parent, row) if row else None

    def get_parent_by_username(self, username: str) -> Parent | None:
        row = _one(self._conn, "SELECT * FROM parents WHERE username = ?", (username,))
        return _row_to(Parent, row) if row else None

    # 孩子

    def create_child(self, parent_id: int, *, nickname: str, grade: str, username: str,
                     password_hash: str, level: str, daily_minutes_limit: int, turn_mode: str,
                     level_source: str = "default", quiet_on: bool = True) -> Child:
        if self._username_taken(username):
            raise ValueError(USERNAME_TAKEN)
        cur = self._conn.execute(
            """INSERT INTO children (parent_id, nickname, grade, username, password_hash, level,
                                     daily_minutes_limit, turn_mode, level_source, quiet_on)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (parent_id, nickname, grade, username, password_hash, level, daily_minutes_limit, turn_mode,
             level_source, quiet_on),
        )
        child = self.get_child(cur.lastrowid)
        assert child
        return child

    def get_child(self, child_id: int) -> Child | None:
        row = _one(self._conn, "SELECT * FROM children WHERE id = ?", (child_id,))
        return _row_to(Child, row) if row else None

    def get_child_by_username(self, username: str) -> Child | None:
        row = _one(self._conn, "SELECT * FROM children WHERE username = ?", (username,))
        return _row_to(Child, row) if row else None

    def get_child_of_parent(self, parent_id: int, child_id: int) -> Child | None:
        row = _one(
            self._conn,
            "SELECT * FROM children WHERE id = ? AND parent_id = ?", (child_id, parent_id)
        )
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

    def start_session(self, child_id: int, started_at: datetime, persona_id: str | None = None,
                      story_level: int | None = None) -> Session:
        cur = self._conn.execute(
            "INSERT INTO sessions (child_id, started_at, persona_id, story_level) VALUES (?, ?, ?, ?)",
            (child_id, _ts(started_at), persona_id, story_level),
        )
        return Session(id=cur.lastrowid, child_id=child_id, started_at=started_at.astimezone(UTC),
                       ended_at=None, child_speaking_ms=0, persona_id=persona_id)

    def companion_names(self, child_id: int) -> dict[str, str]:
        """孩子给每位伙伴起的名字。来回换伙伴时用它找回原来的名字。"""
        rows = self._conn.execute("SELECT persona_id, name FROM companion_names WHERE child_id = ?", (child_id,))
        return {r["persona_id"]: r["name"] for r in rows}

    def choose_persona(self, child_id: int, persona_id: str, name: str) -> Child:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO companion_names (child_id, persona_id, name) VALUES (?, ?, ?)
                   ON CONFLICT (child_id, persona_id) DO UPDATE SET name = excluded.name""",
                (child_id, persona_id, name),
            )
            conn.execute("UPDATE children SET persona_id = ?, persona_name = ? WHERE id = ?",
                         (persona_id, name, child_id))
        child = self.get_child(child_id)
        assert child is not None
        return child

    def companion_voices(self, child_id: int, provider: str) -> dict[str, str]:
        """家长给这条线路选过的伙伴音色。换线路后各自保留，换回来还在。"""
        rows = self._conn.execute(
            "SELECT persona_id, voice FROM companion_voices WHERE child_id = ? AND provider = ?", (child_id, provider)
        )
        return {r["persona_id"]: r["voice"] for r in rows}

    def set_companion_voice(self, child_id: int, persona_id: str, provider: str, voice: str | None) -> None:
        """voice 为 None 就删掉覆盖值，回到伙伴默认音色，以后改默认也跟着生效。"""
        if voice is None:
            self._conn.execute(
                "DELETE FROM companion_voices WHERE child_id = ? AND persona_id = ? AND provider = ?",
                (child_id, persona_id, provider),
            )
            return
        self._conn.execute(
            """INSERT INTO companion_voices (child_id, persona_id, provider, voice) VALUES (?, ?, ?, ?)
               ON CONFLICT (child_id, persona_id, provider) DO UPDATE SET voice = excluded.voice""",
            (child_id, persona_id, provider, voice),
        )

    def set_session_goal(self, session_id: int, goal: Goal | None) -> None:
        """微目标写在会话行上，是分析和"连续 3 次没机会"规则的唯一来源。"""
        self._conn.execute("UPDATE sessions SET goal = ? WHERE id = ?", (_goal_to_json(goal), session_id))

    def end_session(self, session_id: int, ended_at: datetime, child_speaking_ms: int) -> None:
        self._conn.execute(
            f"""UPDATE sessions SET ended_at = ?, child_speaking_ms = ?, child_turns = {_CHILD_TURNS}
               WHERE id = ? AND ended_at IS NULL""",
            (_ts(ended_at), child_speaking_ms, session_id),
        )

    def close_dangling_sessions(self) -> None:
        """进程崩溃留下的未结束会话，按最后一句转写的时间收尾，没有转写就记为零时长。"""
        self._conn.execute(
            f"""UPDATE sessions SET ended_at = COALESCE(
                   (SELECT MAX(at) FROM transcript_lines WHERE session_id = sessions.id), started_at),
                   child_turns = {_CHILD_TURNS}
               WHERE ended_at IS NULL"""
        )

    def sessions_since(self, child_id: int, since: datetime) -> list[Session]:
        """开始时间或结束时间落在 since 之后的会话，跨零点的会话也会被取到。"""
        rows = self._conn.execute(
            """SELECT * FROM sessions WHERE child_id = ?
               AND (started_at >= ? OR ended_at IS NULL OR ended_at >= ?) ORDER BY id""",
            (child_id, _ts(since), _ts(since)),
        ).fetchall()
        return [_session(r) for r in rows]

    def sessions(self, child_id: int) -> list[Session]:
        rows = self._conn.execute("SELECT * FROM sessions WHERE child_id = ? ORDER BY id", (child_id,)).fetchall()
        return [_session(r) for r in rows]

    def has_open_session(self, child_id: int) -> bool:
        return _one(self._conn, "SELECT 1 FROM sessions WHERE child_id = ? AND ended_at IS NULL LIMIT 1",
                    (child_id,)) is not None

    def latest_ended_session(self, child_id: int) -> Session | None:
        row = _one(
            self._conn,
            "SELECT * FROM sessions WHERE child_id = ? AND ended_at IS NOT NULL ORDER BY id DESC LIMIT 1",
            (child_id,),
        )
        return _session(row) if row else None

    def add_transcript_line(self, session_id: int, speaker: Speaker, text: str, at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO transcript_lines (session_id, speaker, text, at) VALUES (?, ?, ?, ?)",
            (session_id, speaker, text, _ts(at)),
        )

    def add_turn_event(self, session_id: int, kind: str, at: datetime, detail: int | None) -> None:
        self._conn.execute(
            "INSERT INTO turn_events (session_id, at, kind, detail) VALUES (?, ?, ?, ?)",
            (session_id, _ts(at), kind, detail),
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
        row = _one(
            self._conn,
            "SELECT role, user_id, expires_at FROM auth_tokens WHERE token_hash = ?", (token_hash,)
        )
        if not row or _dt(row["expires_at"]) < now_utc():
            return None
        return row["role"], row["user_id"]

    def delete_token(self, token_hash: str) -> None:
        self._conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?", (token_hash,))

    # 学习闭环：分析状态、报告、记忆发件箱、趣事集

    def children_needing_work(self) -> list[int]:
        rows = self._conn.execute(
            f"""SELECT s.child_id FROM sessions s LEFT JOIN session_analysis a ON a.session_id = s.id
                WHERE {_UNSETTLED}
                UNION SELECT child_id FROM pending_memory_ops ORDER BY 1"""
        ).fetchall()
        return [r[0] for r in rows]

    def next_retry_at(self) -> datetime | None:
        row = _one(
            self._conn,
            """SELECT MIN(t) FROM (SELECT retry_at AS t FROM session_analysis WHERE status = 'retry'
                                   UNION ALL SELECT retry_at FROM pending_memory_ops)"""
        )
        return _dt(row[0])

    def oldest_unsettled_session(self, child_id: int) -> UnsettledSession | None:
        row = _one(
            self._conn,
            f"""SELECT s.*, a.attempts AS a_attempts, a.retry_at AS a_retry_at
                FROM sessions s LEFT JOIN session_analysis a ON a.session_id = s.id
                WHERE s.child_id = ? AND {_UNSETTLED} ORDER BY s.id LIMIT 1""",
            (child_id,),
        )
        if not row:
            return None
        return UnsettledSession(_session(row), row["a_attempts"] or 0, _dt(row["a_retry_at"]))

    def has_pending_memory_ops(self, child_id: int) -> bool:
        return _one(self._conn, "SELECT 1 FROM pending_memory_ops WHERE child_id = ? LIMIT 1", (child_id,)) is not None

    def child_is_settled(self, child_id: int) -> bool:
        """这个孩子的会话都分析完了，记忆也都写进了 mem0。"""
        return self.oldest_unsettled_session(child_id) is None and not self.has_pending_memory_ops(child_id)

    def record_attempt(self, session_id: int, child_id: int, error: str, retry_at: datetime, now: datetime) -> None:
        """记一次分析失败。只记错误类别，不记转写。终态行不会被改回 retry。"""
        self._conn.execute(
            """INSERT INTO session_analysis (session_id, child_id, status, attempts, retry_at, last_error, updated_at)
               VALUES (?, ?, 'retry', 1, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET attempts = attempts + 1, retry_at = excluded.retry_at,
                   last_error = excluded.last_error, updated_at = excluded.updated_at
               WHERE status = 'retry'""",
            (session_id, child_id, _ts(retry_at), error[:200], _ts(now)),
        )

    def commit_analysis(self, report: SessionReport, ops: Sequence[MemoryOp], now: datetime,
                        stars: Sequence[Star] = ()) -> bool:
        """一个事务：终态 + 报告 + 发件箱 + 定级 + 星星。已经是终态就什么都不做，返回 False。
        结算页看到 ready 时星星一定已经落库；同一天同一种星已经有了就不再写，重放不会重复加点。"""
        with self._tx() as conn:
            row = _one(conn, "SELECT status FROM session_analysis WHERE session_id = ?",
                               (report.session_id,))
            if row and row["status"] != "retry":
                return False
            conn.execute(
                """INSERT INTO session_analysis (session_id, child_id, status, attempts, report, day, updated_at)
                   VALUES (?, ?, ?, 0, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET status = excluded.status, report = excluded.report,
                       day = excluded.day, retry_at = NULL, updated_at = excluded.updated_at""",
                (report.session_id, report.child_id, report.status, _report_to_json(report),
                 report.day.isoformat(), _ts(now)),
            )
            ordered = sorted(ops, key=lambda op: OP_ORDER[_op_name(op)])
            for seq, op in enumerate(ordered):
                conn.execute(
                    """INSERT INTO pending_memory_ops (session_id, seq, child_id, op, memory_id, text, kind)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (report.session_id, seq, report.child_id, _op_name(op), getattr(op, "memory_id", None),
                     getattr(op, "text", None), getattr(op, "kind", None)),
                )
            if report.placement:
                conn.execute(
                    "UPDATE children SET level = ?, level_source = 'placement' WHERE id = ? AND level_source = 'default'",
                    (report.placement, report.child_id),
                )
            for star in stars:
                conn.execute(
                    """INSERT OR IGNORE INTO daily_stars (child_id, day, kind, persona_id, session_id, quote, count, at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (report.child_id, star.day.isoformat(), star.kind, star.persona_id, star.session_id, star.quote,
                     star.count, _ts(now)),
                )
        return True

    def reports(self, child_id: int) -> list[SessionReport]:
        rows = self._conn.execute(
            """SELECT report FROM session_analysis WHERE child_id = ? AND status != 'retry'
               ORDER BY day, session_id""",
            (child_id,),
        ).fetchall()
        return [_report_from_json(r["report"]) for r in rows]

    def recent_goals(self, child_id: int, n: int) -> list[tuple[Goal, GoalOutcome | None]]:
        """最近 n 个带目标的已结束会话，最近的在前；结果来自报告，没分析完就是 None。"""
        rows = self._conn.execute(
            """SELECT s.goal, a.report FROM sessions s LEFT JOIN session_analysis a
                   ON a.session_id = s.id AND a.status != 'retry'
               WHERE s.child_id = ? AND s.ended_at IS NOT NULL AND s.goal IS NOT NULL
               ORDER BY s.id DESC LIMIT ?""",
            (child_id, n),
        ).fetchall()
        return [(_goal_from_json(r["goal"]),
                 _report_from_json(r["report"]).goal_outcome if r["report"] else None) for r in rows]

    def analysis_state(self, session_id: int) -> tuple[AnalysisView, SessionReport | None]:
        row = _one(self._conn, "SELECT status, report FROM session_analysis WHERE session_id = ?",
                                 (session_id,))
        if not row or row["status"] == "retry":
            return "pending", None
        report = _report_from_json(row["report"])
        return ("ready" if report.status == "analyzed" else "too_short"), report

    def pending_memory_ops(self, child_id: int, due_at: datetime) -> list[PendingOp]:
        rows = self._conn.execute(
            """SELECT * FROM pending_memory_ops WHERE child_id = ? AND (retry_at IS NULL OR retry_at <= ?)
               ORDER BY session_id, seq""",
            (child_id, _ts(due_at)),
        ).fetchall()
        return [PendingOp(r["session_id"], r["seq"], _op_from_row(r), r["attempts"]) for r in rows]

    def record_op_failure(self, session_id: int, seq: int, retry_at: datetime) -> None:
        self._conn.execute(
            "UPDATE pending_memory_ops SET attempts = attempts + 1, retry_at = ? WHERE session_id = ? AND seq = ?",
            (_ts(retry_at), session_id, seq),
        )

    def delete_memory_op(self, session_id: int, seq: int) -> None:
        self._conn.execute("DELETE FROM pending_memory_ops WHERE session_id = ? AND seq = ?", (session_id, seq))

    # 每日星星与好友等级

    def stars(self, child_id: int, since: date | None = None) -> list[Star]:
        rows = self._conn.execute(
            "SELECT * FROM daily_stars WHERE child_id = ? AND day >= ? ORDER BY day, at, kind",
            (child_id, (since or date.min).isoformat()),
        ).fetchall()
        return [Star(day=date.fromisoformat(r["day"]), kind=r["kind"], persona_id=r["persona_id"],
                     session_id=r["session_id"], quote=r["quote"], count=r["count"]) for r in rows]

    def star_points(self, child_id: int) -> dict[str, int]:
        """好友点数：每颗星给拿到它时聊天的那位伙伴 1 点。只从星星表数出来，不另存计数。"""
        rows = self._conn.execute(
            """SELECT persona_id, COUNT(*) AS n FROM daily_stars WHERE child_id = ? AND persona_id IS NOT NULL
               GROUP BY persona_id""",
            (child_id,),
        ).fetchall()
        return {r["persona_id"]: r["n"] for r in rows}

    def told_stories(self, child_id: int, persona_id: str) -> set[int]:
        """已经讲过的小故事等级。开场带了小故事、并且伙伴真的开过口的会话才算讲过，
        连接没建起来或伙伴一句没说就断了的，下次还会讲。"""
        rows = self._conn.execute(
            """SELECT DISTINCT story_level FROM sessions s
               WHERE child_id = ? AND persona_id = ? AND story_level IS NOT NULL
                 AND EXISTS (SELECT 1 FROM transcript_lines t WHERE t.session_id = s.id AND t.speaker = 'companion')""",
            (child_id, persona_id),
        ).fetchall()
        return {r["story_level"] for r in rows}

    def companion_spoke_since(self, child_id: int, since: datetime) -> bool:
        """since 之后开始的会话里伙伴有没有开过口。"""
        row = _one(
            self._conn,
            """SELECT 1 FROM sessions s WHERE child_id = ? AND started_at >= ?
                 AND EXISTS (SELECT 1 FROM transcript_lines t WHERE t.session_id = s.id AND t.speaker = 'companion')""",
            (child_id, _ts(since)),
        )
        return row is not None

    def keep_fun_card(self, child_id: int, session_id: int, title: str | None, at: datetime) -> None:
        """收进趣事集，可带孩子改过的标题。重复调用只更新标题。"""
        self._conn.execute(
            """INSERT INTO fun_card_keeps (session_id, child_id, title, kept_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET title = COALESCE(excluded.title, title)""",
            (session_id, child_id, title, _ts(at)),
        )

    def fun_card_keeps(self, child_id: int) -> dict[int, str | None]:
        """session_id → 孩子改过的标题（没改是 None）。"""
        rows = self._conn.execute(
            "SELECT session_id, title FROM fun_card_keeps WHERE child_id = ? ORDER BY session_id", (child_id,)
        ).fetchall()
        return {r["session_id"]: r["title"] for r in rows}


_CHILD_TURNS = "(SELECT COUNT(*) FROM transcript_lines WHERE session_id = sessions.id AND speaker = 'child')"
_UNSETTLED = "s.ended_at IS NOT NULL AND (a.session_id IS NULL OR a.status = 'retry')"


def _session(r: sqlite3.Row) -> Session:
    return Session(id=r["id"], child_id=r["child_id"], started_at=_dt(r["started_at"]),
                   ended_at=_dt(r["ended_at"]), child_speaking_ms=r["child_speaking_ms"],
                   child_turns=r["child_turns"], goal=_goal_from_json(r["goal"]), persona_id=r["persona_id"])


# 存储编码只在这里

def _goal_to_json(goal: Goal | None) -> str | None:
    match goal:
        case None:
            return None
        case SkillGoal(skill_id):
            return json.dumps({"kind": "skill", "skill_id": skill_id})
        case ReviewGoal(key, expression, skill_id):
            return json.dumps({"kind": "review", "review_key": key, "expression": expression, "skill_id": skill_id},
                              ensure_ascii=False)
        case PlacementGoal():
            return json.dumps({"kind": "placement"})


def _goal_from_json(raw: str | dict | None) -> Goal | None:
    if raw is None:
        return None
    data = json.loads(raw) if isinstance(raw, str) else raw
    match data["kind"]:
        case "skill":
            return SkillGoal(data["skill_id"])
        case "review":
            return ReviewGoal(data["review_key"], data["expression"], data["skill_id"])
        case "placement":
            return PlacementGoal()
    raise ValueError(f"未知的目标类型 {data['kind']}")


def _report_to_json(report: SessionReport) -> str:
    data = asdict(report)
    data["day"] = report.day.isoformat()
    data["goal"] = json.loads(_goal_to_json(report.goal)) if report.goal else None
    data["schema_version"] = REPORT_SCHEMA_VERSION
    return json.dumps(data, ensure_ascii=False)


def _report_from_json(raw: str) -> SessionReport:
    d = json.loads(raw)
    return SessionReport(
        session_id=d["session_id"], child_id=d["child_id"], day=date.fromisoformat(d["day"]), status=d["status"],
        goal=_goal_from_json(d["goal"]), goal_outcome=d["goal_outcome"],
        evidence=tuple(SkillEvidence(**e) for e in d["evidence"]),
        review_checks=tuple(ReviewCheck(**c) for c in d["review_checks"]),
        new_reviews=tuple(NewReview(**n) for n in d["new_reviews"]),
        dropped_reviews=tuple(d["dropped_reviews"]),
        fun_card=FunCard(**d["fun_card"]) if d["fun_card"] else None,
        highlight=d["highlight"], hook=d["hook"], placement=d["placement"],
        metrics=SessionMetrics(**d["metrics"]), hook_zh=d.get("hook_zh"),
    )


def _op_name(op: MemoryOp) -> str:
    match op:
        case AddMemory():
            return "add"
        case UpdateMemory():
            return "update"
        case DeleteMemory():
            return "delete"


def _op_from_row(r: sqlite3.Row) -> MemoryOp:
    match r["op"]:
        case "add":
            return AddMemory(r["text"], r["kind"])
        case "update":
            return UpdateMemory(r["memory_id"], r["text"])
        case _:
            return DeleteMemory(r["memory_id"])
