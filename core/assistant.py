"""Answers questions from saved scans and live drive readings. Read-only."""
from __future__ import annotations

import os
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from core import cleanup_manager, duplicates, file_manager, safety
from core import interpreter as i
from core.classifier import (
    APP_CACHE, APP_DATA, BROWSER_CACHE, DOWNLOADS, FORBIDDEN, INSTALLERS, LOGS, PERSONAL,
    RECYCLE_BIN, TEMP, Rule, classify_path)
from core.drive_manager import CRITICAL, WARNING, DriveInfo, format_size, system_drive
from core.interpreter import Request, interpret
from core.storage_history import (
    SavedScan, format_change, format_time, investigate, possible_app)

MB = 1024 ** 2
PAGE = 10                       # items shown at a time
SAVED_MINIMUM = 10 * MB         # scans keep files and folders from this size
UNUSED_DAYS = 180
RECENT_DAYS = 7
STALE_AFTER = 86400             # seconds after which an answer suggests a new scan

EXAMPLES = [
    "Why is my C drive getting full?",
    "Find everything larger than 1 GB on C",
    "Show me the largest folders",
    "Find files that have not been used for six months",
    "Find unnecessary temporary files",
    "Is my Downloads folder taking too much space?",
    "Find duplicate videos",
    "What changed since the previous scan?",
    "Move my Projects folder from C to D",
    "Organise my Downloads folder by type",
]


@dataclass(frozen=True)
class Found:
    path: str
    size: int
    note: str = ""


@dataclass
class Reply:
    lines: list[str] = field(default_factory=list)
    items: list[Found] = field(default_factory=list)
    after: list[str] = field(default_factory=list)      # shown below the items
    offer_scan: str | None = None   # suggest scanning this place
    start_scan: str | None = None   # the user agreed: scan it now
    include_windows: bool = False   # for that scan
    then_ask: str = ""              # question to answer once the scan is done
    # Page to open, filled in: kind, item or place, destination folder. The user
    # checks and confirms it there; the assistant itself never changes files.
    offer_task: tuple[str, str, str] | None = None
    start_task: tuple[str, str, str] | None = None


def _within(path: str, folder: str) -> bool:
    return path.lower().startswith(folder.lower().rstrip("\\") + "\\")


def _date(timestamp: float) -> str:
    return format_time(timestamp)[:10] if timestamp > 0 else "unknown"


class Assistant:
    def __init__(self, database, detect: Callable[[], list[DriveInfo]]):
        self._database = database
        self._detect = detect
        self._previous: Request | None = None
        self._pending: tuple[str, str] | None = None    # scan offered: place, question
        self._task: tuple[str, str, str] | None = None  # file task offered
        self._rest: list[Found] = []
        self._drives: dict[str, DriveInfo] = {}

    def answer(self, text: str) -> Reply:
        request = interpret(text, self._previous)
        pending, self._pending = self._pending, None
        task, self._task = self._task, None
        if request.intent == i.YES:
            if task:
                return Reply(["Opening it. Nothing changes until you confirm there."],
                             start_task=task)
            if pending:
                return self._start_scan(*pending)
            return Reply(["There is nothing waiting for a yes. What would you like to know?"])
        if request.intent == i.NO:
            return Reply(["Okay, nothing was done."])
        if request.intent == i.MORE:
            return self._list([], self._rest) if self._rest else Reply(
                ["There is nothing more to show."])

        self._rest = []
        self._drives = {d.letter: d for d in self._detect()}
        for letter in (request.drive, request.target):
            if letter and letter not in self._drives:
                return Reply([f"I cannot find a drive {letter} on this PC. I can see "
                              f"{', '.join(self._drives)}."])
        handlers = {
            i.HELP: self._help, i.STATUS: self._status, i.WHY_FULL: self._why_full,
            i.CHANGES: self._changes, i.SCAN: self._scan, i.FILES: self._files,
            i.FOLDERS: self._folders, i.FOLDER: self._folder, i.CATEGORY: self._category,
            i.DUPLICATES: self._duplicates, i.MOVABLE: self._movable, i.MOVE: self._move,
            i.COPY: self._move, i.ORGANISE: self._organise, i.RENAME: self._open_form,
            i.NEW_FOLDER: self._open_form,
        }
        handler = handlers.get(request.intent)
        if handler is None:
            return Reply(["I did not understand that. I follow fixed patterns, not a real AI "
                          "model, so simple wording works best. For example:",
                          *(f"• {example}" for example in EXAMPLES[:5])])
        reply = handler(request)
        if request.intent != i.HELP:
            self._previous = request
        self._task = reply.offer_task
        if reply.offer_scan:
            # A question that needed the scan is answered again after it.
            question = "" if request.intent == i.SCAN else text
            self._pending = (reply.offer_scan, question)
        return reply

    # --- Shared helpers ---------------------------------------------------------

    def _load(self, drive: str | None) -> SavedScan | Reply:
        """Newest whole-drive scan, or a reply offering to make one."""
        root = (drive or system_drive()) + "\\"
        info = next((s for s in self._database.scans() if s.root == root), None)
        if info:
            return self._database.load_scan(info)
        known = self._drives.get(root[:2])
        if known and not known.available:
            return Reply([f"{root[:2]} cannot be read. {known.error}"])
        return Reply([f"I have no finished scan of {root} yet, so I cannot answer that. "
                      "Shall I scan it now? Scanning only looks and changes nothing."],
                     offer_scan=root)

    def _start_scan(self, root: str, question: str = "") -> Reply:
        # Same options as the last scan, so that the two can be compared.
        last = next((s for s in self._database.scans() if s.root == root), None)
        return Reply([f"Scanning {root} now."], start_scan=root, then_ask=question,
                     include_windows=bool(last and last.include_windows))

    @staticmethod
    def _source(scan: SavedScan) -> str:
        text = f"Based on the scan of {scan.info.root} from {format_time(scan.info.finished_at)}."
        if time.time() - scan.info.finished_at > STALE_AFTER:
            text += " Things may have changed since; type “scan " + (
                f"{scan.info.root[0]}” for fresh results.")
        return text

    def _list(self, lines: list[str], items: list[Found], after: list[str] = (),
              **extra) -> Reply:
        self._rest = items[PAGE:]
        after = list(after)
        if self._rest:
            after.insert(0, f"{len(self._rest):,} more. Type “more” to see the next ones.")
        return Reply(lines, items[:PAGE], after, **extra)

    # --- Answers ----------------------------------------------------------------

    def _help(self, _request: Request) -> Reply:
        return Reply(["I answer questions about your storage from saved scans on this PC. I "
                      "recognise common phrases; I am not a real AI model. File changes always "
                      "need your confirmation in the File Manager. Try:",
                      *(f"• {example}" for example in EXAMPLES)])

    def _status(self, request: Request) -> Reply:
        lines = []
        for drive in self._drives.values():
            if request.drive in (None, drive.letter):
                lines.append(
                    f"{drive.letter} {drive.status}: {format_size(drive.free)} free of "
                    f"{format_size(drive.total)} ({drive.percent_used:.1f}% used)."
                    if drive.available else f"{drive.letter} {drive.error}")
        full = [d.letter for d in self._drives.values() if d.status in (CRITICAL, WARNING)]
        if full and request.drive in (None, *full):
            lines.append(f"Ask “Why is {(request.drive or full[0])[0]} drive full?” to see "
                         "what uses the space.")
        return Reply(lines)

    def _why_full(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        drive = self._drives.get(request.drive or system_drive())
        lines = []
        if drive and drive.available:
            lines.append(f"{drive.letter} has {format_size(drive.free)} free of "
                         f"{format_size(drive.total)} ({drive.status.lower()}).")
        if isinstance(scan, Reply):
            scan.lines = lines + scan.lines
            return scan
        lines.append("What uses the most space:")
        ranked = sorted(scan.categories.items(), key=lambda x: -x[1])
        lines += [f"• {name}: {format_size(size)}" for name, size in ranked[:5]]
        hidden = (scan.info.drive_used or 0) - scan.info.size
        if hidden > SAVED_MINIMUM:
            lines.append(f"• Not visible to the scan (mostly Windows and protected folders): "
                         f"{format_size(hidden)}")
        review = sum(size for name, size in ranked if name in i.REVIEWABLE)
        lines.append(f"About {format_size(review)} is in categories worth reviewing, such as "
                     "caches, downloads and temporary files. Not all of it is disposable. Ask "
                     "“Find unnecessary files” for details.")
        old = self._earlier(scan)
        if old:
            grown = sorted((f for f in investigate(scan, old).folders if f.change > 0),
                           key=lambda f: -f.change)
            if grown:
                lines.append(f"Since the scan of {format_time(old.info.finished_at)}, "
                             f"{grown[0].path} grew most ({format_change(grown[0].change)}).")
        return self._list(
            lines + ["The largest places and files:"], self._biggest(scan)[:PAGE],
            [self._source(scan)])

    @staticmethod
    def _notable_folders(scan: SavedScan) -> list[Found]:
        """Large folders, leaving out those that only wrap one big subfolder."""
        largest_child: dict[str, int] = defaultdict(int)
        for path, size in scan.folders.items():
            parent = os.path.dirname(path)
            largest_child[parent] = max(largest_child[parent], size)
        found = []
        for path, size in scan.folders.items():
            rule = classify_path(path, True)
            if rule.strong and classify_path(os.path.dirname(path), True) is rule:
                continue  # already inside a listed cache, program folder...
            if rule.strong or largest_child[path] < 0.8 * size:
                found.append(Found(path, size, rule.category))
        return sorted(found, key=lambda f: -f.size)

    def _biggest(self, scan: SavedScan) -> list[Found]:
        """Files and folders that do not contain each other."""
        candidates = [f for f in self._notable_folders(scan)
                      if classify_path(f.path, True).strong]
        candidates += [Found(path, file.size, classify_path(path, False).category)
                       for path, file in scan.large_files.items()]
        folders: list[str] = []
        chosen = []
        for item in sorted(candidates, key=lambda f: -f.size):
            if len(chosen) == PAGE:
                break
            if not any(_within(item.path, folder) for folder in folders):
                chosen.append(item)
                if item.path in scan.folders:
                    folders.append(item.path)
        return chosen

    def _earlier(self, scan: SavedScan) -> SavedScan | None:
        info = next((s for s in self._database.scans()
                     if s.root == scan.info.root and s.id != scan.info.id
                     and s.include_windows == scan.info.include_windows), None)
        return self._database.load_scan(info) if info else None

    def _changes(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        old = self._earlier(scan)
        if old is None:
            return Reply([f"There is only one scan of {scan.info.root}, from "
                          f"{format_time(scan.info.finished_at)}, so I have nothing to "
                          "compare it with. Shall I scan again now?"],
                         offer_scan=scan.info.root)
        found = investigate(scan, old)
        lines = [f"Between {format_time(old.info.finished_at)} and "
                 f"{format_time(scan.info.finished_at)}, the scanned files on "
                 f"{scan.info.root} changed by "
                 f"{format_change(scan.info.size - old.info.size)}."]
        if None not in (old.info.drive_free, scan.info.drive_free):
            lines.append(f"Free space went from {format_size(old.info.drive_free)} to "
                         f"{format_size(scan.info.drive_free)}.")
        items = []
        for f in sorted(found.folders, key=lambda f: -abs(f.change)):
            app = possible_app(f.path)
            items.append(Found(f.path, f.size, format_change(f.change)
                               + (f", possibly {app}" if app else "")))
        lines.append("Folders that changed most:" if items
                     else "No folder changed by 20 MB or more.")
        return self._list(lines, items, [
            "Program names are guesses from folder names. See the Storage Investigation page "
            "for files and other periods.", self._source(scan)])

    def _scan(self, request: Request) -> Reply:
        root = (request.drive or system_drive()) + "\\"
        drive = self._drives.get(root[:2])
        if drive and not drive.available:
            return Reply([f"{root[:2]} cannot be scanned. {drive.error}"])
        return self._start_scan(root)

    def _files(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        extensions = {"." + e for e in i.FILE_TYPES.get(request.file_type, "").split()}
        unused = request.unused or (request.days and not request.recent)
        days = request.days or (RECENT_DAYS if request.recent else UNUSED_DAYS)
        limit = time.time() - days * 86400
        items = []
        for path, file in scan.large_files.items():
            if file.size < (request.min_size or 0) or (
                    request.max_size and file.size > request.max_size):
                continue
            if extensions and os.path.splitext(path)[1].lower() not in extensions:
                continue
            rule = classify_path(path, False)
            if request.categories and rule.category not in request.categories:
                continue
            if request.recent and file.created < limit:
                continue
            if unused and (max(file.modified, file.created) > limit
                           or rule.risk == FORBIDDEN or _is_program(path, rule)):
                continue
            when = (f", created {_date(file.created)}" if request.recent
                    else f", last changed {_date(file.modified)}" if unused else "")
            items.append(Found(path, file.size, rule.category + when))
        items.sort(key=lambda f: -f.size)

        kind = request.file_type or "files"
        about = [f"of {format_size(request.min_size)} or more" if request.min_size else "",
                 f"up to {format_size(request.max_size)}" if request.max_size else "",
                 f"created in the last {days} days" if request.recent else "",
                 f"not changed for {days} days" if unused else ""]
        described = " ".join([kind, *filter(None, about)])
        total = sum(f.size for f in items)
        lines = [f"I found {len(items):,} {described} on {scan.info.root}, "
                 f"{format_size(total)} in total." if items
                 else f"I found no {described} on {scan.info.root}."]
        after = []
        if unused:
            after.append("Windows does not reliably record when a file was last opened, so "
                         "this uses the dates it was created and last changed. A file you only "
                         "read can still be in use. Windows and program files are left out.")
        if request.min_size and not request.file_type:
            after.append("These are single files. For folders, ask: largest folders over "
                         f"{format_size(request.min_size)}")
        if (request.min_size or 0) < SAVED_MINIMUM:
            after.append("Only files of 10 MB or more are included.")
        if items:
            after.append("Large does not mean unnecessary. Check what a file is before acting.")
        return self._list(lines, items, [*after, self._source(scan)])

    def _folders(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        items = [f for f in self._notable_folders(scan) if f.size >= (request.min_size or 0)]
        return self._list(
            [f"The largest folders on {scan.info.root}:" if items
             else f"I found no such folders on {scan.info.root}."], items,
            ["Some of these are inside others, so do not add them up.", self._source(scan)])

    def _category(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        categories = request.categories or i.REVIEWABLE
        totals = [(name, scan.categories.get(name, 0)) for name in categories]
        total = sum(size for _name, size in totals)
        lines = []
        if request.wants_delete:
            lines.append("The Cleanup Manager can remove what is safe to remove, after showing "
                         "you each item and asking. For orientation:")
        if len(categories) == 1:
            lines.append(f"{categories[0]} on {scan.info.root}: {format_size(total)} in total.")
        else:
            lines.append(f"Worth reviewing on {scan.info.root}: {format_size(total)} in total.")
            lines += [f"• {name}: {format_size(size)}"
                      for name, size in sorted(totals, key=lambda t: -t[1]) if size >= MB]

        found: dict[str, tuple[Found, Rule]] = {}
        for path, size in scan.folders.items():
            rule = classify_path(path, True)
            if rule.category in categories and (
                    classify_path(os.path.dirname(path), True).category != rule.category):
                found[path] = (Found(path, size, f"{rule.category}, {rule.risk.lower()} risk"),
                               rule)
        for path, file in scan.large_files.items():
            rule = classify_path(path, False)
            if rule.category in categories and not any(
                    _within(path, f) and parent.category == rule.category
                    for f, (_item, parent) in list(found.items())):
                found[path] = (Found(path, file.size,
                                     f"{rule.category}, {rule.risk.lower()} risk"), rule)
        items = sorted((item for item, _rule in found.values()
                        if item.size >= (request.min_size or 0)), key=lambda f: -f.size)
        after = []
        if len(categories) <= 2:
            after += dict.fromkeys(rule.advice for _item, rule in found.values())
        if total:
            after.append("Only items of 10 MB or more are listed; totals include smaller ones.")
        reply = self._list(lines, items, [*after, self._source(scan)])
        if set(categories) & _CLEANABLE:
            reply.after.append("Shall I open the Cleanup Manager? It lists only what it can "
                               "safely clean, which is less than this.")
            reply.offer_task = (cleanup_manager.CLEAN, "", "")
        return reply

    def _matches(self, request: Request) -> tuple[list[tuple[SavedScan, str]], Reply | None]:
        """Folders with the requested name, best first, in the scans of all drives."""
        name = request.folder.lower().rstrip("\\")
        first = request.drive or system_drive()
        letters = [first] if request.drive else [
            first, *(d for d in self._drives if d != first)]
        exact, partial, missing = [], [], None
        for letter in letters:
            scan = self._load(letter)
            if isinstance(scan, Reply):
                missing = missing or scan
                continue
            for path in scan.folders:
                last = path.lower().rsplit("\\", 1)[-1]
                if name in (last, path.lower()):
                    exact.append((scan, path))
                elif name in last:
                    partial.append((scan, path))
        found = exact or partial
        # Personal and ordinary folders before those inside programs and caches.
        found.sort(key=lambda m: (classify_path(m[1], True).strong,
                                  _is_app_data(m[1]), -m[0].folders[m[1]]))
        return found, missing

    def _not_found(self, request: Request, missing: Reply | None) -> Reply:
        if missing:
            missing.lines = [f"I have not found a folder called “{request.folder}” so far.",
                             *missing.lines]
            return missing
        where = request.drive or "the scanned drives"
        return Reply([f"I found no folder of 10 MB or more called “{request.folder}” on "
                      f"{where}. If it exists, it is small, protected or newer than the last "
                      "scan. You can also type its full path."])

    def _folder(self, request: Request) -> Reply:
        found, missing = self._matches(request)
        if not found:
            return self._not_found(request, missing)
        ordinary = [m for m in found if not classify_path(m[1], True).strong
                    and not _is_app_data(m[1])] or found
        if len(ordinary) > 1:
            return self._list(
                [f"Several folders match “{request.folder}”. Type a full path for details:"],
                [Found(path, scan.folders[path], classify_path(path, True).category)
                 for scan, path in ordinary])
        scan, path = ordinary[0]
        size = scan.folders[path]
        rule = classify_path(path, True)
        lines = []
        if request.wants_delete:
            lines.append("I do not delete whole folders. Look inside and decide file by file, "
                         "or ask me to find unnecessary files.")
        lines.append(f"{path} uses {format_size(size)}.")
        used = scan.info.drive_used or scan.info.size
        share = size / used * 100 if used else 0
        verdict = ("That is a large part" if share >= 20 else "That is a noticeable part"
                   if share >= 5 else "That is only a small part, so it is not the main cause")
        lines.append(f"{verdict}: {share:.1f}% of the space used on {path[:2]}")
        lines.append(rule.advice)
        inside = [Found(p, s, "folder") for p, s in scan.folders.items()
                  if os.path.dirname(p) == path]
        inside += [Found(p, f.size, "file") for p, f in scan.large_files.items()
                   if os.path.dirname(p) == path]
        if inside:
            lines.append("Largest things inside:")
        return self._list(lines, sorted(inside, key=lambda f: -f.size), [self._source(scan)])

    def _duplicates(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        extensions = {"." + e for e in i.FILE_TYPES.get(request.file_type, "").split()}
        groups = defaultdict(list)
        for path, file in scan.large_files.items():
            if (not extensions or os.path.splitext(path)[1].lower() in extensions) and (
                    classify_path(path, False).risk != FORBIDDEN):
                groups[file.size].append(path)
        items = [Found(path, size, f"group {number}")
                 for number, (size, paths) in enumerate(sorted(
                     ((s, p) for s, p in groups.items() if len(p) > 1), reverse=True), 1)
                 for path in sorted(paths)]
        kind = request.file_type or "files"
        return self._list(
            [f"These {kind} on {scan.info.root} have exactly the same size as another one, so "
             "they may be duplicates:" if items else
             f"I found no {kind} of 10 MB or more with exactly the same size on "
             f"{scan.info.root}."],
            items, ["Same size does not prove the contents match. The Cleanup Manager compares "
                    "the contents. Shall I open it?"] * bool(items) + [self._source(scan)],
            offer_task=(duplicates.DUPLICATES, scan.info.root, "") if items else None)

    def _movable(self, request: Request) -> Reply:
        scan = self._load(request.drive)
        if isinstance(scan, Reply):
            return scan
        items = [Found(path, file.size, rule.category)
                 for path, file in scan.large_files.items()
                 if (rule := classify_path(path, False)) in (PERSONAL, DOWNLOADS, INSTALLERS)]
        items.sort(key=lambda f: -f.size)
        return self._list(
            [f"Large personal files, downloads and installers on {scan.info.root} that may suit "
             f"another drive, {format_size(sum(f.size for f in items))} in total:" if items else
             f"I found no large personal files, downloads or installers on {scan.info.root}."],
            items, ["Installed programs and their data are left out, because moving them by hand "
                    "breaks them.", self._source(scan)])

    def _find_items(self, request: Request) -> tuple[list[tuple[str, int | None]],
                                                     Reply | None]:
        """Existing folders or files the user may mean, with their size if known."""
        name = request.folder
        if name[1:2] == ":":
            return [(safety.resolve(name), None)], None
        known = safety.known_folders().get(name.lower())
        if known and request.drive in (None, known[:2].upper()):
            return [(known, None)], None
        found, missing = self._matches(request)
        return [(path, scan.folders[path]) for scan, path in found
                if os.path.lexists(path)], missing if not found else None

    def _move(self, request: Request) -> Reply:
        """Find the item, check the rules, and offer the filled-in File Manager form."""
        copying = request.intent == i.COPY
        kind = file_manager.COPY if copying else file_manager.MOVE
        verb = kind.lower()
        if not request.folder:
            return Reply([f"Tell me which folder to {verb}, for example: {kind} my Projects "
                          "folder from C to D. You can also type a full path.",
                          "Or choose it yourself in the File Manager."],
                         offer_task=(kind, "", ""))
        try:
            found, missing = self._find_items(request)
        except safety.Refused as exc:
            return Reply([str(exc)])
        if not found:
            return self._not_found(request, missing)
        check = safety.check_can_copy if copying else safety.check_can_leave
        allowed, refusal = [], ""
        for path, size in found:
            try:
                check(path)
                allowed.append((path, size))
            except safety.Refused as exc:
                refusal = refusal or f"I cannot {verb} {path}. {exc}"
        if not allowed:
            return Reply([refusal])
        if len(allowed) > 1:
            return self._list([f"Several folders match “{request.folder}”. Type the full path of "
                               "the one you mean:"],
                              [Found(path, size or 0) for path, size in allowed])
        path, size = allowed[0]
        lines = [f"I found {path}" + (f", {format_size(size)} at the last scan." if size
                                      else ".")]
        target = self._drives.get(request.target or "")
        if target is None:
            target = max((d for d in self._drives.values()
                          if d.available and d.letter != path[:2].upper()),
                         key=lambda d: d.free, default=None)
            if target is None:
                return Reply([*lines, f"I see no other drive to {verb} it to."])
            lines.append(f"You did not name a drive. {target.letter} has the most room.")
        if target.letter == path[:2].upper() and not copying:
            return Reply([*lines, f"It is already on {target.letter} To move it within the "
                          "drive, choose the folder in the File Manager."],
                         offer_task=(kind, path, ""))
        if not target.available:
            return Reply([*lines, f"{target.letter} cannot be used. {target.error}"])
        if size and target.free < size + file_manager.MARGIN:
            return Reply([*lines, f"It does not fit: {target.letter} has only "
                          f"{format_size(target.free)} free."])
        destination = f"{target.letter}\\{os.path.basename(path)}"
        lines.append(f"I suggest {destination}, with {format_size(target.free)} free there now.")
        lines.append("Shall I open this in the File Manager? It checks for open files, "
                     "shortcuts and other problems, and nothing changes until you confirm.")
        return Reply(lines, offer_task=(kind, path, target.letter + "\\"))

    def _organise(self, request: Request) -> Reply:
        if not request.folder:
            return Reply(["Tell me which folder to organise, for example: Organise my Downloads "
                          "folder. Or choose it in the File Manager."],
                         offer_task=(file_manager.ORGANISE, "", ""))
        try:
            found, missing = self._find_items(request)
            if not found:
                return self._not_found(request, missing)
            if len(found) > 1:
                return self._list([f"Several folders match “{request.folder}”. Type the full "
                                   "path of the one you mean:"],
                                  [Found(path, size or 0) for path, size in found])
            path = found[0][0]
            safety.check_can_organise(path)
        except (safety.Refused, OSError) as exc:
            return Reply([f"I cannot organise that. {exc}"])
        return Reply([f"I can sort the files directly in {path} into folders such as Photos, "
                      "Documents and Installers. Subfolders and other files stay as they are, "
                      "and it can be undone.",
                      "Shall I open this in the File Manager? Nothing changes until you "
                      "confirm."], offer_task=(file_manager.ORGANISE, path, ""))

    def _open_form(self, request: Request) -> Reply:
        kind = (file_manager.RENAME if request.intent == i.RENAME
                else file_manager.NEW_FOLDER)
        return Reply(["You can do that in the File Manager. Shall I open it?"],
                     offer_task=(kind, "", ""))


_CLEANABLE = {rule.category for rule in (
    TEMP, APP_CACHE, BROWSER_CACHE, RECYCLE_BIN, INSTALLERS, LOGS)}


def _is_program(path: str, rule: Rule) -> bool:
    """Programs installed below AppData: unchanged for long, but possibly used daily."""
    return rule is APP_DATA and path.lower().endswith((".exe", ".dll"))


def _is_app_data(path: str) -> bool:
    return classify_path(path, True) is APP_DATA or "\\appdata\\" in path.lower() + "\\"
