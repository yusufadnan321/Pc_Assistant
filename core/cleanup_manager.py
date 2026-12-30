"""Finds and removes disposable files, from a fixed list of known places only.

Temporary files and caches are deleted. Files of the user (old installers) only ever go
to the Recycle Bin.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from dataclasses import dataclass, field

from core import safety, winfile
from core.classifier import LOW, MEDIUM
from core.drive_manager import detect_drives, format_size
from core.file_manager import DONE, FAILED, PARTLY, WORKING, Task, explain
from core.safety import Refused
from core.winfile import Cancelled, clear_read_only, in_use, long_path

log = logging.getLogger(__name__)

CLEAN = "Clean up"
DELETE, RECYCLE, EMPTY_BIN = "delete", "recycle", "empty bin"
TEMP_DAYS = 7           # temporary items must be untouched for this long
INSTALLER_DAYS = 30
MIN_SIZE = 1024 ** 2    # smaller finds are not worth listing
_LINK_TAG = 0x20000000
_INSTALLERS = (".exe", ".msi", ".msix", ".msixbundle", ".appx", ".iso")

# name, program, folder below Local AppData
_CHROMIUM = [
    ("Google Chrome", "chrome.exe", r"Google\Chrome\User Data"),
    ("Microsoft Edge", "msedge.exe", r"Microsoft\Edge\User Data"),
    ("Brave", "brave.exe", r"BraveSoftware\Brave-Browser\User Data"),
    ("Vivaldi", "vivaldi.exe", r"Vivaldi\User Data"),
]
_BROWSER_CACHES = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
                   "DawnWebGPUCache", "ShaderCache", "GrShaderCache")
# name, program, folder below Roaming AppData, cache folders
_ELECTRON = ("Cache", "Code Cache", "GPUCache", "CachedData")
_APPS = [
    ("Visual Studio Code", "code.exe", "Code", (*_ELECTRON, "CachedExtensionVSIXs")),
    ("Cursor", "cursor.exe", "Cursor", (*_ELECTRON, "CachedExtensionVSIXs")),
    ("Discord", "discord.exe", "discord", _ELECTRON),
    ("Slack", "slack.exe", "Slack", _ELECTRON),
    ("Postman", "postman.exe", "Postman", _ELECTRON),
]


@dataclass(frozen=True)
class DoomedFile:
    path: str
    size: int
    modified: int   # nanoseconds; 0 for files of a cache


@dataclass
class CleanItem:
    """One line the user can tick."""
    name: str
    risk: str
    why: str
    roots: list[str]                    # shown to the user; nothing outside is touched
    method: str = DELETE
    program: str = ""                   # must be closed first
    # Temporary files: each entry of a root is removed whole or not at all.
    units: list[tuple[list[DoomedFile], list[str]]] = field(default_factory=list)
    size: int = 0
    files: int = 0
    blocked: str = ""                   # why it cannot be cleaned now

    @property
    def location(self) -> str:
        first = self.roots[0]
        if len(self.roots) == 1:
            return first
        shared = os.path.commonpath(self.roots)
        return f"{shared} ({len(self.roots)} folders)"

    def count(self) -> CleanItem:
        self.files = sum(len(files) for files, _folders in self.units)
        self.size = sum(f.size for files, _folders in self.units for f in files)
        return self


@dataclass
class CleanResult:
    ok: bool
    message: str
    freed: int = 0


def _walk(path: str, task: Task) -> tuple[list[DoomedFile], list[str], bool]:
    """Files and folders below and including `path`, and whether all could be read.

    Links are never followed or listed, so what they point to is safe and the folder
    that holds them stays.
    """
    files, folders, complete = [], [], True
    stack = [path]
    while stack:
        task.check()
        current = stack.pop()
        try:
            info = os.stat(long_path(current), follow_symlinks=False)
            if info.st_reparse_tag & _LINK_TAG:
                complete = False
            elif info.st_file_attributes & 0x10:
                folders.append(current)
                stack += [os.path.join(current, n) for n in os.listdir(long_path(current))]
            else:
                files.append(DoomedFile(current, info.st_size, info.st_mtime_ns))
        except OSError:
            complete = False
    return files, folders, complete


def _walk_cache(root: str, task: Task) -> tuple[list[DoomedFile], list[str]]:
    """Like _walk but much faster, for caches, where slightly dated sizes do not matter."""
    files, folders = [], []
    stack = [root]
    while stack:
        task.check()
        current = stack.pop()
        folders.append(current)
        try:
            with os.scandir(long_path(current)) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    path = os.path.join(current, entry.name)
                    if info.st_reparse_tag & _LINK_TAG:
                        continue
                    if info.st_file_attributes & 0x10:
                        stack.append(path)
                    else:
                        files.append(DoomedFile(path, info.st_size, 0))
        except OSError:
            continue
    return files, folders


def _ordinary_folder(path: str) -> bool:
    """An existing folder that is really here, not reached through a link."""
    try:
        return (os.path.isdir(long_path(path)) and not safety.is_link(path)
                and os.path.normcase(os.path.realpath(path)) == os.path.normcase(path))
    except OSError:
        return False


def _subfolders(path: str) -> list[str]:
    try:
        return [os.path.join(path, n) for n in sorted(os.listdir(long_path(path)))
                if _ordinary_folder(os.path.join(path, n))]
    except OSError:
        return []


class CleanupManager:
    def __init__(self, database):
        self._database = database

    # --- Finding: changes nothing -------------------------------------------------

    def find(self, task: Task) -> list[CleanItem]:
        """Everything that can be offered now, largest first."""
        found = []
        for search in (self._temporary, self._crash_reports, self._browsers, self._apps,
                       self._packages, self._recycle_bins, self._installers):
            task.check()
            found += search(task)
        return sorted((i for i in found if i.size >= MIN_SIZE), key=lambda i: -i.size)

    @staticmethod
    def _folders() -> tuple[str, str]:
        known = safety.known_folders()
        return known.get("local appdata", ""), known.get("appdata", "")

    def _aged(self, task: Task, name: str, why: str, root: str) -> list[CleanItem]:
        """Entries of a folder in which everything is old and nothing is in use."""
        if not _ordinary_folder(root):
            return []
        task.text = f"Checking {name.lower()}"
        item = CleanItem(name, LOW, why, [root])
        limit = time.time() - TEMP_DAYS * 86400
        for entry in sorted(os.listdir(long_path(root))):
            unit = self._old_unit(os.path.join(root, entry), limit, task)
            if unit:
                item.units.append(unit)
        return [item.count()]

    @staticmethod
    def _old_unit(path: str, limit: float, task: Task):
        """Contents of one entry, or None if any part is recent, in use or unreadable."""
        if safety.is_same_or_inside(safety.OWN_FOLDER, path) or safety.is_same_or_inside(
                path, safety.OWN_FOLDER):
            return None
        files, folders, complete = _walk(path, task)
        if not complete:
            return None
        for name in [f.path for f in files] + folders:
            try:
                info = os.stat(long_path(name), follow_symlinks=False)
            except OSError:
                return None
            created = getattr(info, "st_birthtime", info.st_ctime)
            if max(info.st_mtime, created) > limit:
                return None
        if any(in_use(f.path) for f in files):
            return None
        return files, folders

    def _temporary(self, task: Task) -> list[CleanItem]:
        local, _roaming = self._folders()
        return self._aged(
            task, "Temporary files",
            f"Left behind by programs. Only items untouched for {TEMP_DAYS} days and not in use "
            "are included.", os.path.join(local, "Temp")) if local else []

    def _crash_reports(self, task: Task) -> list[CleanItem]:
        local, _roaming = self._folders()
        return self._aged(
            task, "Crash reports", "Only useful for diagnosing a program that crashed.",
            os.path.join(local, "CrashDumps")) if local else []

    def _cache(self, task: Task, name: str, risk: str, why: str, roots: list[str],
               program: str) -> list[CleanItem]:
        """Whole contents of cache folders; the folders themselves stay."""
        roots = [r for r in roots if _ordinary_folder(r)]
        if not roots:
            return []
        task.text = f"Checking {name}"
        item = CleanItem(name, risk, why, roots, program=program)
        for root in roots:
            files, folders = _walk_cache(root, task)
            item.units.append((files, [f for f in folders if f != root]))
        if program and program in winfile.running_programs():
            item.blocked = f"Close {name.split(':')[0]} first ({program} is running)."
        return [item.count()]

    def _browsers(self, task: Task) -> list[CleanItem]:
        local, _roaming = self._folders()
        found = []
        if not local:
            return found
        for name, program, relative in _CHROMIUM:
            data = os.path.join(local, relative)
            profiles = [data, *(p for p in _subfolders(data)
                                if os.path.isfile(os.path.join(p, "Preferences")))]
            found += self._cache(
                task, f"{name}: cache", LOW,
                "Copies of web pages and pictures. The browser downloads them again. Passwords, "
                "history, bookmarks and logins are not touched.",
                [os.path.join(p, c) for p in profiles for c in _BROWSER_CACHES], program)
            found += self._cache(
                task, f"{name}: offline website data", MEDIUM,
                "Files that websites stored to start faster or work offline. They are fetched "
                "again when you are online. Something saved only for offline use could be lost.",
                [os.path.join(p, "Service Worker", "CacheStorage") for p in profiles], program)
        profiles = _subfolders(os.path.join(local, r"Mozilla\Firefox\Profiles"))
        found += self._cache(
            task, "Firefox: cache", LOW,
            "Copies of web pages and pictures. The browser downloads them again. Passwords, "
            "history, bookmarks and logins are not touched.",
            [os.path.join(p, "cache2") for p in profiles], "firefox.exe")
        return found

    def _apps(self, task: Task) -> list[CleanItem]:
        _local, roaming = self._folders()
        found = []
        for name, program, folder, caches in _APPS if roaming else []:
            found += self._cache(
                task, f"{name}: cache", LOW,
                "The program rebuilds this. Settings, extensions, projects and messages are "
                "not touched.", [os.path.join(roaming, folder, c) for c in caches], program)
        return found

    def _packages(self, task: Task) -> list[CleanItem]:
        local, _roaming = self._folders()
        why = ("Packages {0} already downloaded. It downloads them again when needed, which "
               "requires internet. Installed packages and your projects are not touched.")
        if not local:
            return []
        return (self._cache(task, "npm: package cache", LOW, why.format("npm"),
                            [os.path.join(local, "npm-cache", "_cacache")], "node.exe")
                + self._cache(task, "pip: package cache", LOW, why.format("pip"),
                              [os.path.join(local, "pip", "cache")], "pip.exe"))

    def _recycle_bins(self, _task: Task) -> list[CleanItem]:
        found = []
        for drive in detect_drives():
            if drive.available:
                size, items = winfile.recycle_bin(drive.letter)
                if items:
                    found.append(CleanItem(
                        f"Recycle Bin on {drive.letter}", MEDIUM,
                        "Files you deleted. Look through the Recycle Bin first: after this they "
                        "cannot be restored.", [drive.letter + "\\"], EMPTY_BIN, size=size,
                        files=items))
        return found

    def _installers(self, task: Task) -> list[CleanItem]:
        downloads = safety.known_folders().get("downloads", "")
        if not downloads or not _ordinary_folder(downloads):
            return []
        found = []
        limit = time.time() - INSTALLER_DAYS * 86400
        for name in os.listdir(long_path(downloads)):
            task.check()
            path = os.path.join(downloads, name)
            if not name.lower().endswith(_INSTALLERS):
                continue
            files, folders, complete = _walk(path, task)
            if folders or not complete:
                continue
            info = os.stat(long_path(path))
            if max(info.st_mtime, getattr(info, "st_birthtime", info.st_ctime)) < limit:
                found.append(CleanItem(
                    f"Old download: {name}", MEDIUM,
                    f"A program or installer downloaded more than {INSTALLER_DAYS} days ago. An "
                    "installer is not needed after installing, but keep portable programs that "
                    "you start from here. Goes to the Recycle Bin; the space is free once you "
                    "empty that.",
                    [path], RECYCLE, units=[(files, [])]).count())
        return found

    # --- Cleaning -----------------------------------------------------------------

    def clean(self, task: Task, items: list[CleanItem]) -> CleanResult:
        """Remove what the user ticked and confirmed. Every file is checked again."""
        if not items:
            raise Refused("Nothing is ticked.")
        names = ", ".join(i.name for i in items)
        operation = self._database.begin_operation(
            CLEAN, names, "", sum(i.size for i in items), sum(i.files for i in items), WORKING)
        letters = sorted({i.roots[0][:2] for i in items})
        before = {d: _free(d) for d in letters}
        task.total, task.done = sum(i.size for i in items) or 1, 0
        done: list[dict] = []
        problems: list[str] = []
        stopped = False
        for item in items:
            task.text = f"Cleaning {item.name}"
            start = task.done
            try:
                freed, left = self._clean_item(task, item)
            except Cancelled:
                stopped = True
                freed, left = task.done - start, 0
            except (OSError, Refused) as exc:
                log.warning("Could not clean %s: %s", item.name, exc)
                problems.append(f"{item.name}: {explain(exc)}")
                freed, left = 0, 0
            done.append({"name": item.name, "location": item.location, "freed": freed,
                         "method": item.method})
            if left:
                problems.append(f"{item.name}: {left:,} file(s) were in use, changed or "
                                "protected and stay")
            task.done = start + item.size
            if stopped:
                break

        removed = sum(d["freed"] for d in done if d["method"] != RECYCLE)
        recycled = sum(d["freed"] for d in done if d["method"] == RECYCLE)
        parts = ["Stopped."] if stopped else []
        parts.append(f"Removed {format_size(removed)}.")
        if recycled:
            parts.append(f"Moved {format_size(recycled)} to the Recycle Bin; empty it to free "
                         "the space.")
        for letter in letters:
            now = _free(letter)
            if before[letter] is not None and now is not None:
                parts.append(f"{letter} had {format_size(before[letter])} free and now has "
                             f"{format_size(now)}.")
        parts += [p + "." for p in problems]
        ok = not problems and not stopped
        status = DONE if ok else PARTLY if removed or recycled else FAILED
        message = " ".join(parts)
        self._database.update_operation(operation, status, message, {"items": done},
                                        size=removed + recycled)
        return CleanResult(ok, message, removed + recycled)

    def _clean_item(self, task: Task, item: CleanItem) -> tuple[int, int]:
        """(bytes removed, files left)"""
        if item.program and item.program in winfile.running_programs():
            raise Refused(f"{item.program} was started again, so nothing was removed")
        if item.method == EMPTY_BIN:
            drive = item.roots[0][:2]
            size, count = winfile.recycle_bin(drive)
            if count > item.files:
                raise Refused("more files were deleted since the check. Check again")
            winfile.empty_recycle_bin(drive)
            left_size, left = winfile.recycle_bin(drive)
            return size - left_size, left

        for root in item.roots:
            folder = os.path.dirname(root) if item.method == RECYCLE else root
            if not _ordinary_folder(folder):
                raise Refused("the location changed since the check")
        freed = left = 0
        limit = time.time() - TEMP_DAYS * 86400
        aged = item.method == DELETE and not item.program
        for files, folders in item.units:
            task.check()
            if aged:
                top = folders[0] if folders else files[0].path
                if self._old_unit(top, limit, task) is None:
                    left += len(files)      # used again since the check
                    continue
            parent, reachable = "", False
            for file in files:
                task.check()
                if os.path.dirname(file.path) != parent:
                    # A folder replaced by a link since the check leads to other files.
                    parent = os.path.dirname(file.path)
                    reachable = _ordinary_folder(parent)
                if not any(safety.is_same_or_inside(file.path, r) for r in item.roots):
                    raise ValueError(f"Outside the cleaned folder: {file.path}")
                if reachable and self._remove(file, item.method):
                    freed += file.size
                    task.done += file.size
                else:
                    left += 1
            for folder in reversed(folders):    # deepest last in the list
                try:
                    if _ordinary_folder(folder):
                        os.rmdir(long_path(folder))     # only succeeds when empty
                except OSError:
                    pass
        return freed, left

    @staticmethod
    def _remove(file: DoomedFile, method: str) -> bool:
        try:
            info = os.stat(long_path(file.path), follow_symlinks=False)
            if info.st_reparse_tag & _LINK_TAG:
                return False
            if file.modified and (info.st_size, info.st_mtime_ns) != (
                    file.size, file.modified):
                return False    # changed since the check; not compared for caches
            if method == RECYCLE:
                winfile.move_to_recycle_bin(file.path)
            else:
                clear_read_only(file.path)
                os.unlink(long_path(file.path))
            return not os.path.lexists(long_path(file.path))
        except OSError as exc:
            log.info("Not removed: %s: %s", file.path, exc)
            return False


def _free(letter: str) -> int | None:
    try:
        return shutil.disk_usage(letter + "\\").free
    except OSError:
        return None
