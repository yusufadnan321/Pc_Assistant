"""Compares saved scans and explains what changed. No disk access, no guessing:
measured changes and possible explanations are kept apart."""
from __future__ import annotations

import os
import time
from collections import defaultdict
from dataclasses import dataclass, field

from core.classifier import (
    APP_CACHE, BROWSER_CACHE, FORBIDDEN, LOW, MEDIUM, TEMP, Rule, classify_path)
from core.drive_manager import format_size

MB = 1024 ** 2
FOLDER_THRESHOLD = 20 * MB  # smallest folder change reported
FILE_THRESHOLD = 1 * MB     # smallest size change reported for a large file
RECENT_DAYS = 7             # period examined when there is no earlier scan

CREATED = "Created"
APPEARED = "Newly listed"
GREW = "Grew"
SHRANK = "Shrank"
GONE = "No longer listed"
STATUS_HELP = {
    CREATED: "Windows gives this file a creation date after the earlier scan.",
    APPEARED: "Not in the earlier scan, but its creation date is older. It may have grown "
              "past 10 MB, been moved or renamed, or been in a folder that was not readable.",
    GREW: "Larger than in the earlier scan.",
    SHRANK: "Smaller than in the earlier scan.",
    GONE: "Deleted, moved, renamed, now under 10 MB, or in a folder that was not readable.",
}


@dataclass(frozen=True)
class ScanInfo:
    id: int
    root: str
    include_windows: bool
    finished_at: int
    size: int
    files: int
    drive_used: int | None = None   # these two only for scans of a whole drive
    drive_free: int | None = None


@dataclass(frozen=True)
class SavedFile:
    size: int
    modified: int
    created: int


@dataclass
class SavedScan:
    """What the database keeps of a scan: folders and files of 10 MB or more."""
    info: ScanInfo
    categories: dict[str, int] = field(default_factory=dict)
    folders: dict[str, int] = field(default_factory=dict)
    large_files: dict[str, SavedFile] = field(default_factory=dict)


@dataclass(frozen=True)
class FolderChange:
    path: str
    change: int     # here, not counting subfolders that are reported themselves
    size: int       # whole folder now
    rule: Rule


@dataclass(frozen=True)
class FileChange:
    path: str
    status: str
    change: int
    size: int
    modified: int
    created: int
    rule: Rule


@dataclass
class Investigation:
    new: SavedScan
    old: SavedScan | None
    since: int                      # start of the period examined
    folders: list[FolderChange]
    files: list[FileChange]
    categories: list[tuple[str, int, int]]  # name, size before, size now


def folder_changes(old: SavedScan, new: SavedScan) -> list[FolderChange]:
    """Report each change once, at the deepest folder that accounts for it.

    Without this, 1 GB added to a cache would also show for every folder above it.
    Caches and similar folders are reported whole, as their insides mean little to people.
    """
    root = new.info.root
    before = {**old.folders, old.info.root: old.info.size}
    now = {**new.folders, new.info.root: new.info.size}
    deltas = {path: now.get(path, 0) - before.get(path, 0) for path in {*before, *now}}
    rules = {path: classify_path(path, True) for path in deltas}

    def is_inside_whole(path: str) -> bool:
        rule = rules[path]
        return (path != root and rule.strong and rule.review
                and rules[os.path.dirname(path)] is rule)

    remaining = {path: delta for path, delta in deltas.items() if not is_inside_whole(path)}
    for path in remaining:
        if path != root and abs(deltas[path]) >= FOLDER_THRESHOLD:
            parent = os.path.dirname(path)
            while parent not in remaining:
                parent = os.path.dirname(parent)
            remaining[parent] -= deltas[path]
    return [FolderChange(path, change, now.get(path, 0), rules[path])
            for path, change in remaining.items() if abs(change) >= FOLDER_THRESHOLD]


def file_changes(old: SavedScan | None, new: SavedScan, since: int) -> list[FileChange]:
    changes = []

    def add(path: str, status: str, change: int, file: SavedFile, size: int) -> None:
        changes.append(FileChange(path, status, change, size, file.modified,
                                  file.created, classify_path(path, False)))

    before = old.large_files if old else {}
    for path, file in new.large_files.items():
        previous = before.get(path)
        if previous:
            change = file.size - previous.size
            if abs(change) >= FILE_THRESHOLD:
                add(path, GREW if change > 0 else SHRANK, change, file, file.size)
        elif file.created >= since:
            add(path, CREATED, file.size, file, file.size)
        elif old:
            add(path, APPEARED, file.size, file, file.size)
    for path, file in before.items():
        if path not in new.large_files:
            add(path, GONE, -file.size, file, 0)
    return changes


def investigate(new: SavedScan, old: SavedScan | None = None) -> Investigation:
    """Compare two scans, or look only at recent files if there is no earlier one."""
    if old and (old.info.root, old.info.include_windows) != (
            new.info.root, new.info.include_windows):
        raise ValueError("Only scans of the same place with the same options compare")
    since = old.info.finished_at if old else (
        new.info.finished_at - RECENT_DAYS * 86400)
    names = {*new.categories, *(old.categories if old else ())}
    return Investigation(
        new, old, since,
        folder_changes(old, new) if old else [],
        file_changes(old, new, since),
        [(name, old.categories.get(name, 0) if old else 0, new.categories.get(name, 0))
         for name in names])


# --- Possible explanations -------------------------------------------------------

_KNOWN = {
    "npm-cache": "npm", ".npm": "npm", "node_modules": "npm packages",
    ".vscode": "Visual Studio Code", "pip": "pip (Python)", ".gradle": "Gradle",
    ".m2": "Maven", ".nuget": "NuGet", ".cargo": "Rust Cargo", ".android": "Android tools",
    "idm": "Internet Download Manager", "code": "Visual Studio Code",
    "softwaredistribution": "Windows Update",
    "$recycle.bin": "Recycle Bin (files you deleted)",
}
_VENDORS = {"google", "microsoft", "mozilla", "bravesoftware", "adobe", "jetbrains",
            "programs", "packages"}
_NO_VENDOR_NAME = {"programs", "packages", "bravesoftware"}


def possible_app(path: str) -> str:
    """Program suggested by the folder names, or "". A hint, not evidence."""
    parts = [p for p in path[3:].split("\\") if p]
    lower = [p.lower() for p in parts]
    start = None
    if lower[:1] == ["users"] and lower[2:3] == ["appdata"]:
        start = 4
    elif lower[:1] and lower[0] in ("program files", "program files (x86)", "programdata"):
        start = 1
    if start is not None and lower[start:start + 1] == ["temp"]:
        return ""  # shared by all programs
    for name in lower:
        # "code" alone is a common project folder name, so it counts only in AppData.
        if name in _KNOWN and (name != "code" or start == 4):
            return _KNOWN[name]
    if start is None or len(parts) <= start:
        return ""
    vendor = parts[start]
    if lower[start] in _VENDORS and len(parts) > start + 1:
        product = parts[start + 1].split("_")[0]
        return product if lower[start] in _NO_VENDOR_NAME else f"{vendor} {product}"
    return "" if lower[start] in _VENDORS else vendor


# --- Report ----------------------------------------------------------------------

def format_time(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


def format_change(size: int) -> str:
    return ("+" if size > 0 else "−" if size < 0 else "") + format_size(abs(size))


def report(found: Investigation) -> list[tuple[str, list[str]]]:
    """Sections of (heading, lines) for people to read."""
    new, old = found.new.info, found.old.info if found.old else None
    measured, possible, check = [], [], []
    grown = sorted((f for f in found.folders if f.change > 0), key=lambda f: -f.change)
    shrunk = sorted((f for f in found.folders if f.change < 0), key=lambda f: f.change)
    created = sorted((f for f in found.files if f.status == CREATED), key=lambda f: -f.size)

    if old:
        measured.append(f"Period: {format_time(old.finished_at)} to "
                        f"{format_time(new.finished_at)}.")
        if None not in (old.drive_free, new.drive_free):
            measured.append(
                f"Free space on {new.root} went from {format_size(old.drive_free)} to "
                f"{format_size(new.drive_free)} "
                f"({format_change(new.drive_free - old.drive_free)}).")
        measured.append(f"The scanned files changed by {format_change(new.size - old.size)} "
                        f"in total.")
        if None not in (old.drive_used, new.drive_used):
            hidden = (new.drive_used - old.drive_used) - (new.size - old.size)
            if abs(hidden) >= FOLDER_THRESHOLD:
                measured.append(
                    f"A further {format_change(hidden)} happened where the scan cannot see: "
                    "the Windows folder, restore points or protected folders.")
        for title, changes in (("Grew most", grown), ("Shrank most", shrunk)):
            if changes:
                measured.append(f"{title}:")
                measured += [f"    {format_change(f.change)}   {f.path}" for f in changes[:6]]
        if not found.folders:
            measured.append(f"No folder changed by {format_size(FOLDER_THRESHOLD)} or more.")
        disposable = {TEMP.category, APP_CACHE.category, BROWSER_CACHE.category}
        for name, before, now in sorted(found.categories):
            if name in disposable and abs(now - before) >= FILE_THRESHOLD:
                measured.append(f"{name}: {format_change(now - before)}, "
                                f"now {format_size(now)}.")
    else:
        measured.append(f"There is only one scan of {new.root} so far "
                        f"({format_time(new.finished_at)}), so growth cannot be measured "
                        "yet. Scan again later to compare.")
    period = "since the earlier scan" if old else f"in the {RECENT_DAYS} days before the scan"
    if created:
        measured.append(f"Files of 10 MB or more created {period}: {len(created):,}, "
                        f"using {format_size(sum(f.size for f in created))}. Largest:")
        measured += [f"    {format_size(f.size)}   {f.path}" for f in created[:6]]
    else:
        measured.append(f"No file of 10 MB or more was created {period}.")

    apps: dict[str, int] = defaultdict(int)
    sources = [(f.path, f.change) for f in grown] if old else [
        (f.path, f.size) for f in created]
    for path, size in sources:
        apps[possible_app(path)] += size
    apps.pop("", None)
    if not sources:
        nothing = "Nothing grew enough" if old else "No recent large files"
        return [("Measured", measured), ("Conclusion", [f"{nothing} to need attention."])]
    if apps:
        possible.append("Judging only by folder names, these programs may be involved:")
        possible += [f"    {format_size(size)}   {name}"
                     for name, size in sorted(apps.items(), key=lambda a: -a[1])[:6]]
    possible.append("The app was not watching while this happened, so it cannot say which "
                    "program actually wrote the files.")

    advice: dict[str, list] = {}
    for path, size, rule in ([(f.path, f.change, f.rule) for f in grown] if old
                             else [(f.path, f.size, f.rule) for f in created]):
        if rule.review and rule.risk in (LOW, MEDIUM):
            entry = advice.setdefault(rule.category, [0, rule])
            entry[0] += size
    for category, (size, rule) in sorted(advice.items(), key=lambda a: -a[1][0]):
        check.append(f"{category} ({format_size(size)}, {rule.risk.lower()} risk): "
                     f"{rule.advice}")
    if any(f.rule.risk == FORBIDDEN for f in grown):
        check.append("Some growth is in Windows or program folders. Do not delete anything "
                     "there by hand.")
    if not check:
        check.append("Nothing here looks clearly disposable. Look through the other tabs.")
    return [("Measured", measured), ("Possible explanations (not proven)", possible),
            ("What you can look into", check)]
