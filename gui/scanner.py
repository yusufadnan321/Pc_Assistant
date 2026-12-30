"""Storage Scanner page: runs a scan and shows what uses the space."""
from __future__ import annotations

import logging
import os
import subprocess
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core.drive_manager import format_size, system_drive
from core.storage_scanner import Item, ScanJob, ScanResult

log = logging.getLogger(__name__)

ALL = "All categories"
MIN_SIZES = {"Any size": 0, "100 MB or more": 100 * 1024 ** 2,
             "1 GB or more": 1024 ** 3}
MAX_ROWS = 1000
OLD_AFTER_DAYS = 180


def format_date(timestamp: float) -> str:
    if timestamp <= 0:
        return "Unknown"
    try:
        return time.strftime("%Y-%m-%d", time.localtime(timestamp))
    except (OSError, OverflowError, ValueError):
        return "Unknown"


def show_in_explorer(path: str) -> None:
    """Open File Explorer with the item selected. Nothing is opened or run."""
    if not os.path.lexists(path):
        messagebox.showinfo("Local PC Assistant", f"This no longer exists:\n{path}")
        return
    explorer = os.path.join(system_drive() + "\\", "Windows", "explorer.exe")
    try:
        # File names cannot contain quotes, so the path cannot escape its argument.
        subprocess.Popen(f'"{explorer}" /select,"{path}"')
    except OSError as exc:
        messagebox.showerror("Local PC Assistant", f"Could not open Explorer:\n{exc}")


def short_name(item: Item) -> str:
    """File name, or the end of a folder's path, as many folders are called "Cache"."""
    return "\\".join(item.path[3:].split("\\")[-3:]) if item.is_folder else item.name


class Table(ttk.Frame):
    """A Treeview with a scrollbar and clickable, sortable headings."""

    def __init__(self, parent, px, columns, on_sort=None, tree=False):
        super().__init__(parent)
        self._on_sort = on_sort
        self._titles = {}
        names = [name for name, *_ in columns]
        self.view = ttk.Treeview(self, columns=names[1:], selectmode="browse",
                                 show="tree headings" if tree else "headings")
        if not tree:
            self.view.configure(columns=names)
        for index, (name, width, anchor, sort_key) in enumerate(columns):
            column = "#0" if tree and index == 0 else name
            self._titles[column] = (name, sort_key)
            self.view.column(column, width=px(width), minwidth=px(50), anchor=anchor,
                             stretch=index == 0)
            self.view.heading(column, text=name, anchor=anchor)
            if sort_key and on_sort:
                self.view.heading(column, command=lambda key=sort_key: on_sort(key))
        # The first column takes whatever width the others leave.
        first = "#0" if tree else names[0]
        others = sum(px(width) for _name, width, *_ in columns[1:])
        self.view.bind("<Configure>", lambda e: self.view.column(
            first, width=max(px(80), e.width - others - px(4))))
        bar = ttk.Scrollbar(self, command=self.view.yview)
        self.view.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.view.pack(side="left", fill="both", expand=True)

    def mark_sorted(self, key: str, descending: bool) -> None:
        for column, (name, sort_key) in self._titles.items():
            arrow = (" ▼" if descending else " ▲") if sort_key == key else ""
            self.view.heading(column, text=name + arrow)

    def clear(self) -> None:
        self.view.delete(*self.view.get_children())

    def on_first_column(self, action) -> None:
        """Call action(row) when a name is clicked, or Space is pressed on a row."""
        def clicked(event) -> None:
            row = self.view.identify_row(event.y)
            first = self.view.identify_column(event.x) == (
                "#0" if "#0" in self._titles else "#1")
            if row and first and "indicator" not in self.view.identify_element(
                    event.x, event.y):
                action(row)
        self.view.bind("<ButtonRelease-1>", clicked)
        self.view.bind("<space>", lambda _e: self.view.focus() and action(self.view.focus()))


class Sorter:
    """Current sort column; numbers start with the largest, text with A."""

    KEYS = {
        "name": lambda i: short_name(i).lower(),
        "size": lambda i: i.size,
        "modified": lambda i: i.modified,
        "type": lambda i: i.type,
        "category": lambda i: i.rule.category,
        "risk": lambda i: ("Low", "Medium", "High", "Do not touch").index(i.rule.risk),
    }

    def __init__(self):
        self.key, self.descending = "size", True

    def choose(self, key: str) -> None:
        if key == self.key:
            self.descending = not self.descending
        else:
            self.key, self.descending = key, key in ("size", "modified")

    def apply(self, items: list[Item]) -> list[Item]:
        items = sorted(items, key=self.KEYS["size"], reverse=True)  # ties: largest first
        return sorted(items, key=self.KEYS[self.key], reverse=self.descending)


ITEM_COLUMNS = [
    ("Name", 230, "w", "name"), ("Size", 80, "e", "size"),
    ("Modified", 85, "w", "modified"), ("Type", 75, "w", "type"),
    ("Category", 165, "w", "category"), ("Risk", 90, "w", "risk"),
]


def item_values(item: Item) -> tuple:
    return (format_size(item.size), format_date(item.modified), item.type,
            item.rule.category, item.rule.risk)


class ItemList(ttk.Frame):
    """Flat list of files and folders with category and size filters."""

    def __init__(self, parent, px, on_select):
        super().__init__(parent, padding=(0, px(8), 0, 0))
        self._items: list[Item] = []
        self._rows: dict[str, Item] = {}
        self._sorter = Sorter()
        self._on_select = on_select
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, px(6)))
        self.category = ttk.Combobox(bar, state="readonly", width=26, values=[ALL])
        self.category.set(ALL)
        self.min_size = ttk.Combobox(bar, state="readonly", width=16,
                                     values=list(MIN_SIZES))
        self.min_size.set("Any size")
        for box in (self.category, self.min_size):
            box.pack(side="left", padx=(0, px(8)))
            box.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self._count = ttk.Label(bar, style="Muted.TLabel")
        self._count.pack(side="left")
        self.table = Table(self, px, ITEM_COLUMNS, self._sort)
        self.table.pack(fill="both", expand=True)
        self.table.view.bind("<<TreeviewSelect>>", lambda _e: self.report_selection())

    def show(self, items: list[Item]) -> None:
        self._items = items
        self.category.configure(values=[ALL, *sorted({i.rule.category for i in items})])
        self.category.set(ALL)
        self.refresh()

    def _sort(self, key: str) -> None:
        self._sorter.choose(key)
        self.refresh()

    def refresh(self) -> None:
        category, minimum = self.category.get(), MIN_SIZES[self.min_size.get()]
        matching = self._sorter.apply([
            i for i in self._items
            if i.size >= minimum and category in (ALL, i.rule.category)])
        self.table.clear()
        self.table.mark_sorted(self._sorter.key, self._sorter.descending)
        self._rows = {
            self.table.view.insert("", "end", values=(short_name(i), *item_values(i))): i
            for i in matching[:MAX_ROWS]}
        shown = f"first {MAX_ROWS:,} of " if len(matching) > MAX_ROWS else ""
        self._count.configure(text=f"Showing {shown}{len(matching):,} items")
        self._on_select(None)

    def report_selection(self) -> None:
        self._on_select(self._rows.get(next(iter(self.table.view.selection()), None)))


class FolderTree(ttk.Frame):
    """Folders by size. Subfolders are added when a folder is opened."""

    def __init__(self, parent, px, on_select):
        super().__init__(parent, padding=(0, px(8), 0, 0))
        self._result: ScanResult | None = None
        self._rows: dict[str, Item] = {}
        self._sorter = Sorter()
        self._on_select = on_select
        self.table = Table(self, px, ITEM_COLUMNS, self._sort, tree=True)
        self.table.pack(fill="both", expand=True)
        self.table.view.bind("<<TreeviewOpen>>", self._open)
        self.table.view.bind("<<TreeviewSelect>>", lambda _e: self.report_selection())

    def show(self, result: ScanResult) -> None:
        self._result = result
        self._refresh()

    def _sort(self, key: str) -> None:
        self._sorter.choose(key)
        self._refresh()

    def _refresh(self) -> None:
        self.table.clear()
        self._rows = {}
        self.table.mark_sorted(self._sorter.key, self._sorter.descending)
        if self._result:
            self._add("", self._result.root)
        self._on_select(None)

    def _add(self, row: str, folder: str) -> None:
        view = self.table.view
        for item in self._sorter.apply(self._result.children.get(folder, [])):
            child = view.insert(row, "end", text=item.name, values=item_values(item))
            self._rows[child] = item
            if item.path in self._result.children:
                view.insert(child, "end")  # placeholder that makes it expandable

    def _open(self, _event) -> None:
        view = self.table.view
        row = view.focus()
        children = view.get_children(row)
        if row in self._rows and len(children) == 1 and children[0] not in self._rows:
            view.delete(children[0])
            self._add(row, self._rows[row].path)

    def report_selection(self) -> None:
        self._on_select(self._rows.get(next(iter(self.table.view.selection()), None)))


class ScannerPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._timer = None
        self._selected: Item | None = None
        px = app.px
        job: ScanJob | None = app.scan_job

        ttk.Label(self, text="Storage Scanner", style="Title.TLabel").pack(anchor="w")
        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(px(10), px(6)))
        self.target = ttk.Combobox(controls, width=34)
        self.target.set(job.root if job else system_drive() + "\\")
        self.target.state(["readonly"])
        self.target.pack(side="left")
        self._browse = ttk.Button(controls, text="Choose folder…", command=self._choose)
        self._browse.pack(side="left", padx=px(8))
        self.scan_button = ttk.Button(controls, command=self._scan_or_stop)
        self.scan_button.pack(side="left")
        self._include_windows = tk.BooleanVar(self, bool(job and job.include_windows))
        self._windows_box = ttk.Checkbutton(
            self, text="Include the whole Windows folder (slower, view only)",
            variable=self._include_windows)
        self._windows_box.pack(anchor="w")
        self.status = ttk.Label(self, style="Muted.TLabel", justify="left")
        self.status.pack(fill="x", pady=px(6))
        self.status.bind("<Configure>",
                         lambda e: self.status.configure(wraplength=e.width))

        # Packed before the tabs so the tables, not the details, shrink.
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
        summary = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.summary = Table(summary, px, [
            ("Category", 260, "w", None), ("Size", 100, "e", None),
            ("Share", 80, "e", None), ("Files", 100, "e", None)])
        self.summary.pack(fill="both", expand=True)
        self.review = ItemList(self.tabs, px, self._select)
        self.large = ItemList(self.tabs, px, self._select)
        self.tree = FolderTree(self.tabs, px, self._select)
        skipped = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.skipped = Table(skipped, px, [
            ("Location", 420, "w", None), ("Reason", 290, "w", None)])
        self.skipped.pack(fill="both", expand=True)
        for frame, title in [(summary, "Summary"), (self.review, "Worth reviewing"),
                             (self.large, "Large files"), (self.tree, "Folders"),
                             (skipped, "Not scanned")]:
            self.tabs.add(frame, text=title)
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self._tab_changed())

        self._select(None)
        self._show_job()

    def destroy(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
        super().destroy()

    def set_drives(self, drives) -> None:
        self.target.configure(values=[d.letter + "\\" for d in drives if d.available])

    def scan_place(self, root: str, include_windows: bool | None = None) -> None:
        """Start scanning, unless a scan is already running."""
        if not self._running():
            self.target.set(root)
            if include_windows is not None:
                self._include_windows.set(include_windows)
            self._scan_or_stop()

    def _running(self) -> bool:
        return bool(self._app.scan_job and self._app.scan_job.running)

    def _choose(self) -> None:
        folder = filedialog.askdirectory(parent=self, initialdir=self.target.get(),
                                         title="Choose a folder to scan")
        if folder:
            self.target.set(os.path.normpath(folder))

    def _scan_or_stop(self) -> None:
        if self._running():
            self._app.scan_job.cancel()
            return
        self._app.start_scan(self.target.get(), self._include_windows.get())
        self._show_job()

    def _show_job(self) -> None:
        """Update the page from the current job, and keep polling while it runs."""
        self._timer = None
        job: ScanJob | None = self._app.scan_job
        running = self._running()
        self.scan_button.configure(text="Stop" if running else "Scan")
        for widget in (self._browse, self._windows_box, self.target):
            widget.state(["disabled" if running else "!disabled"])
        if running:
            p = job.progress
            action = "Stopping…" if job.cancelling else f"Scanning {job.root}"
            self.status.configure(
                text=f"{action}   {p.files:,} files, {format_size(p.size)} so far")
            self._timer = self.after(200, self._show_job)
        elif job is None:
            self.status.configure(text="Choose a drive or folder, then press Scan. "
                                       "Scanning only looks; it changes nothing.")
        elif job.result is None:
            self.status.configure(text=job.error)
        else:
            self._show_result(job.result, job.error)

    def _show_result(self, result: ScanResult, warning: str) -> None:
        lines = [f"Found {format_size(result.size)} in {result.files:,} files on "
                 f"{result.root} ({result.seconds:.0f} seconds)."]
        if not result.complete:
            lines = [f"Stopped early, so these results for {result.root} are incomplete. "
                     f"{format_size(result.size)} in {result.files:,} files so far."]
        elif result.drive_used is not None and result.drive_used > result.size:
            lines.append(
                f"Another {format_size(result.drive_used - result.size)} is in use but not "
                "listed: skipped or protected folders, restore points and disk overhead. "
                "See “Not scanned”.")
        if warning:
            lines.append(warning)
        self.status.configure(text="\n".join(lines))

        self.summary.clear()
        for name, (size, files) in sorted(result.categories.items(),
                                          key=lambda c: c[1][0], reverse=True):
            share = size / result.size * 100 if result.size else 0
            self.summary.view.insert("", "end", values=(
                name, format_size(size), f"{share:.1f}%", f"{files:,}"))
        self.review.show(result.findings)
        self.large.show(result.large_files)
        self.tree.show(result)
        self.skipped.clear()
        for path, reason in result.skipped:
            self.skipped.view.insert("", "end", values=(path, reason))
        hidden = result.skipped_count - len(result.skipped)
        if hidden:
            self.skipped.view.insert("", "end", values=(f"…and {hidden:,} more", ""))

    def _tab_changed(self) -> None:
        page = self.nametowidget(self.tabs.select())
        if page in (self.review, self.large, self.tree):
            page.report_selection()
        else:
            self._select(None)

    def _select(self, item: Item | None) -> None:
        self._selected = item
        self._explorer.state(["disabled" if item is None else "!disabled"])
        if item is None:
            self.details.configure(text="Select a file or folder to see its location "
                                        "and a recommendation.\n")
            return
        advice = item.rule.advice
        days = (time.time() - item.modified) / 86400
        if item.modified > 0 and days > OLD_AFTER_DAYS:
            advice += f" Not modified for about {days / 30.4:.0f} months."
        self.details.configure(text=f"{item.path}\n{advice}")
