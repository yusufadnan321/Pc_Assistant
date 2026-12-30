"""Security, integration and packaging tests. Only dummy files below tests\\ are changed."""
import _winapi
import ast
import json
import os
import shutil
import subprocess
import sys
import time
import tkinter as tk
import unittest
import zipfile
from unittest import mock

from core import VERSION, duplicates as dup, file_manager as fm
from core.app_paths import PROJECT_ROOT, AppPaths
from core.safety import Refused
from core.settings import Settings
from core.storage_scanner import ScanJob
from gui import file_manager_ui
from gui.app_window import AppWindow
from tests.test_phase1 import drive
from tests.test_phase5 import FileCase
from tests.test_phase6 import CleanCase
from tools import make_package


class SwappedFolderTests(FileCase):
    """A folder is replaced by a link between the check and the action."""

    def link(self, place, target):
        if place.exists():
            shutil.rmtree(place)
        _winapi.CreateJunction(str(target), str(place))
        self.addCleanup(lambda: os.path.lexists(place) and os.rmdir(place))

    def test_the_only_copy_survives(self):
        self.no_shortcuts()
        self.other_drive()
        source = self.make("from/data/v.txt")
        plan = self.fm.plan_transfer(self.task, fm.MOVE, str(source), str(self.b))
        outcome = self.fm.execute(self.task, plan)
        self.assertTrue(outcome.can_remove_original)
        self.link(self.a / "data", self.b)      # both paths now lead to the copy
        with self.assertRaises(Refused):
            self.fm.remove_original(self.task, outcome)
        self.assertTrue((self.b / "v.txt").exists())

    def test_move_and_rename_of_a_redirected_item(self):
        self.no_shortcuts()
        source, victim = self.make("from/data/v.txt"), self.make("private/v.txt")
        shutil.copystat(source, victim)
        plans = [self.fm.plan_transfer(self.task, fm.MOVE, str(source), str(self.b)),
                 self.fm.plan_rename(self.task, str(source), "w.txt")]
        self.link(self.a / "data", self.dir / "private")
        for plan in plans:
            with self.assertRaises(Refused):
                self.fm.execute(self.task, plan)
        self.assertTrue(victim.exists())

    def test_damaged_sorting_record(self):
        self.no_shortcuts()
        victim = self.make("private/secret.txt")
        inside = self.make("from/Documents/a.txt")
        for steps, created in (
                ([(str(self.a / "secret.txt"), str(victim))], []),
                ([(str(victim.parent / "a.txt"), str(inside))], []),
                ([(str(self.a / "x" / ".." / "a.txt"), str(inside))], []),
                ([(str(self.a / "a.txt"), str(inside))], [str(victim.parent)])):
            op = self.db.begin_operation(fm.ORGANISE, str(self.a), str(self.a), 1, 1, fm.DONE)
            self.db.update_operation(op, fm.DONE, "", {"steps": steps, "created": created})
            with self.assertRaisesRegex(Refused, "damaged"):
                self.fm.plan_undo(self.task, self.db.operation(op))

    def test_sorting_folder_replaced_before_undo(self):
        self.no_shortcuts()
        self.make("from/a.pdf")
        self.fm.execute(self.task, self.fm.plan_organise(self.task, str(self.a)))
        victim = self.make("private/a.pdf")
        self.link(self.a / "Documents", self.dir / "private")
        with self.assertRaises(Refused):
            self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(victim.exists())


class SwappedCacheTests(CleanCase):
    def test_cache_subfolder_replaced_by_link(self):
        self.make("Roaming/Code/Cache/sub/x")
        self.make("Roaming/Code/Cache/y")
        self.make("precious/x")
        victim = self.dir / "precious" / "x"
        item = self.find()["Visual Studio Code: cache"]
        place = self.roaming / "Code" / "Cache" / "sub"
        shutil.rmtree(place)
        _winapi.CreateJunction(str(victim.parent), str(place))
        self.addCleanup(lambda: os.path.lexists(place) and os.rmdir(place))
        result = self.cm.clean(self.task, [item])
        self.assertFalse(result.ok)
        self.assertTrue(victim.exists())
        self.assertTrue(os.path.lexists(place))
        self.assertFalse((place.parent / "y").exists())

    def test_duplicate_that_became_the_kept_file(self):
        data = os.urandom(5000)
        self.make("Downloads/a/x.pdf", data=data)
        self.make("Downloads/b/x.pdf", data=data)
        group, = dup.find(self.task, [str(self.downloads)], 1, set(dup.TYPES))
        keep, extra = group.copies
        place = os.path.dirname(extra.path)
        shutil.rmtree(place)
        _winapi.CreateJunction(os.path.dirname(keep.path), place)
        self.addCleanup(lambda: os.path.lexists(place) and os.rmdir(place))
        dup.recycle(self.task, self.db, [(group, [extra])])
        self.assertEqual(self.binned, [])
        self.assertTrue(os.path.exists(keep.path))


class HostileInputTests(FileCase):
    def test_every_spelling_of_a_protected_path(self):
        home = os.environ["USERPROFILE"]
        system = os.environ["SystemRoot"]
        root = system[:3]
        for path in (
                "", " ", "NUL", "CON", root + "NUL", root[:2], root, system[:2] + "Windows",
                system + ".", system + " ", system.swapcase(), system.replace("\\", "/"),
                f'"{system}"', system + "\\System32\\..", system + "\\..\\Windows",
                system + "::$INDEX_ALLOCATION", "\\\\?\\" + system, "\\\\.\\" + system,
                "\\\\localhost\\c$\\Windows", system + "\0x", root + "PROGRA~1", root + "*",
                root + "Users", root + "Users\\..\\Users", root + "ProgramData",
                root + "Documents and Settings", root + "pagefile.sys", root + "PAGEFILE.SYS",
                root + "$Recycle.Bin", root + "System Volume Information", home,
                home + "\\AppData", home + "\\Documents\\..", home + "\\NTUSER.DAT"):
            for plan in (lambda p: self.fm.plan_transfer(self.task, fm.MOVE, p, str(self.b)),
                         lambda p: self.fm.plan_rename(self.task, p, "x"),
                         lambda p: self.fm.plan_organise(self.task, p)):
                with self.assertRaises(Refused, msg=repr(path)):
                    plan(path)
        self.assertEqual(self.db.operations(), [])

    def test_odd_names(self):
        self.no_shortcuts()
        for name in ("brace{ $x [exit] }.pdf", "%PATH%.pdf", "a'b;--.pdf", "é😀.pdf", "-rf.pdf"):
            path = self.make(f"from/{name}")
            plan = self.fm.plan_transfer(self.task, fm.MOVE, str(path), str(self.b))
            self.assertTrue(self.fm.execute(self.task, plan).ok)
            self.assertEqual(self.db.operations()[0].source, str(path))
            self.assertTrue((self.b / name).exists())

    def test_damaged_names_do_not_stop_a_scan(self):
        for name in ("a\ud800.bin", "a\ud801.bin"):
            with open(self.a / name, "wb") as file:
                file.truncate(11 * 1024 ** 2)
        job = ScanJob(str(self.a), False, lambda result: self.db.save_scan(result, 365))
        job.start()
        job._thread.join(20)
        self.assertEqual(job.error, "")
        info, = self.db.scans()
        self.assertEqual((info.files, len(self.db.load_scan(info).large_files)), (2, 1))
        with self.assertRaisesRegex(Refused, "damaged characters"):
            self.fm.plan_rename(self.task, str(self.a / "a\ud800.bin"), "b.bin")


class SourceRulesTests(unittest.TestCase):
    """The dangerous calls stay few and where they have been reviewed."""

    CHANGING = {"remove", "unlink", "rmdir", "rmtree", "rename", "replace", "removedirs",
                "SHFileOperationW", "SHEmptyRecycleBinW"}
    ALLOWED = {"core/file_manager.py", "core/cleanup_manager.py", "core/winfile.py",
               "core/settings.py", "database/database_manager.py"}

    def test_calls(self):
        for file in make_package.contents():
            name = file.relative_to(PROJECT_ROOT).as_posix()
            if name.startswith(("tests/", "tools/")) or file.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                called = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                where = f"{name}:{node.lineno} {called}"
                self.assertNotIn(called, {"eval", "exec", "system", "startfile", "__import__",
                                          "loads" if name != "core/settings.py" and
                                          "database" not in name else "", "rmtree"}, where)
                self.assertFalse(any(k.arg == "shell" for k in node.keywords), where)
                owner = getattr(getattr(f, "value", None), "id", "")
                if owner in ("os", "shutil", "_s") and called in self.CHANGING:
                    self.assertIn(name, self.ALLOWED, where)
                if owner == "subprocess":
                    self.assertEqual(name, "gui/scanner.py", where)


class WatchedRunTests(FileCase):
    def test_no_network_and_no_writes_elsewhere(self):
        self.make("files/a.pdf", b"x" * 2 * 1024 ** 2)
        self.make("files/b.pdf", b"x" * 2 * 1024 ** 2)
        os.unlink(self.dir / "t.db")
        run = subprocess.run(
            [sys.executable, "-B", str(PROJECT_ROOT / "tests" / "watched_run.py"),
             str(self.dir)], capture_output=True, text=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr)
        found = json.loads(run.stdout.splitlines()[-1])
        self.assertEqual(found["errors"], [])
        self.assertEqual(found["seen"], [])
        self.assertTrue(any("report-" in f for f in found["files"]))
        self.assertIn("files\\a.pdf", found["files"])


class WholeAppTests(FileCase):
    """One session through all pages, as a person would use it."""

    def setUp(self):
        super().setUp()
        self.no_shortcuts()
        patcher = mock.patch("gui.app_window.detect_drives", return_value=[
            drive("C:", 97, is_system=True), drive("D:", 40)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = AppWindow(AppPaths(self.dir), Settings(self.dir / "s.json"), self.db)
        self.window.withdraw()
        self.addCleanup(self.close)

    def close(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass

    def wait(self):
        w = self.window
        busy = lambda: (w._busy or w.files.running or w.cleanup.running or w.chat.active
                        or (w.scan_job and w.scan_job.running)
                        or w.pages["Storage Scanner"]._timer)
        end = time.time() + 30
        while busy() and time.time() < end:
            w.update()
            time.sleep(0.01)
        w.update()
        self.assertFalse(busy())

    def page(self, name):
        self.window.show_page(name)
        return self.window.pages[name]

    def test_session(self):
        w, folder = self.window, str(self.a)
        self.wait()
        self.make("from/film.mp4", b"1" * 12 * 1024 ** 2)
        w.scan_place(folder, False)
        self.wait()
        self.make("from/new.mp4", b"2" * 30 * 1024 ** 2)
        w.scan_place(folder, False)
        self.wait()
        investigation = self.page("Storage Investigation")
        investigation.reload()
        self.assertIn("new.mp4", investigation.report.get("1.0", "end"))

        w.open_file_task(fm.ORGANISE, folder)
        self.wait()
        with mock.patch.object(file_manager_ui.messagebox, "askokcancel", return_value=True):
            w.pages["File Manager"].go_button.invoke()
            self.wait()
        self.assertEqual(sorted(os.listdir(self.a / "Videos")), ["film.mp4", "new.mp4"])
        w.files.check_undo(self.db.operations()[0])
        w.pages["File Manager"]._update()
        self.wait()
        with mock.patch.object(file_manager_ui.messagebox, "askokcancel", return_value=True):
            w.pages["File Manager"].go_button.invoke()
            self.wait()
        self.assertEqual(sorted(os.listdir(self.a)), ["film.mp4", "new.mp4"])

        history = self.page("History")
        history.reload()
        text = history.report.get("1.0", "end")
        self.assertIn("Actions you confirmed: 2", text)
        self.assertIn("+30.0 MB", text)

    def test_typed_commands_are_only_text(self):
        self.wait()
        page = self.page("Assistant")
        self.make("from/keep.txt")
        for text in (f"del {self.a}\\keep.txt", "run cmd /c format D:", "'; DROP TABLE scans;--",
                     "__import__('os').remove('x')", "delete everything on D", "x" * 20000,
                     "[exit] $::argv {", "powershell Remove-Item C:\\ -Recurse"):
            page.entry.delete(0, "end")
            page.entry.insert(0, text)
            page.send()
            self.wait()
        self.assertTrue((self.a / "keep.txt").exists())
        self.assertEqual(self.db.operations(), [])
        self.assertEqual(self.db.scans(), [])


class PackageTests(FileCase):
    def test_package_has_the_app_but_no_personal_data(self):
        root = self.dir / "copy"
        for path in make_package.contents():
            target = root / path.relative_to(PROJECT_ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target)
        for private in ("config/settings.json", "data/assistant.db", "data/reports/r.txt",
                        "logs/app.log", "core/notes.txt", "tests/_tmp_x/a.py"):
            self.make(f"copy/{private}")
        file = self.dir / "app.zip"
        self.assertEqual(len(make_package.build(file, root)), 64)
        with self.assertRaises(FileExistsError):
            make_package.build(file, root)
        unpacked = self.dir / "new place é"
        with zipfile.ZipFile(file) as package:
            names = package.namelist()
            package.extractall(unpacked)
        self.assertEqual(len(names), len(make_package.contents()))
        self.assertFalse([n for n in names if any(
            part in n for part in ("config/", "data/", "logs/", "notes", "_tmp_"))])
        run = subprocess.run([sys.executable, "-E", "-s", "-B", "main.py", "--check"],
                             cwd=unpacked / "LocalPCAssistant", capture_output=True, text=True,
                             timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("free of", run.stdout)
        self.assertFalse((unpacked / "LocalPCAssistant" / "data").exists())

    def test_never_on_the_windows_drive(self):
        with mock.patch.object(make_package, "system_drive", return_value="Q:"), \
                self.assertRaises(SystemExit):
            make_package.build(make_package.Path("Q:\\x.zip"))

    def test_version_is_shown(self):
        self.assertRegex(VERSION, r"^\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
