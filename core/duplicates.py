"""Finds files with identical contents and moves extra copies to the Recycle Bin.

Only common personal file types are considered, and never inside program, system or
software project folders, where identical files are normal and needed.
"""
from __future__ import annotations

import hashlib
import logging
import os
from collections import defaultdict
from dataclasses import dataclass

from core import classifier as c
from core import safety, winfile
from core.drive_manager import format_size
from core.file_manager import (
    DONE, FAILED, PARTLY, TYPE_FOLDERS, TYPE_OF, WORKING, Task, explain)
from core.safety import Refused
from core.winfile import Cancelled, long_path

log = logging.getLogger(__name__)

DUPLICATES = "Remove duplicates"
TYPES = tuple(TYPE_FOLDERS)
_ALLOWED = (c.OTHER, c.PERSONAL, c.DOWNLOADS, c.INSTALLERS)
_SAMPLE = 64 * 1024
_BLOCK = 1024 ** 2
_LINK_TAG = 0x20000000
_ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000


@dataclass(frozen=True)
class Copy:
    path: str
    size: int
    modified: int   # nanoseconds
    created: int


@dataclass(frozen=True)
class Group:
    """Files with the same contents, oldest first."""
    digest: bytes
    copies: tuple[Copy, ...]

    @property
    def size(self) -> int:
        return self.copies[0].size

    @property
    def wasted(self) -> int:
        return self.size * (len(self.copies) - 1)


def _files(roots: list[str], minimum: int, kinds: set[str], task: Task):
    """Personal files below the roots, skipping protected and project folders."""
    skipped = {os.path.normcase(folder) for _name, folder in safety.installed_programs()}
    skipped.add(os.path.normcase(safety.OWN_FOLDER))
    # Folders that may hold stray program files without being a program themselves.
    general = {os.path.normcase(p) for p in (*roots, *safety.known_folders().values())}
    stack = [(root, c.classify_path(root, True)) for root in roots]
    while stack:
        task.check()
        folder, rule = stack.pop()
        try:
            entries = list(os.scandir(long_path(folder)))
        except OSError:
            continue
        profile = os.path.dirname(folder).lower().endswith(":\\users")
        if not profile and os.path.normcase(folder) not in general and any(
                e.name.lower() in safety.PROJECT_MARKERS or e.name.lower().endswith(".dll")
                for e in entries):
            continue    # a software project or a program
        for entry in entries:
            path = os.path.join(folder, entry.name)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if info.st_reparse_tag & _LINK_TAG or info.st_file_attributes & _ONLINE_ONLY:
                continue
            if info.st_file_attributes & 0x10:
                parts = tuple(p for p in path[3:].lower().split("\\") if p)
                child = c.classify_folder(parts, rule)
                hidden_settings = parts[0] == "users" and len(parts) == 3 and (
                    parts[2].startswith("."))
                if child in _ALLOWED and os.path.normcase(path) not in skipped and (
                        not hidden_settings):
                    stack.append((path, child))
            elif (info.st_size >= max(1, minimum)
                  and TYPE_OF.get(os.path.splitext(entry.name)[1].lower()) in kinds
                  and c.classify_file(entry.name, rule) in _ALLOWED
                  and not (entry.name.lower().endswith(".exe")
                           and c.classify_file(entry.name, rule) is c.OTHER)):
                yield path


def _describe(path: str) -> tuple[Copy, tuple[int, int]]:
    info = os.stat(long_path(path), follow_symlinks=False)
    created = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
    return Copy(path, info.st_size, info.st_mtime_ns, created), (info.st_dev, info.st_ino)


def _sample(copy: Copy) -> bytes:
    """Start and end of a file: a quick way to rule out most non-duplicates."""
    with open(long_path(copy.path), "rb", buffering=0) as file:
        data = file.read(_SAMPLE)
        if copy.size > 2 * _SAMPLE:
            file.seek(-_SAMPLE, os.SEEK_END)
            data += file.read(_SAMPLE)
    return data


def _digest(copy: Copy, task: Task) -> bytes:
    digest = hashlib.sha256()
    with open(long_path(copy.path), "rb", buffering=0) as file:
        while block := file.read(_BLOCK):
            digest.update(block)
            task.done += len(block)
            task.check()
    return digest.digest()


def find(task: Task, roots: list[str], minimum: int, kinds: set[str]) -> list[Group]:
    """Groups of identical files, the most wasteful first. Reads files, changes nothing."""
    roots = [safety.resolve(root) for root in roots]
    for root in roots:
        if c.classify_path(root, True) not in _ALLOWED:
            raise Refused(f"{root} belongs to Windows or to programs. Identical files are "
                          "normal there and must stay.")
    task.text = "Looking for files of the same size"
    by_size: dict[int, list[Copy]] = defaultdict(list)
    seen = set()
    for path in _files(roots, minimum, kinds, task):
        try:
            copy, identity = _describe(path)
        except OSError:
            continue
        if identity not in seen:    # two names of one file on disk waste nothing
            seen.add(identity)
            by_size[copy.size].append(copy)

    task.text = "Comparing beginnings and ends"
    candidates: dict[tuple[int, bytes], list[Copy]] = defaultdict(list)
    for size, copies in by_size.items():
        for copy in copies if len(copies) > 1 else ():
            task.check()
            try:
                candidates[size, _sample(copy)].append(copy)
            except OSError:
                continue
    remaining = [copies for copies in candidates.values() if len(copies) > 1]

    task.text = "Comparing full contents"
    task.total = sum(copy.size for copies in remaining for copy in copies)
    groups = []
    for copies in remaining:
        by_digest: dict[bytes, list[Copy]] = defaultdict(list)
        for copy in copies:
            try:
                by_digest[_digest(copy, task)].append(copy)
            except OSError:
                continue
        groups += [Group(digest, tuple(sorted(same, key=lambda x: (x.created, x.path))))
                   for digest, same in by_digest.items() if len(same) > 1]
    return sorted(groups, key=lambda g: -g.wasted)


def recycle(task: Task, database, choices: list[tuple[Group, list[Copy]]]) -> str:
    """Move the chosen copies to the Recycle Bin. One verified copy of each always stays."""
    choices = [(group, chosen) for group, chosen in choices if chosen]
    if not choices:
        raise Refused("Nothing is ticked.")
    for group, chosen in choices:
        if not set(chosen) < set(group.copies):
            raise Refused("At least one copy of each file must stay.")
    total = [copy for _group, chosen in choices for copy in chosen]
    operation = database.begin_operation(
        DUPLICATES, f"{len(total)} extra copies", "", sum(x.size for x in total), len(total),
        WORKING)
    task.total = sum(g.size * (len(chosen) + 1) for g, chosen in choices)
    moved, problems, stopped = [], [], False
    try:
        for group, chosen in choices:
            keepers = [x for x in group.copies if x not in chosen]
            task.text = f"Checking {os.path.basename(group.copies[0].path)}"
            kept = next((k for k in keepers if _still_same(k, group, task)), None)
            if kept is None:
                problems.append(f"{keepers[0].path} changed or is gone, so its copies stay.")
                continue
            for copy in chosen:
                task.check()
                try:
                    if not _still_same(copy, group, task):
                        problems.append(f"{copy.path} changed, so it stays.")
                        continue
                    winfile.move_to_recycle_bin(copy.path)
                    moved.append({"removed": copy.path, "kept": kept.path, "size": copy.size})
                except OSError as exc:
                    problems.append(f"{copy.path}: {explain(exc)}.")
    except Cancelled:
        stopped = True
    size = sum(m["size"] for m in moved)
    message = " ".join([
        *(["Stopped."] if stopped else []),
        f"Moved {len(moved)} extra copies ({format_size(size)}) to the Recycle Bin. Empty it to "
        "free the space, or restore them there.", *problems[:5]])
    status = DONE if not problems and not stopped else PARTLY if moved else FAILED
    database.update_operation(operation, status, message, {"items": moved}, size=size)
    return message


def _still_same(copy: Copy, group: Group, task: Task) -> bool:
    try:
        if os.path.normcase(os.path.realpath(copy.path)) != os.path.normcase(copy.path):
            return False    # reached through a link now, perhaps the very file that is kept
        now, _identity = _describe(copy.path)
        return now == copy and _digest(copy, task) == group.digest
    except OSError:
        return False
