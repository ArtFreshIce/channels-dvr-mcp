"""Owner-only ACLs and an exclusive lock for Windows.

Unix mode bits are not a privacy control here. A protected DACL grants the
current user full control and grants nobody else. A state directory also
propagates that entry to new children, so SQLite's database, wal, and shm
files stay private. The process lock is LockFileEx on the lock file.
"""

from __future__ import annotations

import ctypes
import errno
from ctypes import wintypes
from pathlib import Path
from typing import Any, NoReturn, cast

from ..errors import ConfigError

# WinDLL and get_last_error exist on Windows. The cast keeps this module
# type-checkable on macOS and Linux, where the type stubs omit those names.
_win_ctypes = cast(Any, ctypes)
_get_last_error: Any = _win_ctypes.get_last_error
_KERNEL32: Any = _win_ctypes.WinDLL("kernel32", use_last_error=True)
_ADVAPI32: Any = _win_ctypes.WinDLL("advapi32", use_last_error=True)

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SE_DACL_PRESENT = 0x0004
_SE_DACL_PROTECTED = 0x1000
_ACL_REVISION = 2
_ACL_SIZE_INFORMATION = 2
_SECURITY_DESCRIPTOR_REVISION = 1
_ACCESS_ALLOWED_ACE_TYPE = 0
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2
_INHERIT_ONLY_ACE = 0x8
_INHERIT_FLAGS = _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE
_FILE_ALL_ACCESS = 0x001F01FF
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x80
_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33

_ACE_HEADER_SIZE = 4
_ACCESS_MASK_SIZE = 4


class _AceHeader(ctypes.Structure):
    _fields_ = (
        ("AceType", wintypes.BYTE),
        ("AceFlags", wintypes.BYTE),
        ("AceSize", wintypes.WORD),
    )


class _SecurityDescriptor(ctypes.Structure):
    _fields_ = (
        ("Revision", wintypes.BYTE),
        ("Sbz1", wintypes.BYTE),
        ("Control", wintypes.WORD),
        ("Owner", ctypes.c_void_p),
        ("Group", ctypes.c_void_p),
        ("Sacl", ctypes.c_void_p),
        ("Dacl", ctypes.c_void_p),
    )


class _SecurityAttributes(ctypes.Structure):
    _fields_ = (
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    )


class _SidAndAttributes(ctypes.Structure):
    _fields_ = (
        ("Sid", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
    )


class _TokenUser(ctypes.Structure):
    _fields_ = (("User", _SidAndAttributes),)


class _AclSizeInformation(ctypes.Structure):
    _fields_ = (
        ("AceCount", wintypes.DWORD),
        ("AclBytesInUse", wintypes.DWORD),
        ("AclBytesFree", wintypes.DWORD),
    )


class _Overlapped(ctypes.Structure):
    _fields_ = (
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    )


def _bind() -> None:
    _KERNEL32.GetCurrentProcess.argtypes = ()
    _KERNEL32.GetCurrentProcess.restype = wintypes.HANDLE
    _KERNEL32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _KERNEL32.CloseHandle.restype = wintypes.BOOL
    _KERNEL32.LocalFree.argtypes = (ctypes.c_void_p,)
    _KERNEL32.LocalFree.restype = ctypes.c_void_p
    _KERNEL32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _KERNEL32.CreateFileW.restype = wintypes.HANDLE
    _KERNEL32.LockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _KERNEL32.LockFileEx.restype = wintypes.BOOL
    _KERNEL32.UnlockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _KERNEL32.UnlockFileEx.restype = wintypes.BOOL

    _ADVAPI32.OpenProcessToken.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    )
    _ADVAPI32.OpenProcessToken.restype = wintypes.BOOL
    _ADVAPI32.GetTokenInformation.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    _ADVAPI32.GetTokenInformation.restype = wintypes.BOOL
    _ADVAPI32.GetLengthSid.argtypes = (ctypes.c_void_p,)
    _ADVAPI32.GetLengthSid.restype = wintypes.DWORD
    _ADVAPI32.CopySid.argtypes = (wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)
    _ADVAPI32.CopySid.restype = wintypes.BOOL
    _ADVAPI32.EqualSid.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    _ADVAPI32.EqualSid.restype = wintypes.BOOL
    _ADVAPI32.IsValidSid.argtypes = (ctypes.c_void_p,)
    _ADVAPI32.IsValidSid.restype = wintypes.BOOL
    _ADVAPI32.InitializeAcl.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD)
    _ADVAPI32.InitializeAcl.restype = wintypes.BOOL
    _ADVAPI32.AddAccessAllowedAceEx.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    )
    _ADVAPI32.AddAccessAllowedAceEx.restype = wintypes.BOOL
    _ADVAPI32.InitializeSecurityDescriptor.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    _ADVAPI32.InitializeSecurityDescriptor.restype = wintypes.BOOL
    _ADVAPI32.SetSecurityDescriptorDacl.argtypes = (
        ctypes.c_void_p,
        wintypes.BOOL,
        ctypes.c_void_p,
        wintypes.BOOL,
    )
    _ADVAPI32.SetSecurityDescriptorDacl.restype = wintypes.BOOL
    _ADVAPI32.SetNamedSecurityInfoW.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    _ADVAPI32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _ADVAPI32.GetNamedSecurityInfoW.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    )
    _ADVAPI32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _ADVAPI32.GetSecurityDescriptorControl.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    )
    _ADVAPI32.GetSecurityDescriptorControl.restype = wintypes.BOOL
    _ADVAPI32.GetAclInformation.argtypes = (
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    _ADVAPI32.GetAclInformation.restype = wintypes.BOOL
    _ADVAPI32.GetAce.argtypes = (
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    )
    _ADVAPI32.GetAce.restype = wintypes.BOOL


_bind()


def _invoke(func: Any, *args: Any) -> Any:
    return func(*args)


def _absolute(path: Path) -> str:
    return str(path.resolve())


def _win_error(winerr: int, what: str) -> OSError:
    return OSError(0, what, None, winerr)


def _raise_busy_or_os(winerr: int, what: str, failure: str) -> NoReturn:
    if winerr in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
        raise BlockingIOError(errno.EWOULDBLOCK, what)
    if winerr == _ERROR_ACCESS_DENIED:
        raise ConfigError(failure) from _win_error(winerr, what)
    raise _win_error(winerr, what)


def _invalid_handle(handle: int) -> bool:
    width = ctypes.sizeof(ctypes.c_void_p) * 8
    return handle in (-1, (1 << width) - 1)


class _WindowsLock:
    """Holds a LockFileEx lease. release() unlocks and closes the handle."""

    def __init__(self, handle: int) -> None:
        self._handle = handle
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        overlapped = _Overlapped()
        try:
            _invoke(
                _KERNEL32.UnlockFileEx,
                self._handle,
                0,
                0xFFFFFFFF,
                0xFFFFFFFF,
                ctypes.byref(overlapped),
            )
        finally:
            _invoke(_KERNEL32.CloseHandle, self._handle)


def _current_user_sid() -> ctypes.Array[ctypes.c_char]:
    token = wintypes.HANDLE()
    process = _invoke(_KERNEL32.GetCurrentProcess)
    if not _invoke(_ADVAPI32.OpenProcessToken, process, _TOKEN_QUERY, ctypes.byref(token)):
        raise _win_error(_get_last_error(), "OpenProcessToken")
    try:
        needed = wintypes.DWORD(0)
        _invoke(
            _ADVAPI32.GetTokenInformation,
            token,
            _TOKEN_USER,
            None,
            0,
            ctypes.byref(needed),
        )
        if needed.value <= 0:
            raise _win_error(_get_last_error(), "GetTokenInformation")
        buffer = ctypes.create_string_buffer(needed.value)
        if not _invoke(
            _ADVAPI32.GetTokenInformation,
            token,
            _TOKEN_USER,
            buffer,
            needed,
            ctypes.byref(needed),
        ):
            raise _win_error(_get_last_error(), "GetTokenInformation")
        user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        length = int(_invoke(_ADVAPI32.GetLengthSid, user.User.Sid))
        if length <= 0:
            raise _win_error(_get_last_error(), "GetLengthSid")
        copied = ctypes.create_string_buffer(length)
        if not _invoke(_ADVAPI32.CopySid, length, copied, user.User.Sid):
            raise _win_error(_get_last_error(), "CopySid")
        if not _invoke(_ADVAPI32.IsValidSid, copied):
            raise _win_error(_get_last_error(), "IsValidSid")
        return copied
    finally:
        _invoke(_KERNEL32.CloseHandle, token)


def _build_acl(sid: ctypes.Array[ctypes.c_char], *, inherit: bool) -> ctypes.Array[ctypes.c_char]:
    sid_len = ctypes.sizeof(sid)
    acl_size = 8 + _ACE_HEADER_SIZE + _ACCESS_MASK_SIZE + sid_len + 64
    acl = ctypes.create_string_buffer(acl_size)
    if not _invoke(_ADVAPI32.InitializeAcl, acl, acl_size, _ACL_REVISION):
        raise _win_error(_get_last_error(), "InitializeAcl")
    flags = _INHERIT_FLAGS if inherit else 0
    if not _invoke(
        _ADVAPI32.AddAccessAllowedAceEx,
        acl,
        _ACL_REVISION,
        flags,
        _FILE_ALL_ACCESS,
        sid,
    ):
        raise _win_error(_get_last_error(), "AddAccessAllowedAceEx")
    return acl


def _apply_dacl(
    path: Path, sid: ctypes.Array[ctypes.c_char], *, inherit: bool, failure: str
) -> None:
    acl = _build_acl(sid, inherit=inherit)
    status = _invoke(
        _ADVAPI32.SetNamedSecurityInfoW,
        _absolute(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION
        | _DACL_SECURITY_INFORMATION
        | _PROTECTED_DACL_SECURITY_INFORMATION,
        sid,
        None,
        acl,
        None,
    )
    if not isinstance(status, int) or status != 0:
        code = status if isinstance(status, int) else _get_last_error()
        raise ConfigError(failure) from _win_error(code, "SetNamedSecurityInfoW")


class _BirthSecurity:
    """Security descriptor kept alive for the duration of CreateFileW."""

    def __init__(self, *, inherit: bool) -> None:
        self.sid = _current_user_sid()
        self.acl = _build_acl(self.sid, inherit=inherit)
        self.sd = _SecurityDescriptor()
        if not _invoke(
            _ADVAPI32.InitializeSecurityDescriptor,
            ctypes.byref(self.sd),
            _SECURITY_DESCRIPTOR_REVISION,
        ):
            raise _win_error(_get_last_error(), "InitializeSecurityDescriptor")
        if not _invoke(
            _ADVAPI32.SetSecurityDescriptorDacl,
            ctypes.byref(self.sd),
            True,
            ctypes.addressof(self.acl),
            False,
        ):
            raise _win_error(_get_last_error(), "SetSecurityDescriptorDacl")
        self.sa = _SecurityAttributes()
        self.sa.nLength = ctypes.sizeof(self.sa)
        self.sa.lpSecurityDescriptor = ctypes.addressof(self.sd)
        self.sa.bInheritHandle = False


def _open_handle(path: Path, *, failure: str) -> int:
    birth = _BirthSecurity(inherit=False)
    raw = _invoke(
        _KERNEL32.CreateFileW,
        _absolute(path),
        _GENERIC_READ | _GENERIC_WRITE,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        ctypes.byref(birth.sa),
        _OPEN_ALWAYS,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if isinstance(raw, int) and not _invalid_handle(raw):
        return raw
    _raise_busy_or_os(_get_last_error(), "CreateFileW", failure)


def _lock_handle(handle: int, failure: str) -> None:
    overlapped = _Overlapped()
    ok = _invoke(
        _KERNEL32.LockFileEx,
        handle,
        _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
        0,
        0xFFFFFFFF,
        0xFFFFFFFF,
        ctypes.byref(overlapped),
    )
    if not ok:
        _raise_busy_or_os(_get_last_error(), "LockFileEx", failure)


def assert_owner_only(
    path: Path,
    *,
    directory: bool,
    protected: bool,
    failure: str,
) -> None:
    """Raise ConfigError unless the DACL grants only the current user full control."""
    sid = _current_user_sid()
    owner = ctypes.c_void_p()
    group = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    sacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    status = _invoke(
        _ADVAPI32.GetNamedSecurityInfoW,
        _absolute(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        ctypes.byref(group),
        ctypes.byref(dacl),
        ctypes.byref(sacl),
        ctypes.byref(descriptor),
    )
    if not isinstance(status, int) or status != 0:
        code = status if isinstance(status, int) else _get_last_error()
        raise ConfigError(failure) from _win_error(code, "GetNamedSecurityInfoW")
    try:
        _assert_descriptor(
            descriptor,
            owner,
            dacl,
            sid,
            directory=directory,
            protected=protected,
            failure=failure,
        )
    finally:
        if descriptor.value:
            _invoke(_KERNEL32.LocalFree, descriptor)


def _assert_descriptor(
    descriptor: ctypes.c_void_p,
    owner: ctypes.c_void_p,
    dacl: ctypes.c_void_p,
    sid: ctypes.Array[ctypes.c_char],
    *,
    directory: bool,
    protected: bool,
    failure: str,
) -> None:
    control = wintypes.WORD()
    revision = wintypes.DWORD()
    if not _invoke(
        _ADVAPI32.GetSecurityDescriptorControl,
        descriptor,
        ctypes.byref(control),
        ctypes.byref(revision),
    ):
        raise ConfigError(failure) from _win_error(
            _get_last_error(), "GetSecurityDescriptorControl"
        )
    if not (control.value & _SE_DACL_PRESENT):
        raise ConfigError(failure)
    if protected and not (control.value & _SE_DACL_PROTECTED):
        raise ConfigError(failure)
    if not owner.value or not _invoke(_ADVAPI32.EqualSid, owner, sid):
        raise ConfigError(failure)
    if not dacl.value:
        raise ConfigError(failure)
    info = _AclSizeInformation()
    if not _invoke(
        _ADVAPI32.GetAclInformation,
        dacl,
        ctypes.byref(info),
        ctypes.sizeof(info),
        _ACL_SIZE_INFORMATION,
    ):
        raise ConfigError(failure) from _win_error(_get_last_error(), "GetAclInformation")
    granting = 0
    inheritable = False
    for index in range(int(info.AceCount)):
        ace = ctypes.c_void_p()
        if not _invoke(_ADVAPI32.GetAce, dacl, index, ctypes.byref(ace)) or ace.value is None:
            raise ConfigError(failure) from _win_error(_get_last_error(), "GetAce")
        header = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents
        if header.AceType != _ACCESS_ALLOWED_ACE_TYPE:
            raise ConfigError(failure)
        if header.AceFlags & _INHERIT_ONLY_ACE:
            continue
        mask = ctypes.c_uint32.from_address(ace.value + _ACE_HEADER_SIZE).value
        ace_sid = ace.value + _ACE_HEADER_SIZE + _ACCESS_MASK_SIZE
        if not _invoke(_ADVAPI32.EqualSid, ace_sid, sid):
            raise ConfigError(failure)
        if (mask & _FILE_ALL_ACCESS) != _FILE_ALL_ACCESS:
            raise ConfigError(failure)
        granting += 1
        if (header.AceFlags & _INHERIT_FLAGS) == _INHERIT_FLAGS:
            inheritable = True
    if granting < 1:
        raise ConfigError(failure)
    if directory and not inheritable:
        raise ConfigError(failure)


def ensure_private_directory(path: Path, *, failure: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise ConfigError(failure)
    sid = _current_user_sid()
    _apply_dacl(path, sid, inherit=True, failure=failure)
    assert_owner_only(path, directory=True, protected=True, failure=failure)


def ensure_private_file(path: Path, *, failure: str) -> None:
    if not path.exists():
        return
    sid = _current_user_sid()
    _apply_dacl(path, sid, inherit=False, failure=failure)
    assert_owner_only(path, directory=False, protected=True, failure=failure)


def create_private_file(path: Path, *, failure: str) -> None:
    """Create the file if needed, without truncating, and restrict it to this user."""
    handle = _open_handle(path, failure=failure)
    _invoke(_KERNEL32.CloseHandle, handle)
    ensure_private_file(path, failure=failure)


def acquire_lock(path: Path, *, failure: str) -> _WindowsLock:
    handle = _open_handle(path, failure=failure)
    try:
        ensure_private_file(path, failure=failure)
        _lock_handle(handle, failure)
    except Exception:
        _invoke(_KERNEL32.CloseHandle, handle)
        raise
    return _WindowsLock(handle)
