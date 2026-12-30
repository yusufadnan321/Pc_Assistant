"""File management tests. They only touch dummy files in a folder below tests\\."""
import os
import shutil
import sqlite3
import threading
import time
import tkinter as tk
import unittest
import _winapi
from pathlib import Path
from unittest import mock

from core import file_manager as fm, safety, winfile
from core.app_paths import AppPaths
from core.drive_manager import DriveInfo
from core.file_manager import FileManager, Task
from core.safety import Refused
from core.settings import Settings
from database.database_manager import DatabaseManager
from gui import file_manager_ui as ui
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

GB = 1024 ** 3


class FileCase(TempCase):
    def setUp(self):
        super().setUp()
        for target, value in (("OWN_FOLDER", "Q:\\app"),):  # the tests are inside it
            patcher = mock.patch.object(safety, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.a, self.b = self.dir / "from", self.dir / "to"
        self.a.mkdir()
        self.b.mkdir()
        self.db = DatabaseManager(self.dir / "t.db")
        self.fm = FileManager(self.db)
        self.task = Task(lambda _t: None)

    def make(self, path, data=b"hello"):
        path = self.dir / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def no_shortcuts(self):
        """Skip reading the real Start menu, which has its own tests."""
        patcher = mock.patch.object(safety, "shortcuts_to", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def other_drive(self):
        """Treat the two folders as different drives, so the copy route is used."""
        real = os.stat

        def stat(path, *args, **kwargs):
            info = real(path, *args, **kwargs)
            if str(path).endswith("\\to") and not kwargs:
                return mock.Mock(st_dev=-1, st_mode=info.st_mode)
            return info
        patcher = mock.patch.object(fm.os, "stat", stat)
        patcher.start()
        self.addCleanup(patcher.stop)

    def status(self):
        return self.db.operations()[0].status

    def leftovers(self):
        return [p.name for p in self.dir.rglob("*") if fm.STAGING in p.name]


class SafetyTests(FileCase):
    def refused(self, check, path, text=""):
        with self.assertRaises(Refused, msg=path) as caught:
            check(path)
        self.assertIn(text, str(caught.exception))

    def test_protected_places_cannot_leave(self):
        windows = os.environ["SystemRoot"]
        drive, profile = windows[:3], os.environ["USERPROFILE"]
        for path in (drive, windows, windows + "\\System32\\drivers", drive + "Program Files",
                     drive + "Program Files (x86)\\X", drive + "ProgramData\\X",
                     drive + "Users", profile, profile + "\\Documents", profile + "\\AppData",
                     profile + "\\AppData\\Local\\X\\y.txt", profile + "\\.ssh",
                     drive + "pagefile.sys", drive + "$Recycle.Bin\\x", drive + "Windows.old",
                     "D:\\SteamLibrary\\steamapps\\common", "D:\\x\\ntuser.dat"):
            self.refused(safety.check_can_leave, path)
        safety.check_can_leave(profile + "\\Documents\\Letters")

    def test_own_folder(self):
        with mock.patch.object(safety, "OWN_FOLDER", str(self.a / "app")):
            for path in (self.a, self.a / "app", self.a / "app" / "core"):
                self.refused(safety.check_can_leave, str(path), "this app runs from")

    def test_programs_and_settings_are_detected(self):
        path = str(self.a)
        with mock.patch.object(safety, "installed_programs",
                               return_value=[("Great App", path + "\\bin")]):
            self.refused(safety.check_can_leave, path, "Great App")
            self.refused(safety.check_can_leave, path + "\\bin\\data", "Great App")
        with mock.patch.dict(os.environ, {"MY_TOOLS": f"x;{path}\\tools"}):
            self.refused(safety.check_can_leave, path, "MY_TOOLS")
        safety.check_can_leave(path)

    def test_destinations(self):
        for path in (os.environ["SystemRoot"], os.environ["APPDATA"], str(self.dir / "none")):
            self.refused(safety.check_can_receive, path)
        safety.check_can_receive(str(self.b))
        safety.check_can_receive(str(self.dir)[:3])

    def test_paths(self):
        for path in ("relative", "C:relative", "\\\\server\\share", "", "..\\x",
                     str(self.dir / "missing")):
            self.refused(safety.resolve, path)
        self.assertEqual(safety.resolve(f"{self.a}\\..\\to\\"), str(self.b))
        _winapi.CreateJunction(str(self.a), str(self.dir / "link"))
        self.addCleanup(os.rmdir, self.dir / "link")
        self.refused(safety.resolve, str(self.dir / "link"), "link")
        self.make("from/sub/x")
        self.assertEqual(safety.resolve(str(self.dir / "link" / "sub")), str(self.a / "sub"))

    def test_names(self):
        for name in ("", " ", "..", "a/b", "a\\b", "..\\x", "a:b", "x?", "con", "NUL.txt",
                     "end.", "a" * 201, "a\nb"):
            self.refused(safety.check_name, name)
        self.assertEqual(safety.check_name(" My file.txt "), "My file.txt")

    def test_projects_are_not_organised(self):
        self.make("from/package.json")
        self.refused(safety.check_can_organise, str(self.a), "software project")

    def test_shortcuts_are_found(self):
        self.make("desk/App.lnk", b"\0\0" + str(self.a / "x.exe").encode("utf-16-le") + b"\0\0")
        self.make("desk/Other.lnk", str(self.dir / "fromage\\x").encode() + b"\0")
        with mock.patch.object(safety.os.path, "expandvars",
                               return_value=str(self.dir / "desk")), \
                mock.patch.object(safety, "known_folders", return_value={}):
            self.assertEqual(safety.shortcuts_to(str(self.a)), ["App"])


class SameDriveTests(FileCase):
    def move(self, source, folder=None):
        plan = self.fm.plan_transfer(self.task, fm.MOVE, str(source), str(folder or self.b))
        return plan, self.fm.execute(self.task, plan)

    def test_move_and_undo(self):
        self.make("from/P/a.txt")
        plan, outcome = self.move(self.a / "P")
        self.assertTrue(outcome.ok, outcome.message)
        self.assertFalse(plan.two_steps)
        self.assertEqual((self.b / "P" / "a.txt").read_bytes(), b"hello")
        self.assertFalse((self.a / "P").exists())
        undo = self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(self.fm.execute(self.task, undo).ok)
        self.assertTrue((self.a / "P" / "a.txt").exists())
        self.assertEqual([o.status for o in self.db.operations()], [fm.DONE, fm.UNDONE])
        with self.assertRaises(Refused):
            self.fm.plan_undo(self.task, self.db.operations()[1])

    def test_conflict_never_overwrites(self):
        self.make("from/a.txt", b"new")
        self.make("to/a.txt", b"old")
        plan, _ = self.move(self.a / "a.txt")
        self.assertIn("a (2).txt", plan.warnings[0])
        self.assertEqual((self.b / "a.txt").read_bytes(), b"old")
        self.assertEqual((self.b / "a (2).txt").read_bytes(), b"new")

    def test_shortcut_warning(self):
        self.make("from/P/a.txt")
        with mock.patch.object(safety, "shortcuts_to", return_value=["My App"]) as find:
            plan, outcome = self.move(self.a / "P")
        self.assertTrue(outcome.ok)
        self.assertIn("My App", plan.warnings[0])
        find.assert_called_once()

    def test_impossible_moves(self):
        self.make("from/P/a.txt")
        for source, folder in ((self.a / "P", self.a), (self.a, self.a / "P"),
                               (self.a / "P", self.dir / "none")):
            with self.assertRaises(Refused):
                self.move(source, folder)
        self.assertEqual(self.db.operations(), [])

    def test_file_in_use_is_refused(self):
        path = self.make("from/P/open.txt")
        with open(path, "rb"), self.assertRaises(Refused) as caught:
            self.move(self.a / "P")
        self.assertIn("open.txt", str(caught.exception))
        self.assertTrue(path.exists())

    def test_change_after_check_is_noticed(self):
        self.make("from/P/a.txt")
        plan = self.fm.plan_transfer(self.task, fm.MOVE, str(self.a / "P"), str(self.b))
        self.make("from/P/later.txt")
        with self.assertRaises(Refused):
            self.fm.execute(self.task, plan)
        self.assertTrue((self.a / "P" / "a.txt").exists())
        self.assertEqual(self.db.operations(), [])

    def test_rename(self):
        path = self.make("from/a.txt")
        self.make("from/b.txt")
        with self.assertRaises(Refused):
            self.fm.plan_rename(self.task, str(path), "B.TXT")
        plan = self.fm.plan_rename(self.task, str(path), "A.txt")   # only the case changes
        self.assertTrue(self.fm.execute(self.task, plan).ok)
        self.assertIn("A.txt", os.listdir(self.a))
        plan = self.fm.plan_rename(self.task, str(path), "c.md")
        self.assertIn("extension", plan.warnings[0])
        self.assertTrue(self.fm.execute(self.task, plan).ok)
        undo = self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(self.fm.execute(self.task, undo).ok)
        self.assertIn("A.txt", os.listdir(self.a))

    def test_new_folder(self):
        plan = self.fm.plan_new_folder(self.task, str(self.b), "New")
        self.assertTrue(self.fm.execute(self.task, plan).ok)
        self.assertTrue((self.b / "New").is_dir())
        with self.assertRaises(Refused):
            self.fm.plan_new_folder(self.task, str(self.b), "new")

    def test_organise_and_undo(self):
        for name in ("a.jpg", "b.MP4", "c.pdf", "keep.xyz", "sub/d.jpg", "script.ts"):
            self.make(f"from/{name}")
        self.make("from/Photos/a.jpg", b"older")
        before = {p.relative_to(self.a): p.read_bytes() for p in self.a.rglob("*") if p.is_file()}
        plan = self.fm.plan_organise(self.task, str(self.a))
        self.assertEqual(plan.files, 3)
        self.assertTrue(self.fm.execute(self.task, plan).ok)
        self.assertEqual((self.a / "Photos" / "a.jpg").read_bytes(), b"older")
        self.assertTrue((self.a / "Photos" / "a (2).jpg").exists())
        self.assertTrue((self.a / "Videos" / "b.MP4").exists())
        for name in ("keep.xyz", "sub/d.jpg", "script.ts"):
            self.assertTrue((self.a / name).exists())
        undo = self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(self.fm.execute(self.task, undo).ok)
        after = {p.relative_to(self.a): p.read_bytes() for p in self.a.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.a / "Videos").exists())  # created by the sorting
        self.assertTrue((self.a / "Photos").exists())

    def test_organise_stopped_halfway_can_be_undone(self):
        for n in range(4):
            self.make(f"from/{n}.jpg")
        plan = self.fm.plan_organise(self.task, str(self.a))
        real, calls = os.rename, []

        def rename(a, b):
            calls.append(a)
            if len(calls) == 3:
                raise PermissionError(13, "Access is denied", a, 5)
            real(a, b)
        with mock.patch.object(fm.os, "rename", rename):
            outcome = self.fm.execute(self.task, plan)
        self.assertFalse(outcome.ok)
        self.assertIn("2 of 4", outcome.message)
        self.assertEqual(self.status(), fm.PARTLY)
        undo = self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(self.fm.execute(self.task, undo).ok)
        self.assertEqual(len(list(self.a.glob("*.jpg"))), 4)


class OtherDriveTests(FileCase):
    def setUp(self):
        super().setUp()
        self.no_shortcuts()
        self.other_drive()
        self.make("from/P/a.txt", b"alpha")
        self.make("from/P/sub/b.bin", os.urandom(3_000_000))
        self.make("from/P/empty.txt", b"")
        (self.a / "P" / "nothing").mkdir()
        self.source = self.a / "P"

    def plan(self, kind=fm.MOVE):
        return self.fm.plan_transfer(self.task, kind, str(self.source), str(self.b))

    def snapshot(self, root):
        return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
                for p in root.rglob("*")}

    def test_two_step_move(self):
        before = self.snapshot(self.source)
        secret = self.source / "a.txt"
        os.utime(secret, (1e9, 1e9))
        os.utime(self.source / "sub", (1.1e9, 1.1e9))
        winfile.set_times(str(secret), 9 * 10 ** 17, 10 ** 18)
        with open(f"{secret}:note", "w") as stream:
            stream.write("extra")
        os.utime(secret, (1e9, 1e9))
        winfile.set_attributes(str(secret), 0x1 | 0x2)
        plan = self.plan()
        self.assertTrue(plan.two_steps)
        outcome = self.fm.execute(self.task, plan)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertEqual(self.snapshot(self.source), before)    # original still complete
        self.assertEqual(self.snapshot(self.b / "P"), before)
        self.assertEqual(self.status(), fm.COPIED)
        info = os.stat(self.b / "P" / "a.txt")
        self.assertEqual(info.st_mtime, 1e9)
        self.assertEqual(getattr(info, "st_birthtime", info.st_ctime), 9e8)
        self.assertEqual(info.st_file_attributes & 3, 3)
        self.assertEqual(os.stat(self.b / "P" / "sub").st_mtime, 1.1e9)
        with open(f"{self.b / 'P' / 'a.txt'}:note") as stream:
            self.assertEqual(stream.read(), "extra")

        outcome = self.fm.remove_original(self.task, outcome)
        self.assertTrue(outcome.ok, outcome.message)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.snapshot(self.b / "P"), before)
        self.assertEqual(self.status(), fm.DONE)
        self.assertEqual(self.leftovers(), [])
        winfile.clear_read_only(str(self.b / "P" / "a.txt"))

    def test_copy_keeps_original(self):
        outcome = self.fm.execute(self.task, self.plan(fm.COPY))
        self.assertTrue(outcome.ok)
        self.assertFalse(outcome.can_remove_original)
        with self.assertRaises(Refused):
            self.fm.remove_original(self.task, outcome)
        self.assertTrue(self.source.exists())

    def failed(self, plan):
        before = self.snapshot(self.source)
        outcome = self.fm.execute(self.task, plan)
        self.assertFalse(outcome.ok)
        self.assertFalse(outcome.can_remove_original)
        self.assertEqual(self.snapshot(self.source), before)
        self.assertEqual(self.leftovers(), [])
        self.assertFalse((self.b / "P").exists())
        with self.assertRaises(Refused):
            self.fm.remove_original(self.task, outcome)
        return outcome

    def test_corrupted_copy_is_detected(self):
        real = fm.copy_file

        def corrupt(source, target, *rest):
            real(source, target, *rest)
            if target.endswith("b.bin"):
                with open(target, "r+b") as f:
                    f.seek(2_000_000)
                    f.write(b"broken")
        plan = self.plan()
        with mock.patch.object(fm, "copy_file", corrupt):
            self.assertIn("not identical", self.failed(plan).message)
        self.assertEqual(self.status(), fm.FAILED)

    def test_disk_full_or_disconnected(self):
        for code, text in ((112, "full"), (21, "not ready")):
            plan = self.plan()
            with mock.patch.object(fm, "copy_file", side_effect=OSError(
                    None, "x", "f", code)):
                self.assertIn(text, self.failed(plan).message)

    def test_stop(self):
        plan = self.plan()
        real = fm.copy_file

        def stop(source, target, report, _cancelled):
            real(source, target, report, lambda: target.endswith("b.bin"))
        with mock.patch.object(fm, "copy_file", stop):
            self.assertIn("Stopped", self.failed(plan).message)
        self.assertEqual(self.status(), fm.CANCELLED)

    def test_original_changed_while_copying(self):
        plan = self.plan()
        real = fm.copy_file

        def edit(source, *rest):
            real(source, *rest)
            if source.endswith("b.bin"):
                (self.source / "new.txt").write_bytes(b"typed meanwhile")
        with mock.patch.object(fm, "copy_file", edit):
            outcome = self.fm.execute(self.task, plan)
        self.assertIn("changed while", outcome.message)
        self.assertTrue((self.source / "new.txt").exists())
        self.assertEqual(self.leftovers(), [])

    def test_original_changed_before_removal_is_kept(self):
        outcome = self.fm.execute(self.task, self.plan())
        self.make("from/P/a.txt", b"edited")
        with self.assertRaises(Refused):
            self.fm.remove_original(self.task, outcome)
        self.assertEqual((self.source / "a.txt").read_bytes(), b"edited")
        self.assertEqual(len(self.snapshot(self.source)), 5)

    def test_damaged_copy_keeps_original(self):
        outcome = self.fm.execute(self.task, self.plan())
        (self.b / "P" / "a.txt").unlink()
        with self.assertRaises(Refused):
            self.fm.remove_original(self.task, outcome)
        self.assertTrue((self.source / "a.txt").exists())

    def test_file_that_cannot_be_removed_is_reported(self):
        outcome = self.fm.execute(self.task, self.plan())
        real = os.unlink

        def unlink(path):
            if path.endswith("a.txt"):
                raise PermissionError(13, "Access is denied", path, 5)
            real(path)
        with mock.patch.object(fm.os, "unlink", unlink):
            outcome = self.fm.remove_original(self.task, outcome)
        self.assertFalse(outcome.ok)
        self.assertIn("could not be removed", outcome.message)
        self.assertTrue((self.source / "a.txt").exists())
        self.assertEqual(self.status(), fm.COPIED)

    def test_space_and_fat_limits(self):
        for drive, text in (
                (DriveInfo("D:", "", total=10 * GB, free=1000, filesystem="NTFS"), "space"),
                (DriveInfo("D:", "", error="gone"), "gone")):
            with mock.patch.object(fm, "read_drive", return_value=drive), \
                    self.assertRaises(Refused) as caught:
                self.plan()
            self.assertIn(text, str(caught.exception))
        fat = DriveInfo("D:", "", total=100 * GB, free=90 * GB, filesystem="FAT32")
        with mock.patch.object(fm, "read_drive", return_value=fat), \
                mock.patch.object(fm, "FAT_LIMIT", 1000), self.assertRaises(Refused):
            self.plan()

    def test_links_inside_are_refused(self):
        _winapi.CreateJunction(str(self.b), str(self.source / "link"))
        self.addCleanup(lambda: os.path.lexists(self.source / "link")
                        and os.rmdir(self.source / "link"))
        with self.assertRaises(Refused) as caught:
            self.plan()
        self.assertIn("link", str(caught.exception))

    def test_long_paths(self):
        deep = str(self.source)
        for _ in range(6):
            deep += "\\" + "n" * 60
        os.makedirs("\\\\?\\" + deep)
        with open("\\\\?\\" + deep + "\\f.txt", "wb") as f:
            f.write(b"deep")
        self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.b / "P"), True)
        self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.source), True)
        outcome = self.fm.execute(self.task, self.plan())
        self.assertTrue(outcome.ok, outcome.message)
        self.assertTrue(self.fm.remove_original(self.task, outcome).ok)
        with open("\\\\?\\" + deep.replace("\\from\\", "\\to\\") + "\\f.txt", "rb") as f:
            self.assertEqual(f.read(), b"deep")

    def test_undo_puts_everything_back(self):
        before = self.snapshot(self.source)
        outcome = self.fm.execute(self.task, self.plan())
        self.fm.remove_original(self.task, outcome)
        undo = self.fm.plan_undo(self.task, self.db.operations()[0])
        self.assertTrue(self.fm.execute(self.task, undo).ok)
        self.assertEqual(self.snapshot(self.source), before)

    def test_unrecorded_operation_does_not_start(self):
        plan = self.plan()
        with mock.patch.object(self.db, "begin_operation",
                               side_effect=sqlite3.OperationalError("full")), \
                self.assertRaises(sqlite3.OperationalError):
            self.fm.execute(self.task, plan)
        self.assertEqual(os.listdir(self.b), [])


class RecordTests(FileCase):
    def test_interrupted_operations(self):
        ids = {status: self.db.begin_operation(fm.MOVE, "C:\\a", "D:\\a", 1, 1, status)
               for status in (fm.COPYING, fm.REMOVING, fm.WORKING, fm.DONE)}
        self.assertEqual(self.db.close_interrupted_operations(365), 3)
        found = {o.id: o for o in self.db.operations()}
        self.assertEqual(found[ids[fm.COPYING]].status, fm.INTERRUPTED)
        self.assertIn(fm.STAGING, found[ids[fm.COPYING]].message)
        self.assertEqual(found[ids[fm.REMOVING]].status, fm.COPIED)
        self.assertEqual(found[ids[fm.DONE]].status, fm.DONE)

    def test_discard_only_accepts_own_copies(self):
        with self.assertRaises(ValueError):
            FileManager._discard(str(self.a))
        self.assertTrue(self.a.exists())

    def test_in_use(self):
        path = str(self.make("x.txt"))
        self.assertFalse(winfile.in_use(path))
        winfile.set_attributes(path, 1)
        self.assertFalse(winfile.in_use(path))
        with open(path, "rb"):
            self.assertTrue(winfile.in_use(path))
        winfile.clear_read_only(path)


class FileManagerPageTests(FileCase):
    def setUp(self):
        super().setUp()
        self.no_shortcuts()
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=[drive("C:", is_system=True)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"), self.db)
        self.window.withdraw()
        self.addCleanup(self.destroy_window)
        self.wait()
        self.make("from/P/a.txt")

    def destroy_window(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass    # the test closed it

    @property
    def page(self):
        return self.window.pages["File Manager"]

    def wait(self):
        deadline = time.time() + 15
        while (self.window._busy or self.window.files.running) and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.window.update()
        self.assertFalse(self.window.files.running)

    def shown(self):
        return self.page.result.get("1.0", "end")

    def ready(self):
        return not self.page.go_button.instate(["disabled"])

    def open(self, kind=fm.MOVE):
        self.window.open_file_task(kind, str(self.a / "P"), str(self.b))
        self.wait()

    def test_nothing_happens_without_confirmation(self):
        self.open()
        self.assertIn("Nothing has been done yet", self.shown())
        self.assertTrue(self.ready())
        with mock.patch.object(ui.messagebox, "askokcancel", return_value=False) as asked:
            self.page.go_button.invoke()
        self.assertIn(str(self.b / "P"), asked.call_args[0][1])
        self.assertTrue((self.a / "P").exists())
        self.assertEqual(self.db.operations(), [])

    def test_move_theme_change_and_undo(self):
        self.open()
        self.window.change_theme("light")
        self.assertTrue(self.ready())
        with mock.patch.object(ui.messagebox, "askokcancel", return_value=True), \
                mock.patch.object(ui.messagebox, "askyesno") as second:
            self.page.go_button.invoke()
            self.wait()
            second.assert_not_called()      # same drive: there is no second step
            self.assertTrue((self.b / "P" / "a.txt").exists())
            self.assertFalse(self.ready())
            view = self.page.history.view
            view.selection_set(view.get_children()[0])
            self.page._selected()
            self.page.undo_button.invoke()
            self.wait()
            self.assertIn(str(self.a / "P"), self.shown())
            self.page.go_button.invoke()
            self.wait()
        self.assertTrue((self.a / "P" / "a.txt").exists())

    def test_removing_original_needs_second_yes(self):
        self.other_drive()
        for answer in (False, True):
            self.open()
            with mock.patch.object(ui.messagebox, "askokcancel", return_value=True), \
                    mock.patch.object(ui.messagebox, "askyesno", return_value=answer) as second:
                self.page.go_button.invoke()
                self.wait()
            second.assert_called_once()
            self.assertEqual(second.call_args[1]["default"], "no")
            self.assertEqual((self.a / "P").exists(), not answer)
        self.assertEqual(sorted(os.listdir(self.b)), ["P", "P (2)"])

    def test_editing_the_form_cancels_the_checked_plan(self):
        self.open()
        self.window.files.folder.set(str(self.dir))
        self.assertFalse(self.ready())

    def test_refusals_are_shown(self):
        self.window.open_file_task(fm.MOVE, os.environ["SystemRoot"], str(self.b))
        self.wait()
        self.assertIn("Managed by Windows", self.shown())
        self.assertFalse(self.ready())

    def test_every_form(self):
        for kind in ui.KINDS:
            self.window.files.kind.set(kind)
            self.page._kind_changed()
        self.window.files.folder.set(str(self.b))
        self.window.files.name.set("Fresh")
        self.page.check_button.invoke()
        self.wait()
        with mock.patch.object(ui.messagebox, "askokcancel", return_value=True):
            self.page.go_button.invoke()
            self.wait()
        self.assertTrue((self.b / "Fresh").is_dir())

    def test_closing_during_copy_stops_it_safely(self):
        self.other_drive()
        self.open()
        real, copying = fm.copy_file, threading.Event()

        def slow(source, target, report, cancelled):
            copying.set()
            deadline = time.time() + 10
            while not cancelled() and time.time() < deadline:
                time.sleep(0.01)
            real(source, target, report, cancelled)
        with mock.patch.object(fm, "copy_file", slow), \
                mock.patch.object(ui.messagebox, "askokcancel",
                                  side_effect=[True, False, True]):
            self.page.go_button.invoke()
            self.assertTrue(copying.wait(10))
            self.window.close()
            self.assertTrue(self.window.files.changing_files)   # the user said no
            self.window.close()
            task = self.window.files.task
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    self.window.update()
                except tk.TclError:
                    break       # the window is gone
                time.sleep(0.01)
        self.assertFalse(task.running)
        self.assertTrue((self.a / "P" / "a.txt").exists())
        self.assertEqual(os.listdir(self.b), [])
        self.assertEqual(self.status(), fm.CANCELLED)


if __name__ == "__main__":
    unittest.main()
