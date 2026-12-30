"""History page: the report, every action, and free space readings."""
from __future__ import annotations

import logging
import os
import sqlite3
import time
import tkinter as tk
from tkinter import ttk

from core import reports
from core.cleanup_manager import CLEAN
from core.drive_manager import format_size
from core.duplicates import DUPLICATES
from core.file_manager import Operation
from core.storage_history import format_change, format_time
from gui.investigation import ChangeList
from gui.scanner import show_in_explorer
from gui.theme import FONT

log = logging.getLogger(__name__)

PERIODS = {"Last 7 days": 7, "Last 30 days": 30, "Last 90 days": 90, "Last year": 365,
           "Everything": 3650}
CLEANUPS = (CLEAN, DUPLICATES)
FILTERS = {
    "All actions": lambda o: True,
    "Cleanups": lambda o: o.kind in CLEANUPS,
    "Moves and other changes": lambda o: o.kind not in CLEANUPS,
    "Failed or not finished": lambda o: o.status not in reports.FINISHED,
}
DETAIL_ITEMS = 6


def item_name(o: Operation) -> str:
    return os.path.basename(o.source) or o.source if o.destination else o.source


def action_details(o: Operation) -> str:
    lines = [f"{o.source}  →  {o.destination}"] if o.destination else [o.source]
    items = o.details.get("items", [])
    for item in items[:DETAIL_ITEMS]:
        if "removed" in item:
            lines.append(f"Recycled {item['removed']}, kept {item['kept']}")
        else:
            lines.append(f"{format_size(item['freed'])} from {item['location']}")
    if len(items) > DETAIL_ITEMS:
        lines.append(f"and {len(items) - DETAIL_ITEMS:,} more")
    return "\n".join([*lines, o.message] if o.message else lines)


class HistoryPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._operations: list[Operation] = []
        self.sections: list[reports.Section] = []
        px, p = app.px, app.palette
        ttk.Label(self, text="History", style="Title.TLabel").pack(anchor="w")
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=px(10))
        self.period = ttk.Combobox(bar, state="readonly", width=16, values=list(PERIODS))
        self.period.set("Last 30 days")
        self.period.pack(side="left")
        self.period.bind("<<ComboboxSelected>>", lambda _e: self.reload())
        self.save_button = ttk.Button(bar, text="Save report", command=self._save)
        self.save_button.pack(side="right")
        self.status = ttk.Label(bar, style="Muted.TLabel")
        self.status.pack(side="left", padx=px(12))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        frame = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.report = tk.Text(
            frame, wrap="word", font=(FONT, 10), relief="flat", height=8, state="disabled",
            background=p["card"], foreground=p["text"], selectbackground=p["selected"],
            selectforeground=p["text"], padx=px(14), pady=px(8), spacing3=px(4),
            highlightthickness=0)
        self.report.tag_configure("heading", font=(FONT, 11, "bold"), spacing1=px(8),
                                  foreground=p["accent"])
        self.report.tag_configure("line", lmargin2=px(16))
        scroll = ttk.Scrollbar(frame, command=self.report.yview)
        self.report.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.report.pack(side="left", fill="both", expand=True)

        actions = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.filter = ttk.Combobox(actions, state="readonly", width=26, values=list(FILTERS))
        self.filter.set("All actions")
        self.filter.pack(anchor="w")
        self.filter.bind("<<ComboboxSelected>>", lambda _e: self._show_actions())
        self.details = ttk.Label(actions, justify="left", anchor="nw")
        self.details.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.details.bind("<Configure>",
                          lambda e: self.details.configure(wraplength=e.width))
        self.actions = ChangeList(actions, px, [
            ("Item", 230, "w", lambda o: item_name(o).lower(), item_name),
            ("Action", 125, "w", lambda o: o.kind, lambda o: o.kind),
            ("Size", 80, "e", lambda o: o.size, lambda o: format_size(o.size)),
            ("Result", 165, "w", lambda o: o.status, lambda o: o.status),
            ("When", 125, "w", lambda o: o.started_at, lambda o: format_time(o.started_at))],
            self._select)
        self.actions.sort("When")
        self.actions.pack(fill="both", expand=True)

        self.free = ChangeList(self.tabs, px, [
            ("When", 200, "w", lambda r: r[0], lambda r: format_time(r[0])),
            ("Drive", 80, "w", lambda r: r[1], lambda r: r[1]),
            ("Free", 120, "e", lambda r: r[2], lambda r: format_size(r[2])),
            ("Change", 120, "e", lambda r: r[3], lambda r: format_change(r[3]))])
        self.free.sort("When")
        for tab, title in [(frame, "Report"), (actions, "Actions"), (self.free, "Free space")]:
            self.tabs.add(tab, text=title)
        self.bind("<Map>", lambda _e: self.reload())

    def reload(self) -> None:
        days = PERIODS[self.period.get()]
        since = int(time.time()) - days * 86400
        database = self._app.database
        try:
            self.sections = reports.build(database, days)
            self._operations = database.operations(-1, since)
            rows = []
            for letter, serial in database.known_drives(since):
                readings = database.drive_readings(letter, serial, since)
                rows += [(at, letter, free, free - before[2]) for (at, _total, free), before
                         in zip(readings, [readings[0], *readings])]
        except sqlite3.Error as exc:
            log.error("Could not read history: %s", exc)
            self.status.configure(text=f"The saved history could not be read: {exc}")
            self.save_button.state(["disabled"])
            return
        self.save_button.state(["!disabled"])
        self.status.configure(text="")
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        for heading, lines in self.sections:
            self.report.insert("end", heading + "\n", "heading")
            for line in lines:
                self.report.insert("end", line + "\n", "line")
        self.report.configure(state="disabled")
        self._show_actions()
        self.free.show(rows)

    def _show_actions(self) -> None:
        wanted = FILTERS[self.filter.get()]
        self.actions.show([o for o in self._operations if wanted(o)])

    def _select(self, o: Operation | None) -> None:
        self.details.configure(text=action_details(o) if o else (
            "You confirmed every action listed here. To undo a move, use File Manager > Done "
            "before.\n"))

    def _save(self) -> None:
        try:
            path = reports.save(self.sections, self.period.get(),
                                self._app.paths.reports_dir)
        except OSError as exc:
            log.error("Could not save the report: %s", exc)
            self.status.configure(text=f"The report could not be saved: {exc}")
            return
        self.status.configure(text=f"Saved as {path.name}")
        show_in_explorer(str(path))
