"""Plans and carries out moves, copies, renames and sorting. Never overwrites anything.

Between drives a move has two separate steps: `execute` makes a verified copy, and only a
later call to `remove_original`, which needs the user's agreement, deletes the original.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from core import safety
from core.classifier import DEVELOPMENT, classify_path
from core.drive_manager import CRITICAL, format_size, health_status, read_drive
from core.safety import Refused
from core.winfile import (
    Cancelled, clear_read_only, copy_file, flush_to_disk, in_use, long_path, set_attributes,
    set_times)

log = logging.getLogger(__name__)

MOVE, COPY, RENAME = "Move", "Copy", "Rename"
ORGANISE, NEW_FOLDER = "Organise by type", "New folder"

# Stored states of an operation
COPYING, COPIED, REMOVING = "Copying", "Copied, original kept", "Removing original"
WORKING, DONE, PARTLY = "Working", "Done", "Partly done"
FAILED, CANCELLED, INTERRUPTED, UNDONE = "Failed", "Stopped", "Interrupted", "Undone"

MARGIN = 200 * 1024 ** 2        # space to leave free at the destination
FAT_LIMIT = 4 * 1024 ** 3 - 1
STAGING = ".unfinished-copy-"
_BLOCK = 1024 ** 2
_LINK_TAG = 0x20000000
_ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000
_HIDDEN_OR_SYSTEM = 0x2 | 0x4

TYPE_FOLDERS = {
    "Photos": "jpg jpeg png gif bmp heic webp raw cr2 nef tif tiff",
    "Videos": "mp4 mkv mov avi wmv webm m4v flv",
    "Music": "mp3 wav flac m4a aac ogg wma",
    "Documents": "pdf doc docx xls xlsx ppt pptx txt rtf odt ods epub csv",
    "Archives": "zip rar 7z tar gz",
    "Installers": "exe msi msix msixbundle appx iso",
}
TYPE_OF = {"." + e: folder for folder, names in TYPE_FOLDERS.items() for e in names.split()}


@dataclass(frozen=True)
class Entry:
    relative: str       # "" for the item itself
    is_folder: bool
    size: int
    modified: int       # nanoseconds
    created: int
    attributes: int

    def under(self, root: str) -> str:
        return os.path.join(root, self.relative) if self.relative else root


@dataclass
class Plan:
    kind: str
    source: str
    destination: str            # exact final path
    size: int = 0
    files: int = 0
    same_drive: bool = True
    steps: list[tuple[str, str]] = field(default_factory=list)  # for sorting
    entries: list[Entry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    undo_of: int | None = None
    remove_folders: list[str] = field(default_factory=list)     # if empty, after an undo

    @property
    def two_steps(self) -> bool:
        return self.kind == MOVE and not self.same_drive


@dataclass
class Outcome:
    ok: bool
    message: str
    plan: Plan
    operation: int | None = None
    can_remove_original: bool = False


class Task:
    """Runs a function in a background thread. It receives this task to report progress."""

    def __init__(self, work: Callable[[Task], object]):
        self.text = "Checking…"
        self.done = self.total = 0
        self.result = None
        self.error = ""
        self._work = work
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> Task:
        self._thread.start()
        return self

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            self.result = self._work(self)
        except Refused as exc:
            self.error = str(exc)
        except Cancelled:
            self.error = "Stopped. Nothing was changed."
        except Exception as exc:
            log.exception("File task failed")
            self.error = f"It failed: {explain(exc)}"


def explain(exc: Exception) -> str:
    if isinstance(exc, OSError):
        reason = {32: "it is in use by another program", 33: "it is in use by another program",
                  5: "access was denied", 112: "the drive is full",
                  21: "the drive is not ready"}.get(
                      getattr(exc, "winerror", None), exc.strerror or str(exc))
        name = (exc.filename or "").removeprefix("\\\\?\\") if isinstance(
            exc.filename, str) else ""
        return f"{reason} ({name})" if name else reason
    return str(exc)


# --- Reading, never changing -----------------------------------------------------

def _entry(path: str, relative: str) -> Entry:
    info = os.stat(long_path(path), follow_symlinks=False)
    if info.st_reparse_tag & _LINK_TAG:
        raise Refused(f"It contains a link to another place, which cannot be moved or copied "
                      f"safely: {path}")
    is_folder = bool(info.st_file_attributes & 0x10)
    if info.st_file_attributes & _ONLINE_ONLY:
        raise Refused(f"It contains online-only cloud files that are not on this PC: {path}")
    created = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
    return Entry(relative, is_folder, 0 if is_folder else info.st_size, info.st_mtime_ns,
                 created, info.st_file_attributes)


def read_tree(path: str, task: Task) -> list[Entry]:
    """The item and everything inside; folders come before their contents."""
    entries = [_entry(path, "")]
    for entry in entries:
        task.check()
        if entry.is_folder:
            folder = entry.under(path)
            for name in sorted(os.listdir(long_path(folder))):
                relative = os.path.join(entry.relative, name)
                entries.append(_entry(os.path.join(folder, name), relative))
    return entries


def _sorted_within(path: str, folder: str) -> bool:
    """Whether sorting `folder` could have produced this path: in it or one level below."""
    parent = os.path.dirname(path)
    return os.path.normpath(path) == path and folder in (parent, os.path.dirname(parent))


def _contents(entries: list[Entry]) -> list[tuple]:
    """What must stay the same for an item to count as unchanged."""
    return sorted((e.relative, e.is_folder, e.size, 0 if e.is_folder else e.modified)
                  for e in entries)


def free_name(folder: str, name: str, taken: set[str] = frozenset()) -> str:
    """`name`, or "name (2)" and so on if that exists."""
    stem, extension = os.path.splitext(name)
    number, candidate = 1, name
    while candidate.lower() in taken or os.path.lexists(
            long_path(os.path.join(folder, candidate))):
        number += 1
        candidate = f"{stem} ({number}){extension}"
    return candidate


def _files_in_use(path: str, entries: list[Entry], task: Task) -> list[str]:
    found = []
    for entry in entries:
        task.check()
        if not entry.is_folder and in_use(entry.under(path)):
            found.append(entry.under(path))
    return found


def _refuse_if_in_use(path: str, entries: list[Entry], task: Task) -> None:
    busy = _files_in_use(path, entries, task)
    if busy:
        more = f" and {len(busy) - 1} more" if len(busy) > 1 else ""
        raise Refused(f"Another program is using {busy[0]}{more}. Close that program, then "
                      "check again.")


def _warnings(plan: Plan) -> list[str]:
    found = []
    if plan.kind != COPY:
        shortcuts = safety.shortcuts_to(plan.source)
        if shortcuts:
            names = ", ".join(shortcuts[:5]) + ("…" if len(shortcuts) > 5 else "")
            found.append(f"These shortcuts point here and will stop working: {names}.")
        if any(classify_path(e.under(plan.source), True) is DEVELOPMENT
               for e in plan.entries if e.is_folder):
            found.append("It contains development files. Close editors and terminals that use "
                         "it. Python environments must be created again at the new place, and "
                         "tools that remember the old path need updating.")
        if "\\onedrive" in plan.source.lower():
            found.append("It is in OneDrive. Moving it out removes it from your cloud storage.")
    if plan.kind == RENAME and not plan.entries[0].is_folder and (
            os.path.splitext(plan.source)[1].lower()
            != os.path.splitext(plan.destination)[1].lower()):
        found.append("The file extension changes, so Windows may open it differently.")
    return found


class FileManager:
    def __init__(self, database):
        self._database = database

    # --- Planning: checks everything and changes nothing --------------------------
    # `warn=False` skips only the advice for the user, never a safety check.

    def plan_transfer(self, task: Task, kind: str, source: str, folder: str,
                      name: str = "", warn: bool = True) -> Plan:
        source, folder = safety.resolve(source), safety.resolve(folder)
        if kind == MOVE:
            safety.check_can_leave(source)
        else:
            safety.check_can_copy(source)
        safety.check_can_receive(folder)
        if safety.is_same_or_inside(folder, source):
            raise Refused("The destination is inside the item itself.")
        name = safety.check_name(name) if name else os.path.basename(source)
        if kind == MOVE and os.path.normcase(folder) == os.path.normcase(
                os.path.dirname(source)):
            raise Refused("It is already in that folder.")

        entries = read_tree(source, task)
        plan = Plan(kind, source, os.path.join(folder, free_name(folder, name)),
                    sum(e.size for e in entries), sum(not e.is_folder for e in entries),
                    os.stat(long_path(source)).st_dev == os.stat(long_path(folder)).st_dev,
                    entries=entries)
        if kind == MOVE:
            _refuse_if_in_use(source, entries, task)
        plan.warnings = _warnings(plan) if warn else []
        if os.path.basename(plan.destination) != name:
            plan.warnings.insert(0, f"{name} already exists there, so the new one will be "
                                    f"called {os.path.basename(plan.destination)}.")
        if kind == COPY or not plan.same_drive:
            drive = read_drive(folder[:2], "")
            if not drive.available:
                raise Refused(f"{folder[:2]} cannot be used. {drive.error}")
            if drive.free < plan.size + MARGIN:
                raise Refused(
                    f"There is not enough space. It needs {format_size(plan.size)} plus "
                    f"{format_size(MARGIN)} to spare, and {drive.letter} has "
                    f"{format_size(drive.free)} free.")
            if drive.filesystem.upper() in ("FAT", "FAT32") and any(
                    e.size > FAT_LIMIT for e in entries):
                raise Refused(f"{drive.letter} uses {drive.filesystem}, which cannot hold files "
                              "of 4 GB or more.")
            if health_status((drive.used + plan.size) / drive.total * 100) == CRITICAL:
                plan.warnings.append(f"{drive.letter} will be more than 95% full afterwards.")
        return plan

    def plan_rename(self, task: Task, source: str, name: str, warn: bool = True) -> Plan:
        source, name = safety.resolve(source), safety.check_name(name)
        safety.check_can_leave(source)
        folder, old_name = os.path.split(source)
        if name == old_name:
            raise Refused("It already has that name.")
        destination = os.path.join(folder, name)
        if name.lower() != old_name.lower() and os.path.lexists(long_path(destination)):
            raise Refused(f"{name} already exists in this folder.")
        entries = read_tree(source, task)
        _refuse_if_in_use(source, entries, task)
        plan = Plan(RENAME, source, destination, sum(e.size for e in entries),
                    sum(not e.is_folder for e in entries), entries=entries)
        plan.warnings = _warnings(plan) if warn else []
        return plan

    def plan_new_folder(self, _task: Task, folder: str, name: str) -> Plan:
        folder, name = safety.resolve(folder), safety.check_name(name)
        safety.check_can_receive(folder)
        destination = os.path.join(folder, name)
        if os.path.lexists(long_path(destination)):
            raise Refused(f"{name} already exists in this folder.")
        return Plan(NEW_FOLDER, folder, destination)

    def plan_organise(self, task: Task, folder: str, warn: bool = True) -> Plan:
        folder = safety.resolve(folder)
        safety.check_can_organise(folder)
        plan = Plan(ORGANISE, folder, folder)
        taken: dict[str, set[str]] = {}
        busy = 0
        for name in sorted(os.listdir(long_path(folder))):
            task.check()
            kind = TYPE_OF.get(os.path.splitext(name)[1].lower())
            path = os.path.join(folder, name)
            info = os.stat(long_path(path), follow_symlinks=False)
            if kind is None or info.st_file_attributes & (
                    0x10 | _HIDDEN_OR_SYSTEM | _ONLINE_ONLY) or info.st_reparse_tag & _LINK_TAG:
                continue
            if in_use(path):
                busy += 1
                continue
            target = os.path.join(folder, kind)
            if os.path.lexists(long_path(target)) and (
                    not os.path.isdir(long_path(target)) or safety.is_link(target)):
                raise Refused(f"{target} exists but is not an ordinary folder.")
            names = taken.setdefault(kind, set())
            new_name = free_name(target, name, names)
            names.add(new_name.lower())
            plan.steps.append((path, os.path.join(target, new_name)))
            plan.size += info.st_size
        plan.files = len(plan.steps)
        if not plan.steps:
            raise Refused("There is nothing to sort here. Only photos, videos, music, documents, "
                          "archives and installers directly in this folder are sorted.")
        if busy:
            plan.warnings.append(f"{busy} file(s) in use by other programs will be left.")
        shortcuts = safety.shortcuts_to(folder) if warn else []
        if shortcuts:
            plan.warnings.append("Shortcuts to files in this folder may stop working: "
                                 + ", ".join(shortcuts[:5]))
        return plan

    def plan_undo(self, task: Task, operation, warn: bool = True) -> Plan:
        if operation.status not in (DONE, PARTLY) or operation.kind not in (
                MOVE, RENAME, ORGANISE):
            raise Refused("This operation cannot be undone.")
        if operation.kind == ORGANISE:
            steps = [(new, old) for old, new in operation.details.get("steps", [])]
            created = operation.details.get("created", [])
            safety.check_not_redirected(operation.source)
            for path in (*created, *(p for step in steps for p in step)):
                if not _sorted_within(path, operation.source):
                    raise Refused("The record of this operation is damaged, so it cannot be "
                                  "undone.")
            for current, original in steps:
                if not os.path.isfile(long_path(current)):
                    raise Refused(f"{current} is no longer there.")
                if os.path.lexists(long_path(original)):
                    raise Refused(f"{original} exists again, so nothing can be put back there.")
                safety.check_not_redirected(current)
                safety.check_can_organise(os.path.dirname(original))
            plan = Plan(ORGANISE, operation.source, operation.source, operation.size,
                        len(steps), steps=steps,
                        remove_folders=created)
        else:
            folder, name = os.path.split(operation.source)
            if operation.kind == RENAME:
                plan = self.plan_rename(task, operation.destination, name, warn)
            else:
                plan = self.plan_transfer(task, MOVE, operation.destination, folder, name,
                                          warn)
            if plan.destination != operation.source:
                raise Refused(f"{operation.source} exists again, so it cannot be put back.")
        plan.undo_of = operation.id
        return plan

    # --- Doing --------------------------------------------------------------------

    def execute(self, task: Task, plan: Plan) -> Outcome:
        """Carry out a plan the user has confirmed. Everything is checked again first."""
        self._check_unchanged(task, plan)
        operation = self._database.begin_operation(
            plan.kind, plan.source, plan.destination, plan.size, plan.files,
            COPYING if plan.kind == COPY or plan.two_steps else WORKING)
        try:
            if plan.kind == ORGANISE:
                return self._organise(task, plan, operation)
            if plan.kind == NEW_FOLDER:
                os.mkdir(long_path(plan.destination))
                message = f"Created {plan.destination}."
            elif plan.kind == COPY or plan.two_steps:
                return self._copy(task, plan, operation)
            else:
                # On the same drive this only changes the name, so no data is at risk.
                os.rename(long_path(plan.source), long_path(plan.destination))
                message = f"Now at {plan.destination}."
            folder, name = os.path.split(plan.destination)
            if name not in os.listdir(long_path(folder)):
                raise OSError(f"{plan.destination} was not found afterwards")
            self._finish(operation, plan, DONE, message)
            return Outcome(True, message, plan, operation)
        except OSError as exc:
            message = f"It failed: {explain(exc)}."
            self._database.update_operation(operation, FAILED, message)
            return Outcome(False, message, plan, operation)

    def _check_unchanged(self, task: Task, plan: Plan) -> None:
        folder, name = os.path.split(plan.destination)
        if plan.undo_of is not None:
            old = self._database.operation(plan.undo_of)
            fresh = self.plan_undo(task, old, warn=False)
        elif plan.kind in (MOVE, COPY):
            fresh = self.plan_transfer(task, plan.kind, plan.source, folder, name,
                                       warn=False)
        elif plan.kind == RENAME:
            fresh = self.plan_rename(task, plan.source, name, warn=False)
        elif plan.kind == ORGANISE:
            fresh = self.plan_organise(task, plan.source, warn=False)
        else:
            fresh = self.plan_new_folder(task, folder, name)
        if (fresh.source, fresh.destination, fresh.steps, fresh.same_drive,
                _contents(fresh.entries)) != (
                plan.source, plan.destination, plan.steps, plan.same_drive, _contents(plan.entries)):
            raise Refused("Something changed since the check. Please check again. Nothing was "
                          "done.")

    def _finish(self, operation: int, plan: Plan, status: str, message: str,
                details: dict | None = None) -> None:
        self._database.update_operation(operation, status, message, details)
        if plan.undo_of is not None and status == DONE:
            self._database.update_operation(plan.undo_of, UNDONE)

    def _organise(self, task: Task, plan: Plan, operation: int) -> Outcome:
        task.text, task.total = "Sorting", len(plan.steps)
        finished: list[tuple[str, str]] = []
        created: list[str] = []
        problem = ""
        try:
            for old, new in plan.steps:
                task.check()
                folder = os.path.dirname(new)
                if not os.path.isdir(long_path(folder)):
                    os.mkdir(long_path(folder))
                    created.append(folder)
                os.rename(long_path(old), long_path(new))
                finished.append((old, new))
                task.done += 1
                # Saved at every step so that even a crash leaves an accurate record.
                self._database.update_operation(operation, WORKING, "",
                                                {"steps": finished, "created": created})
        except Cancelled:
            problem = "Stopped."
        except OSError as exc:
            problem = f"Stopped, because {explain(exc)}."
        for folder in plan.remove_folders:
            try:
                os.rmdir(long_path(folder))     # fails, harmlessly, unless it is empty
            except OSError:
                pass
        missing = [new for _old, new in finished if not os.path.isfile(long_path(new))]
        if missing:
            problem += f" {len(missing)} file(s) were not found afterwards."
        message = f"{len(finished)} of {len(plan.steps)} files moved. {problem}".strip()
        status = DONE if not problem else PARTLY if finished else FAILED
        self._finish(operation, plan, status, message,
                     {"steps": finished, "created": created})
        return Outcome(not problem, message, plan, operation)

    def _copy(self, task: Task, plan: Plan, operation: int) -> Outcome:
        staging = f"{plan.destination}{STAGING}{operation}"
        task.total = plan.size * 3      # copy, read the original, read the copy
        problem = status = ""
        ours = False                    # whether `staging` was made by this operation
        try:
            if os.path.lexists(long_path(staging)):
                raise OSError(f"{staging} already exists")
            ours = True
            for entry in plan.entries:
                task.check()
                self._copy_entry(task, plan, entry, staging)
            for entry in reversed(plan.entries):
                if entry.is_folder:     # after the contents, which change folder dates
                    set_attributes(entry.under(staging), entry.attributes)
                    set_times(entry.under(staging), entry.created, entry.modified)
            task.text = "Checking the copy"
            if _contents(read_tree(plan.source, task)) != _contents(plan.entries):
                raise Refused("the original changed while it was being copied")
            copied = read_tree(staging, task)
            if [(e.relative, e.is_folder, e.size) for e in copied] != [
                    (e.relative, e.is_folder, e.size) for e in plan.entries]:
                raise OSError("the copy is not complete")
            os.rename(long_path(staging), long_path(plan.destination))
        except Cancelled:
            status, problem = CANCELLED, "Stopped."
        except (OSError, Refused) as exc:
            log.warning("Copy failed: %s", exc)
            status, problem = FAILED, f"It failed: {explain(exc)}."
        if problem:
            problem += " The original was not touched."
            if ours and not self._discard(staging):
                problem += f" An unfinished copy could not be removed: {staging}"
            self._database.update_operation(operation, status, problem)
            return Outcome(False, problem, plan, operation)

        message = (f"Copied to {plan.destination}. All {plan.files:,} files were compared with "
                   "the original and match.")
        self._finish(operation, plan, COPIED if plan.kind == MOVE else DONE, message)
        return Outcome(True, message, plan, operation, can_remove_original=plan.kind == MOVE)

    def _copy_entry(self, task: Task, plan: Plan, entry: Entry, staging: str) -> None:
        source, target = entry.under(plan.source), entry.under(staging)
        if entry.is_folder:
            os.mkdir(long_path(target))
            return
        task.text = f"Copying {os.path.basename(source)}"
        start = task.done

        def report(done: int) -> None:
            task.done = start + done
        copy_file(source, target, report, task.cancelled)
        clear_read_only(target)
        flush_to_disk(target)
        task.done = start + entry.size
        if _hash(source, task) != _hash(target, task):
            raise OSError(f"the copy of {source} is not identical")
        set_attributes(target, entry.attributes)
        set_times(target, entry.created, entry.modified)

    @staticmethod
    def _discard(staging: str) -> bool:
        """Remove an unfinished copy made by this app."""
        if STAGING not in os.path.basename(staging):
            raise ValueError("Not an unfinished copy")
        if not os.path.lexists(long_path(staging)):
            return True
        try:
            return not _delete(staging, read_tree(staging, Task(lambda _t: None)))
        except (OSError, Refused):
            return False

    def remove_original(self, task: Task, outcome: Outcome) -> Outcome:
        """Second step of a move between drives, after the user agreed to it."""
        plan = outcome.plan
        if not (outcome.can_remove_original and plan.two_steps):
            raise Refused("There is no verified copy, so the original stays.")
        task.text = "Checking again before removing the original"
        # If a folder above became a link, both paths could lead to the only copy.
        safety.check_not_redirected(plan.source)
        safety.check_not_redirected(plan.destination)
        safety.check_can_leave(plan.source)
        if _contents(read_tree(plan.source, task)) != _contents(plan.entries):
            raise Refused("The original changed after it was copied, so it was kept.")
        copy = read_tree(plan.destination, task)
        if [(e.relative, e.size) for e in copy] != [
                (e.relative, e.size) for e in plan.entries]:
            raise Refused("The copy changed, so the original was kept.")
        _refuse_if_in_use(plan.source, plan.entries, task)
        self._database.update_operation(outcome.operation, REMOVING)
        task.text = "Removing the original"
        left = _delete(plan.source, plan.entries)
        if left:
            message = (f"The complete copy is at {plan.destination}, but {len(left)} original "
                       f"item(s) could not be removed, for example {left[0]}.")
            self._database.update_operation(outcome.operation, COPIED, message)
            return Outcome(False, message, plan, outcome.operation)
        message = f"Moved to {plan.destination}. {format_size(plan.size)} freed on " \
                  f"{plan.source[:2]}"
        self._finish(outcome.operation, plan, DONE, message)
        return Outcome(True, message, plan, outcome.operation)


def _hash(path: str, task: Task) -> bytes:
    digest = hashlib.sha256()
    with open(long_path(path), "rb", buffering=0) as file:
        while block := file.read(_BLOCK):
            digest.update(block)
            task.done += len(block)
            task.check()
    return digest.digest()


def _delete(root: str, entries: list[Entry]) -> list[str]:
    """Delete exactly these entries, contents first. Returns what could not be deleted.

    Folders are removed only when empty, so files that are not listed always survive.
    """
    left = []
    for entry in reversed(entries):
        path = entry.under(root)
        try:
            clear_read_only(path)
            (os.rmdir if entry.is_folder else os.unlink)(long_path(path))
        except OSError as exc:
            log.warning("Could not remove %s: %s", path, exc)
            left.append(path)
    return left


def describe(plan: Plan) -> list[str]:
    """Exactly what will happen, for the user to confirm."""
    amount = f"{plan.files:,} file(s), {format_size(plan.size)}"
    if plan.kind == NEW_FOLDER:
        return [f"Create the folder {plan.destination}"]
    if plan.kind == ORGANISE:
        folders: dict[str, int] = {}
        for _old, new in plan.steps:
            folders[os.path.dirname(new)] = folders.get(os.path.dirname(new), 0) + 1
        verb = "Put back" if plan.undo_of is not None else "Sort"
        return [f"{verb} {amount} in {plan.source}:",
                *(f"• {count} into {folder}" for folder, count in sorted(folders.items())),
                "Files stay on the same drive. Other files and all subfolders stay as they are."]
    lines = [f"{plan.kind} {amount}", f"From: {plan.source}", f"To: {plan.destination}"]
    if plan.two_steps:
        lines += ["Step 1: copy everything and compare every file with the original.",
                  "Step 2: ask you again, then remove the original."]
    elif plan.kind == COPY:
        lines.append("Every file is compared with the original. The original stays.")
    else:
        lines.append("Same drive, so this takes a moment and needs no extra space.")
    return lines


@dataclass(frozen=True)
class Operation:
    id: int
    kind: str
    source: str
    destination: str
    size: int
    files: int
    status: str
    message: str
    started_at: int
    details: dict

