"""Scanner tests. Run from the project folder: python -B -m unittest"""
import _winapi
import os
import sqlite3
import threading
import time
import unittest
from unittest import mock

from core import classifier as c, storage_scanner as s
from core.app_paths import AppPaths
from core.settings import Settings
from database import database_manager
from database.database_manager import DatabaseManager
from gui import scanner as ui
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

MB = s.MB


def classify(path):
    """Category of a file path given below the drive root."""
    *folders, name = path.split("\\")
    folders = tuple(f.lower() for f in folders)
    rule = c.OTHER
    for depth in range(1, len(folders) + 1):
        rule = c.classify_folder(folders[:depth], rule)
    return c.classify_file(name, rule)


class ClassifierTests(unittest.TestCase):
    def test_categories(self):
        local = "Users\\Ann\\AppData\\Local\\"
        for path, expected in {
            "pagefile.sys": c.SYSTEM,
            "Windows\\System32\\big.log": c.SYSTEM,
            "Windows\\Temp\\x": c.TEMP,
            "Windows\\SoftwareDistribution\\Download\\a\\b": c.UPDATES,
            "Windows.old\\Users\\a.docx": c.OLD_WINDOWS,
            "$Recycle.Bin\\S-1\\$R1.mp4": c.RECYCLE_BIN,
            "Program Files\\App\\cache\\setup.msi": c.INSTALLED,
            "ProgramData\\Package Cache\\x.msi": c.INSTALLER_CACHE,
            "MSOCache\\All Users\\office.msi": c.INSTALLER_CACHE,
            local + "Temp\\a.docx": c.TEMP,
            local + "Google\\Chrome\\User Data\\Default\\Cache\\f": c.BROWSER_CACHE,
            local + "Google\\Chrome\\User Data\\Default\\History": c.APP_DATA,
            local + "Tool\\Cache\\f": c.APP_CACHE,
            local + "Docker\\wsl\\data.vhdx": c.VIRTUAL,
            local + "Tool\\photo.jpg": c.APP_DATA,
            "Users\\Ann\\NTUSER.DAT": c.SYSTEM,
            "Users\\Ann\\Documents\\thesis.docx": c.PERSONAL,
            "Users\\Ann\\Documents\\copy.bak": c.BACKUPS,
            "Users\\Ann\\Downloads\\setup.exe": c.INSTALLERS,
            "Users\\Ann\\Downloads\\film.mp4": c.DOWNLOADS,
            "work\\site\\node_modules\\a\\b.js": c.DEVELOPMENT,
            "work\\site\\cache\\f": c.OTHER,     # unknown, so not called disposable
            "work\\site\\temp\\f": c.OTHER,
            "work\\main.py": c.OTHER,
            "films\\a.mkv": c.PERSONAL,
            "noextension": c.OTHER,
        }.items():
            self.assertIs(classify(path), expected, path)

    def test_only_reviewable_categories_are_suggested(self):
        for rule in (c.OTHER, c.SYSTEM, c.INSTALLED, c.INSTALLER_CACHE, c.APP_DATA,
                     c.PERSONAL, c.DATABASE):
            self.assertFalse(rule.review, rule.category)

    def test_windows_folder_limits(self):
        for path, expected in {
            "windows": "partial", "windows\\temp": "full", "windows\\temp\\x": "full",
            "windows\\softwaredistribution": "partial",
            "windows\\softwaredistribution\\datastore": "skip",
            "windows\\system32": "skip", "windows\\winsxs\\temp": "skip",
        }.items():
            self.assertEqual(c.windows_access(tuple(path.split("\\"))), expected, path)


class ScanTests(TempCase):
    def make(self, path, size):
        target = self.dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * size)
        return target

    def test_totals_lists_and_tree(self):
        self.make("a/big.bin", 12 * MB)
        self.make("a/deep/er/old.bak", 2 * MB)
        self.make("small.txt", 10)
        r = s.scan(self.dir)
        self.assertTrue(r.complete)
        self.assertEqual((r.size, r.files, r.folders), (14 * MB + 10, 3, 4))
        self.assertEqual(sum(size for size, _ in r.categories.values()), r.size)
        self.assertEqual([i.name for i in r.large_files], ["big.bin"])
        self.assertEqual([i.name for i in r.findings], ["old.bak"])
        top = r.children[r.root]
        self.assertEqual([(i.name, i.size, i.files) for i in top], [("a", 14 * MB, 2)])
        self.assertEqual([i.name for i in r.children[top[0].path]], ["deep"])
        self.assertIsNone(r.drive_used)

    def test_future_date_does_not_hide_folder_date(self):
        os.utime(self.make("a/good.bin", 2 * MB), (1e9, 1e9))
        os.utime(self.make("a/bad.bin", 10), (9e9, 9e9))
        r = s.scan(self.dir)
        self.assertEqual(r.children[r.root][0].modified, 1e9)

    def test_category_folder_listed_once(self):
        self.make("node_modules/a/node_modules/x.js", 2 * MB)
        self.assertEqual([i.name for i in s.scan(self.dir).findings], ["node_modules"])

    def test_junction_loop_is_not_followed(self):
        self.make("data/f.bin", 100)
        _winapi.CreateJunction(str(self.dir), str(self.dir / "data" / "loop"))
        self.addCleanup(os.rmdir, self.dir / "data" / "loop")
        r = s.scan(self.dir)
        self.assertEqual((r.size, r.files), (100, 1))
        self.assertIn("not followed", r.skipped[0][1])

    def test_hard_link_counted_once(self):
        os.link(self.make("one.bin", 2 * MB), self.dir / "two.bin")
        self.assertEqual(s.scan(self.dir).size, 2 * MB)

    def test_sparse_file_uses_real_size(self):
        self.make("sparse.bin", 0)
        os.system(f'fsutil sparse setflag "{self.dir / "sparse.bin"}" >nul')
        with open(self.dir / "sparse.bin", "r+b") as f:
            f.seek(50 * MB)     # leaves a hole; truncate() would write real zeros
            f.write(b"x")
        self.assertLess(s.scan(self.dir).size, MB)

    def test_very_long_path(self):
        folder = "\\\\?\\" + str(self.dir / "long")
        for _ in range(8):
            folder += "\\" + "n" * 60
        os.makedirs(folder)
        with open(folder + "\\f.bin", "wb") as f:
            f.write(b"x" * 500)
        self.addCleanup(s.shutil.rmtree, "\\\\?\\" + str(self.dir / "long"))
        self.assertEqual(s.scan(self.dir).size, 500)

    def test_denied_folder_is_reported(self):
        self.make("ok/f", 10)
        self.make("secret/f", 10)
        real = os.scandir

        def scandir(path):
            if path.endswith("secret"):
                raise PermissionError(13, "Access is denied")
            return real(path)
        with mock.patch.object(s.os, "scandir", scandir):
            r = s.scan(self.dir)
        self.assertEqual(r.size, 10)
        self.assertEqual([reason for _, reason in r.skipped], ["Access denied"])

    def test_impossible_roots(self):
        for root in (self.dir / "missing", "\\\\server\\share", self.make("file", 1)):
            with self.assertRaises(s.ScanError):
                s.scan(root)
        with mock.patch.object(s, "drive_type", return_value=s.DRIVE_REMOTE), \
                self.assertRaises(s.ScanError):
            s.scan(self.dir)

    def test_disconnect_is_an_error(self):
        with mock.patch.object(s.os.path, "isdir", return_value=False), \
                self.assertRaises(s.ScanError):
            s.scan(self.dir)

    def test_scan_changes_nothing(self):
        self.make("a/f.bin", 2 * MB)
        before = [(p, p.stat()) for p in sorted(self.dir.rglob("*"))]
        s.scan(self.dir)
        self.assertEqual(before, [(p, p.stat()) for p in sorted(self.dir.rglob("*"))])

    def run_job(self, cancel=False, save=None):
        saved = []
        job = s.ScanJob(str(self.dir), False, save or saved.append)
        if cancel:
            job.cancel()
        job.start()
        job._thread.join(10)
        self.assertFalse(job.running)
        return job, saved

    def test_job_saves_only_complete_scans(self):
        job, saved = self.run_job()
        self.assertEqual(saved, [job.result])
        job, saved = self.run_job(cancel=True)
        self.assertFalse(job.result.complete)
        self.assertEqual(saved, [])

    def test_job_reports_save_failure(self):
        job, _ = self.run_job(save=mock.Mock(side_effect=sqlite3.OperationalError("full")))
        self.assertIsNotNone(job.result)
        self.assertIn("full", job.error)


def result(finished_at=1_000_000, **extra):
    big = s.Item("D:\\x\\big.iso", 50 * MB, 900_000, c.INSTALLERS)
    folder = s.Item("D:\\x", 51 * MB, 900_000, c.OTHER, True, 2)
    tiny = s.Item("D:\\x\\sub", 2 * MB, 0, c.OTHER, True, 1)
    values = dict(size=51 * MB, files=2, categories={"Other": [MB, 1]},
                  large_files=[big], findings=[big],
                  children={"D:\\": [folder], "D:\\x": [tiny]}, drive_used=80 * MB)
    return s.ScanResult("D:\\", False, finished_at=finished_at, **{**values, **extra})


class ScanDatabaseTests(TempCase):
    def rows(self, sql):
        connection = sqlite3.connect(self.dir / "t.db")
        try:
            return connection.execute(sql).fetchall()
        finally:
            connection.close()

    def test_save_and_limits(self):
        db = DatabaseManager(self.dir / "t.db")
        db.save_scan(result(), 30)
        self.assertEqual(
            self.rows("SELECT kind, name FROM scan_items ORDER BY kind"),
            [("category", "Other"), ("file", "D:\\x\\big.iso"), ("folder", "D:\\x")])
        for n in range(12):
            db.save_scan(result(1_000_001 + n), 30)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scans"), [(5,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scan_items"), [(15,)])
        db.save_scan(result(1_000_000 + 40 * 86400), 30)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scans"), [(1,)])

    def test_phase1_database_is_upgraded(self):
        with mock.patch.object(database_manager, "MIGRATIONS",
                               database_manager.MIGRATIONS[:1]):
            DatabaseManager(self.dir / "t.db").save_drive_readings([drive()], 30)
        db = DatabaseManager(self.dir / "t.db")
        self.assertEqual(len(db.drive_readings("C:")), 1)
        db.save_scan(result(), 30)


class ScannerPageTests(TempCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=[drive("C:", is_system=True), drive("D:")])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"),
                                DatabaseManager(self.dir / "t.db"))
        self.window.withdraw()
        self.addCleanup(self.window.destroy)
        self.wait(lambda: not self.window._busy)

    def wait(self, condition):
        deadline = time.time() + 10
        while not condition() and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.assertTrue(condition())

    @property
    def page(self):
        return self.window.pages["Storage Scanner"]

    def finished_job(self, **extra):
        job = s.ScanJob("D:\\", False, None)
        job.result = result(**extra)
        self.window.scan_job = job
        self.page._show_job()

    def test_scan_from_dashboard_survives_theme_change(self):
        release = threading.Event()

        def fake(root, include, cancel, progress):
            release.wait(10)
            return result()
        with mock.patch.object(s, "scan", fake):
            self.window.pages["Dashboard"].select("D:")
            self.window.scan_place("D:\\")
            self.assertEqual(self.page.scan_button.cget("text"), "Stop")
            self.window.change_theme("light")
            self.assertEqual(self.page.scan_button.cget("text"), "Stop")
            release.set()
            self.wait(lambda: self.page.scan_button.cget("text") == "Scan")
        self.assertIn("51.0 MB", self.page.status.cget("text"))
        self.assertIn("29.0 MB is in use but not listed", self.page.status.cget("text"))
        self.assertEqual(len(self.page.large.table.view.get_children()), 1)

    def test_filter_sort_select_and_expand(self):
        items = [s.Item("D:\\b.iso", 200 * MB, 5, c.INSTALLERS),
                 s.Item("D:\\a.bak", 20 * MB, time.time(), c.BACKUPS)]
        self.finished_job(large_files=items)
        large, view = self.page.large, self.page.large.table.view
        names = lambda: [view.set(r, "Name") for r in view.get_children()]
        self.assertEqual(names(), ["b.iso", "a.bak"])
        large._sort("name")
        self.assertEqual(names(), ["a.bak", "b.iso"])
        large.min_size.set("100 MB or more")
        large.refresh()
        self.assertEqual(names(), ["b.iso"])
        view.selection_set(view.get_children()[0])
        large.report_selection()
        self.assertIn("D:\\b.iso", self.page.details.cget("text"))
        self.assertIn("Not modified for about", self.page.details.cget("text"))

        tree = self.page.tree.table.view
        row = tree.get_children()[0]
        tree.focus(row)
        self.page.tree._open(None)
        self.assertEqual([tree.item(r, "text") for r in tree.get_children(row)], ["sub"])

    def test_long_names_and_all_columns_fit(self):
        self.finished_job(findings=[s.Item(
            "C:\\Users\\Ann\\App\\Profile 1\\Cache", 5 * MB, 5, c.APP_CACHE, True, 9)])
        self.window.deiconify()
        self.window.geometry("{}x{}".format(*self.window.minsize()))
        self.window.show_page("Storage Scanner")
        for tab in (self.page.review, self.page.tree):
            self.page.tabs.select(tab)
            view = tab.table.view
            for _ in range(5):
                self.window.update()
            columns = ("#0", *view["columns"]) if tab is self.page.tree else view["columns"]
            self.assertLessEqual(sum(view.column(name, "width") for name in columns),
                                 view.winfo_width())
        view = self.page.review.table.view
        self.assertEqual(view.set(view.get_children()[0], "Name"), "App\\Profile 1\\Cache")

    def test_stopped_and_failed_scans_are_labelled(self):
        self.finished_job(complete=False)
        self.assertIn("incomplete", self.page.status.cget("text"))
        job = s.ScanJob("Z:\\", False, None)
        job.error = "Z:\\ cannot be read"
        self.window.scan_job = job
        self.page._show_job()
        self.assertIn("cannot be read", self.page.status.cget("text"))

    def test_show_in_explorer(self):
        with mock.patch.object(ui.subprocess, "Popen") as popen, \
                mock.patch.object(ui.messagebox, "showinfo") as info:
            ui.show_in_explorer(str(self.dir / "gone"))
            popen.assert_not_called()
            info.assert_called_once()
            ui.show_in_explorer(str(self.dir))
        self.assertTrue(popen.call_args[0][0].endswith(f'/select,"{self.dir}"'))


if __name__ == "__main__":
    unittest.main()
