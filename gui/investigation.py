"""Storage Investigation page: what changed between two saved scans."""
from __future__ import annotations

import logging
import sqlite3
import tkinter as tk
from tkinter import ttk

from core.drive_manager import format_size
from core.storage_history import (
    STATUS_HELP, FileChange, FolderChange, ScanInfo, format_change, format_time,
    investigate, possible_app, report)
from gui.scanner import MAX_ROWS, Table, format_date, show_in_explorer
from gui.theme import FONT

log = logging.getLogger(__name__)

RECENT_ONLY = "No comparison: recent files only"


class ChangeList(ttk.Frame):
    """Sortable rows. Each column is (title, width, anchor, key, text)."""

    def __init__(self, parent, px, columns, on_select=lambda row: None):
        super().__init__(parent, padding=(0, px(8), 0, 0))
        self._columns = columns
        self._keys = {title: key for title, _w, _a, key, _t in columns}
        self._sorted_by, self._descending = "Change", True
        self._data: list = []
        self._rows: dict = {}
        self._on_select = on_select
        self.table = Table(self, px, [(title, width, anchor, title)
                                      for title, width, anchor, _k, _t in columns],
                           self.sort)
        self.table.pack(fill="both", expand=True)
        self.table.view.bind("<<TreeviewSelect>>", lambda _e: self.report_selection())

    def show(self, rows: list) -> None:
        self._data = rows
        self._refresh()

    def sort(self, title: str) -> None:
        self._descending = not self._descending if title == self._sorted_by else (
            title in ("Change", "Now", "Before", "Free", "Created", "When"))
        self._sorted_by = title
        self._refresh()

    def _refresh(self) -> None:
        self.table.clear()
        self.table.mark_sorted(self._sorted_by, self._descending)
        rows = sorted(self._data, key=self._keys[self._sorted_by], reverse=self._descending)
        self._rows = {
            self.table.view.insert(
                "", "end", values=[text(row) for *_rest, text in self._columns]): row
            for row in rows[:MAX_ROWS]}
        self._on_select(None)

    def report_selection(self) -> None:
        self._on_select(self._rows.get(next(iter(self.table.view.selection()), None)))


class InvestigationPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._scans: list[ScanInfo] = []
        self._baselines: dict[str, ScanInfo | None] = {}
        self._loaded: tuple | None = None   # newest scan and baseline being shown
        self._selected = None
        px = app.px

        ttk.Label(self, text="Storage Investigation", style="Title.TLabel").pack(anchor="w")
        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(px(10), px(6)))
        self.root_box = ttk.Combobox(controls, state="readonly", width=24)
        self.root_box.pack(side="left")
        self.root_box.bind("<<ComboboxSelected>>", lambda _e: self._root_chosen())
        ttk.Label(controls, text="Compare with").pack(side="left", padx=px(8))
        self.baseline_box = ttk.Combobox(controls, state="readonly", width=32)
        self.baseline_box.pack(side="left")
        self.baseline_box.bind("<<ComboboxSelected>>", lambda _e: self._show())
        self.scan_button = ttk.Button(controls, text="Scan now", command=self._scan)
        self.scan_button.pack(side="right")
        self.status = ttk.Label(self, style="Muted.TLabel")
        self.status.pack(fill="x", pady=px(6))
        self.status.bind("<Configure>",
                         lambda e: self.status.configure(wraplength=e.width))

        details = ttk.Frame(self)
        details.pack(side="bottom", fill="x", pady=(px(10), 0))
        self._explorer = ttk.Button(
            details, text="Show in Explorer",
            command=lambda: show_in_explorer(self._selected.path))
        self._explorer.pack(side="right", anchor="n", padx=(px(12), 0))
        self.details = ttk.Label(details, justify="left", anchor="nw")
        self.details.pack(side="left", fill="x", expand=True)
        self.details.bind("<Configure>",
                          lambda e: self.details.configure(wraplength=e.width))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        p = app.palette
        text_frame = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.report = tk.Text(
            text_frame, wrap="word", font=(FONT, 10), relief="flat", height=8,
            background=p["card"], foreground=p["text"], insertbackground=p["text"],
            selectbackground=p["selected"], selectforeground=p["text"],
            padx=px(14), pady=px(8), spacing3=px(4), highlightthickness=0)
        self.report.tag_configure("heading", font=(FONT, 11, "bold"), spacing1=px(8),
                                  foreground=p["accent"])
        self.report.tag_configure("line", lmargin2=px(16))
        bar = ttk.Scrollbar(text_frame, command=self.report.yview)
        self.report.configure(yscrollcommand=bar.set, state="disabled")
        bar.pack(side="right", fill="y")
        self.report.pack(side="left", fill="both", expand=True)

        change = ("Change", 95, "e", lambda r: r.change, lambda r: format_change(r.change))
        now = ("Now", 80, "e", lambda r: r.size, lambda r: format_size(r.size))
        category = ("Category", 165, "w", lambda r: r.rule.category,
                    lambda r: r.rule.category)
        self.folders = ChangeList(self.tabs, px, [
            ("Folder", 300, "w", lambda r: r.path.lower(), lambda r: r.path),
            change, now, category], self._select)
        self.files = ChangeList(self.tabs, px, [
            ("File", 250, "w", lambda r: r.path.lower(),
             lambda r: r.path.rsplit("\\", 1)[-1]),
            change, now,
            ("What happened", 125, "w", lambda r: r.status, lambda r: r.status),
            ("Created", 85, "w", lambda r: r.created, lambda r: format_date(r.created)),
            category], self._select)
        self.categories = ChangeList(self.tabs, px, [
            ("Category", 260, "w", lambda r: r[0], lambda r: r[0]),
            ("Change", 100, "e", lambda r: r[2] - r[1], lambda r: format_change(r[2] - r[1])),
            ("Before", 100, "e", lambda r: r[1], lambda r: format_size(r[1])),
            ("Now", 100, "e", lambda r: r[2], lambda r: format_size(r[2]))])
        self.free = ChangeList(self.tabs, px, [
            ("When", 200, "w", lambda r: r[0], lambda r: format_time(r[0])),
            ("Free", 120, "e", lambda r: r[1], lambda r: format_size(r[1])),
            ("Change", 120, "e", lambda r: r[2], lambda r: format_change(r[2]))])
        self.free.sort("When")
        for frame, title in [(text_frame, "Report"), (self.folders, "Folders"),
                             (self.files, "Large files"), (self.categories, "Categories"),
                             (self.free, "Free space")]:
            self.tabs.add(frame, text=title)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())
        self._select(None)
        # Picks up scans finished while another page was open.
        self.bind("<Map>", lambda _e: self.reload())

    def reload(self) -> None:
        try:
            self._scans = self._app.database.scans()
        except sqlite3.Error as exc:
            self._fail(exc)
            return
        roots = list(dict.fromkeys(s.root for s in self._scans))
        self.root_box.configure(values=roots)
        if not roots:
            self.status.configure(text="No finished scans yet. Press Scan now to record a "
                                       "starting point, then scan again later to see what "
                                       "changed.")
            self.baseline_box.set("")
            return
        if self.root_box.get() not in roots:
            system = self._app.system_root()
            self.root_box.set(system if system in roots else roots[0])
        self._list_baselines()

    def _newest(self) -> ScanInfo:
        return next(s for s in self._scans if s.root == self.root_box.get())

    def _root_chosen(self) -> None:
        self.baseline_box.set("")
        self._list_baselines()

    def _list_baselines(self) -> None:
        newest = self._newest()
        earlier = [s for s in self._scans
                   if s.id != newest.id and s.root == newest.root
                   and s.include_windows == newest.include_windows]
        self._baselines = {}
        for scan in earlier:
            label = f"Scan of {format_time(scan.finished_at)}"
            if label in self._baselines:
                label += f" (no. {scan.id})"
            self._baselines[label] = scan
        self._baselines[RECENT_ONLY] = None
        self.baseline_box.configure(values=list(self._baselines))
        # A new scan makes the previous choice stale, so start from the one before it.
        if (self.baseline_box.get() not in self._baselines
                or not self._loaded or self._loaded[0] != newest):
            self.baseline_box.set(next(iter(self._baselines)))
        self._show()

    def _show(self) -> None:
        newest, baseline = self._newest(), self._baselines[self.baseline_box.get()]
        if self._loaded == (newest, baseline):
            return
        database = self._app.database
        try:
            found = investigate(database.load_scan(newest),
                                database.load_scan(baseline) if baseline else None)
            readings = database.drive_readings(newest.root[:2])
        except sqlite3.Error as exc:
            self._fail(exc)
            return
        self._loaded = (newest, baseline)
        text = f"Newest scan of {newest.root}: {format_time(newest.finished_at)}."
        if not baseline and any(s.root == newest.root and s.id != newest.id
                                and s.include_windows != newest.include_windows
                                for s in self._scans):
            text += (" Scans with and without the whole Windows folder are not compared "
                     "with each other.")
        self.status.configure(text=text)

        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        for heading, lines in report(found):
            self.report.insert("end", heading + "\n", "heading")
            for line in lines:
                self.report.insert("end", line + "\n", "line")
        self.report.configure(state="disabled")
        self.folders.show(found.folders)
        self.files.show(found.files)
        self.categories.show(found.categories if baseline else [])
        previous = [readings[0], *readings]
        self.free.show([(at, free, free - before[2])
                        for (at, _total, free), before in zip(readings, previous)]
                       if readings else [])

    def _fail(self, exc: Exception) -> None:
        log.error("Could not read history: %s", exc)
        self.status.configure(text=f"The saved history could not be read: {exc}")

    def _scan(self) -> None:
        chosen = self.root_box.get()
        include = self._newest().include_windows if chosen else False
        self._app.scan_place(chosen or self._app.system_root(), include)

    def _tab_changed(self) -> None:
        page = self.nametowidget(self.tabs.select())
        if page in (self.folders, self.files):
            page.report_selection()
        else:
            self._select(None)

    def _select(self, row: FolderChange | FileChange | None) -> None:
        self._selected = row
        self._explorer.state(["disabled" if row is None else "!disabled"])
        if row is None:
            self.details.configure(text="Measured changes come from comparing scans. "
                                        "Program names are only hints.\n")
            return
        lines = [row.path]
        if isinstance(row, FileChange):
            lines.append(STATUS_HELP[row.status])
        app = possible_app(row.path)
        lines.append((f"Possibly related to: {app}. " if app else "") + row.rule.advice)
        self.details.configure(text="\n".join(lines))
