"""Runs the whole app once while Python reports every sensitive action it takes.

Started by test_phase8 in its own process, because such a watch cannot be switched off.
Usage: watched_run.py DATA_FOLDER [real]    ("real" checks the real cleanup places)
"""
import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
data = Path(sys.argv[1]).resolve()
seen: list[str] = []
CHANGES = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.link", "os.symlink",
           "os.truncate", "os.chmod", "os.utime", "shutil.rmtree", "shutil.move",
           "shutil.copyfile", "sqlite3.connect"}
FORBIDDEN = ("socket.", "subprocess.", "os.system", "os.startfile", "os.exec", "os.spawn",
             "winreg.SetValue", "winreg.CreateKey", "winreg.DeleteKey", "winreg.DeleteValue",
             "urllib.", "http.", "ftplib.", "smtplib.", "webbrowser.")
NETWORK_LIBRARIES = ("ws2_32", "wininet", "winhttp", "urlmon")


def outside(path) -> bool:
    text = os.path.abspath(os.fsdecode(path)).removeprefix("\\\\?\\")
    return not text.lower().startswith(str(data).lower())


def watch(event, args) -> None:
    if event.startswith(FORBIDDEN):
        seen.append(f"{event} {args!r}")
    elif event == "ctypes.dlopen" and any(n in str(args[0]).lower() for n in NETWORK_LIBRARIES):
        seen.append(f"{event} {args!r}")
    elif event == "open" and isinstance(args[0], (str, bytes)):
        if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC) and outside(args[0]):
            seen.append(f"write {args[0]!r}")
    elif event in CHANGES and any(isinstance(a, (str, bytes)) and outside(a) for a in args[:2]):
        seen.append(f"{event} {args!r}")


sys.addaudithook(watch)

from core import safety  # noqa: E402  (after the watch has started)
from core.app_log import start_logging  # noqa: E402
from core.app_paths import AppPaths  # noqa: E402
from core.settings import Settings  # noqa: E402
from database.database_manager import DatabaseManager  # noqa: E402
from gui import history_ui  # noqa: E402
from gui.app_window import AppWindow  # noqa: E402

errors = []
AppWindow.report_callback_exception = lambda _w, _t, value, _tb: errors.append(repr(value))
history_ui.show_in_explorer = lambda _path: None    # would open a window
paths = AppPaths(data)
paths.prepare()
start_logging(paths.log_file)
settings = Settings(paths.settings_file)
settings.update("monitoring_enabled", True)
if "real" not in sys.argv:
    mock.patch.object(safety, "known_folders", lambda: {
        "local appdata": str(data / "Local"), "downloads": str(data / "files")}).start()
window = AppWindow(paths, settings, DatabaseManager(paths.database_file))
window.withdraw()


def wait(busy) -> None:
    end = time.time() + 60
    while busy() and time.time() < end:
        window.update()
        time.sleep(0.01)
    window.update()
    if busy():
        errors.append("timeout")


wait(lambda: window._busy)
window.scan_place(str(data / "files"), False)
wait(lambda: window.scan_job.running)
for name in window.pages:
    window.show_page(name)
    window.update()
chat = window.pages["Assistant"]
for question in ("Why is my C drive full?", "run cmd /c del C:\\*", "find duplicates on D"):
    chat.entry.insert(0, question)
    chat.send()
    wait(lambda: window.chat.active)
window.open_file_task("Clean up")
wait(lambda: window.cleanup.running)
window.pages["History"].reload()
window.pages["History"].save_button.invoke()
window.change_theme("light")
window.close()
print(json.dumps({"seen": seen, "errors": errors,
                  "files": sorted(str(p.relative_to(data)) for p in data.rglob("*")
                                  if p.is_file())}))
