"""Main window: navigation, theme, and running drive checks off the GUI thread."""
from __future__ import annotations

import gc
import logging
import queue
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from core import VERSION
from core.app_paths import ICON, AppPaths
from core.assistant import Assistant
from core.cleanup_manager import CLEAN, CleanupManager
from core.drive_manager import detect_drives, system_drive
from core.duplicates import DUPLICATES
from core.file_manager import FileManager
from core.monitor import Limits, check
from core.settings import Settings
from core.storage_scanner import ScanJob
from database.database_manager import DatabaseManager
from gui.assistant_ui import AssistantPage, ChatSession
from gui.cleanup_ui import CleanupPage, CleanupSession
from gui.dashboard import DashboardPage
from gui.file_manager_ui import FileManagerPage, FileSession
from gui.history_ui import HistoryPage
from gui.investigation import InvestigationPage
from gui.monitoring import MonitoringPage, MonitorSession
from gui.scanner import ScannerPage
from gui.settings_ui import SettingsPage
from gui.theme import apply_theme

log = logging.getLogger(__name__)

PAGES = {
    "Dashboard": DashboardPage,
    "Storage Scanner": ScannerPage,
    "Storage Investigation": InvestigationPage,
    "Assistant": AssistantPage,
    "File Manager": FileManagerPage,
    "Cleanup Manager": CleanupPage,
    "Monitoring": MonitoringPage,
    "History": HistoryPage,
    "Settings": SettingsPage,
}


class AppWindow(tk.Tk):
    def __init__(self, paths: AppPaths, settings: Settings, database: DatabaseManager):
        super().__init__()
        self.paths = paths
        self.settings = settings
        self.database = database
        self._scale = self.winfo_fpixels("1i") / 96
        self._results: queue.Queue = queue.Queue()
        self._busy = False
        self._last_check: tuple | None = None
        self.scan_job: ScanJob | None = None  # kept here so it outlives page rebuilds
        self.chat = ChatSession(self, Assistant(database, lambda: detect_drives()))

        self.files = FileSession(self, FileManager(database))
        self.cleanup = CleanupSession(self, CleanupManager(database))
        self.monitor = MonitorSession(self)
        self.closing = False

        self.title("Local PC Assistant")
        try:
            self.iconbitmap(default=str(ICON))
        except tk.TclError:
            log.warning("The icon could not be loaded")
        self.protocol("WM_DELETE_WINDOW", self.close)
        width = min(self.px(1000), self.winfo_screenwidth())
        height = min(self.px(700), self.winfo_screenheight() - self.px(80))
        self.geometry(f"{width}x{height}")
        self.minsize(min(self.px(900), width), min(self.px(520), height))
        self.bind("<F5>", lambda _e: self.refresh_drives())
        self._build("Dashboard")
        self.refresh_drives()
        self.monitor.restart(check_now=False)

    def px(self, size: int) -> int:
        """Convert a size at 100% display scaling to this display."""
        return round(size * self._scale)

    def report_callback_exception(self, exc, value, traceback) -> None:
        log.error("Unexpected error", exc_info=(exc, value, traceback))
        messagebox.showerror("Local PC Assistant",
                             f"Something went wrong:\n{value}\n\n"
                             f"Details were saved in {self.paths.log_file}")

    def _build(self, page: str) -> None:
        for child in self.winfo_children():
            child.destroy()
        self.pages: dict[str, ttk.Frame] = {}
        self._nav: dict[str, ttk.Button] = {}
        # Tk objects must be freed in this thread, not by chance in a worker thread.
        gc.collect()
        self.palette = apply_theme(self, self.settings["theme"])

        sidebar = ttk.Frame(self, style="Sidebar.TFrame", padding=self.px(10))
        sidebar.pack(side="left", fill="y")
        ttk.Label(sidebar, text="Local PC Assistant", style="Brand.TLabel").pack(
            anchor="w", padx=self.px(8), pady=(self.px(6), self.px(14)))
        content = ttk.Frame(self)
        content.pack(side="left", fill="both", expand=True)

        for name, target in PAGES.items():
            button = ttk.Button(sidebar, style="Nav.TButton", text=name,
                                command=lambda name=name: self.show_page(name))
            button.pack(fill="x", pady=self.px(1))
            self._nav[name] = button
            self.pages[name] = target(content, self)
        ttk.Label(sidebar, text=f"Version {VERSION}. Works offline.",
                  style="SidebarNote.TLabel").pack(side="bottom", padx=self.px(8))

        if self._last_check:
            self._show_drives()
        self.pages["Dashboard"].set_busy(self._busy)
        self.show_page(page)

    def show_page(self, name: str) -> None:
        for page_name, page in self.pages.items():
            if page_name == name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
            self._nav[page_name].state(
                ["selected" if page_name == name else "!selected"])

    def _show_drives(self) -> None:
        self.pages["Dashboard"].show_drives(*self._last_check)
        self.pages["Storage Scanner"].set_drives(self._last_check[0])
        self.pages["Cleanup Manager"].set_drives(self._last_check[0])
        self.pages["Monitoring"].set_drives(self._last_check[0])

    def start_scan(self, root: str, include_windows: bool) -> None:
        retention_days = self.settings["history_retention_days"]
        self.scan_job = ScanJob(
            root, include_windows,
            lambda result: self.database.save_scan(result, retention_days))
        self.scan_job.start()

    def open_file_task(self, kind: str, source: str = "", folder: str = "") -> None:
        """Open the page for a task suggested by the assistant."""
        if kind in (CLEAN, DUPLICATES):
            self.show_page("Cleanup Manager")
            self.pages["Cleanup Manager"].open(kind, source)
            return
        self.show_page("File Manager")
        self.pages["File Manager"].open(kind, source, folder)

    def destroy(self) -> None:
        for timer in self.tk.splitlist(self.tk.call("after", "info")):
            # Not after_cancel(): it would also delete the command of a page's timer, and
            # the page fails when it deletes that itself.
            self.tk.call("after", "cancel", timer)
        super().destroy()

    @property
    def changing_files(self) -> bool:
        return self.files.changing_files or self.cleanup.changing_files

    def close(self) -> None:
        """Close the window, but never in the middle of changing files."""
        if self.changing_files and not self.closing:
            if not messagebox.askokcancel(
                    "Local PC Assistant", "A file operation is running. Stop it safely and "
                    "close?", parent=self, default="cancel"):
                return
            self.closing = True
            for session in (self.files, self.cleanup):
                if session.task:
                    session.task.cancel()
        if any(s.changing_files and s.task.running for s in (self.files, self.cleanup)):
            self.after(100, self.close)
            return
        self.destroy()

    def scan_place(self, root: str, include_windows: bool | None = None) -> None:
        self.show_page("Storage Scanner")
        self.pages["Storage Scanner"].scan_place(root, include_windows)

    @staticmethod
    def system_root() -> str:
        return system_drive() + "\\"

    def change_theme(self, theme: str) -> None:
        try:
            self.settings.update("theme", theme)
        except OSError as exc:
            log.error("Could not save settings: %s", exc)
            messagebox.showerror("Local PC Assistant",
                                 f"The setting could not be saved:\n{exc}")
        self._build("Settings")

    def refresh_drives(self) -> bool:
        """Check the drives in the background. False if a check is already running."""
        if self._busy:
            return False
        self._busy = True
        self.pages["Dashboard"].set_busy(True)
        threading.Thread(target=self._check_drives, daemon=True,
                         args=(self.settings["history_retention_days"],
                               self.monitor.limits)).start()
        self.after(50, self._collect_result)
        return True

    def _check_drives(self, retention_days: int, limits: Limits | None) -> None:
        """Runs in a worker thread, so it must not touch any widget."""
        drives, problem, events = None, "", None
        try:
            drives = detect_drives()
            self.database.save_drive_readings(drives, retention_days)
            if limits:
                events = check(self.database, drives, limits, retention_days)
        except (sqlite3.Error, OSError) as exc:
            log.exception("Drive check failed")
            problem = (f"The drives could not be checked: {exc}" if drives is None
                       else f"This reading could not be saved to history: {exc}")
        except Exception as exc:
            log.exception("Unexpected error while checking drives")
            problem = f"Unexpected error while checking drives: {exc}"
        self._results.put((drives, time.time(), problem, events))

    def _collect_result(self) -> None:
        try:
            drives, checked_at, problem, events = self._results.get_nowait()
        except queue.Empty:
            self.after(50, self._collect_result)
            return
        self._busy = False
        dashboard = self.pages["Dashboard"]
        dashboard.set_busy(False)
        self.monitor.received(events, checked_at)
        if drives is not None:
            self._last_check = (drives, checked_at)
            self._show_drives()
        if problem:
            dashboard.show_error(problem)
