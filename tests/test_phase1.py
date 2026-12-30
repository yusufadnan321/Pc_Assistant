"""Run from the project folder: python -B -m unittest"""
import ast
import gc
import json
import logging
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import main
from core import app_paths, drive_manager as dm
from core.app_paths import PROJECT_ROOT, AppPaths, StorageLocationError
from core.settings import DEFAULTS, Settings
from database.database_manager import DatabaseManager
from gui.app_window import AppWindow

GB = 1024 ** 3


def drive(letter="C:", percent=50, **extra):
    values = dict(kind="Local disk", serial="ABCD", total=100 * GB,
                  free=(100 - percent) * GB)
    return dm.DriveInfo(letter, **{**values, **extra})


class TempCase(unittest.TestCase):
    """Uses a temporary folder inside the project, never the Windows drive."""

    def setUp(self):
        gc.collect()  # frees the previous test's window in this thread, as Tk requires
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.dir = Path(tempfile.mkdtemp(prefix="_tmp_", dir=PROJECT_ROOT / "tests"))
        self.addCleanup(shutil.rmtree, self.dir)
        # An unexpected error in the window must fail the test, not wait behind a message box.
        errors = []
        patcher = mock.patch.object(AppWindow, "report_callback_exception",
                                    lambda _w, _t, value, _tb: errors.append(repr(value)))
        patcher.start()
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(patcher.stop)


class DriveTests(unittest.TestCase):
    def test_health_boundaries(self):
        for percent, expected in [
                (0, dm.HEALTHY), (69.99, dm.HEALTHY), (70, dm.MODERATE),
                (84.99, dm.MODERATE), (85, dm.WARNING), (95, dm.WARNING),
                (95.01, dm.CRITICAL), (100, dm.CRITICAL)]:
            self.assertEqual(dm.health_status(percent), expected, percent)

    def test_format_size(self):
        self.assertEqual(dm.format_size(0), "0 bytes")
        self.assertEqual(dm.format_size(1536), "1.5 KB")
        self.assertEqual(dm.format_size(118 * GB), "118.0 GB")
        self.assertEqual(dm.format_size(2048 * GB), "2.00 TB")

    def test_real_drives(self):
        drives = {d.letter: d for d in dm.detect_drives()}
        self.assertTrue(drives[dm.system_drive()].is_system)
        self.assertEqual(sum(d.is_system for d in drives.values()), 1)
        for d in drives.values():
            if d.available:
                self.assertEqual(d.total, shutil.disk_usage(d.letter + "\\").total)

    def test_unreadable_drive_is_reported(self):
        with mock.patch.object(dm.shutil, "disk_usage",
                               side_effect=PermissionError(13, "Access is denied")):
            d = dm.read_drive(dm.system_drive(), "")
        self.assertEqual(d.status, dm.UNAVAILABLE)
        self.assertIn("Access is denied", d.error)

    def test_network_drive_is_not_contacted(self):
        with mock.patch.object(dm, "_kernel32") as kernel, \
                mock.patch.object(dm.shutil, "disk_usage") as usage:
            kernel.GetDriveTypeW.return_value = dm.DRIVE_REMOTE
            d = dm.read_drive("Z:", "C:")
        usage.assert_not_called()
        kernel.GetVolumeInformationW.assert_not_called()
        self.assertEqual(d.status, dm.UNAVAILABLE)


class PathTests(unittest.TestCase):
    def test_project_location_allowed(self):
        AppPaths().check()

    def test_only_a_link_to_the_windows_drive_is_refused(self):
        resolve = Path.resolve

        def redirected(path, *args):
            return Path("Q:\\elsewhere") if path.name == "app.log" or (
                path.name == "logs") else resolve(path, *args)
        with mock.patch.object(app_paths, "system_drive", return_value="Q:"), \
                mock.patch.object(Path, "resolve", redirected):
            with self.assertRaises(StorageLocationError):
                AppPaths().prepare()

    def test_first_question_suggests_another_drive_only_if_there_is_one(self):
        windows = drive("C:", is_system=True)
        for place, drives, expected in [
                ("Q:", [windows, drive("D:")], False),
                (PROJECT_ROOT.drive.upper(), [windows], False),
                (PROJECT_ROOT.drive.upper(), [windows, drive("E:", kind="CD/DVD drive"),
                                              drive("F:", 100)], False),
                (PROJECT_ROOT.drive.upper(), [windows, drive("D:", 90), drive("E:", 20)], True)]:
            with mock.patch.object(app_paths, "system_drive", return_value=place):
                AppPaths().check()      # allowed in every case
                text = main.location_question(AppPaths(), drives)
            self.assertEqual("put the app on E:" in text, expected)
            self.assertEqual("Windows drive" in text, expected)
            self.assertIn("Nothing has been written yet", text)

    def test_self_test(self):
        self.assertEqual(main.self_test(), 0)


class SettingsTests(TempCase):
    def test_round_trip(self):
        path = self.dir / "settings.json"
        Settings(path).update("theme", "light")
        self.assertEqual(Settings(path)["theme"], "light")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["settings.json"])

    def test_bad_files_fall_back_to_defaults(self):
        path = self.dir / "settings.json"
        for content in (b"{broken", b"[]", b"\xff\xfe\x00",
                        json.dumps({"theme": ["x"], "other": 1,
                                    "history_retention_days": True}).encode()):
            path.write_bytes(content)
            settings = Settings(path)
            self.assertEqual({k: settings[k] for k in DEFAULTS}, DEFAULTS)

    def test_invalid_update_rejected(self):
        with self.assertRaises(ValueError):
            Settings(self.dir / "settings.json").update("theme", "pink")


class DatabaseTests(TempCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "test.db"

    def test_hourly_limit_and_retention(self):
        db = DatabaseManager(self.path)
        day = 86400
        self.assertEqual(db.save_drive_readings([drive()], 30, now=100 * day), 1)
        self.assertEqual(db.save_drive_readings([drive()], 30, now=100 * day + 60), 0)
        self.assertEqual(
            db.save_drive_readings([drive(serial="NEW")], 30, now=100 * day + 60), 1)
        db.save_drive_readings([drive(percent=60)], 30, now=131 * day)
        self.assertEqual(db.drive_readings("C:"), [(131 * day, 100 * GB, 40 * GB)])

    def test_unavailable_drive_not_saved(self):
        db = DatabaseManager(self.path)
        self.assertEqual(db.save_drive_readings([drive(error="gone")], 30), 0)

    def test_reopen_keeps_data(self):
        DatabaseManager(self.path).save_drive_readings([drive()], 30)
        self.assertEqual(len(DatabaseManager(self.path).drive_readings("C:")), 1)

    def test_damaged_file_is_kept_and_replaced(self):
        self.path.write_bytes(b"not a database " * 100)
        self.assertEqual(DatabaseManager(self.path).drive_readings("C:"), [])
        self.assertEqual(len(list(self.dir.glob("*.damaged-*"))), 1)


class WindowTests(TempCase):
    def open(self, drives, **options):
        database = DatabaseManager(self.dir / "test.db")
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=drives, **options)
        patcher.start()
        self.addCleanup(patcher.stop)
        window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"), database)
        window.withdraw()
        self.addCleanup(window.destroy)
        self.wait(window)
        return window

    def wait(self, window):
        deadline = time.time() + 10
        while window._busy and time.time() < deadline:
            window.update()
            time.sleep(0.01)
        self.assertFalse(window._busy)
        window.update()

    def test_cards_alert_selection_and_theme(self):
        window = self.open([drive("C:", 97, is_system=True), drive("D:"),
                            drive("F:", error="Not readable")])
        page = window.pages["Dashboard"]
        self.assertEqual(list(page.cards), ["C:", "D:", "F:"])
        self.assertEqual(page.selected, "C:")
        self.assertIn("C: is critically full", page._alert.cget("text"))
        page._toggle_advanced()
        for letter in page.cards:
            page.select(letter)
        window.change_theme("light")
        window.update()
        self.assertEqual(len(window.pages["Dashboard"].cards), 3)

    def test_removed_drive_disappears(self):
        window = self.open([drive("C:", is_system=True), drive("E:")])
        window.pages["Dashboard"].select("E:")
        with mock.patch("gui.app_window.detect_drives",
                        return_value=[drive("C:", is_system=True)]):
            window.refresh_drives()
            self.wait(window)
        self.assertEqual(window.pages["Dashboard"].selected, "C:")

    def test_failures_are_shown(self):
        window = self.open(None, side_effect=OSError("disk gone"))
        self.assertIn("disk gone", window.pages["Dashboard"]._alert.cget("text"))
        with mock.patch.object(DatabaseManager, "save_drive_readings",
                               side_effect=sqlite3.OperationalError("locked")), \
                mock.patch("gui.app_window.detect_drives", return_value=[drive()]):
            window.refresh_drives()
            self.wait(window)
        self.assertEqual(len(window.pages["Dashboard"].cards), 1)
        self.assertIn("locked", window.pages["Dashboard"]._alert.cget("text"))


class OfflineTests(unittest.TestCase):
    def test_no_network_modules_imported(self):
        banned = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "asyncio",
                  "socketserver", "xmlrpc", "webbrowser", "requests"}
        for file in PROJECT_ROOT.rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    self.assertNotIn(name.split(".")[0], banned, file)


if __name__ == "__main__":
    unittest.main()
