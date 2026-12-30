"""Windows file calls that Python lacks: cancellable copy, times, attributes, in-use test."""
from __future__ import annotations

import ctypes
import os
from collections.abc import Callable
from ctypes import wintypes

READ_ONLY = 0x1
_COPIED_ATTRIBUTES = 0x1 | 0x2 | 0x4 | 0x20     # read-only, hidden, system, archive
_NORMAL = 0x80
_GENERIC_READ, _GENERIC_WRITE = 0x80000000, 0x40000000
_WRITE_ATTRIBUTES = 0x100
_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000                  # needed to open folders
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_FAIL_IF_EXISTS = 0x1
_ACCESS_DENIED, _SHARING_VIOLATION, _LOCK_VIOLATION, _ABORTED = 5, 32, 33, 1235
_EPOCH_AS_FILETIME = 116444736000000000

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_PROGRESS = ctypes.WINFUNCTYPE(
    wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong,
    ctypes.c_longlong, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE, wintypes.HANDLE,
    wintypes.LPVOID)
_k.CopyFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, _PROGRESS, wintypes.LPVOID,
                           wintypes.LPVOID, wintypes.DWORD]
_k.CopyFileExW.restype = wintypes.BOOL
_k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_k.CreateFileW.restype = wintypes.HANDLE
_k.CloseHandle.argtypes = [wintypes.HANDLE]
_k.SetFileTime.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 3
_k.SetFileTime.restype = wintypes.BOOL
_k.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_k.SetFileAttributesW.restype = wintypes.BOOL


class Cancelled(Exception):
    """The user stopped the operation."""


def long_path(path: str) -> str:
    """Form of an absolute path that is not limited to 260 characters."""
    return path if path.startswith("\\\\?\\") else "\\\\?\\" + path


def _raise_last(path: str) -> None:
    code = ctypes.get_last_error()
    raise OSError(None, ctypes.FormatError(code).strip(), path, code)


def copy_file(source: str, target: str, report: Callable[[int], None],
              cancelled: Callable[[], bool]) -> None:
    """Copy one file including alternate streams. Never overwrites."""
    def on_progress(_size, done, *_rest) -> int:
        report(done)
        return 1 if cancelled() else 0  # 1: stop and delete the partial target

    if not _k.CopyFileExW(long_path(source), long_path(target), _PROGRESS(on_progress),
                          None, None, _FAIL_IF_EXISTS):
        if ctypes.get_last_error() == _ABORTED:
            raise Cancelled
        _raise_last(source)


def set_attributes(path: str, attributes: int) -> None:
    if not _k.SetFileAttributesW(long_path(path),
                                 attributes & _COPIED_ATTRIBUTES or _NORMAL):
        _raise_last(path)


def clear_read_only(path: str) -> None:
    attributes = os.stat(long_path(path), follow_symlinks=False).st_file_attributes
    if attributes & READ_ONLY:
        set_attributes(path, attributes & ~READ_ONLY)


def flush_to_disk(path: str) -> None:
    with open(long_path(path), "r+b") as file:
        os.fsync(file.fileno())


def set_times(path: str, created_ns: int, modified_ns: int) -> None:
    """Set creation and modification time of a file or folder."""
    def filetime(ns: int) -> wintypes.FILETIME:
        value = max(1, ns // 100 + _EPOCH_AS_FILETIME)
        return wintypes.FILETIME(value & 0xFFFFFFFF, value >> 32)

    handle = _k.CreateFileW(long_path(path), _WRITE_ATTRIBUTES, _SHARE_ALL, None,
                            _OPEN_EXISTING, _BACKUP_SEMANTICS, None)
    if handle == _INVALID_HANDLE:
        _raise_last(path)
    try:
        if not _k.SetFileTime(handle, ctypes.byref(filetime(created_ns)), None,
                              ctypes.byref(filetime(modified_ns))):
            _raise_last(path)
    finally:
        _k.CloseHandle(handle)


def in_use(path: str) -> bool:
    """Whether another program has the file open. Changes nothing."""
    for access in (_GENERIC_READ | _GENERIC_WRITE, _GENERIC_READ):
        handle = _k.CreateFileW(long_path(path), access, 0, None, _OPEN_EXISTING, 0, None)
        if handle != _INVALID_HANDLE:
            _k.CloseHandle(handle)
            return False
        if ctypes.get_last_error() != _ACCESS_DENIED:  # read-only files refuse write access
            break
    return ctypes.get_last_error() in (_SHARING_VIOLATION, _LOCK_VIOLATION)


# --- Recycle Bin and running programs ------------------------------------------------

class _BinInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong),
                ("i64NumItems", ctypes.c_longlong)]


class _FileOperation(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR)]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


_s = ctypes.WinDLL("shell32")
_s.SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_BinInfo)]
_s.SHEmptyRecycleBinW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]
_s.SHFileOperationW.argtypes = [ctypes.POINTER(_FileOperation)]
_k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k.Process32FirstW.argtypes = _k.Process32NextW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]


def recycle_bin(drive: str) -> tuple[int, int]:
    """(bytes, items) in this user's Recycle Bin on a drive such as "D:"."""
    info = _BinInfo(ctypes.sizeof(_BinInfo))
    if _s.SHQueryRecycleBinW(drive + "\\", ctypes.byref(info)):
        return 0, 0
    return info.i64Size, info.i64NumItems


def empty_recycle_bin(drive: str) -> None:
    if len(drive) != 2 or drive[1] != ":":
        raise ValueError(drive)     # an empty name would mean every drive
    result = _s.SHEmptyRecycleBinW(None, drive + "\\", 0x1 | 0x2 | 0x4)  # no prompts or sound
    if result and recycle_bin(drive)[1]:
        raise OSError(f"Windows could not empty the Recycle Bin (code {result & 0xFFFFFFFF:#x})")


def move_to_recycle_bin(path: str) -> None:
    """Recycle one file. Windows itself asks if it could only delete it permanently."""
    if len(path) >= 260:
        raise OSError("the path is too long for the Recycle Bin")
    ctypes.windll.ole32.CoInitializeEx(None, 0x2)
    names = ctypes.create_unicode_buffer(path + "\0")   # a list that ends with two zeros
    operation = _FileOperation(
        wFunc=3, pFrom=ctypes.cast(names, ctypes.c_void_p),
        # allow undo, no confirmation, silent, no error window, warn before a real delete
        fFlags=0x40 | 0x10 | 0x4 | 0x400 | 0x4000)
    result = _s.SHFileOperationW(ctypes.byref(operation))
    if result or operation.fAnyOperationsAborted or os.path.lexists(path):
        raise OSError("Windows could not move it to the Recycle Bin")


def running_programs() -> set[str]:
    """Lower-case names of running programs, such as "chrome.exe"."""
    snapshot = _k.CreateToolhelp32Snapshot(0x2, 0)
    if snapshot == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry))
        names = set()
        more = _k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names.add(entry.szExeFile.lower())
            more = _k.Process32NextW(snapshot, ctypes.byref(entry))
        return names
    finally:
        _k.CloseHandle(snapshot)
