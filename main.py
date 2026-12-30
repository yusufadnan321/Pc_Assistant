"""Local PC Assistant. Run with no arguments for the window, or --check for text."""
import sys

sys.dont_write_bytecode = True  # keeps Python from writing cache files to its own drive
if sys.version_info < (3, 10):
    sys.exit("Local PC Assistant needs Python 3.10 or newer.")

import argparse
import ctypes
import logging
import sqlite3
import tempfile
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import messagebox

from core.app_log import start_logging
from core.app_paths import AppPaths, StorageLocationError
from core.drive_manager import DriveInfo, detect_drives, format_size
from core.settings import Settings
from database.database_manager import DatabaseManager
from gui.app_window import AppWindow

TITLE = "Local PC Assistant"


def print_drives() -> None:
    for drive in detect_drives():
        if drive.available:
            print(f"{drive.letter} {drive.status:<9} {drive.percent_used:5.1f}% used, "
                  f"{format_size(drive.free)} free of {format_size(drive.total)}")
        else:
            print(f"{drive.letter} {drive.status}: {drive.error}")


def ask(show, message: str) -> bool:
    """Show a message box before the main window exists."""
    root = tk.Tk()
    root.withdraw()
    try:
        return bool(show(TITLE, message, parent=root))
    finally:
        root.destroy()


def location_question(paths: AppPaths, drives: list[DriveInfo]) -> str:
    """What the first start asks before anything is written."""
    places = "\n".join(f"{name}: {path}" for name, path in paths.locations())
    text = f"This app will store its own data only here:\n\n{places}\n\n"
    better = [d for d in drives if d.available and d.kind == "Local disk"
              and not d.is_system and d.free > 1024 ** 3]
    if paths.on_windows_drive and better:
        best = max(better, key=lambda d: d.free)
        text += (f"This is the Windows drive. The app needs little space, but if you want to "
                 f"spare this drive, choose Cancel and put the app on {best.letter} instead "
                 f"({format_size(best.free)} free).\n\n")
    return text + "Nothing has been written yet. Continue?"


def self_test() -> int:
    """Open every page once with temporary data. For checking a build or an installation."""
    paths = AppPaths()
    try:
        paths.prepare()
        with tempfile.TemporaryDirectory(dir=paths.temp_dir) as folder:
            trial = AppPaths(Path(folder))
            trial.prepare()
            errors = []
            window = AppWindow(trial, Settings(trial.settings_file),
                               DatabaseManager(trial.database_file))
            window.report_callback_exception = lambda _t, value, _tb: errors.append(value)
            for theme in ("dark", "light"):
                window.change_theme(theme)
                for name in window.pages:
                    window.show_page(name)
                    window.update()
            window.close()
            if errors:
                raise errors[0]
        return 0
    except Exception:
        (paths.root / "self-test-error.txt").write_text(traceback.format_exc(), "utf-8")
        return 1


def claim_single_instance() -> bool:
    """False if the app is already open. Windows frees the claim when the app ends."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\LocalPCAssistant")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def run_window() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
    except (AttributeError, OSError):
        pass

    if not claim_single_instance():
        ask(messagebox.showinfo, "The app is already open.")
        return 0

    if ctypes.windll.shell32.IsUserAnAdmin() and not ask(messagebox.askokcancel, (
            "The app was started as administrator. It never needs that, and Windows then "
            "protects fewer files from mistakes. It is better to start it normally.\n\n"
            "Continue as administrator anyway?")):
        return 0

    paths = AppPaths()
    try:
        paths.check()
        settings = Settings(paths.settings_file)
        if not settings["location_confirmed"] and not ask(
                messagebox.askokcancel, location_question(paths, detect_drives())):
            return 0
        paths.prepare()
        start_logging(paths.log_file)
        if not settings["location_confirmed"]:
            settings.update("location_confirmed", True)
        database = DatabaseManager(paths.database_file)
        interrupted = database.close_interrupted_operations(
            settings["history_retention_days"])
    except (StorageLocationError, OSError, sqlite3.Error) as exc:
        ask(messagebox.showerror, f"The app cannot start.\n\n{exc}")
        return 1

    logging.info("Started")
    window = AppWindow(paths, settings, database)
    if interrupted:
        window.after(500, lambda: messagebox.showwarning(TITLE, (
            "The app closed during a file operation last time. See File Manager > Done before "
            "for what happened."), parent=window))
    window.mainloop()
    logging.info("Closed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--check", action="store_true",
                        help="print drive status and exit; writes no files")
    parser.add_argument("--self-test", action="store_true",
                        help="open every page once with temporary data and exit")
    options = parser.parse_args()
    if options.check:
        print_drives()
        return 0
    if options.self_test:
        return self_test()
    return run_window()


if __name__ == "__main__":
    sys.exit(main())
