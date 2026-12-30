"""File Manager page: check a change, confirm it, watch it, undo it."""
from __future__ import annotations

import logging
import os
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core.drive_manager import format_size
from core.file_manager import (
    COPIED, COPY, DONE, MOVE, NEW_FOLDER, ORGANISE, PARTLY, RENAME, FileManager, Operation,
    Outcome, Plan, Task, describe)
from core.storage_history import format_time
from gui.scanner import Table, show_in_explorer
from gui.theme import FONT

log = logging.getLogger(__name__)
TITLE = "Local PC Assistant"
KINDS = (MOVE, COPY, RENAME, ORGANISE, NEW_FOLDER)
HINTS = {
    MOVE: "Between drives, the copy is checked first and you are asked again before the "
          "original is removed.",
    COPY: "Every copied file is compared with the original.",
    RENAME: "Changes the name and nothing else.",
    ORGANISE: "Sorts the files directly in a folder into Photos, Videos, Music, Documents, "
              "Archives and Installers.",
    NEW_FOLDER: "Creates an empty folder.",
}


class FileSession:
    """Form contents and the running task. Lives in the window, so page rebuilds keep it."""

    def __init__(self, app, manager: FileManager):
        self.app = app
        self.manager = manager
        self.kind = tk.StringVar(app, MOVE)
        self.source = tk.StringVar(app)
        self.folder = tk.StringVar(app)
        self.name = tk.StringVar(app)
        self.task: Task | None = None
        self.stage = ""                 # "check", "do" or "remove" while a task runs
        self.plan: Plan | None = None   # checked and ready to confirm
        self.message = ""

    @property
    def running(self) -> bool:
        return self.task is not None

    @property
    def changing_files(self) -> bool:
        return self.running and self.stage != "check"

    def _start(self, stage: str, work) -> None:
        self.stage, self.message = stage, ""
        self.task = Task(work).start()

    def check(self) -> None:
        if self.running:
            return
        kind, source = self.kind.get(), self.source.get()
        folder, name = self.folder.get(), self.name.get()
        manager = self.manager
        self.plan = None
        self._start("check", {
            MOVE: lambda t: manager.plan_transfer(t, MOVE, source, folder),
            COPY: lambda t: manager.plan_transfer(t, COPY, source, folder),
            RENAME: lambda t: manager.plan_rename(t, source, name),
            ORGANISE: lambda t: manager.plan_organise(t, source),
            NEW_FOLDER: lambda t: manager.plan_new_folder(t, folder, name)}[kind])

    def check_undo(self, operation: Operation) -> None:
        if not self.running:
            self.plan = None
            self._start("check", lambda t: self.manager.plan_undo(t, operation))

    def confirm(self) -> None:
        """Ask, and only then carry out the checked plan."""
        plan = self.plan
        if plan is None or self.running:
            return
        if self.app.changing_files:
            messagebox.showinfo(TITLE, "A cleanup is still running.", parent=self.app)
            return
        text = "\n".join(describe(plan))
        if plan.warnings:
            text += "\n\nPlease note:\n" + "\n".join(f"• {w}" for w in plan.warnings)
        if messagebox.askokcancel(TITLE, f"{text}\n\nGo ahead?", parent=self.app,
                                  default="cancel"):
            self.plan = None
            self._start("do", lambda t: self.manager.execute(t, plan))

    def poll(self) -> bool:
        """Take in a finished task. True if one finished. Called from the GUI thread."""
        task = self.task
        if task is None or task.running:
            return False
        self.task = None
        if task.error:
            self.message = task.error
        elif isinstance(task.result, Plan):
            self.plan = task.result
        elif isinstance(task.result, Outcome):
            self._show_outcome(task.result)
        if self.stage != "check":
            self.app.refresh_drives()
        return True

    def _show_outcome(self, outcome: Outcome) -> None:
        self.message = outcome.message
        if not outcome.can_remove_original or self.app.closing:
            return
        plan = outcome.plan
        if messagebox.askyesno(
                TITLE, f"{outcome.message}\n\nRemove the original now?\n{plan.source}\n\n"
                f"This frees {format_size(plan.size)} on {plan.source[:2]} The original is "
                "deleted, not put in the Recycle Bin. The checked copy stays.",
                parent=self.app, icon="warning", default="no"):
            self._start("remove", lambda t: self.manager.remove_original(t, outcome))
        else:
            self.message += " You kept the original, so no space was freed."


class FileManagerPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._session: FileSession = app.files
        self._timer = None
        self._operations: dict[str, Operation] = {}
        px, p, s = app.px, app.palette, self._session

        ttk.Label(self, text="File Manager", style="Title.TLabel").pack(anchor="w")
        kinds = ttk.Frame(self)
        kinds.pack(fill="x", pady=(px(8), 0))
        self._inputs: list[ttk.Widget] = []
        for kind in KINDS:
            button = ttk.Radiobutton(kinds, text=kind, value=kind, variable=s.kind,
                                     command=self._kind_changed)
            button.pack(side="left", padx=(0, px(14)))
            self._inputs.append(button)
        self._hint = ttk.Label(self, style="Muted.TLabel")
        self._hint.pack(anchor="w", pady=px(4))

        form = ttk.Frame(self)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        self._rows = {}
        for row, (key, label, variable, choices) in enumerate([
                ("source", "Item", s.source,
                 [("Folder…", lambda: self._choose_folder(s.source)),
                  ("File…", self._choose_file)]),
                ("folder", "Put it in", s.folder,
                 [("Folder…", lambda: self._choose_folder(s.folder))]),
                ("name", "New name", s.name, [])]):
            widgets = [ttk.Label(form, text=label), ttk.Entry(form, textvariable=variable)]
            widgets += [ttk.Button(form, text=text, command=command)
                        for text, command in choices]
            for column, widget in enumerate(widgets):
                widget.grid(row=row, column=column, sticky="ew", pady=px(2),
                            padx=(0, px(8)))
            self._rows[key] = widgets
            self._inputs += widgets[1:]
            variable_trace = variable.trace_add("write", lambda *_a: self._edited())
            widgets[0].bind("<Destroy>", lambda _e, v=variable, t=variable_trace:
                            v.trace_remove("write", t))

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=px(8))
        self.check_button = ttk.Button(actions, text="1. Check", command=self._check)
        self.check_button.pack(side="left")
        self.go_button = ttk.Button(actions, text="2. Do it…", command=self._go)
        self.go_button.pack(side="left", padx=px(8))
        self.stop_button = ttk.Button(actions, text="Stop",
                                      command=lambda: s.task and s.task.cancel())
        self.stop_button.pack(side="left")
        self.progress = ttk.Label(actions, style="Muted.TLabel")
        self.progress.pack(side="left", padx=px(12))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        result = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        self.result = tk.Text(
            result, wrap="word", font=(FONT, 10), relief="flat", height=6, state="disabled",
            background=p["card"], foreground=p["text"], selectbackground=p["selected"],
            selectforeground=p["text"], padx=px(14), pady=px(8), spacing3=px(3),
            highlightthickness=0)
        self.result.tag_configure("note", foreground=p["accent"])
        self.result.pack(fill="both", expand=True)
        history = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
        bar = ttk.Frame(history)
        bar.pack(side="bottom", fill="x", pady=(px(6), 0))
        self.undo_button = ttk.Button(bar, text="Undo…", command=self._undo)
        self.undo_button.pack(side="right", anchor="n")
        self._show_button = ttk.Button(bar, text="Show in Explorer", command=self._show_item)
        self._show_button.pack(side="right", anchor="n", padx=px(8))
        self.details = ttk.Label(bar, justify="left")
        self.details.pack(side="left", fill="x", expand=True)
        self.details.bind("<Configure>",
                          lambda e: self.details.configure(wraplength=e.width))
        self.history = Table(history, px, [
            ("Item", 230, "w", None), ("Action", 125, "w", None), ("Size", 80, "e", None),
            ("Result", 165, "w", None), ("When", 125, "w", None)])
        self.history.pack(fill="both", expand=True)
        self.history.view.bind("<<TreeviewSelect>>", lambda _e: self._selected())
        self.tabs.add(result, text="Check and result")
        self.tabs.add(history, text="Done before")

        self.bind("<Map>", lambda _e: self._load_history())     # cleanups are listed too
        self._kind_changed(clear=False)
        self._load_history()
        self._update()

    def destroy(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
        super().destroy()

    # --- Form -------------------------------------------------------------------

    def _choose_folder(self, variable: tk.StringVar) -> None:
        folder = filedialog.askdirectory(parent=self, title="Choose a folder")
        if folder:
            variable.set(os.path.normpath(folder))

    def _choose_file(self) -> None:
        file = filedialog.askopenfilename(parent=self, title="Choose a file")
        if file:
            self._session.source.set(os.path.normpath(file))

    def _kind_changed(self, clear: bool = True) -> None:
        kind = self._session.kind.get()
        needed = {MOVE: ("source", "folder"), COPY: ("source", "folder"),
                  RENAME: ("source", "name"), ORGANISE: ("source",),
                  NEW_FOLDER: ("folder", "name")}[kind]
        for key, widgets in self._rows.items():
            for widget in widgets:
                widget.grid() if key in needed else widget.grid_remove()
        self._hint.configure(text=HINTS[kind])
        if clear:
            self._edited()

    def _edited(self) -> None:
        """A checked plan no longer matches the form once the form changes."""
        if not self._session.running and (self._session.plan or self._session.message):
            self._session.plan, self._session.message = None, ""
            self._show()

    def _check(self) -> None:
        self._session.check()
        self.tabs.select(0)
        self._update()

    def _go(self) -> None:
        self._session.confirm()
        self._update()

    def open(self, kind: str, source: str = "", folder: str = "") -> None:
        """Fill in the form, for the assistant, and check it if it is complete."""
        s = self._session
        if s.running:
            messagebox.showinfo(TITLE, "Another file operation is still running.", parent=self)
            return
        s.kind.set(kind)
        s.source.set(source)
        s.folder.set(folder)
        s.name.set("")
        self._kind_changed()
        if source and (folder or kind == ORGANISE):
            self._check()

    # --- Progress and results -----------------------------------------------------

    def _update(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        s = self._session
        if s.poll():
            self._load_history()
        self._show()
        if s.running:
            self._timer = self.after(100, self._update)

    def _show(self) -> None:
        s = self._session
        running = s.running
        for widget in self._inputs:
            widget.state(["disabled" if running else "!disabled"])
        self.check_button.state(["disabled" if running else "!disabled"])
        self.go_button.state(["disabled" if running or not s.plan else "!disabled"])
        can_stop = running and s.stage != "remove"
        self.stop_button.state(["!disabled" if can_stop else "disabled"])
        self._selected()
        if running:
            share = f"  {min(100, s.task.done * 100 // s.task.total)}%" if s.task.total else ""
            self.progress.configure(text=s.task.text + share)
            return
        self.progress.configure(text="")
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        if s.plan:
            self.result.insert("end", "Nothing has been done yet. This is what would happen:\n")
            self.result.insert("end", "\n".join(describe(s.plan)) + "\n")
            for warning in s.plan.warnings:
                self.result.insert("end", f"Note: {warning}\n", "note")
            self.result.insert("end", "Press “2. Do it…” to continue.")
        else:
            self.result.insert("end", s.message or "Fill in the form and press “1. Check”. "
                                                   "Checking changes nothing.")
        self.result.configure(state="disabled")

    # --- History ------------------------------------------------------------------

    def _load_history(self) -> None:
        self.history.clear()
        self._operations = {}
        try:
            operations = self._app.database.operations()
        except sqlite3.Error as exc:
            log.error("Could not read operations: %s", exc)
            self.details.configure(text=f"The list could not be read: {exc}")
            return
        for o in operations:
            name = o.source if not o.destination else os.path.basename(
                o.destination if o.kind == NEW_FOLDER else o.source)
            row = self.history.view.insert("", "end", values=(
                name or o.source, o.kind, format_size(o.size), o.status,
                format_time(o.started_at)))
            self._operations[row] = o
        self._selected()

    def _current(self) -> Operation | None:
        return self._operations.get(next(iter(self.history.view.selection()), None))

    def _selected(self) -> None:
        o = self._current()
        undo = (o and o.status in (DONE, PARTLY) and o.kind in (MOVE, RENAME, ORGANISE)
                and not self._session.running)
        self.undo_button.state(["!disabled" if undo else "disabled"])
        self._show_button.state(["!disabled" if o and o.destination else "disabled"])
        text = "Select an operation to see its details.\n"
        if o:
            text = (f"From {o.source}\nTo {o.destination}\n" if o.destination else "")
            text += o.message
        self.details.configure(text=text)

    def _show_item(self) -> None:
        o = self._current()
        path = o.destination if os.path.lexists(o.destination) or o.status in (
            DONE, COPIED) else o.source
        show_in_explorer(path)

    def _undo(self) -> None:
        o = self._current()
        if o:
            self._session.check_undo(o)
            self.tabs.select(0)
            self._update()
