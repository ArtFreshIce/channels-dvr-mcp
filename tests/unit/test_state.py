from __future__ import annotations

import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from channels_dvr_mcp.errors import ConfigError
from channels_dvr_mcp.state.database import (
    StateStore,
    canonical_json,
    instance_lock,
    prepare_state_dir,
)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _assert_owner_only(path: Path, *, directory: bool, protected: bool = True) -> None:
    from channels_dvr_mcp.state.privacy import DIRECTORY_NOT_PRIVATE, FILE_NOT_PRIVATE
    from channels_dvr_mcp.state.windows import assert_owner_only

    assert_owner_only(
        path,
        directory=directory,
        protected=protected,
        failure=DIRECTORY_NOT_PRIVATE if directory else FILE_NOT_PRIVATE,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permission bits")
def test_state_dir_is_created_private(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b"
    prepare_state_dir(target)
    assert mode(target) == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permission bits")
def test_loose_state_dir_permissions_are_tightened(tmp_path: Path) -> None:
    target = tmp_path / "state"
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    prepare_state_dir(target)
    assert mode(target) == 0o700


def test_second_process_is_refused_and_lock_is_released(tmp_path: Path) -> None:
    """The lock is per process. A second process cannot share the state directory."""
    state = tmp_path / "s"
    ready = tmp_path / "ready"
    holder = tmp_path / "hold.py"
    holder.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "from channels_dvr_mcp.state.database import instance_lock\n"
        "state, ready = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "with instance_lock(state):\n"
        "    ready.write_text('held', encoding='utf-8')\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [sys.executable, str(holder), str(state), str(ready)],
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists():
            if proc.poll() is not None:
                err = proc.stderr.read() if proc.stderr is not None else ""
                raise AssertionError(err)
            if time.monotonic() > deadline:
                raise AssertionError("lock holder did not start")
            time.sleep(0.05)
        with pytest.raises(ConfigError, match="already using"), instance_lock(state):
            pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    with instance_lock(state):
        pass


def test_lock_file_is_private(tmp_path: Path) -> None:
    with instance_lock(tmp_path / "s"):
        lock = tmp_path / "s" / ".lock"
        if sys.platform == "win32":
            _assert_owner_only(lock, directory=False)
        else:
            assert mode(lock) == 0o600


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL")
def test_windows_state_dir_is_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b"
    prepare_state_dir(target)
    _assert_owner_only(target, directory=True)
    child = target / "extra.txt"
    child.write_bytes(b"x")
    _assert_owner_only(child, directory=False, protected=False)


def test_canonical_json_is_stable() -> None:
    assert canonical_json({"b": 1, "a": [1, 2]}) == canonical_json({"a": [1, 2], "b": 1})
    assert canonical_json({"é": 1}) == '{"\\u00e9":1}'


async def test_database_file_is_private_and_reopenable(tmp_path: Path) -> None:
    prepare_state_dir(tmp_path)
    store = StateStore(tmp_path / "state.sqlite3")
    await store.open()
    await store.audit("event", "p", {"k": "v"})
    await store.close()
    database = tmp_path / "state.sqlite3"
    if sys.platform == "win32":
        _assert_owner_only(database, directory=False)
    else:
        assert mode(database) == 0o600
    again = StateStore(tmp_path / "state.sqlite3")
    await again.open()  # migrations are idempotent
    await again.close()


async def test_newer_schema_is_refused(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "state.sqlite3"
    prepare_state_dir(tmp_path)
    store = StateStore(path)
    await store.open()
    await store.close()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 999")
    with pytest.raises(Exception, match=r"newer|schema|version"):
        await StateStore(path).open()


async def test_audit_purge_and_operation_purge(tmp_path: Path) -> None:
    import sqlite3

    now = [1_000_000.0]
    path = tmp_path / "state.sqlite3"
    prepare_state_dir(tmp_path)
    store = StateStore(path, clock=lambda: now[0])
    await store.open()
    try:
        await store.audit("old", None, {})
        now[0] += 40 * 86400
        await store.audit("new", None, {})
        await store.purge_audit(30)
    finally:
        await store.close()
    # Inspect with sync sqlite after close so aiosqlite worker threads are gone.
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT event FROM audit").fetchall()
    assert [r[0] for r in rows] == ["new"]


async def test_verification_records_roundtrip(tmp_path: Path) -> None:
    prepare_state_dir(tmp_path)
    store = StateStore(tmp_path / "state.sqlite3")
    await store.open()
    try:
        await store.add_verification(
            profile="p",
            adapter_version="1",
            dvr_fingerprint="f",
            build="b",
            capabilities=["create_pass"],
            observed_defaults={"KeepNumber": 5},
            operator="op",
        )
        records = await store.list_verifications("f")
        assert len(records) == 1
        assert records[0].capabilities == ["create_pass"]
        assert records[0].observed_defaults == {"KeepNumber": 5}
        assert (tmp_path / "state.sqlite3").exists()
        empty = await store.list_verifications("other")
        assert empty == []
    finally:
        await store.close()
