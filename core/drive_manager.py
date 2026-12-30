"""Detects drives and reports their capacity. Read-only, Windows API only."""
from __future__ import annotations

import ctypes
import os
import shutil
import string
from ctypes import wintypes
from dataclasses import dataclass

HEALTHY = "Healthy"
MODERATE = "Moderate"
WARNING = "Warning"
CRITICAL = "Critical"
UNAVAILABLE = "Unavailable"

DRIVE_REMOTE = 4
_DRIVE_TYPES = {
    2: "Removable drive",
    3: "Local disk",
    DRIVE_REMOTE: "Network drive",
    5: "CD/DVD drive",
    6: "RAM disk",
}
_SEM_FAILCRITICALERRORS = 0x0001

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetLogicalDrives.restype = wintypes.DWORD
_kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetDriveTypeW.restype = wintypes.UINT
_kernel32.GetVolumeInformationW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
]
_kernel32.GetVolumeInformationW.restype = wintypes.BOOL
_kernel32.GetSystemWindowsDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
_kernel32.GetSystemWindowsDirectoryW.restype = wintypes.UINT
_kernel32.SetThreadErrorMode.argtypes = [
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_kernel32.SetThreadErrorMode.restype = wintypes.BOOL


@dataclass(frozen=True)
class DriveInfo:
    letter: str                 # "C:"
    kind: str
    label: str = ""
    filesystem: str = ""
    serial: str = ""            # identifies the volume if letters are reassigned
    total: int = 0
    free: int = 0
    is_system: bool = False
    error: str = ""             # why capacity is unknown, if it is

    @property
    def available(self) -> bool:
        return not self.error and self.total > 0

    @property
    def used(self) -> int:
        return self.total - self.free

    @property
    def percent_used(self) -> float:
        return self.used / self.total * 100 if self.total else 0.0

    @property
    def status(self) -> str:
        return health_status(self.percent_used) if self.available else UNAVAILABLE


def health_status(percent_used: float) -> str:
    """Below 70 healthy, 70 up to 85 moderate, 85 to 95 warning, above 95 critical."""
    if percent_used < 70:
        return HEALTHY
    if percent_used < 85:
        return MODERATE
    if percent_used <= 95:
        return WARNING
    return CRITICAL


def format_size(size: int) -> str:
    """Binary units with the labels File Explorer uses (1 GB = 1024 MB)."""
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if abs(value) < 1024:
            return f"{int(value)} bytes" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.2f} TB"


def system_drive() -> str:
    """Letter of the drive Windows runs from, for example "C:"."""
    buffer = ctypes.create_unicode_buffer(260)
    if not _kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.path.splitdrive(buffer.value)[0].upper()


def drive_letters() -> list[str]:
    mask = _kernel32.GetLogicalDrives()
    return [f"{letter}:" for i, letter in enumerate(string.ascii_uppercase)
            if mask & (1 << i)]


def drive_type(letter: str) -> int:
    return _kernel32.GetDriveTypeW(letter + "\\")


def _volume_details(root: str) -> tuple[str, str, str]:
    label = ctypes.create_unicode_buffer(261)
    filesystem = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD()
    if not _kernel32.GetVolumeInformationW(
            root, label, len(label), ctypes.byref(serial), None, None,
            filesystem, len(filesystem)):
        raise ctypes.WinError(ctypes.get_last_error())
    return label.value, filesystem.value, f"{serial.value:08X}"


def read_drive(letter: str, system_letter: str) -> DriveInfo:
    """Read one drive. Problems are returned in `error`, never raised."""
    root = letter + "\\"
    kind_code = drive_type(letter)
    kind = _DRIVE_TYPES.get(kind_code, "Unknown drive")
    is_system = letter == system_letter
    if kind_code == DRIVE_REMOTE:
        # Asking for its capacity would send network traffic.
        return DriveInfo(letter, kind, is_system=is_system,
                         error="Network drives are not checked (offline app).")
    try:
        usage = shutil.disk_usage(root)
    except OSError as exc:
        return DriveInfo(letter, kind, is_system=is_system,
                         error=f"Not readable: {exc.strerror or exc}")
    try:
        label, filesystem, serial = _volume_details(root)
    except OSError:
        label = filesystem = serial = ""  # capacity is still valid without these
    return DriveInfo(letter, kind, label, filesystem, serial,
                     usage.total, usage.free, is_system)


def detect_drives() -> list[DriveInfo]:
    # Stops Windows showing "insert a disk" pop-ups for empty card readers.
    previous = wintypes.DWORD()
    changed = _kernel32.SetThreadErrorMode(
        _SEM_FAILCRITICALERRORS, ctypes.byref(previous))
    try:
        system_letter = system_drive()
        return [read_drive(letter, system_letter) for letter in drive_letters()]
    finally:
        if changed:
            _kernel32.SetThreadErrorMode(previous.value, None)
