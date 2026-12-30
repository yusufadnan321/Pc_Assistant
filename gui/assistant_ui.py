"""Assistant page: a conversation about storage."""
from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import tkinter as tk
from tkinter import ttk

from core.assistant import Assistant, Reply
from core.drive_manager import format_size, system_drive
from gui.scanner import show_in_explorer
from gui.theme import FONT

log = logging.getLogger(__name__)

WELCOME = Reply([
    "Hello. Ask me about your storage, or type “help” for examples.",
    "I work offline with fixed phrases, not a real AI model. File changes always "
    "need your confirmation. This conversation is not saved."])


class ChatSession:
    """The conversation. It lives in the window, so page rebuilds do not lose it."""

    def __init__(self, app, assistant: Assistant):
        self._app = app
        self._assistant = assistant
        self.entries: list[str | Reply] = [WELCOME]     # str: typed by the user
        self.thinking = False
        self._answers: queue.Queue = queue.Queue()
        self._scan: tuple | None = None                 # running job, question to answer next

    @property
    def active(self) -> bool:
        return self.thinking or self._scan is not None

    @property
    def status(self) -> str:
        if self.thinking:
            return "Looking…"
        if self._scan:
            job = self._scan[0]
            return f"Scanning {job.root}: {job.progress.files:,} files so far"
        return ""

    def ask(self, text: str, show: bool = True) -> None:
        if self.thinking or not text.strip():
            return
        if show:
            self.entries.append(text.strip())
        self.thinking = True
        threading.Thread(target=self._answer, args=(text,), daemon=True).start()

    def _answer(self, text: str) -> None:
        """Runs in a worker thread, so it must not touch any widget."""
        try:
            reply = self._assistant.answer(text)
        except (sqlite3.Error, OSError) as exc:
            log.exception("Assistant could not read its data")
            reply = Reply([f"I could not read the information I need: {exc}"])
        except Exception as exc:
            log.exception("Assistant failed")
            reply = Reply([f"Something went wrong while answering: {exc}"])
        self._answers.put(reply)

    def poll(self) -> None:
        """Take in finished answers and scans. Called from the GUI thread."""
        try:
            reply = self._answers.get_nowait()
        except queue.Empty:
            pass
        else:
            self.thinking = False
            self.entries.append(reply)
            if reply.start_scan:
                self._start_scan(reply)
            if reply.start_task:
                self._app.open_file_task(*reply.start_task)
        if self._scan and not self._scan[0].running and not self.thinking:
            job, question = self._scan
            self._scan = None
            self._scan_finished(job, question)

    def _start_scan(self, reply: Reply) -> None:
        running = self._app.scan_job
        if running and running.running:
            self.entries.append(Reply([f"A scan of {running.root} is already running. "
                                       "Please ask again when it has finished."]))
            return
        self._app.start_scan(reply.start_scan, reply.include_windows)
        self._scan = (self._app.scan_job, reply.then_ask)

    def _scan_finished(self, job, question: str) -> None:
        if job.error:
            self.entries.append(Reply([job.error]))
        elif not job.result.complete:
            self.entries.append(Reply(["The scan was stopped early, so it was not saved."]))
        else:
            self.entries.append(Reply([
                f"Scan finished: {format_size(job.result.size)} in {job.result.files:,} files. "
                "Details are on the Storage Scanner page."]))
            self.ask(question, show=False)


class AssistantPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._session: ChatSession = app.chat
        self._shown = 0
        self._timer = None
        px, p = app.px, app.palette

        ttk.Label(self, text="Assistant", style="Title.TLabel").pack(anchor="w")

        # Packed from the bottom so the conversation, not the input, shrinks.
        entry_row = ttk.Frame(self)
        entry_row.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.send_button = ttk.Button(entry_row, text="Send", command=self.send)
        self.send_button.pack(side="right", padx=(px(8), 0))
        self.entry = ttk.Entry(entry_row, font=(FONT, 11))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _e: self.send())
        examples = ttk.Frame(self)
        examples.pack(side="bottom", fill="x", pady=(px(8), 0))
        for text in (f"Why is {system_drive()[0]} drive full?", "Largest folders",
                     "Unnecessary files", "What changed?"):
            ttk.Button(examples, text=text, command=lambda text=text: self.ask(text)).pack(
                side="left", padx=(0, px(8)))
        self.status = ttk.Label(self, style="Muted.TLabel")
        self.status.pack(side="bottom", anchor="w", pady=(px(6), 0))

        area = ttk.Frame(self)
        area.pack(fill="both", expand=True, pady=(px(10), 0))
        self.log = tk.Text(
            area, wrap="word", font=(FONT, 10), relief="flat", height=6, state="disabled",
            background=p["card"], foreground=p["text"], selectbackground=p["selected"],
            selectforeground=p["text"], padx=px(14), pady=px(8), spacing3=px(3),
            highlightthickness=0, cursor="arrow")
        bar = ttk.Scrollbar(area, command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_configure("speaker", font=(FONT, 10, "bold"), spacing1=px(10),
                               foreground=p["accent"])
        self.log.tag_configure("line", lmargin2=px(12))
        self.log.tag_configure("item", tabs=(px(80), "right", px(92), "left"),
                               lmargin2=px(92))
        self.log.tag_configure("note", foreground=p["muted"])
        self.log.tag_configure("link", foreground=p["accent"], underline=True)
        self.log.tag_bind("link", "<Enter>", lambda _e: self.log.configure(cursor="hand2"))
        self.log.tag_bind("link", "<Leave>", lambda _e: self.log.configure(cursor="arrow"))

        self.bind("<Map>", lambda _e: self.entry.focus_set())
        self._update()

    def destroy(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
        super().destroy()

    def send(self) -> None:
        if not self._session.thinking:
            text = self.entry.get()
            self.entry.delete(0, "end")
            self.ask(text)

    def ask(self, text: str) -> None:
        self._session.ask(text)
        if self._timer:
            self.after_cancel(self._timer)
        self._update()

    def _update(self) -> None:
        """Show new entries, and keep checking while an answer or scan is under way."""
        self._timer = None
        self._session.poll()
        if self._shown < len(self._session.entries):
            self.log.configure(state="normal")
            for entry in self._session.entries[self._shown:]:
                start = self.log.index("end-1c")
                self._write(entry)
            self._shown = len(self._session.entries)
            self.log.configure(state="disabled")
            # Put the start of a long answer at the top rather than its end at the bottom.
            self.log.see("end")
            self.update_idletasks()
            self.log.see(start)
        self.status.configure(text=self._session.status)
        self.send_button.state(["disabled" if self._session.thinking else "!disabled"])
        if self._session.active:
            self._timer = self.after(100, self._update)

    def _write(self, entry: str | Reply) -> None:
        if isinstance(entry, str):
            self.log.insert("end", "You\n", "speaker", entry + "\n", "line")
            return
        self.log.insert("end", "Assistant\n", "speaker")
        for line in entry.lines:
            self.log.insert("end", line + "\n", "line")
        for item in entry.items:
            self.log.insert("end", f"\t{format_size(item.size)}\t", "item")
            self._link(item.path, lambda path=item.path: show_in_explorer(path), "item")
            self.log.insert("end", f"   {item.note}\n", ("item", "note"))
        for line in entry.after:
            self.log.insert("end", line + "\n", ("line", "note"))
        if entry.offer_scan:
            self._link(f"Yes, scan {entry.offer_scan} now", lambda: self.ask("yes"), "line")
            self.log.insert("end", "\n")
        if entry.offer_task:
            self._link("Yes, open it", lambda: self._open_task(entry.offer_task), "line")
            self.log.insert("end", "\n")

    def _open_task(self, task: tuple[str, str, str]) -> None:
        self.winfo_toplevel().open_file_task(*task)

    def _link(self, text: str, action, *tags: str) -> None:
        tag = f"action{self.log.index('end-1c')}"
        self.log.tag_bind(tag, "<Button-1>", lambda _e: action())
        self.log.insert("end", text, ("link", tag, *tags))
