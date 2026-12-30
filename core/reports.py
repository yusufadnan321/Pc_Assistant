"""Writes the storage report from saved history. Reads the database only, not the drives."""
from __future__ import annotations

import os
import time
from collections import defaultdict
from pathlib import Path

from core.cleanup_manager import CLEAN, RECYCLE
from core.drive_manager import format_size
from core.duplicates import DUPLICATES
from core.file_manager import DONE, MOVE, UNDONE, Operation
from core.storage_history import (
    SavedScan, folder_changes, format_change, format_time)

SHOWN = 5
FINISHED = (DONE, UNDONE)

Section = tuple[str, list[str]]


def recovered(operations: list[Operation]) -> tuple[int, int]:
    """Bytes removed for good, and bytes sent to the Recycle Bin."""
    removed = recycled = 0
    for o in operations:
        if o.kind == DUPLICATES:
            recycled += sum(i["size"] for i in o.details.get("items", []))
        elif o.kind == CLEAN:
            for item in o.details.get("items", []):
                if item["method"] == RECYCLE:
                    recycled += item["freed"]
                else:
                    removed += item["freed"]
    return removed, recycled


def moved(operations: list[Operation]) -> dict[tuple[str, str], int]:
    """Bytes moved from one drive to another. Undoing a move is a move back."""
    totals: dict[tuple[str, str], int] = defaultdict(int)
    for o in operations:
        route = o.source[:2].upper(), o.destination[:2].upper()
        if o.kind == MOVE and o.status in FINISHED and route[0] != route[1]:
            totals[route] += o.size
    return dict(totals)


def unfinished(operations: list[Operation]) -> list[Operation]:
    return [o for o in operations if o.status not in FINISHED]


def largest_folders(scan: SavedScan) -> list[tuple[str, int]]:
    """Large folders without repeating a folder and its parent.

    A folder that is mostly one subfolder says little, so that subfolder is listed instead.
    """
    biggest_child: dict[str, int] = defaultdict(int)
    for path, size in scan.folders.items():
        parent = os.path.dirname(path)
        biggest_child[parent] = max(biggest_child[parent], size)
    chosen: list[tuple[str, int]] = []
    for path, size in sorted(scan.folders.items(), key=lambda f: -f[1]):
        if path == scan.info.root or biggest_child[path] * 2 >= size:
            continue
        if not any(path.startswith(other + "\\") for other, _size in chosen):
            chosen.append((path, size))
            if len(chosen) == SHOWN:
                break
    return chosen


def _drives(database, since: int) -> list[str]:
    lines = []
    for letter, serial in database.known_drives(since):
        readings = database.drive_readings(letter, serial, since)
        (first_at, _t, first), (last_at, total, last) = readings[0], readings[-1]
        percent = (total - last) / total * 100
        lines.append(f"{letter} {format_size(last)} free of {format_size(total)} "
                     f"({percent:.1f}% used) on {format_time(last_at)}.")
        if len(readings) > 1:
            low_at, _t, low = min(readings, key=lambda r: r[2])
            lines.append(f"    Before: {format_size(first)} free on {format_time(first_at)}. "
                         f"Change: {format_change(last - first)}.")
            lines.append(f"    Lowest: {format_size(low)} free on {format_time(low_at)}.")
        else:
            lines.append("    Only one reading so far, so there is nothing to compare.")
    return lines or ["No readings in this period."]


def _actions(operations: list[Operation]) -> list[str]:
    if not operations:
        return ["This app changed no files in this period."]
    removed, recycled = recovered(operations)
    lines = [f"Storage recovered by cleaning: {format_size(removed)}."]
    if recycled:
        lines.append(f"Sent to the Recycle Bin: {format_size(recycled)}. This frees space only "
                     "when the bin is emptied.")
    routes = moved(operations)
    lines += [f"Moved from {a} to {b} {format_size(size)}."
              for (a, b), size in sorted(routes.items())]
    if not routes:
        lines.append("Nothing was moved to another drive.")
    lines.append(f"Actions you confirmed: {len(operations):,}.")
    return lines


def _consumers(database, scans) -> list[str]:
    lines = []
    newest = {}
    for scan in scans:      # newest first
        newest.setdefault(scan.root, scan)
    for info in list(newest.values())[:SHOWN]:
        scan = database.load_scan(info)
        lines.append(f"{info.root} {format_size(info.size)} in {info.files:,} files, scanned "
                     f"{format_time(info.finished_at)}.")
        for name, size in sorted(scan.categories.items(), key=lambda c: -c[1])[:SHOWN]:
            lines.append(f"    {format_size(size)}   {name}")
        folders = largest_folders(scan)
        if folders:
            lines.append("  Largest folders:")
            lines += [f"    {format_size(size)}   {path}" for path, size in folders]
    return lines or ["No scan in this period. Use Storage Scanner to make one."]


def _growth(database, scans) -> list[str]:
    lines = []
    places = defaultdict(list)
    for scan in scans:
        places[scan.root, scan.include_windows].append(scan)
    for (root, windows), found in places.items():
        if len(found) < 2:
            continue
        new, old = database.load_scan(found[0]), database.load_scan(found[-1])
        lines.append(f"{root}{' (with the whole Windows folder)' if windows else ''}: "
                     f"{format_change(new.info.size - old.info.size)} from "
                     f"{format_time(old.info.finished_at)} to "
                     f"{format_time(new.info.finished_at)}.")
        changes = sorted(folder_changes(old, new), key=lambda c: -abs(c.change))[:SHOWN]
        lines += [f"    {format_change(c.change)}   {c.path}" for c in changes]
    return lines or ["Two scans of the same place are needed to show this."]


def build(database, days: int, now: int | None = None) -> list[Section]:
    """Sections of (heading, lines) about the last days."""
    now = int(time.time()) if now is None else now
    since = now - days * 86400
    operations = database.operations(-1, since)
    scans = [s for s in database.scans() if s.finished_at >= since]
    events = database.events(since)
    problems = unfinished(operations)
    warnings = [f"{format_time(e.at)}   {e.message}" for e in events[:SHOWN]]
    if len(events) > SHOWN:
        warnings.append(f"And {len(events) - SHOWN:,} earlier. See Monitoring.")
    failed = [f"{format_time(o.started_at)}   {o.kind}: "
              + (o.message if o.message.startswith(o.status) else f"{o.status}. {o.message}")
              for o in problems[:SHOWN]]
    if len(problems) > SHOWN:
        failed.append(f"And {len(problems) - SHOWN:,} earlier. See the Actions tab.")
    return [
        ("Free space, now and before", _drives(database, since)),
        ("Recovered and moved", _actions(operations)),
        ("Failed or not completely done", failed or ["None."]),
        ("Largest users of space", _consumers(database, scans)),
        ("Changes between the first and last scan", _growth(database, scans)),
        ("Noticed by monitoring", warnings or ["Nothing, or monitoring was off."]),
    ]


def save(sections: list[Section], period: str, folder: Path, now: float | None = None) -> Path:
    """Write the report as a new text file; never replaces one."""
    now = time.time() if now is None else now
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"Storage report: {period}", f"Written {format_time(now)}", ""]
    for heading, content in sections:
        lines += [heading, "-" * len(heading), *content, ""]
    stem = time.strftime("report-%Y-%m-%d-%H%M%S", time.localtime(now))
    path, number = folder / f"{stem}.txt", 2
    while path.exists():
        path, number = folder / f"{stem}-{number}.txt", number + 1
    with open(path, "x", encoding="utf-8") as file:
        file.write("\n".join(lines))
    return path
