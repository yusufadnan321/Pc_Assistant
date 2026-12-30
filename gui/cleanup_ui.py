"""Cleanup Manager page: tick, confirm, clean. Also finds duplicate files."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core import duplicates
from core.classifier import LOW
from core.cleanup_manager import CLEAN, EMPTY_BIN, RECYCLE, CleanItem, CleanResult, CleanupManager
from core.drive_manager import format_size
from core.duplicates import DUPLICATES, Copy, Group
from core.file_manager import Task
from gui.scanner import Table, format_date, show_in_explorer

TITLE = "Local PC Assistant"
ON, OFF = "☑ ", "☐ "
MAX_GROUPS = 300
ALL_TYPES = "All personal file types"
MIN_SIZES = {"1 MB or more": 1024 ** 2, "10 MB or more": 10 * 1024 ** 2,
             "100 MB or more": 100 * 1024 ** 2, "Any size": 1}


class CleanupSession:
    """Results, ticks and the running task. Lives in the window, so rebuilds keep them."""

    def __init__(self, app, manager: CleanupManager):
        self.app = app
        self.manager = manager
        self.task: Task | None = None
        self.stage = ""                             # "check", "clean", "find" or "recycle"
        self.items: list[CleanItem] | None = None   # None: not checked yet
        self.ticked: set[int] = set()               # positions in items
        self.groups: list[Group] | None = None
        self.chosen: set[str] = set()               # paths of copies
        self.place = tk.StringVar(app)
        self.messages = {CLEAN: "", DUPLICATES: ""}

    @property
    def running(self) -> bool:
        return self.task is not None

    @property
    def changing_files(self) -> bool:
        return self.running and self.stage in ("clean", "recycle")

    def _start(self, stage: str, work) -> None:
        self.stage = stage
        self.messages[self.tab] = ""
        self.task = Task(work).start()

    @property
    def tab(self) -> str:
        return CLEAN if self.stage in ("check", "clean") else DUPLICATES

    def check(self) -> None:
        if not self.running:
            self.items, self.ticked = None, set()
            self._start("check", self.manager.find)

    def find(self, roots: list[str], minimum: int, kinds: set[str]) -> None:
        if not self.running:
            self.groups, self.chosen = None, set()
            self._start("find", lambda t: duplicates.find(t, roots, minimum, kinds))

    def _may_start(self) -> bool:
        if self.running:
            return False
        if self.app.changing_files:
            messagebox.showinfo(TITLE, "A file operation is still running.", parent=self.app)
            return False
        return True

    def clean(self) -> None:
        items = [self.items[n] for n in sorted(self.ticked)] if self.items else []
        if not items or not self._may_start():
            return
        lines = [f"• {i.name}: {format_size(i.size)}, {i.risk.lower()} risk\n   {i.location}"
                 for i in items[:12]]
        if len(items) > 12:
            lines.append(f"…and {len(items) - 12} more")
        forever = [i for i in items if i.method != RECYCLE]
        if forever:
            lines.append("\nCaches, temporary files and Recycle Bin contents are deleted for "
                         "good.")
        if len(forever) < len(items):
            lines.append("\nOld downloads go to the Recycle Bin.")
        if any(i.method == EMPTY_BIN for i in items):
            lines.append("\nEmptying the Recycle Bin cannot be undone. Have you looked inside?")
        if messagebox.askokcancel(
                TITLE, f"Clean {format_size(sum(i.size for i in items))}?\n\n"
                + "\n".join(lines), parent=self.app, icon="warning", default="cancel"):
            self.items, self.ticked = None, set()
            self._start("clean", lambda t: self.manager.clean(t, items))

    def recycle(self) -> None:
        choices = [(g, [x for x in g.copies if x.path in self.chosen])
                   for g in self.groups or []]
        chosen = [x for _g, copies in choices for x in copies]
        if not chosen or not self._may_start():
            return
        lines = [f"• {x.path}" for x in chosen[:12]]
        if len(chosen) > 12:
            lines.append(f"…and {len(chosen) - 12} more")
        if messagebox.askokcancel(
                TITLE, f"Move {len(chosen)} extra copies "
                f"({format_size(sum(x.size for x in chosen))}) to the Recycle Bin?\n\n"
                + "\n".join(lines) + "\n\nThe contents are compared once more first. At least "
                "one copy of each file stays.", parent=self.app, default="cancel"):
            self.groups, self.chosen = None, set()
            self._start("recycle", lambda t: duplicates.recycle(
                t, self.app.database, choices))

    def tick_copy(self, group: Group, copy: Copy) -> bool:
        """Tick or untick a copy. False if it is the last one that would stay."""
        if copy.path in self.chosen:
            self.chosen.discard(copy.path)
        elif sum(x.path not in self.chosen for x in group.copies) > 1:
            self.chosen.add(copy.path)
        else:
            return False
        return True

    def poll(self) -> bool:
        """Take in a finished task. True if one finished. Called from the GUI thread."""
        task = self.task
        if task is None or task.running:
            return False
        self.task = None
        if task.error:
            self.messages[self.tab] = task.error
        elif self.stage == "check":
            self.items = task.result
        elif self.stage == "find":
            self.groups = task.result
        elif isinstance(task.result, CleanResult):
            self.messages[CLEAN] = task.result.message
        else:
            self.messages[DUPLICATES] = task.result
        if self.stage in ("clean", "recycle"):
            self.app.refresh_drives()
        return True


class CleanupPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._session: CleanupSession = app.cleanup
        self._timer = None
        self._copies: dict[str, tuple[Group, Copy]] = {}
        px = app.px

        ttk.Label(self, text="Cleanup Manager", style="Title.TLabel").pack(anchor="w")
        status = ttk.Frame(self)
        status.pack(fill="x", pady=px(6))
        self.stop_button = ttk.Button(status, text="Stop", command=self._stop)
        self.stop_button.pack(side="right")
        self.progress = ttk.Label(status, style="Muted.TLabel")
        self.progress.pack(side="left")
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_clean_tab(px)
        self._build_duplicates_tab(px)
        self._show_all()
        self._update()

    def destroy(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
        super().destroy()

    @staticmethod
    def _wrapping_label(parent) -> ttk.Label:
        label = ttk.Label(parent, justify="left", anchor="nw")
        label.bind("<Configure>", lambda e: label.configure(wraplength=e.width))
        return label

    def _build_clean_tab(self, px) -> None:
        frame = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(0, px(6)))
        self.check_button = ttk.Button(bar, text="1. Check", command=self._check)
        self.check_button.pack(side="left")
        self.low_button = ttk.Button(bar, text="Tick all low risk", command=self._tick_low)
        self.low_button.pack(side="left", padx=px(8))
        self.clean_button = ttk.Button(bar, text="2. Clean…",
                                       command=lambda: self._do(self._session.clean))
        self.clean_button.pack(side="left")
        self.details = self._wrapping_label(frame)
        self.details.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.list = Table(frame, px, [
            ("Click a name to tick it", 330, "w", None), ("Size", 85, "e", None),
            ("Files", 75, "e", None), ("Risk", 75, "w", None), ("Now", 105, "w", None)])
        self.list.pack(fill="both", expand=True)
        self.list.on_first_column(self._toggle_item)
        self.list.view.bind("<<TreeviewSelect>>", lambda _e: self._explain_item())
        self.tabs.add(frame, text="Clean up")

    def _build_duplicates_tab(self, px) -> None:
        frame = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(0, px(6)))
        self.place_box = ttk.Combobox(bar, textvariable=self._session.place, state="readonly",
                                      width=18)
        self.place_box.pack(side="left")
        self.folder_button = ttk.Button(bar, text="Folder…", command=self._choose_folder)
        self.folder_button.pack(side="left", padx=px(6))
        self.type_box = ttk.Combobox(bar, state="readonly", width=19,
                                     values=[ALL_TYPES, *duplicates.TYPES])
        self.type_box.set(ALL_TYPES)
        self.type_box.pack(side="left")
        self.size_box = ttk.Combobox(bar, state="readonly", width=13, values=list(MIN_SIZES))
        self.size_box.set("1 MB or more")
        self.size_box.pack(side="left", padx=px(6))
        self.find_button = ttk.Button(bar, text="1. Find", command=self._find)
        self.find_button.pack(side="left")
        actions = ttk.Frame(frame)
        actions.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.recycle_button = ttk.Button(actions, text="2. To Recycle Bin…",
                                         command=lambda: self._do(self._session.recycle))
        self.recycle_button.pack(side="right", anchor="n")
        self.extra_button = ttk.Button(actions, text="Tick all but the oldest",
                                       command=self._tick_extra)
        self.extra_button.pack(side="right", anchor="n", padx=px(8))
        self.show_button = ttk.Button(actions, text="Show in Explorer", command=self._show_copy)
        self.show_button.pack(side="right", anchor="n")
        self.summary = self._wrapping_label(actions)
        self.summary.pack(side="left", fill="x", expand=True)
        self.tree = Table(frame, px, [
            ("Click a path to tick it", 420, "w", None), ("Size", 85, "e", None),
            ("Created", 90, "w", None)], tree=True)
        self.tree.pack(fill="both", expand=True)
        self.tree.on_first_column(self._toggle_copy)
        self.tree.view.bind("<<TreeviewSelect>>", lambda _e: self._copy_selected())
        self.tabs.add(frame, text="Duplicates")

    # --- Opening and running --------------------------------------------------------

    def open(self, kind: str, place: str = "") -> None:
        """Used by the assistant."""
        if kind == CLEAN:
            self.tabs.select(0)
            self._check()
        else:
            self.tabs.select(1)
            if place and not self._session.running:
                self._session.place.set(place)
                self._find()

    def set_drives(self, drives) -> None:
        letters = [d.letter + "\\" for d in drives if d.available]
        self.place_box.configure(values=letters)
        if not self._session.place.get() and letters:
            self._session.place.set(letters[0])

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, title="Choose a folder")
        if folder:
            self._session.place.set(os.path.normpath(folder))

    def _do(self, action) -> None:
        action()
        self._show_all()
        self._update()

    def _check(self) -> None:
        self._do(self._session.check)

    def _find(self) -> None:
        kind = self.type_box.get()
        kinds = set(duplicates.TYPES) if kind == ALL_TYPES else {kind}
        self._do(lambda: self._session.find(
            [self._session.place.get()], MIN_SIZES[self.size_box.get()], kinds))

    def _stop(self) -> None:
        if self._session.task:
            self._session.task.cancel()

    def _update(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        s = self._session
        if s.poll():
            self._show_all()
        if s.running:
            share = f"  {min(100, s.task.done * 100 // s.task.total)}%" if s.task.total else ""
            self.progress.configure(text=s.task.text + share)
            self._timer = self.after(100, self._update)
        else:
            self.progress.configure(text="Nothing is ticked for you, and nothing is removed "
                                         "until you confirm.")
        self._buttons()

    # --- Showing --------------------------------------------------------------------

    def _buttons(self) -> None:
        s = self._session

        def enable(button, condition) -> None:
            button.state(["!disabled" if condition and not s.running else "disabled"])
        for widget in (self.check_button, self.find_button, self.place_box, self.type_box,
                       self.size_box, self.folder_button):
            enable(widget, True)
        enable(self.low_button, s.items)
        enable(self.clean_button, s.ticked)
        enable(self.extra_button, s.groups)
        enable(self.recycle_button, s.chosen)
        enable(self.show_button, self._selected_copy())
        self.stop_button.state(["!disabled" if s.running else "disabled"])

    def _show_all(self) -> None:
        self._show_items()
        self._show_groups()
        self._buttons()

    def _show_items(self) -> None:
        s = self._session
        self.list.clear()
        for number, item in enumerate(s.items or []):
            self.list.view.insert("", "end", iid=str(number), values=(
                (ON if number in s.ticked else OFF) + item.name, format_size(item.size),
                f"{item.files:,}", item.risk, "Close it first" if item.blocked else "Ready"))
        self._explain_item()

    def _explain_item(self) -> None:
        s = self._session
        row = next(iter(self.list.view.selection()), None)
        if row and s.items:
            item = s.items[int(row)]
            text = "\n".join(filter(None, [item.location, item.why, item.blocked]))
        elif s.items is None:
            text = s.messages[CLEAN] or ("Press “1. Check” to see what can be cleaned. Checking "
                                         "changes nothing.")
        elif not s.items:
            text = "There is nothing to clean."
        else:
            text = "Select a line to see where it is and what it means."
        if s.ticked:
            total = sum(s.items[n].size for n in s.ticked)
            text += f"\nTicked: {len(s.ticked)}, {format_size(total)}"
        self.details.configure(text=text)

    def _toggle_item(self, row: str) -> None:
        s = self._session
        item = s.items[int(row)] if s.items else None
        if item is None or s.running:
            return
        if item.blocked and int(row) not in s.ticked:
            return      # the details below say what to close
        s.ticked ^= {int(row)}
        self.list.view.set(row, "#1", (ON if int(row) in s.ticked else OFF) + item.name)
        self._explain_item()
        self._buttons()

    def _tick_low(self) -> None:
        s = self._session
        s.ticked |= {n for n, i in enumerate(s.items) if i.risk == LOW and not i.blocked}
        self._show_all()

    def _show_groups(self) -> None:
        s = self._session
        self.tree.clear()
        self._copies = {}
        for group in (s.groups or [])[:MAX_GROUPS]:
            parent = self.tree.view.insert(
                "", "end", open=True, values=(format_size(group.size), ""),
                text=f"{len(group.copies)} copies of {os.path.basename(group.copies[0].path)}")
            for copy in group.copies:
                row = self.tree.view.insert(
                    parent, "end", text=(ON if copy.path in s.chosen else OFF) + copy.path,
                    values=("", format_date(copy.created / 1e9)))
                self._copies[row] = (group, copy)
        self._summarise()

    def _summarise(self, note: str = "") -> None:
        s = self._session
        if s.groups is None:
            text = s.messages[DUPLICATES] or (
                "Finds photos, videos, music, documents, archives and installers with exactly "
                "the same contents. Program and project folders are left out.")
        elif not s.groups:
            text = "No duplicates found."
        else:
            text = (f"{len(s.groups):,} files have copies, wasting "
                    f"{format_size(sum(g.wasted for g in s.groups))}.")
            if len(s.groups) > MAX_GROUPS:
                text += f" Showing the largest {MAX_GROUPS}."
            size = sum(g.size for g in s.groups for x in g.copies if x.path in s.chosen)
            text += f"\nTicked: {len(s.chosen):,}, {format_size(size)}"
        self.summary.configure(text=f"{note}\n{text}" if note else text)

    def _toggle_copy(self, row: str) -> None:
        if row not in self._copies or self._session.running:
            return
        group, copy = self._copies[row]
        changed = self._session.tick_copy(group, copy)
        on = copy.path in self._session.chosen
        self.tree.view.item(row, text=(ON if on else OFF) + copy.path)
        self._summarise("" if changed else "One copy of each file must stay.")
        self._buttons()

    def _tick_extra(self) -> None:
        # Only groups on screen, so nothing is ticked that the user cannot see.
        s = self._session
        s.chosen = {x.path for g in s.groups[:MAX_GROUPS] for x in g.copies[1:]}
        self._show_all()

    def _selected_copy(self) -> Copy | None:
        row = next(iter(self.tree.view.selection()), None)
        return self._copies[row][1] if row in self._copies else None

    def _copy_selected(self) -> None:
        copy = self._selected_copy()
        self._summarise(copy.path if copy else "")
        self._buttons()

    def _show_copy(self) -> None:
        copy = self._selected_copy()
        if copy:
            show_in_explorer(copy.path)
