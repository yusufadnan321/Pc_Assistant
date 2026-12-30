"""Decides when free space deserves a warning. Compares capacity readings only: it never
looks at files. All state is in the database, so a restart does not repeat warnings."""
from __future__ import annotations

import time
from dataclasses import dataclass

from core.drive_manager import DriveInfo, format_size
from core.storage_history import format_time

GB = 1024 ** 3
WATCHED = ("Local disk", "Removable drive")     # a CD is always full
WINDOW = 24 * 3600      # a change is measured against readings of the last day

LOW, BETTER, LOST, GAINED = "Low space", "More room", "Space lost", "Space gained"

# Percent used at which each level starts. Level 4 is the user's own limit in GB.
_LEVELS = ((95, 3), (93, 2), (85, 1))
_OWN_LIMIT = 4


@dataclass(frozen=True)
class Limits:
    change: int         # bytes gained or lost that count as a significant change
    low: int            # warn below this many free bytes on the Windows drive


@dataclass(frozen=True)
class Event:
    at: int
    letter: str
    serial: str
    kind: str
    free: int
    total: int
    message: str
    level: int | None = None    # only for LOW and BETTER
    notify: bool = False        # show a notice; not stored


def level_of(drive: DriveInfo, limits: Limits, slack: float = 0) -> int:
    """0 for enough space, up to 4. Slack makes it stricter, so that a drive hovering
    around a limit does not cause a warning each time it crosses it."""
    if drive.is_system and drive.free < limits.low * (1 + slack / 10):
        return _OWN_LIMIT
    percent = drive.percent_used + slack
    return next((level for start, level in _LEVELS
                 if percent > start or (percent == start and level != 3)), 0)


def _low_message(drive: DriveInfo, level: int, limits: Limits) -> str:
    free, percent = format_size(drive.free), f"{drive.percent_used:.1f}%"
    return {
        1: f"{drive.letter} is getting full: {percent} used, {free} free.",
        2: f"{drive.letter} is close to the critical level: {percent} used, {free} free.",
        3: f"{drive.letter} is critically full: {percent} used, {free} free.",
        4: f"{drive.letter} has only {free} free, less than your limit of "
           f"{format_size(limits.low)}.",
    }[level]


def _own_work(operations, letter: str, since: int) -> bool:
    """Whether this app itself changed files on the drive in that time."""
    for o in operations:
        if o.started_at < since:
            continue
        paths = [o.source, o.destination]
        for item in o.details.get("items", []):
            paths += [item.get("location", ""), item.get("removed", "")]
        if any(p[:2].upper() == letter for p in paths):
            return True
    return False


def _level_event(database, drive: DriveInfo, limits: Limits, now: int) -> Event | None:
    known = database.last_level(drive.letter, drive.serial)
    level = level_of(drive, limits)
    if level > known:
        return Event(now, drive.letter, drive.serial, LOW, drive.free, drive.total,
                     _low_message(drive, level, limits), level, True)
    level = level_of(drive, limits, slack=1)
    if level < known:
        return Event(now, drive.letter, drive.serial, BETTER, drive.free, drive.total,
                     f"{drive.letter} has more room again: {format_size(drive.free)} free, "
                     f"{drive.percent_used:.1f}% used.", level)
    return None


def _change_event(database, drive: DriveInfo, limits: Limits, now: int) -> Event | None:
    since = now - WINDOW
    readings = [(at, free) for at, _total, free
                in database.drive_readings(drive.letter, drive.serial, since) if at <= now]
    last = database.last_change(drive.letter, drive.serial)
    if last and since <= last[0] <= now:    # do not report the same change twice
        readings = [last, *(r for r in readings if r[0] > last[0])]
    if not readings:
        return None
    most = max(readings, key=lambda r: r[1])
    least = min(readings, key=lambda r: r[1])
    if most[1] - drive.free >= limits.change:
        kind, (at, free), word = LOST, most, "less"
    elif drive.free - least[1] >= limits.change:
        kind, (at, free), word = GAINED, least, "more"
    else:
        return None
    own = _own_work(database.operations(-1, at), drive.letter, at)
    message = (f"{drive.letter} has {format_size(abs(drive.free - free))} {word} free space "
               f"than at {format_time(at)}: {format_size(free)} then, "
               f"{format_size(drive.free)} now.")
    if own:
        message += " This app moved, copied or cleaned files there in that time."
    return Event(now, drive.letter, drive.serial, kind, drive.free, drive.total, message,
                 notify=kind == LOST and not own)


def check(database, drives: list[DriveInfo], limits: Limits, retention_days: int,
          now: int | None = None) -> list[Event]:
    """Compare the drives with earlier readings; save and return what is worth knowing."""
    now = int(time.time()) if now is None else now
    events = []
    for drive in drives:
        if drive.available and drive.kind in WATCHED:
            for find in (_level_event, _change_event):
                event = find(database, drive, limits, now)
                if event:
                    events.append(event)
    if events:
        database.save_events(events, retention_days)
        # Keep the exact reading too, although the hourly one may just have been saved.
        changed = {e.letter for e in events}
        database.save_drive_readings([d for d in drives if d.letter in changed],
                                     retention_days, now, min_interval=1)
    return events
