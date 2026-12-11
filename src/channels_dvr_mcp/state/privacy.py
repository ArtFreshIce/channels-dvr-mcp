"""Make a state directory private to the current user, and lock it to one process.

macOS and Linux use mode 0700 for the directory and 0600 for the files.
Windows uses a protected owner-only ACL (see windows.py). The lock is
fcntl.flock on Unix and LockFileEx on Windows.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Protocol

from ..errors import ConfigError

DIRECTORY_NOT_PRIVATE = "state_dir must be private to this user and could not be made private."
FILE_NOT_PRIVATE = "state file must be private to this user and could not be made private."


class HeldLock(Protocol):
    def release(self) -> None: ...


class _PosixLock:
    def __init__(self, fd: int) -> None:
        self._fd = fd

    def release(self) -> None:
        import fcntl

        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)


def ensure_private_directory(path: Path) -> None:
    """Create the directory or tighten an existing one so only this user can use it."""
    if sys.platform == "win32":
        from .windows import ensure_private_directory as win_directory

        win_directory(path, failure=DIRECTORY_NOT_PRIVATE)
        return
    old = os.umask(0o077)
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    finally:
        os.umask(old)
    if not path.is_dir():
        raise ConfigError(DIRECTORY_NOT_PRIVATE)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        try:
            path.chmod(0o700)
        except OSError as exc:
            raise ConfigError(DIRECTORY_NOT_PRIVATE) from exc
        mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ConfigError(DIRECTORY_NOT_PRIVATE)


def ensure_private_file(path: Path) -> None:
    """Tighten an existing file. Missing files are left for the caller to create."""
    if sys.platform == "win32":
        from .windows import ensure_private_file as win_file

        win_file(path, failure=FILE_NOT_PRIVATE)
        return
    if not path.is_file():
        return
    try:
        path.chmod(0o600)
    except OSError as exc:
        raise ConfigError(FILE_NOT_PRIVATE) from exc
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ConfigError(FILE_NOT_PRIVATE)


def create_private_file(path: Path) -> None:
    """Create a file without truncating it, then restrict it to this user."""
    if sys.platform == "win32":
        from .windows import create_private_file as win_create

        win_create(path, failure=FILE_NOT_PRIVATE)
        return
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    os.close(fd)
    ensure_private_file(path)


def ensure_private_database(path: Path) -> None:
    """Restrict the database and any WAL siblings SQLite has already created."""
    ensure_private_file(path)
    for suffix in ("-wal", "-shm"):
        sibling = Path(f"{path}{suffix}")
        if sibling.is_file():
            ensure_private_file(sibling)


def acquire_lock(path: Path) -> HeldLock:
    """Take a non-blocking exclusive lock. Raises BlockingIOError when it is busy."""
    if sys.platform == "win32":
        from .windows import acquire_lock as win_lock

        return win_lock(path, failure=FILE_NOT_PRIVATE)
    import fcntl

    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        ensure_private_file(path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        os.close(fd)
        raise
    return _PosixLock(fd)
