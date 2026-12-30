"""Assistant tests. Run from the project folder: python -B -m unittest"""
import os
import sqlite3
import time
import unittest
from unittest import mock

from core import classifier as c, file_manager as fm, interpreter as i, safety
from core import storage_scanner as s
from core.app_paths import AppPaths
from core.assistant import PAGE, Assistant
from core.cleanup_manager import CLEAN
from core.interpreter import GB, interpret
from core.settings import Settings
from database.database_manager import DatabaseManager
from gui import assistant_ui
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

MB, DAY = 1024 ** 2, 86400
ANN = "C:\\Users\\Ann"


class InterpreterTests(unittest.TestCase):
    def check(self, text, intent, previous=None, **expected):
        r = interpret(text, previous)
        self.assertEqual(r.intent, intent, text)
        for name, value in expected.items():
            self.assertEqual(getattr(r, name), value, f"{text}: {name}")
        return r

    def test_requested_commands(self):
        self.check("Why is my C drive getting full?", i.WHY_FULL, drive="C:")
        self.check("Find everything larger than 1 GB on C.", i.FILES, drive="C:", min_size=GB)
        self.check("Show me the largest folders.", i.FOLDERS, drive=None, folder=None)
        self.check("Find files that have not been used for six months.", i.FILES, days=180,
                   unused=True, recent=False)
        self.check("Find unnecessary temporary files.", i.CATEGORY,
                   categories=("Temporary files",), wants_delete=False)
        self.check("Move my project folder from C to D.", i.MOVE, drive="C:", target="D:",
                   folder="project")
        self.check("Find duplicate videos.", i.DUPLICATES, file_type="videos")
        self.check("Check whether my Downloads folder is taking too much space.", i.FOLDER,
                   folder="downloads")
        self.check("Show me what changed since the previous scan.", i.CHANGES)

    def test_other_wording(self):
        for text, intent, extra in [
            ("what is using space on d", i.WHY_FULL, {"drive": "D:"}),
            ("How much free space do I have?", i.STATUS, {}),
            ("rescan drive E", i.SCAN, {"drive": "E:"}),
            ("show largest foldres on e:", i.FOLDERS, {"drive": "E:"}),
            ("which folder is the biggest", i.FOLDERS, {"folder": None}),
            ("files under 50 mb", i.FILES, {"max_size": 50 * MB, "min_size": None}),
            ("videos over 1.5gb", i.FILES, {"min_size": int(1.5 * GB), "file_type": "videos"}),
            ("files not changed for a year", i.FILES, {"days": 365, "unused": True}),
            ("files older than 2 weeks", i.FILES, {"days": 14, "unused": True}),
            ("files created in the last 3 days", i.FILES, {"days": 3, "recent": True}),
            ("show files in a folder", i.FILES, {"unused": False, "drive": None}),
            ("is this a drive problem", i.UNKNOWN, {"drive": None}),
            ("delete junk", i.CATEGORY, {"wants_delete": True, "categories": i.REVIEWABLE}),
            ("what can I move to D?", i.MOVABLE, {}),
            ("organize my files by type", i.ORGANISE, {}),
            ("sort my downloads folder", i.ORGANISE, {"folder": "downloads"}),
            ("copy my work folder to d", i.COPY, {"folder": "work", "target": "D:"}),
            ("create a new folder", i.NEW_FOLDER, {}),
            ("rename a folder", i.RENAME, {}),
            ("thanks!", i.HELP, {}), ("Yes.", i.YES, {}), ("show more", i.MORE, {}),
            ("write me a poem", i.UNKNOWN, {}), ("", i.UNKNOWN, {}), ("???", i.UNKNOWN, {}),
        ]:
            self.check(text, intent, **extra)

    def test_paths(self):
        self.check('move "C:\\My Work\\site" to E', i.MOVE, drive="C:", target="E:",
                   folder="C:\\My Work\\site")
        self.check("move c:\\a b\\big project to drive d", i.MOVE, target="D:",
                   folder="c:\\a b\\big project")

    def test_follow_ups(self):
        first = interpret("find files larger than 1 GB on C")
        r = self.check("and on D?", i.FILES, first, drive="D:", min_size=GB)
        r = self.check("only videos", i.FILES, r, drive="D:", file_type="videos", min_size=GB)
        self.check("just 100 MB", i.FILES, r, min_size=100 * MB)
        self.check("why is C full", i.WHY_FULL, r, min_size=None, file_type=None)
        self.check("write me a poem", i.UNKNOWN, r)
        # A detail must never turn a new sentence into a repeat of a move request.
        self.check("what about D", i.STATUS, interpret("move my work folder to E"), drive="D:")

    def test_long_input_is_quick(self):
        start = time.perf_counter()
        for text in ("a " * 50000, "folder " * 10000, "C:\\" * 10000, '"' * 9999):
            interpret(text)
        self.assertLess(time.perf_counter() - start, 2)


class AssistantTests(TempCase):
    def setUp(self):
        super().setUp()
        self.db = DatabaseManager(self.dir / "t.db")
        self.drives = [drive("C:", 97, is_system=True), drive("D:", 40),
                       drive("E:", 10, total=GB, free=100 * MB),
                       drive("N:", error="Network drives are not checked.")]
        self.assistant = Assistant(self.db, lambda: self.drives)

    def ask(self, text):
        self.reply = self.assistant.answer(text)
        self.text = "\n".join([*self.reply.lines, *self.reply.after])
        self.paths = [item.path for item in self.reply.items]
        return self.text

    def scan(self, files, days_ago=0, **extra):
        """Save a scan with these files: path -> size in MB, or (size, age in days)."""
        now = time.time()
        folders, large, totals, size = {}, [], {}, 0
        for path, value in files.items():
            megabytes, age = value if isinstance(value, tuple) else (value, 1)
            amount, rule = megabytes * MB, c.classify_path(path, False)
            size += amount
            totals.setdefault(rule.category, [0, 0])[0] += amount
            large.append(s.Item(path, amount, now - age * DAY, rule, created=now - age * DAY))
            parent = os.path.dirname(path)
            while len(parent) > 3:
                folders[parent] = folders.get(parent, 0) + amount
                parent = os.path.dirname(parent)
        items = [s.Item(p, n, 0, c.OTHER, True) for p, n in folders.items()]
        self.db.save_scan(s.ScanResult(
            next(iter(files))[:3], False, finished_at=now - days_ago * DAY, size=size,
            files=len(files), large_files=large, categories=totals, children={"": items},
            drive_used=size + 500 * MB, drive_free=GB, **extra), 365)

    FILES = {
        ANN + "\\Downloads\\film.mp4": (2000, 400),
        ANN + "\\Downloads\\setup.exe": 150,
        ANN + "\\Videos\\copy.mp4": (2000, 3),
        ANN + "\\Project\\data.bin": 300,
        ANN + "\\AppData\\Local\\Temp\\x.dat": 700,
        ANN + "\\AppData\\Local\\Tool\\Project\\y.dat": 60,
        ANN + "\\AppData\\Local\\Chat\\chat.exe": (90, 900),
        "C:\\Program Files\\App\\app.dll": (900, 900),
        "C:\\pagefile.sys": 4000,
    }

    def test_no_scan_offers_one_then_answers(self):
        self.assertIn("no finished scan of C:\\", self.ask("why is my C drive getting full"))
        self.assertIn("free of", self.text)
        self.assertEqual(self.reply.offer_scan, "C:\\")
        self.ask("yes")
        self.assertEqual((self.reply.start_scan, self.reply.then_ask),
                         ("C:\\", "why is my C drive getting full"))
        self.ask("yes")
        self.assertIsNone(self.reply.start_scan)

    def test_only_a_direct_yes_starts_the_offered_scan(self):
        self.ask("largest folders")
        self.ask("how much free space")
        self.ask("yes")
        self.assertIsNone(self.reply.start_scan)

    def test_why_full(self):
        self.scan(self.FILES)
        text = self.ask("why is c full")
        self.assertIn("Windows system: 3.9 GB", text)
        self.assertIn("Not visible to the scan", text)
        self.assertEqual(self.paths[0], "C:\\pagefile.sys")
        self.assertIn("Based on the scan of C:\\", text)

    def test_large_files_and_filters(self):
        self.scan(self.FILES)
        self.ask("find everything larger than 1 GB on C")
        self.assertEqual(len(self.paths), 3)
        self.assertIn("largest folders over 1.0 GB", self.text)
        self.ask("largest folders over 1.0 GB")
        self.assertIn(ANN + "\\Downloads", self.paths)
        self.ask("find everything larger than 1 GB on C")
        self.ask("only videos")
        self.assertEqual(len(self.paths), 2)
        self.ask("files created in the last 5 days larger than 1 GB")
        self.assertEqual(set(self.paths), {ANN + "\\Videos\\copy.mp4", "C:\\pagefile.sys"})

    def test_unused_is_honest_and_leaves_out_programs(self):
        self.scan(self.FILES)
        text = self.ask("find files that have not been used for six months")
        self.assertEqual(self.paths, [ANN + "\\Downloads\\film.mp4"])
        self.assertIn("does not reliably record", text)

    def test_category(self):
        self.scan(self.FILES)
        text = self.ask("find unnecessary temporary files")
        self.assertIn("700.0 MB", text)
        self.assertEqual(self.paths, [ANN + "\\AppData\\Local\\Temp"])
        text = self.ask("delete temp files")
        self.assertEqual(self.reply.offer_task, (CLEAN, "", ""))

    def test_unnecessary_never_lists_personal_or_system(self):
        self.scan(self.FILES)
        self.ask("what can I delete")
        for path in self.paths:
            self.assertTrue("Downloads" in path or "Temp" in path, path)

    def test_folder(self):
        self.scan(self.FILES)
        text = self.ask("check whether my Downloads folder is taking too much space")
        self.assertIn(ANN + "\\Downloads uses 2.1 GB", text)
        self.assertIn("large part", text)
        self.assertEqual(self.paths[0], ANN + "\\Downloads\\film.mp4")
        self.assertIn("I found no folder", self.ask("how big is my nonsense folder on C"))

    def test_duplicates_are_only_possible(self):
        self.scan(self.FILES)
        text = self.ask("find duplicate videos")
        self.assertEqual(len(self.paths), 2)
        self.assertIn("does not prove", text)

    def test_changes(self):
        self.scan({ANN + "\\AppData\\Local\\Temp\\x.dat": 100}, days_ago=2)
        self.assertIn("only one scan", self.ask("what changed since the previous scan"))
        self.assertEqual(self.reply.offer_scan, "C:\\")
        self.scan(self.FILES)
        self.assertIn("Between", self.ask("what changed since the previous scan"))
        temp = next(x for x in self.reply.items if x.path.endswith("Temp"))
        self.assertIn("+600.0 MB", temp.note)

    def test_move_only_prepares_the_form(self):
        self.scan(self.FILES)
        project = ANN + "\\Project"
        with mock.patch("os.rename") as rename, mock.patch("os.unlink") as unlink, \
                mock.patch.object(safety, "resolve", lambda p: p), \
                mock.patch("os.path.lexists", return_value=True):
            text = self.ask(f'move "{project}" to D')
            self.assertIn("I suggest D:\\Project", text)
            self.assertEqual(self.reply.offer_task, (fm.MOVE, project, "D:\\"))
            self.assertIsNone(self.reply.start_task)
            self.ask("yes")
            self.assertEqual(self.reply.start_task, (fm.MOVE, project, "D:\\"))
            self.ask("yes")
            self.assertIsNone(self.reply.start_task)
            # Of the two folders called Project, the one inside AppData is not allowed.
            self.ask("move my project folder from C to D")
            self.assertEqual(self.reply.offer_task, (fm.MOVE, project, "D:\\"))
            self.assertIn("does not fit", self.ask("move my project folder from C to E"))
            self.assertIn("already on C:", self.ask(f'move "{project}" to C'))
            for path in ("C:\\Program Files\\App", ANN + "\\AppData\\Local\\Tool", ANN):
                self.assertIn("I cannot move", self.ask(f'move "{path}" to D'))
                self.assertIsNone(self.reply.offer_task)
            self.assertIn("Several folders match", self.ask("copy my project folder to D"))
            self.ask(f'copy "{project}" to D')
            self.assertEqual(self.reply.offer_task[0], fm.COPY)
        rename.assert_not_called()
        unlink.assert_not_called()

    def test_organise_offers_form(self):
        folder = self.dir / "pics"
        folder.mkdir()
        with mock.patch.object(safety, "OWN_FOLDER", "Q:\\app"):
            self.ask(f'organise "{folder}"')
        self.assertEqual(self.reply.offer_task, (fm.ORGANISE, str(folder), ""))
        self.ask("create a folder")
        self.assertEqual(self.reply.offer_task, (fm.NEW_FOLDER, "", ""))

    def test_drives(self):
        self.assertIn("cannot find a drive Z:", self.ask("scan z"))
        self.assertIn("cannot be scanned", self.ask("scan n"))
        self.assertIn("not checked", self.ask("largest files on n:"))
        self.assertIn("C: Critical", self.ask("drive status"))
        self.assertIsNone(self.reply.start_scan)

    def test_more(self):
        self.scan({f"C:\\d\\f{n}.bin": 20 + n for n in range(PAGE + 3)})
        self.ask("largest files")
        self.assertEqual(len(self.paths), PAGE)
        self.ask("more")
        self.assertEqual(len(self.paths), 3)
        self.assertIn("nothing more", self.ask("more"))

    def test_old_scan_is_flagged(self):
        self.scan(self.FILES, days_ago=3)
        self.assertIn("may have changed", self.ask("largest files"))

    def test_new_scan_keeps_windows_option(self):
        self.scan(self.FILES)
        with mock.patch.object(self.db, "scans", return_value=[
                mock.Mock(root="C:\\", include_windows=True)]):
            self.ask("scan c")
        self.assertTrue(self.reply.include_windows)

    def test_commands_are_never_executed(self):
        self.scan(self.FILES)
        with mock.patch("subprocess.Popen") as popen, mock.patch("os.system") as system:
            for text in ("format C:", "del /s /q C:\\*", "powershell rm -r C:\\",
                         'delete "C:\\Windows"', "; shutdown /s"):
                self.ask(text)
                self.assertIsNone(self.reply.start_scan)
        popen.assert_not_called()
        system.assert_not_called()


class AssistantPageTests(TempCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=[drive("C:", 97, is_system=True)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = DatabaseManager(self.dir / "t.db")
        self.window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"), self.db)
        self.window.withdraw()
        self.addCleanup(self.window.destroy)
        self.wait()

    @property
    def page(self):
        return self.window.pages["Assistant"]

    def wait(self):
        deadline = time.time() + 10
        while (self.window._busy or self.window.chat.active) and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.window.update()
        self.assertFalse(self.window.chat.active)

    def shown(self):
        return self.page.log.get("1.0", "end")

    def type(self, text):
        self.page.entry.insert(0, text)
        self.page.send()

    def test_offer_scan_and_answer(self):
        self.type("find files larger than 1 GB")
        self.wait()
        self.assertIn("Yes, scan C:\\ now", self.shown())
        item = s.Item("C:\\films\\a.mkv", 2 * GB, 5, c.PERSONAL)

        def fake(root, include, cancel, progress):
            time.sleep(0.2)
            return s.ScanResult("C:\\", include, finished_at=time.time(), size=2 * GB, files=1,
                                large_files=[item])
        with mock.patch.object(s, "scan", fake):
            self.type("yes")
            self.window.change_theme("light")   # rebuilds the page halfway
            self.wait()
        self.assertIn("Scan finished", self.shown())
        self.assertIn("C:\\films\\a.mkv", self.shown())
        self.assertEqual(self.shown().count("find files larger than 1 GB"), 1)

        tag = next(t for t in self.page.log.tag_names() if t.startswith("action")
                   and "a.mkv" in self.page.log.get(*self.page.log.tag_ranges(t)[:2]))
        self.assertTrue(self.page.log.tag_bind(tag, "<Button-1>", None))

    def test_failed_and_stopped_scans(self):
        for outcome, expected in [
                (mock.Mock(side_effect=s.ScanError("C: gone")), "C: gone"),
                (lambda *a: s.ScanResult("C:\\", False, complete=False), "stopped early")]:
            with mock.patch.object(s, "scan", outcome):
                self.type("scan c")
                self.wait()
            self.assertIn(expected, self.shown())

    def test_errors_are_explained(self):
        with mock.patch.object(DatabaseManager, "scans",
                               side_effect=sqlite3.OperationalError("locked")):
            self.type("largest files")
            self.wait()
        self.assertIn("could not read the information I need: locked", self.shown())

    def test_empty_input_ignored(self):
        self.type("   ")
        self.assertEqual(len(self.window.chat.entries), 1)
        self.assertIs(self.window.chat.entries[0], assistant_ui.WELCOME)


if __name__ == "__main__":
    unittest.main()
