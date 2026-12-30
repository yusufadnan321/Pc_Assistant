"""SQLite storage. Each call opens its own connection, so any thread may use it."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from core.drive_manager import DriveInfo
from core.file_manager import (
    COPIED, COPYING, INTERRUPTED, REMOVING, STAGING, WORKING, Operation)
from core.monitor import BETTER, GAINED, LOST, LOW, Event
from core.storage_history import SavedFile, SavedScan, ScanInfo
from core.storage_scanner import MB, ScanResult

log = logging.getLogger(__name__)

# Add a script to upgrade the schema; never edit one that has shipped.
MIGRATIONS = [
    """
    CREATE TABLE drive_readings (
        id INTEGER PRIMARY KEY,
        taken_at INTEGER NOT NULL,
        letter TEXT NOT NULL,
        serial TEXT NOT NULL,
        total INTEGER NOT NULL,
        free INTEGER NOT NULL
    );
    CREATE INDEX idx_readings_drive ON drive_readings (letter, serial, taken_at);
    CREATE INDEX idx_readings_time ON drive_readings (taken_at);
    """,
    """
    CREATE TABLE scans (
        id INTEGER PRIMARY KEY,
        root TEXT NOT NULL,
        include_windows INTEGER NOT NULL,
        finished_at INTEGER NOT NULL,
        size INTEGER NOT NULL,
        files INTEGER NOT NULL
    );
    CREATE INDEX idx_scans_root ON scans (root, finished_at);
    CREATE TABLE scan_items (
        scan_id INTEGER NOT NULL REFERENCES scans (id) ON DELETE CASCADE,
        kind TEXT NOT NULL,  -- 'folder', 'file' or 'category'
        name TEXT NOT NULL,  -- full path, or category name
        size INTEGER NOT NULL,
        modified INTEGER,
        PRIMARY KEY (scan_id, kind, name)
    ) WITHOUT ROWID;
    """,
    """
    ALTER TABLE scans ADD COLUMN drive_used INTEGER;
    ALTER TABLE scans ADD COLUMN drive_free INTEGER;
    ALTER TABLE scan_items ADD COLUMN created INTEGER;
    """,
    """
    CREATE TABLE operations (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        source TEXT NOT NULL,
        destination TEXT NOT NULL,
        size INTEGER NOT NULL,
        files INTEGER NOT NULL,
        status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        started_at INTEGER NOT NULL,
        details TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_operations_time ON operations (started_at);
    """,
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY,
        at INTEGER NOT NULL,
        letter TEXT NOT NULL,
        serial TEXT NOT NULL,
        kind TEXT NOT NULL,
        free INTEGER NOT NULL,
        total INTEGER NOT NULL,
        message TEXT NOT NULL,
        level INTEGER
    );
    CREATE INDEX idx_events_time ON events (at);
    CREATE INDEX idx_events_drive ON events (letter, serial, kind, id);
    """,
]
MIN_READING_INTERVAL = 3600  # seconds between saved readings of one drive
NEWEST_SCANS_KEPT = 5   # per scanned place; older ones are thinned to one per day
DAILY_SCANS_KEPT = 30
MIN_SAVED_FOLDER = 10 * MB
EVENTS_KEPT = 1000


def _text(value: str) -> str:
    """Windows allows damaged Unicode in file names, but SQLite does not."""
    return value.encode("utf-8", "replace").decode("utf-8")


class DatabaseManager:
    def __init__(self, path: Path):
        self._path = path
        try:
            self._migrate()
        except sqlite3.OperationalError:
            raise  # locked, disk full...: the file itself may be fine
        except sqlite3.DatabaseError as exc:
            damaged = path.with_name(f"{path.name}.damaged-{int(time.time())}")
            os.replace(path, damaged)
            log.error("Database damaged (%s). Kept as %s; starting a new one",
                      exc, damaged.name)
            self._migrate()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self._path, timeout=5)
        try:
            connection.execute("PRAGMA temp_store = MEMORY")
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def _migrate(self) -> None:
        with self._connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            for number, script in enumerate(MIGRATIONS[version:], version + 1):
                db.executescript(
                    f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")

    def save_drive_readings(self, drives: list[DriveInfo], retention_days: int,
                            now: int | None = None,
                            min_interval: int = MIN_READING_INTERVAL) -> int:
        """Save at most one reading per drive per interval, and drop expired ones."""
        now = int(time.time()) if now is None else now
        saved = 0
        with self._connect() as db:
            for drive in drives:
                if not drive.available:
                    continue
                last = db.execute(
                    "SELECT MAX(taken_at) FROM drive_readings"
                    " WHERE letter = ? AND serial = ?",
                    (drive.letter, drive.serial)).fetchone()[0]
                if last is not None and 0 <= now - last < min_interval:
                    continue
                db.execute(
                    "INSERT INTO drive_readings (taken_at, letter, serial, total, free)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (now, drive.letter, drive.serial, drive.total, drive.free))
                saved += 1
            db.execute("DELETE FROM drive_readings WHERE taken_at < ?",
                       (now - retention_days * 86400,))
        return saved

    def drive_readings(self, letter: str, serial: str | None = None,
                       since: int = 0) -> list[tuple[int, int, int]]:
        """(taken_at, total, free) for a drive letter, oldest first."""
        with self._connect() as db:
            return db.execute(
                "SELECT taken_at, total, free FROM drive_readings"
                " WHERE letter = ? AND serial = COALESCE(?, serial) AND taken_at >= ?"
                " ORDER BY taken_at", (letter, serial, since)).fetchall()

    def known_drives(self, since: int = 0) -> list[tuple[str, str]]:
        """(letter, serial) of every drive with readings."""
        with self._connect() as db:
            return db.execute(
                "SELECT DISTINCT letter, serial FROM drive_readings WHERE taken_at >= ?"
                " ORDER BY letter, serial", (since,)).fetchall()

    # --- Monitoring events ----------------------------------------------------------

    def save_events(self, events: list[Event], retention_days: int) -> None:
        with self._connect() as db:
            db.executemany(
                "INSERT INTO events (at, letter, serial, kind, free, total, message, level)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(e.at, e.letter, e.serial, e.kind, e.free, e.total, e.message, e.level)
                 for e in events])
            # The newest of each drive and kind stays: it says what was already reported.
            db.execute(
                "DELETE FROM events WHERE (at < ? OR id <= (SELECT MAX(id) FROM events) - ?)"
                " AND id NOT IN (SELECT MAX(id) FROM events GROUP BY letter, serial, kind)",
                (events[-1].at - retention_days * 86400, EVENTS_KEPT))

    def events(self, since: int = 0) -> list[Event]:
        """Newest first."""
        with self._connect() as db:
            return [Event(*row) for row in db.execute(
                "SELECT at, letter, serial, kind, free, total, message, level FROM events"
                " WHERE at >= ? ORDER BY id DESC", (since,))]

    def _last_event(self, column: str, letter: str, serial: str, kinds: tuple[str, str]):
        with self._connect() as db:
            return db.execute(
                f"SELECT {column} FROM events WHERE letter = ? AND serial = ?"
                " AND kind IN (?, ?) ORDER BY id DESC LIMIT 1",
                (letter, serial, *kinds)).fetchone()

    def last_level(self, letter: str, serial: str) -> int:
        """Warning level last reported for a drive; 0 if none."""
        row = self._last_event("level", letter, serial, (LOW, BETTER))
        return row[0] if row else 0

    def last_change(self, letter: str, serial: str) -> tuple[int, int] | None:
        """(at, free) of the last reported gain or loss."""
        return self._last_event("at, free", letter, serial, (LOST, GAINED))

    def save_scan(self, result: ScanResult, retention_days: int) -> int:
        """Save sizes and paths of the larger items of a scan; returns its id."""
        items = [("category", name, size, None, None)
                 for name, (size, _files) in result.categories.items()]
        items += [("file", i.path, i.size, int(i.modified), int(i.created))
                  for i in result.large_files]
        items += [("folder", i.path, i.size, int(i.modified), None)
                  for group in result.children.values() for i in group
                  if i.size >= MIN_SAVED_FOLDER]
        with self._connect() as db:
            scan_id = db.execute(
                "INSERT INTO scans (root, include_windows, finished_at, size, files,"
                " drive_used, drive_free) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_text(result.root), result.include_windows, int(result.finished_at),
                 result.size, result.files, result.drive_used,
                 result.drive_free)).lastrowid
            # OR IGNORE: two damaged names can become the same text.
            db.executemany("INSERT OR IGNORE INTO scan_items (scan_id, kind, name, size, modified, created)"
                           " VALUES (?, ?, ?, ?, ?, ?)",
                           ((scan_id, kind, _text(name), *rest)
                            for kind, name, *rest in items))
            db.execute("DELETE FROM scans WHERE finished_at < ?",
                       (int(result.finished_at) - retention_days * 86400,))
            self._thin_out(db, result.root, result.include_windows)
        return scan_id

    @staticmethod
    def _thin_out(db, root: str, include_windows: bool) -> None:
        """Many scans in one day must not push out the older ones to compare with."""
        days, kept = set(), 0
        for scan_id, finished_at in db.execute(
                "SELECT id, finished_at FROM scans WHERE root = ? AND include_windows = ?"
                " ORDER BY finished_at DESC, id DESC", (root, include_windows)).fetchall():
            day = time.localtime(finished_at)[:3]
            if kept < NEWEST_SCANS_KEPT or (day not in days and kept < DAILY_SCANS_KEPT):
                kept += 1
            else:
                db.execute("DELETE FROM scans WHERE id = ?", (scan_id,))
            days.add(day)

    def scans(self) -> list[ScanInfo]:
        """All saved scans, newest first."""
        with self._connect() as db:
            return [ScanInfo(row[0], row[1], bool(row[2]), *row[3:]) for row in db.execute(
                "SELECT id, root, include_windows, finished_at, size, files,"
                " drive_used, drive_free FROM scans ORDER BY finished_at DESC, id DESC")]

    def load_scan(self, info: ScanInfo) -> SavedScan:
        scan = SavedScan(info)
        with self._connect() as db:
            for kind, name, size, modified, created in db.execute(
                    "SELECT kind, name, size, modified, created FROM scan_items"
                    " WHERE scan_id = ?", (info.id,)):
                if kind == "category":
                    scan.categories[name] = size
                elif kind == "folder":
                    scan.folders[name] = size
                else:
                    scan.large_files[name] = SavedFile(size, modified or 0, created or 0)
        return scan

    # --- File operations ----------------------------------------------------------

    def begin_operation(self, kind: str, source: str, destination: str, size: int,
                        files: int, status: str) -> int:
        """Record an operation before it starts, so that none can go unrecorded."""
        with self._connect() as db:
            return db.execute(
                "INSERT INTO operations (kind, source, destination, size, files, status,"
                " started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (kind, _text(source), _text(destination), size, files, status,
                 int(time.time()))).lastrowid

    def update_operation(self, operation_id: int, status: str, message: str | None = None,
                         details: dict | None = None, size: int | None = None) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE operations SET status = ?, message = COALESCE(?, message),"
                " details = COALESCE(?, details), size = COALESCE(?, size) WHERE id = ?",
                (status, None if message is None else _text(message), None if details is None else json.dumps(details), size,
                 operation_id))

    def operations(self, limit: int = 200, since: int = 0) -> list[Operation]:
        """Newest first."""
        with self._connect() as db:
            return [Operation(*row[:-1], json.loads(row[-1])) for row in db.execute(
                "SELECT id, kind, source, destination, size, files, status, message,"
                " started_at, details FROM operations WHERE started_at >= ?"
                " ORDER BY id DESC LIMIT ?", (since, limit))]

    def operation(self, operation_id: int) -> Operation:
        return next(o for o in self.operations(-1) if o.id == operation_id)

    def close_interrupted_operations(self, retention_days: int) -> int:
        """At start-up, mark what a crash or power cut left unfinished. Returns how many."""
        found = 0
        for o in self.operations(-1):
            if o.status == COPYING:
                self.update_operation(o.id, INTERRUPTED, (
                    "The app closed during copying. The original was not touched. If "
                    f"{o.destination}{STAGING}{o.id} exists, it is incomplete and can be "
                    "deleted."))
            elif o.status == REMOVING:
                self.update_operation(o.id, COPIED, (
                    f"The app closed while removing the original. The complete copy is at "
                    f"{o.destination}. Parts of the original may remain at {o.source}."))
            elif o.status == WORKING:
                self.update_operation(o.id, INTERRUPTED, (
                    "The app closed during this operation, so only a part may have been done."))
            else:
                continue
            found += 1
        with self._connect() as db:
            db.execute("DELETE FROM operations WHERE started_at < ?",
                       (int(time.time()) - retention_days * 86400,))
        return found
