"""SQLite state: plans, approvals, operation journal, audit and verification records.

DESIGN.md sections 4, 6.3 and 7.2. The database holds intent and decisions, never the library.
It lives on a single local volume (WAL), with a 0700 directory and 0600 files. One process owns
a state directory (an exclusive lock file); transactions never span network I/O.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import stat
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from ..errors import ConfigError

SCHEMA_VERSION = 1

_MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE plans (
        id TEXT PRIMARY KEY,
        principal TEXT NOT NULL,
        dvr_fingerprint TEXT NOT NULL,
        action TEXT NOT NULL,
        body_json TEXT NOT NULL,
        body_hash TEXT NOT NULL,
        result_json TEXT NOT NULL,
        revision_hash TEXT NOT NULL,
        dup_hash TEXT NOT NULL,
        state TEXT NOT NULL,
        executable INTEGER NOT NULL,
        blockers_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        approved_at REAL,
        approver TEXT,
        approval_json TEXT
    );
    CREATE INDEX plans_state ON plans(state);
    CREATE TABLE operations (
        id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(id),
        principal TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        action TEXT NOT NULL,
        state TEXT NOT NULL,
        result_json TEXT,
        dvr_fingerprint TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        UNIQUE (principal, idempotency_key)
    );
    CREATE INDEX operations_state ON operations(state);
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        principal TEXT,
        event TEXT NOT NULL,
        detail_json TEXT NOT NULL
    );
    CREATE INDEX audit_ts ON audit(ts);
    CREATE TABLE verifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile TEXT NOT NULL,
        adapter_version TEXT NOT NULL,
        dvr_fingerprint TEXT NOT NULL,
        build TEXT,
        capabilities_json TEXT NOT NULL,
        observed_defaults_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        operator TEXT NOT NULL
    );
    """,
}
LATEST_VERSION = max(_MIGRATIONS)

UNRESOLVED_STATES = ("executing", "unknown")
MAX_AUDIT_ROWS = 100_000


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


@dataclass(frozen=True)
class PlanRow:
    id: str
    principal: str
    dvr_fingerprint: str
    action: str
    body_json: str
    body_hash: str
    result_json: str
    revision_hash: str
    dup_hash: str
    state: str
    executable: bool
    blockers: list[str]
    created_at: float
    expires_at: float
    approved_at: float | None
    approver: str | None
    approval: dict[str, Any] | None

    @property
    def body(self) -> dict[str, Any]:
        loaded = json.loads(self.body_json)
        assert isinstance(loaded, dict)
        return loaded

    @property
    def result(self) -> dict[str, Any]:
        loaded = json.loads(self.result_json)
        assert isinstance(loaded, dict)
        return loaded


@dataclass(frozen=True)
class OperationRow:
    id: str
    plan_id: str
    principal: str
    idempotency_key: str
    request_hash: str
    action: str
    state: str
    result: dict[str, Any] | None
    dvr_fingerprint: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class VerificationRow:
    id: int
    profile: str
    adapter_version: str
    dvr_fingerprint: str
    build: str | None
    capabilities: list[str]
    observed_defaults: dict[str, Any]
    created_at: float
    operator: str


def _plan(row: aiosqlite.Row) -> PlanRow:
    return PlanRow(
        id=row["id"],
        principal=row["principal"],
        dvr_fingerprint=row["dvr_fingerprint"],
        action=row["action"],
        body_json=row["body_json"],
        body_hash=row["body_hash"],
        result_json=row["result_json"],
        revision_hash=row["revision_hash"],
        dup_hash=row["dup_hash"],
        state=row["state"],
        executable=bool(row["executable"]),
        blockers=json.loads(row["blockers_json"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        approved_at=row["approved_at"],
        approver=row["approver"],
        approval=json.loads(row["approval_json"]) if row["approval_json"] else None,
    )


def _op(row: aiosqlite.Row) -> OperationRow:
    return OperationRow(
        id=row["id"],
        plan_id=row["plan_id"],
        principal=row["principal"],
        idempotency_key=row["idempotency_key"],
        request_hash=row["request_hash"],
        action=row["action"],
        state=row["state"],
        result=json.loads(row["result_json"]) if row["result_json"] else None,
        dvr_fingerprint=row["dvr_fingerprint"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def prepare_state_dir(path: Path) -> None:
    """Create the state directory (0700) or tighten an existing one we own."""
    old = os.umask(0o077)
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    finally:
        os.umask(old)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        try:
            path.chmod(0o700)
        except OSError as exc:
            raise ConfigError("state_dir must be private (0700) and could not be fixed.") from exc


@contextlib.contextmanager
def instance_lock(state_dir: Path) -> Any:
    """Exclusive per-state-directory lock: one server process per state database."""
    prepare_state_dir(state_dir)
    lock_path = state_dir / ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise ConfigError(
            "Another Channels server is already using this state directory. Quit that app, or "
            "set state_dir to a different absolute folder for this one. One folder serves one process."
        ) from None
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class StateStore:
    """Async persistence. A single connection guarded by a lock keeps transactions atomic."""

    def __init__(self, path: Path, clock: Any = time.time) -> None:
        self._path = path
        self._clock = clock
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("state store is not open")
        return self._db

    async def open(self) -> None:
        prepare_state_dir(self._path.parent)
        old = os.umask(0o077)
        try:
            self._db = await aiosqlite.connect(self._path, isolation_level=None)
        finally:
            os.umask(old)
        self._db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA journal_mode=WAL")
        await self.db.execute("PRAGMA foreign_keys=ON")
        await self.db.execute("PRAGMA busy_timeout=5000")
        await self.db.execute("PRAGMA synchronous=FULL")
        await self._migrate()
        with contextlib.suppress(OSError):
            self._path.chmod(0o600)

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def _migrate(self) -> None:
        async with self.db.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        current = int(row[0]) if row else 0
        if current > LATEST_VERSION:
            raise ConfigError(
                "state database was written by a newer version; refusing to downgrade it."
            )
        if current == LATEST_VERSION:
            return
        await self.db.execute("BEGIN IMMEDIATE")
        try:
            for version in range(current + 1, LATEST_VERSION + 1):
                for statement in _MIGRATIONS[version].split(";"):
                    if statement.strip():
                        await self.db.execute(statement)
                await self.db.execute(f"PRAGMA user_version={version}")
            await self.db.execute("COMMIT")
        except BaseException:
            await self.db.execute("ROLLBACK")
            raise

    @contextlib.asynccontextmanager
    async def _tx(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._lock:
            await self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                await self.db.execute("ROLLBACK")
                raise
            else:
                await self.db.execute("COMMIT")

    # -- startup recovery ----------------------------------------------------------------

    async def recover_on_start(self) -> dict[str, int]:
        """Invalidate open plans/approvals and mark in-flight writes unknown (never resubmit)."""
        now = self._clock()
        async with self._tx() as db:
            cur = await db.execute(
                "UPDATE plans SET state='expired' WHERE state IN ('prepared','approved')"
            )
            plans = cur.rowcount
            cur = await db.execute(
                "UPDATE operations SET state='unknown', updated_at=? WHERE state='executing'",
                (now,),
            )
            ops = cur.rowcount
        return {"plans_invalidated": plans, "operations_marked_unknown": ops}

    # -- plans ---------------------------------------------------------------------------

    async def create_plan(
        self,
        *,
        plan_id: str,
        principal: str,
        dvr_fingerprint: str,
        action: str,
        body: dict[str, Any],
        body_hash: str,
        result: dict[str, Any],
        revision_hash: str,
        dup_hash: str,
        executable: bool,
        blockers: list[str],
        created_at: float,
        expires_at: float,
    ) -> None:
        async with self._tx() as db:
            await db.execute(
                "INSERT INTO plans (id, principal, dvr_fingerprint, action, body_json, body_hash,"
                " result_json, revision_hash, dup_hash, state, executable, blockers_json,"
                " created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,'prepared',?,?,?,?)",
                (
                    plan_id,
                    principal,
                    dvr_fingerprint,
                    action,
                    canonical_json(body),
                    body_hash,
                    canonical_json(result),
                    revision_hash,
                    dup_hash,
                    int(executable),
                    canonical_json(blockers),
                    created_at,
                    expires_at,
                ),
            )

    async def get_plan(self, plan_id: str) -> PlanRow | None:
        async with self._lock, self.db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)) as cur:
            row = await cur.fetchone()
        return _plan(row) if row else None

    async def list_plans(self, states: tuple[str, ...] = ("prepared", "approved")) -> list[PlanRow]:
        marks = ",".join("?" for _ in states)
        async with (
            self._lock,
            self.db.execute(
                f"SELECT * FROM plans WHERE state IN ({marks}) ORDER BY created_at DESC LIMIT 200",  # noqa: S608
                states,
            ) as cur,
        ):
            rows = await cur.fetchall()
        return [_plan(r) for r in rows]

    async def expire_plans(self) -> int:
        now = self._clock()
        async with self._tx() as db:
            cur = await db.execute(
                "UPDATE plans SET state='expired' WHERE state IN ('prepared','approved')"
                " AND expires_at<=?",
                (now,),
            )
            return cur.rowcount

    async def approve_plan(self, plan_id: str, approver: str, approval: dict[str, Any]) -> bool:
        """Atomically move prepared -> approved if still valid. One-time; no expiry extension."""
        now = self._clock()
        async with self._tx() as db:
            cur = await db.execute(
                "UPDATE plans SET state='approved', approved_at=?, approver=?, approval_json=?"
                " WHERE id=? AND state='prepared' AND expires_at>? AND executable=1",
                (now, approver, canonical_json(approval), plan_id, now),
            )
            return cur.rowcount == 1

    async def set_plan_state(self, plan_id: str, state: str, only_from: tuple[str, ...]) -> bool:
        marks = ",".join("?" for _ in only_from)
        async with self._tx() as db:
            cur = await db.execute(
                f"UPDATE plans SET state=? WHERE id=? AND state IN ({marks})",  # noqa: S608
                (state, plan_id, *only_from),
            )
            return cur.rowcount == 1

    # -- operations ----------------------------------------------------------------------

    async def begin_execution(
        self,
        *,
        plan_id: str,
        principal: str,
        idempotency_key: str,
        request_hash: str,
        operation_id: str,
        action: str,
        dvr_fingerprint: str,
        initial_result: dict[str, Any] | None = None,
    ) -> tuple[str, OperationRow | None]:
        """Atomically replay/conflict-check, check for unresolved ops, consume the approval and
        journal ``executing``. Returns (outcome, operation) where outcome is one of
        ``started``, ``replay``, ``conflict``, ``blocked`` or ``not_approved``.
        """
        now = self._clock()
        async with self._tx() as db:
            async with db.execute(
                "SELECT * FROM operations WHERE principal=? AND idempotency_key=?",
                (principal, idempotency_key),
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None:
                op = _op(existing)
                return ("replay" if op.request_hash == request_hash else "conflict"), op
            async with db.execute(
                "SELECT * FROM operations WHERE dvr_fingerprint=? AND state IN ('executing','unknown')"
                " LIMIT 1",
                (dvr_fingerprint,),
            ) as cur:
                blocking = await cur.fetchone()
            if blocking is not None:
                return "blocked", _op(blocking)
            cur2 = await db.execute(
                "UPDATE plans SET state='consumed' WHERE id=? AND state='approved' AND expires_at>?",
                (plan_id, now),
            )
            if cur2.rowcount != 1:
                return "not_approved", None
            await db.execute(
                "INSERT INTO operations (id, plan_id, principal, idempotency_key, request_hash,"
                " action, state, result_json, dvr_fingerprint, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,'executing',?,?,?,?)",
                (
                    operation_id,
                    plan_id,
                    principal,
                    idempotency_key,
                    request_hash,
                    action,
                    canonical_json(initial_result) if initial_result is not None else None,
                    dvr_fingerprint,
                    now,
                    now,
                ),
            )
            async with db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)) as cur:
                row = await cur.fetchone()
        assert row is not None
        return "started", _op(row)

    async def finish_operation(
        self, operation_id: str, state: str, result: dict[str, Any] | None
    ) -> bool:
        """Transition an operation out of ``executing``/``unknown``. Returns whether a row moved.

        Terminal outcomes cannot be overwritten by a late finish (CAS), so reconcile vs CLI
        resolve cannot clobber each other arbitrarily.
        """
        async with self._tx() as db:
            cur = await db.execute(
                "UPDATE operations SET state=?, result_json=?, updated_at=? "
                "WHERE id=? AND state IN ('executing','unknown')",
                (
                    state,
                    canonical_json(result) if result is not None else None,
                    self._clock(),
                    operation_id,
                ),
            )
            return cur.rowcount == 1

    async def find_operation(self, principal: str, idempotency_key: str) -> OperationRow | None:
        async with (
            self._lock,
            self.db.execute(
                "SELECT * FROM operations WHERE principal=? AND idempotency_key=?",
                (principal, idempotency_key),
            ) as cur,
        ):
            row = await cur.fetchone()
        return _op(row) if row else None

    async def get_operation(self, operation_id: str) -> OperationRow | None:
        async with (
            self._lock,
            self.db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)) as cur,
        ):
            row = await cur.fetchone()
        return _op(row) if row else None

    async def list_operations(self, limit: int = 50) -> list[OperationRow]:
        async with (
            self._lock,
            self.db.execute(
                "SELECT * FROM operations ORDER BY created_at DESC LIMIT ?", (limit,)
            ) as cur,
        ):
            rows = await cur.fetchall()
        return [_op(r) for r in rows]

    async def purge_old_operations(self, retention_seconds: float) -> int:
        """Operation keys are retained 30 days (DESIGN.md 7.2); unresolved ops are kept."""
        cutoff = self._clock() - retention_seconds
        async with self._tx() as db:
            cur = await db.execute(
                "DELETE FROM operations WHERE updated_at<? AND state NOT IN ('executing','unknown')",
                (cutoff,),
            )
            return cur.rowcount

    # -- audit ---------------------------------------------------------------------------

    async def audit(self, event: str, principal: str | None, detail: dict[str, Any]) -> None:
        async with self._tx() as db:
            await db.execute(
                "INSERT INTO audit (ts, principal, event, detail_json) VALUES (?,?,?,?)",
                (self._clock(), principal, event, canonical_json(detail)),
            )

    async def purge_audit(self, retention_days: int) -> int:
        cutoff = self._clock() - retention_days * 86400
        async with self._tx() as db:
            cur = await db.execute("DELETE FROM audit WHERE ts<?", (cutoff,))
            removed = cur.rowcount
            cur = await db.execute(
                "DELETE FROM audit WHERE id <= (SELECT MAX(id) FROM audit) - ?", (MAX_AUDIT_ROWS,)
            )
            return removed + cur.rowcount

    async def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        async with (
            self._lock,
            self.db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)) as cur,
        ):
            rows = await cur.fetchall()
        return [
            {
                "ts": r["ts"],
                "principal": r["principal"],
                "event": r["event"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]

    # -- verification records -------------------------------------------------------------

    async def add_verification(
        self,
        *,
        profile: str,
        adapter_version: str,
        dvr_fingerprint: str,
        build: str | None,
        capabilities: list[str],
        observed_defaults: dict[str, Any],
        operator: str,
    ) -> None:
        async with self._tx() as db:
            await db.execute(
                "INSERT INTO verifications (profile, adapter_version, dvr_fingerprint, build,"
                " capabilities_json, observed_defaults_json, created_at, operator)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (
                    profile,
                    adapter_version,
                    dvr_fingerprint,
                    build,
                    canonical_json(sorted(capabilities)),
                    canonical_json(observed_defaults),
                    self._clock(),
                    operator,
                ),
            )

    async def list_verifications(self, dvr_fingerprint: str) -> list[VerificationRow]:
        async with (
            self._lock,
            self.db.execute(
                "SELECT * FROM verifications WHERE dvr_fingerprint=? ORDER BY id DESC",
                (dvr_fingerprint,),
            ) as cur,
        ):
            rows = await cur.fetchall()
        return [
            VerificationRow(
                id=r["id"],
                profile=r["profile"],
                adapter_version=r["adapter_version"],
                dvr_fingerprint=r["dvr_fingerprint"],
                build=r["build"],
                capabilities=json.loads(r["capabilities_json"]),
                observed_defaults=json.loads(r["observed_defaults_json"]),
                created_at=r["created_at"],
                operator=r["operator"],
            )
            for r in rows
        ]

    async def delete_verifications(self, dvr_fingerprint: str) -> int:
        async with self._tx() as db:
            cur = await db.execute(
                "DELETE FROM verifications WHERE dvr_fingerprint=?", (dvr_fingerprint,)
            )
            return cur.rowcount
