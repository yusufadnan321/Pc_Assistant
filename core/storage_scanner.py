"""Read-only scan of a drive or folder. Reads names, sizes and dates, never contents."""
from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import threading
import time
from collections import defaultdict
from ctypes import wintypes
from dataclasses import dataclass, field

from core.classifier import (
    Rule, classify_file, classify_folder, classify_path, windows_access)
from core.drive_manager import DRIVE_REMOTE, drive_type

log = logging.getLogger(__name__)

MB = 1024 ** 2
LARGE_FILE = 10 * MB    # every file from this size is listed
MIN_LISTED = 1 * MB     # smallest folder, or possibly unnecessary file, that is listed
MAX_SKIPPED_LISTED = 5000

_DIRECTORY = 0x10
_SPARSE_OR_COMPRESSED = 0x200 | 0x800
_RECALL_ON_OPEN = 0x40000           # online-only: opening it would download it
_ONLINE_ONLY = 0x1000 | _RECALL_ON_OPEN | 0x400000
_LINK_TAG = 0x20000000              # reparse tags that stand in for another path

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetCompressedFileSizeW.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_kernel32.GetCompressedFileSizeW.restype = wintypes.DWORD


class ScanError(Exception):
    """The scan could not be carried out at all."""


@dataclass(frozen=True)
class Item:
    path: str
    size: int
    modified: float     # for a folder: the newest file inside
    rule: Rule
    is_folder: bool = False
    files: int = 1
    created: float = 0.0    # files only

    @property
    def name(self) -> str:
        return os.path.basename(self.path) or self.path

    @property
    def type(self) -> str:
        if self.is_folder:
            return "Folder"
        extension = os.path.splitext(self.path)[1]
        return f"{extension[1:].upper()} file" if len(extension) > 1 else "File"


@dataclass
class ScanResult:
    root: str
    include_windows: bool
    complete: bool = True               # False if stopped by the user
    finished_at: float = 0.0
    seconds: float = 0.0
    size: int = 0
    files: int = 0
    folders: int = 0
    drive_used: int | None = None       # these two only for a whole drive
    drive_free: int | None = None
    categories: dict[str, list[int]] = field(default_factory=dict)  # name -> [bytes, files]
    large_files: list[Item] = field(default_factory=list)
    findings: list[Item] = field(default_factory=list)
    children: dict[str, list[Item]] = field(default_factory=dict)   # folder -> subfolders
    skipped: list[tuple[str, str]] = field(default_factory=list)    # path, reason
    skipped_count: int = 0

    def skip(self, path: str, reason: str) -> None:
        self.skipped_count += 1
        if len(self.skipped) < MAX_SKIPPED_LISTED:
            self.skipped.append((path, reason))


@dataclass
class Progress:
    files: int = 0
    size: int = 0
    folder: str = ""


class _Node:
    __slots__ = ("path", "parent", "rule", "size", "files", "modified")

    def __init__(self, path: str, parent: int, rule: Rule):
        self.path, self.parent, self.rule = path, parent, rule
        self.size = self.files = 0
        self.modified = 0.0


def _size_on_disk(path: str, fallback: int) -> int:
    high = wintypes.DWORD()
    ctypes.set_last_error(0)
    low = _kernel32.GetCompressedFileSizeW(path, ctypes.byref(high))
    if low == 0xFFFFFFFF and ctypes.get_last_error():
        return fallback
    return (high.value << 32) + low


def _reason(exc: OSError) -> str:
    if isinstance(exc, PermissionError):
        return "Access denied"
    if isinstance(exc, FileNotFoundError):
        return "Disappeared during the scan"
    return exc.strerror or str(exc)


def _created(info: os.stat_result) -> float:
    # Python 3.12 renamed this; before that, ctime was the creation time on Windows.
    return info.st_birthtime if hasattr(info, "st_birthtime") else info.st_ctime


def _is_link(info: os.stat_result) -> bool:
    return bool(info.st_reparse_tag & _LINK_TAG)


def scan(root: str, include_windows: bool = False,
         cancel: threading.Event | None = None,
         progress: Progress | None = None) -> ScanResult:
    cancel = cancel or threading.Event()
    progress = progress or Progress()
    started = time.monotonic()
    latest_real_date = time.time() + 86400  # some files carry nonsense future dates

    root = os.path.realpath(root)
    if not re.match(r"[A-Za-z]:\\", root) or drive_type(root[:2]) == DRIVE_REMOTE:
        raise ScanError("Only folders on drives of this PC can be scanned.")
    root = root[0].upper() + root[1:]
    root_parts = tuple(p.lower() for p in root[3:].split("\\") if p)
    # Choosing a folder inside Windows is a specific request to scan it.
    skip_windows = not include_windows and root_parts[:1] != ("windows",)

    result = ScanResult(root, include_windows)
    categories = defaultdict(lambda: [0, 0])
    seen_hard_links: set[tuple[int, int]] = set()
    nodes = [_Node(root, -1, classify_path(root, True))]
    stack = [(0, root_parts)]

    while stack:
        if cancel.is_set():
            result.complete = False
            break
        index, parts = stack.pop()
        node = nodes[index]
        progress.folder = node.path
        in_windows = parts[:1] == ("windows",)
        pass_through = (skip_windows and in_windows
                        and windows_access(parts) == "partial")
        if pass_through and len(parts) == 1:
            result.skip(node.path, "System folder, only partly checked")
        try:
            # The \\?\ prefix allows paths longer than 260 characters.
            entries = os.scandir("\\\\?\\" + node.path)
        except OSError as exc:
            if index == 0:
                raise ScanError(f"{root} cannot be read: {_reason(exc)}") from exc
            result.skip(node.path, _reason(exc))
            continue
        prefix = node.path if node.path.endswith("\\") else node.path + "\\"
        with entries:
            while True:
                try:
                    entry = next(entries, None)
                except OSError as exc:
                    result.skip(node.path, _reason(exc))
                    break
                if entry is None:
                    break
                path = prefix + entry.name
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    result.skip(path, _reason(exc))
                    continue
                attributes = info.st_file_attributes
                if _is_link(info):
                    result.skip(path, "Link to another location (not followed)")
                    continue

                if attributes & _DIRECTORY:
                    child = parts + (entry.name.lower(),)
                    if (skip_windows and child[0] == "windows"
                            and windows_access(child) == "skip"):
                        continue
                    if attributes & _RECALL_ON_OPEN:
                        result.skip(path, "Online-only folder (not downloaded)")
                        continue
                    nodes.append(_Node(path, index, classify_folder(child, node.rule)))
                    stack.append((len(nodes) - 1, child))
                    continue

                if pass_through:
                    continue
                size = info.st_size
                if attributes & _ONLINE_ONLY:
                    size = 0  # the content is not on this disk
                else:
                    if size >= MIN_LISTED or in_windows:
                        # Slower, so only where shared (hard-linked) files matter.
                        try:
                            full = os.stat(entry.path, follow_symlinks=False)
                        except OSError:
                            full = None
                        if full and full.st_nlink > 1:
                            identity = (full.st_dev, full.st_ino)
                            if identity in seen_hard_links:
                                continue
                            seen_hard_links.add(identity)
                    if attributes & _SPARSE_OR_COMPRESSED:
                        size = _size_on_disk(entry.path, size)

                rule = classify_file(entry.name, node.rule)
                node.size += size
                node.files += 1
                if node.modified < info.st_mtime < latest_real_date:
                    node.modified = info.st_mtime
                total = categories[rule.category]
                total[0] += size
                total[1] += 1
                progress.files += 1
                progress.size += size
                worth_review = rule.review and rule is not node.rule
                if size >= LARGE_FILE or (worth_review and size >= MIN_LISTED):
                    item = Item(path, size, info.st_mtime, rule, created=_created(info))
                    if size >= LARGE_FILE:
                        result.large_files.append(item)
                    if worth_review:
                        result.findings.append(item)

    if not os.path.isdir(root):
        raise ScanError(f"{root} was disconnected or removed during the scan.")

    # Parents always come before their children, so going backwards adds up totals.
    children = defaultdict(list)
    for node in reversed(nodes):
        if node.parent >= 0:
            parent = nodes[node.parent]
            parent.size += node.size
            parent.files += node.files
            parent.modified = max(parent.modified, node.modified)
        if node.size < MIN_LISTED:
            continue
        item = Item(node.path, node.size, node.modified, node.rule, True, node.files)
        if node.parent >= 0:
            children[nodes[node.parent].path].append(item)
        if node.rule.review and (
                node.parent < 0 or nodes[node.parent].rule is not node.rule):
            result.findings.append(item)

    result.children = dict(children)
    result.categories = dict(categories)
    result.size, result.files = nodes[0].size, nodes[0].files
    result.folders = len(nodes)
    if not root_parts:
        try:
            usage = shutil.disk_usage(root)
            result.drive_used, result.drive_free = usage.used, usage.free
        except OSError:
            pass
    result.finished_at = time.time()
    result.seconds = time.monotonic() - started
    return result


class ScanJob:
    """Runs one scan in a background thread. Poll `running`, then read the outcome."""

    def __init__(self, root: str, include_windows: bool, save):
        self.root = root
        self.include_windows = include_windows
        self.progress = Progress()
        self.result: ScanResult | None = None
        self.error = ""
        self._save = save           # called with a complete result
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelling(self) -> bool:
        return self._cancel.is_set()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            self.result = scan(self.root, self.include_windows, self._cancel, self.progress)
        except ScanError as exc:
            self.error = str(exc)
            return
        except Exception as exc:
            log.exception("Scan failed")
            self.error = f"The scan failed: {exc}"
            return
        log.info("Scanned %s: %d files, %d not scanned, %.0f s, complete=%s",
                 self.result.root, self.result.files, self.result.skipped_count,
                 self.result.seconds, self.result.complete)
        if self.result.complete:
            try:
                self._save(self.result)
            except Exception as exc:
                log.exception("Could not save scan")
                self.error = f"The scan finished but could not be saved to history: {exc}"
