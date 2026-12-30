"""Storage history tests. Run from the project folder: python -B -m unittest"""
import os
import sqlite3
import time
import unittest
from unittest import mock

from core import classifier as c, storage_history as h, storage_scanner as s
from core.app_paths import AppPaths
from core.settings import Settings
from database import database_manager
from database.database_manager import DatabaseManager
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

MB, GB, DAY = 1024 ** 2, 1024 ** 3, 86400
T0 = 1_700_000_000
LOCAL = "C:\\Users\\Ann\\AppData\\Local"


def saved(at=T0, size=0, folders=None, files=None, categories=None, **info):
    values = dict(id=at, root="C:\\", include_windows=False, finished_at=at,
                  size=size, files=1)
    return h.SavedScan(h.ScanInfo(**{**values, **info}), categories or {},
                       folders or {}, files or {})


def chain(path, size):
    """The folder and every folder above it, all of one size."""
    found = {}
    while len(path) > 3:
        found[path] = size
        path = os.path.dirname(path)
    return found


class CompareTests(unittest.TestCase):
    def changes(self, old, new):
        return {f.path: f.change for f in h.folder_changes(old, new)}

    def test_growth_reported_once_at_deepest_folder(self):
        cache = LOCAL + "\\Tool\\Cache"
        old = saved(size=GB, folders=chain(cache, GB))
        new = saved(size=3 * GB, folders=chain(cache, 3 * GB))
        self.assertEqual(self.changes(old, new), {cache: 2 * GB})

    def test_changes_add_up(self):
        old = saved(size=500 * MB, folders={"C:\\a": 400 * MB, "C:\\a\\x": 100 * MB,
                                            "C:\\a\\y": 200 * MB})
        new = saved(size=900 * MB, folders={"C:\\a": 750 * MB, "C:\\a\\x": 400 * MB,
                                            "C:\\a\\y": 100 * MB})
        found = self.changes(old, new)
        self.assertEqual(found, {"C:\\a\\x": 300 * MB, "C:\\a\\y": -100 * MB,
                                 "C:\\a": 150 * MB, "C:\\": 50 * MB})
        self.assertEqual(sum(found.values()), 400 * MB)

    def test_rename_inside_folder(self):
        old = saved(size=GB, folders={"C:\\a": GB, "C:\\a\\old": GB})
        new = saved(size=GB, folders={"C:\\a": GB, "C:\\a\\new": GB})
        self.assertEqual(self.changes(old, new), {"C:\\a\\old": -GB, "C:\\a\\new": GB})

    def test_cache_is_reported_whole(self):
        cache = LOCAL + "\\npm-cache"
        inside = {cache + f"\\{n}": 100 * MB for n in range(10)}
        new = saved(size=GB, folders={**chain(cache, 1000 * MB), **inside})
        self.assertEqual(self.changes(saved(size=24 * MB), new), {cache: 1000 * MB})

    def test_small_changes_ignored(self):
        self.assertEqual(self.changes(saved(size=GB), saved(size=GB + 5 * MB)), {})

    def test_file_statuses(self):
        f = h.SavedFile
        old = saved(files={"C:\\grow": f(20 * MB, 0, 0), "C:\\same": f(20 * MB, 0, 0),
                           "C:\\shrink": f(50 * MB, 0, 0), "C:\\gone": f(30 * MB, 0, 0)})
        new = saved(T0 + DAY, files={
            "C:\\grow": f(90 * MB, 0, 0), "C:\\same": f(20 * MB, 0, 0),
            "C:\\shrink": f(20 * MB, 0, 0), "C:\\new": f(40 * MB, 0, T0 + 5),
            "C:\\moved": f(40 * MB, 0, T0 - 5)})
        found = {x.path[3:]: (x.status, x.change // MB)
                 for x in h.investigate(new, old).files}
        self.assertEqual(found, {
            "grow": (h.GREW, 70), "shrink": (h.SHRANK, -30), "new": (h.CREATED, 40),
            "moved": (h.APPEARED, 40), "gone": (h.GONE, -30)})

    def test_without_baseline_only_recent_files(self):
        found = h.investigate(saved(files={
            "C:\\new": h.SavedFile(GB, 0, T0 - DAY),
            "C:\\old": h.SavedFile(GB, 0, T0 - 30 * DAY)}))
        self.assertEqual([f.path for f in found.files], ["C:\\new"])
        self.assertEqual(found.folders, [])
        text = str(h.report(found))
        self.assertIn("only one scan", text)
        self.assertIn("growth cannot be measured", text)

    def test_different_scopes_are_refused(self):
        for other in (saved(root="D:\\"), saved(include_windows=True)):
            with self.assertRaises(ValueError):
                h.investigate(saved(), other)

    def test_no_growth_gives_short_report(self):
        sections = h.report(h.investigate(saved(T0 + DAY, size=GB), saved(size=GB)))
        self.assertEqual([title for title, _ in sections], ["Measured", "Conclusion"])

    def test_possible_app(self):
        for path, expected in {
            LOCAL + "\\Google\\Chrome\\User Data": "Google Chrome",
            LOCAL + "\\BraveSoftware\\Brave-Browser\\x": "Brave-Browser",
            LOCAL + "\\Packages\\Spotify_abc123\\x": "Spotify",
            LOCAL + "\\npm-cache\\_cacache": "npm",
            LOCAL + "\\Discord": "Discord",
            LOCAL + "\\Temp\\xyz": "", LOCAL: "", LOCAL + "\\Google": "",
            "C:\\Users\\Ann\\AppData\\Roaming\\Code\\Cache": "Visual Studio Code",
            "D:\\code\\thing": "", "C:\\Users\\Ann\\Videos": "", "C:\\": "",
            "C:\\Program Files\\VLC\\x": "VLC",
        }.items():
            self.assertEqual(h.possible_app(path), expected, path)

    def test_report_separates_measured_from_possible(self):
        cache = LOCAL + "\\Google\\Chrome\\User Data\\Default\\Cache"
        old = saved(size=GB, folders=chain(cache, GB), drive_free=11 * GB,
                    drive_used=100 * GB, categories={"Browser cache": GB})
        new = saved(T0 + DAY, size=6 * GB, folders=chain(cache, 6 * GB), drive_free=2 * GB,
                    drive_used=109 * GB, categories={"Browser cache": 6 * GB})
        measured, possible, check = (
            "\n".join(lines) for _, lines in h.report(h.investigate(new, old)))
        self.assertIn("from 11.0 GB to 2.0 GB (−9.0 GB)", measured)
        self.assertIn("further +4.0 GB happened where the scan cannot see", measured)
        self.assertIn("+5.0 GB   " + cache, measured)
        self.assertNotIn("Google Chrome", measured.replace(cache, ""))
        self.assertIn("5.0 GB   Google Chrome", possible)
        self.assertIn("cannot say which program", possible)
        self.assertIn("Browser cache (5.0 GB, low risk)", check)


class HistoryDatabaseTests(TempCase):
    def result(self, at, **extra):
        item = s.Item("D:\\a.iso", 50 * MB, 5, c.INSTALLERS, created=7)
        return s.ScanResult("D:\\", finished_at=at, size=50 * MB, files=1,
                            large_files=[item], categories={"Other": [5, 1]},
                            **{"include_windows": False, **extra})

    def test_round_trip(self):
        db = DatabaseManager(self.dir / "t.db")
        db.save_scan(self.result(T0, drive_used=9, drive_free=8, children={
            "D:\\": [s.Item("D:\\x", 11 * MB, 5, c.OTHER, True)]}), 365)
        info = db.scans()[0]
        self.assertEqual((info.drive_used, info.drive_free, info.include_windows),
                         (9, 8, False))
        scan = db.load_scan(info)
        self.assertEqual(scan.large_files, {"D:\\a.iso": h.SavedFile(50 * MB, 5, 7)})
        self.assertEqual(scan.folders, {"D:\\x": 11 * MB})
        self.assertEqual(scan.categories, {"Other": 5})

    def test_frequent_scans_do_not_push_out_older_days(self):
        db = DatabaseManager(self.dir / "t.db")
        for day in range(3):
            db.save_scan(self.result(T0 + day * DAY), 365)
        db.save_scan(self.result(T0 + DAY, include_windows=True), 365)
        for n in range(20):
            db.save_scan(self.result(T0 + 10 * DAY + n), 365)
        kept = [i.finished_at for i in db.scans() if not i.include_windows]
        self.assertEqual(kept, [T0 + 10 * DAY + n for n in (19, 18, 17, 16, 15)]
                         + [T0 + 2 * DAY, T0 + DAY, T0])
        self.assertEqual(sum(i.include_windows for i in db.scans()), 1)

    def test_phase2_database_is_upgraded(self):
        path = self.dir / "t.db"
        with mock.patch.object(database_manager, "MIGRATIONS",
                               database_manager.MIGRATIONS[:2]):
            DatabaseManager(path)
        connection = sqlite3.connect(path)
        with connection:
            connection.execute("INSERT INTO scans VALUES (1, 'D:\\', 0, ?, 5, 1)", (T0,))
            connection.execute("INSERT INTO scan_items VALUES (1, 'file', 'D:\\a', 5, 3)")
        connection.close()
        db = DatabaseManager(path)
        db.save_scan(self.result(T0 + DAY, drive_used=9, drive_free=8), 365)
        new, old = (db.load_scan(i) for i in db.scans())
        self.assertIsNone(old.info.drive_free)
        self.assertEqual(old.large_files["D:\\a"].created, 0)
        h.report(h.investigate(new, old))

    def test_real_scans_detect_a_new_file(self):
        target = self.dir / "watched"
        target.mkdir()
        db = DatabaseManager(self.dir / "t.db")
        first = s.scan(target)
        first.finished_at -= 5
        db.save_scan(first, 365)
        (target / "sub").mkdir()
        (target / "sub" / "new.bin").write_bytes(b"x" * 25 * MB)
        db.save_scan(s.scan(target), 365)
        new, old = (db.load_scan(i) for i in db.scans())
        found = h.investigate(new, old)
        self.assertEqual([(f.path, f.change) for f in found.folders],
                         [(str(target / "sub"), 25 * MB)])
        self.assertEqual([f.status for f in found.files], [h.CREATED])


class InvestigationPageTests(TempCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=[drive("C:", is_system=True)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = DatabaseManager(self.dir / "t.db")
        self.window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"), self.db)
        self.window.withdraw()
        self.addCleanup(self.window.destroy)
        deadline = time.time() + 10
        while self.window._busy and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.page = self.window.pages["Storage Investigation"]

    def save(self, at, size, include=False):
        item = s.Item("C:\\big.iso", size, at, c.INSTALLERS, created=T0 - 50 * DAY)
        self.db.save_scan(s.ScanResult(
            "C:\\", include, finished_at=at, size=size, files=1, large_files=[item],
            categories={"Installers": [size, 1]}), 3650)

    def rows(self, tab):
        return len(tab.table.view.get_children())

    def test_no_scans_then_one_then_two(self):
        self.page.reload()
        self.assertIn("No finished scans yet", self.page.status.cget("text"))
        self.save(T0, 100 * MB)
        self.page.reload()
        self.assertIn("only one scan", self.page.report.get("1.0", "end"))
        self.save(T0 + DAY, 300 * MB)
        self.page.reload()
        self.assertIn("+200.0 MB", self.page.report.get("1.0", "end"))
        self.assertEqual((self.rows(self.page.folders), self.rows(self.page.files),
                          self.rows(self.page.categories), self.rows(self.page.free)),
                         (1, 1, 1, 1))
        view = self.page.files.table.view
        view.selection_set(view.get_children()[0])
        self.page.files.report_selection()
        self.assertIn("Larger than in the earlier scan", self.page.details.cget("text"))
        for tab in (self.page.folders, self.page.files, self.page.categories,
                    self.page.free):
            for title in tab._keys:
                tab.sort(title)

    def test_choosing_baseline_and_scope_note(self):
        for day, size in enumerate((100, 200, 400)):
            self.save(T0 + day * DAY, size * MB)
        self.page.reload()
        labels = self.page.baseline_box.cget("values")
        self.assertEqual(len(labels), 3)
        self.page.baseline_box.set(labels[1])
        self.page._show()
        self.assertIn("+300.0 MB", self.page.report.get("1.0", "end"))
        self.page.reload()  # returning to the page keeps the choice
        self.assertEqual(self.page.baseline_box.get(), labels[1])
        self.save(T0 + 5 * DAY, 500 * MB, include=True)
        self.page.reload()
        self.assertIn("not compared", self.page.status.cget("text"))

    def test_database_error_is_shown(self):
        with mock.patch.object(DatabaseManager, "scans",
                               side_effect=sqlite3.OperationalError("locked")):
            self.page.reload()
        self.assertIn("locked", self.page.status.cget("text"))

    def test_scan_now(self):
        with mock.patch.object(self.window, "scan_place") as scan:
            self.page.scan_button.invoke()
        scan.assert_called_once_with(self.window.system_root(), False)


if __name__ == "__main__":
    unittest.main()
