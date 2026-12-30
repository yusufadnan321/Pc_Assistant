"""Cleanup and duplicate tests. Everything happens in a folder below tests\\, and the
real Recycle Bin is never used."""
import _winapi
import os
import shutil
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

from core import cleanup_manager as cm, duplicates as dup, file_manager as fm, safety, winfile
from core.app_paths import AppPaths
from core.cleanup_manager import CleanupManager
from core.file_manager import Task
from core.safety import Refused
from core.settings import Settings
from database.database_manager import DatabaseManager
from gui import cleanup_ui as ui
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

MB = 1024 ** 2
OLD = time.time() - 60 * 86400


class CleanCase(TempCase):
    def setUp(self):
        super().setUp()
        self.local, self.roaming = self.dir / "Local", self.dir / "Roaming"
        self.downloads, self.bin = self.dir / "Downloads", self.dir / "bin"
        for folder in (self.local, self.roaming, self.downloads, self.bin):
            folder.mkdir()
        self.running = set()
        self.binned = []
        for target, name, value in [
                (safety, "OWN_FOLDER", "Q:\\app"),
                (safety, "installed_programs", lambda: []),
                (safety, "known_folders", lambda: {
                    "local appdata": str(self.local), "appdata": str(self.roaming),
                    "downloads": str(self.downloads)}),
                (winfile, "running_programs", lambda: self.running),
                (winfile, "recycle_bin", lambda _d: (0, 0)),
                (winfile, "empty_recycle_bin", mock.Mock(side_effect=AssertionError)),
                (winfile, "move_to_recycle_bin", self.pretend_recycle)]:
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = DatabaseManager(self.dir / "t.db")
        self.cm = CleanupManager(self.db)
        self.task = Task(lambda _t: None)

    def pretend_recycle(self, path):
        shutil.move(path, self.bin / f"{len(self.binned)}")
        self.binned.append(path)

    def make(self, path, size=2 * MB, old=True, data=None):
        path = self.dir / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else os.urandom(size))
        while old and path != self.dir:
            winfile.set_times(str(path), int(OLD * 1e9), int(OLD * 1e9))
            path = path.parent
        return self.dir / path if path != self.dir else None

    def files(self, folder="."):
        root = self.dir / folder
        return sorted(str(p.relative_to(root)).replace("\\", "/")
                      for p in root.rglob("*") if p.is_file())

    def find(self):
        return {i.name: i for i in self.cm.find(self.task)}


class CleanupTests(CleanCase):
    def test_temp_keeps_recent_open_and_linked(self):
        self.make("Local/Temp/old/deep/a.bin")
        self.make("Local/Temp/single.tmp")
        self.make("Local/Temp/recent.bin", old=False)
        self.make("Local/Temp/mixed/old.bin")
        self.make("Local/Temp/mixed/new.bin", old=False)     # so old.bin must stay as well
        self.make("Local/Temp/open/b.bin")
        self.make("precious/photo.jpg", 100)
        self.make("Local/Temp/linked/c.bin")
        link = self.local / "Temp" / "linked" / "link"
        _winapi.CreateJunction(str(self.dir / "precious"), str(link))
        self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))
        with open(self.local / "Temp" / "open" / "b.bin", "rb"):
            item = self.find()["Temporary files"]
            self.assertEqual((item.files, item.size), (2, 4 * MB))
            result = self.cm.clean(self.task, [item])
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.freed, 4 * MB)
        self.assertEqual(self.files("Local/Temp"), [
            "linked/c.bin", "linked/link/photo.jpg", "mixed/new.bin", "mixed/old.bin",
            "open/b.bin", "recent.bin"])
        self.assertFalse((self.local / "Temp" / "old").exists())
        self.assertTrue((self.local / "Temp").is_dir())
        self.assertEqual(self.files("precious"), ["photo.jpg"])

    def test_temp_used_again_after_the_check_stays(self):
        self.make("Local/Temp/tool/a.bin")
        item = self.find()["Temporary files"]
        self.make("Local/Temp/tool/new.bin", old=False)
        result = self.cm.clean(self.task, [item])
        self.assertFalse(result.ok)
        self.assertEqual(result.freed, 0)
        self.assertEqual(len(self.files("Local/Temp")), 2)

    def browser(self):
        base = "Local/Google/Chrome/User Data/"
        for path in ("Default/Preferences", "Default/Cache/Cache_Data/x", "Default/History",
                     "Default/Login Data", "Default/Bookmarks", "Default/IndexedDB/y",
                     "Default/Service Worker/CacheStorage/z", "Local State",
                     "Profile 2/Preferences", "Profile 2/Code Cache/js/x",
                     "NotAProfile/Cache/keep"):
            self.make(base + path, old=False)

    def test_browser_cache_only(self):
        self.browser()
        found = self.find()
        self.assertEqual(set(found), {"Google Chrome: cache",
                                      "Google Chrome: offline website data"})
        self.assertEqual(found["Google Chrome: cache"].files, 2)
        self.assertTrue(self.cm.clean(self.task, [found["Google Chrome: cache"]]).ok)
        self.assertEqual(self.files("Local/Google/Chrome/User Data"), sorted([
            "Default/Bookmarks", "Default/History", "Default/IndexedDB/y",
            "Default/Login Data", "Default/Preferences",
            "Default/Service Worker/CacheStorage/z", "Local State", "NotAProfile/Cache/keep",
            "Profile 2/Preferences"]))
        self.assertTrue((self.local / "Google/Chrome/User Data/Default/Cache").is_dir())

    def test_running_program_blocks_cleaning(self):
        self.browser()
        item = self.find()["Google Chrome: cache"]
        self.running.add("chrome.exe")
        self.assertIn("Close Google Chrome", self.find()["Google Chrome: cache"].blocked)
        result = self.cm.clean(self.task, [item])    # started after the check
        self.assertFalse(result.ok)
        self.assertEqual(result.freed, 0)
        self.assertEqual(self.db.operations()[0].status, fm.FAILED)
        self.assertEqual(len(self.files("Local")), 11)

    def test_other_app_data_is_never_offered(self):
        for path in ("Roaming/Code/User/settings.json", "Roaming/Code/Backups/x",
                     "Roaming/Unknown/Cache/x", "Local/npm-cache/_npx/x",
                     "Roaming/discord/Local Storage/x"):
            self.make(path)
        self.make("Roaming/Code/CachedData/x")
        self.make("Local/npm-cache/_cacache/x")
        found = self.find()
        self.assertEqual({n: i.files for n, i in found.items()},
                         {"Visual Studio Code: cache": 1, "npm: package cache": 1})
        self.cm.clean(self.task, list(found.values()))
        self.assertEqual(len(self.files("Local") + self.files("Roaming")), 5)

    def test_cache_that_is_a_link_is_left_alone(self):
        self.make("precious/a", 2 * MB)
        self.make("Roaming/Code/x", 5)
        link = self.roaming / "Code" / "Cache"
        _winapi.CreateJunction(str(self.dir / "precious"), str(link))
        self.addCleanup(os.rmdir, link)
        self.assertEqual(self.find(), {})

    def test_cache_replaced_by_link_after_the_check(self):
        self.make("precious/x", 2 * MB)
        self.make("Roaming/Code/Cache/x")
        item = self.find()["Visual Studio Code: cache"]
        cache = self.roaming / "Code" / "Cache"
        shutil.rmtree(cache)
        _winapi.CreateJunction(str(self.dir / "precious"), str(cache))
        self.addCleanup(os.rmdir, cache)
        self.assertFalse(self.cm.clean(self.task, [item]).ok)
        self.assertEqual(self.files("precious"), ["x"])

    def test_old_downloads_go_to_the_recycle_bin(self):
        self.make("Downloads/setup.exe")
        self.make("Downloads/new.exe", old=False)
        self.make("Downloads/thesis.docx")
        self.make("Downloads/tool/inner.exe")
        found = self.find()
        self.assertEqual(list(found), ["Old download: setup.exe"])
        result = self.cm.clean(self.task, list(found.values()))
        self.assertIn("to the Recycle Bin", result.message)
        self.assertEqual(self.binned, [str(self.downloads / "setup.exe")])
        self.assertEqual(len(self.files("Downloads")), 3)

    def test_changed_download_stays(self):
        self.make("Downloads/setup.exe")
        item = self.find()["Old download: setup.exe"]
        self.make("Downloads/setup.exe", 3 * MB, old=False)
        self.assertFalse(self.cm.clean(self.task, [item]).ok)
        self.assertEqual(self.binned, [])

    def test_recycle_bin(self):
        content = [5 * MB, 3]

        def empty(letter):
            self.assertEqual(letter, "D:")
            content[:] = [0, 0]
        with mock.patch.object(cm, "detect_drives", return_value=[drive("D:")]), \
                mock.patch.object(winfile, "recycle_bin", lambda _d: tuple(content)), \
                mock.patch.object(winfile, "empty_recycle_bin", side_effect=empty) as emptied:
            item = self.find()["Recycle Bin on D:"]
            content[:] = [9 * MB, 4]        # something was deleted since the check
            self.assertFalse(self.cm.clean(self.task, [item]).ok)
            emptied.assert_not_called()
            item = self.find()["Recycle Bin on D:"]
            result = self.cm.clean(self.task, [item])
        self.assertTrue(result.ok)
        self.assertEqual(result.freed, 9 * MB)

    def test_only_one_drive_can_be_emptied(self):
        for bad in ("", "\\", "D", "D:\\"):
            with self.assertRaises(ValueError):
                REAL_EMPTY(bad)

    def test_stop_and_record(self):
        self.make("Roaming/Code/Cache/x")
        self.make("Roaming/Code/Cache/y")
        item = self.find()["Visual Studio Code: cache"]
        real = self.cm._remove

        def stop_after_first(file, method):
            self.task.cancel()
            return real(file, method)
        with mock.patch.object(self.cm, "_remove", stop_after_first):
            result = self.cm.clean(self.task, [item])
        self.assertIn("Stopped", result.message)
        self.assertEqual(result.freed, 2 * MB)
        self.assertEqual(len(self.files("Roaming")), 1)
        record = self.db.operations()[0]
        self.assertEqual((record.kind, record.status, record.size),
                         (cm.CLEAN, fm.PARTLY, 2 * MB))
        self.assertEqual(record.details["items"][0]["freed"], 2 * MB)

    def test_path_outside_the_item_is_an_error(self):
        victim = self.dir / "victim.txt"
        victim.write_bytes(b"x")
        self.make("Roaming/Code/Cache/x")
        item = self.find()["Visual Studio Code: cache"]
        item.units[0][0].append(cm.DoomedFile(str(victim), 1, 0))
        with self.assertRaises(ValueError):
            self.cm.clean(self.task, [item])
        self.assertTrue(victim.exists())


REAL_EMPTY = winfile.empty_recycle_bin


class DuplicateTests(CleanCase):
    def search(self, *roots, minimum=1, kinds=None):
        return dup.find(self.task, [str(self.dir / r) for r in roots or ("Downloads",)],
                        minimum, kinds or set(dup.TYPES))

    def test_same_contents_only(self):
        data = os.urandom(300_000)
        almost = bytearray(data)
        almost[150_000] ^= 1                # same size, start and end
        self.make("Downloads/a.jpg", data=data)
        self.make("Downloads/sub/b.jpg", data=data, old=False)
        self.make("Downloads/c.jpg", data=bytes(almost))
        self.make("Downloads/d.jpg", data=data[:-1])
        self.make("Downloads/empty1.txt", data=b"")
        self.make("Downloads/empty2.txt", data=b"")
        groups = self.search()
        self.assertEqual([[os.path.basename(x.path) for x in g.copies] for g in groups],
                         [["a.jpg", "b.jpg"]])      # oldest first
        self.assertEqual(groups[0].wasted, 300_000)
        self.assertEqual(self.search(minimum=MB), [])
        self.assertEqual(self.search(kinds={"Videos"}), [])

    def test_places_and_types_left_out(self):
        data = os.urandom(1000)
        for path in ("work/project/.git/x", "work/project/one.png", "work/project/two.png",
                     "work/app/lib.dll", "work/app/a.png", "work/app/b.png",
                     "work/node_modules/a.png", "work/node_modules/b.png",
                     "work/one.py", "work/two.py", "work/one.exe", "work/two.exe",
                     "work/one.db", "work/two.db", "work/installed/a.pdf",
                     "work/installed/b.pdf"):
            self.make(path, data=data)
        with mock.patch.object(safety, "installed_programs", return_value=[
                ("Tool", str(self.dir / "work" / "installed"))]):
            self.assertEqual(self.search("work"), [])
        with self.assertRaises(Refused):
            dup.find(self.task, [os.environ["SystemRoot"]], 1, set(dup.TYPES))

    def test_links_are_not_duplicates(self):
        self.make("Downloads/a.pdf", 1000)
        os.link(self.downloads / "a.pdf", self.downloads / "b.pdf")
        _winapi.CreateJunction(str(self.downloads), str(self.downloads / "loop"))
        self.addCleanup(os.rmdir, self.downloads / "loop")
        self.assertEqual(self.search(), [])

    def three(self):
        data = os.urandom(200_000)
        for name in ("a", "b", "c"):
            self.make(f"Downloads/{name}.pdf", data=data)
        return self.search()[0]

    def test_recycle_keeps_one(self):
        group = self.three()
        for chosen in (group.copies, [dup.Copy("X:\\other", 1, 1, 1)]):
            with self.assertRaises(Refused):
                dup.recycle(self.task, self.db, [(group, list(chosen))])
        self.assertEqual(self.binned, [])
        message = dup.recycle(self.task, self.db, [(group, list(group.copies[1:]))])
        self.assertIn("Moved 2 extra copies", message)
        self.assertEqual(self.files("Downloads"), ["a.pdf"])
        record = self.db.operations()[0]
        self.assertEqual((record.status, record.size), (fm.DONE, 400_000))
        self.assertEqual(record.details["items"][0]["kept"], group.copies[0].path)

    def test_nothing_goes_if_the_kept_copy_changed(self):
        for change in (lambda p: p.write_bytes(b"edited"), lambda p: p.unlink()):
            group = self.three()
            change(self.downloads / "a.pdf")
            dup.recycle(self.task, self.db, [(group, list(group.copies[1:]))])
            self.assertEqual(self.binned, [])
            self.assertEqual(self.db.operations()[0].status, fm.FAILED)

    def test_silently_changed_contents_are_noticed(self):
        group = self.three()
        b = self.downloads / "b.pdf"
        info = os.stat(b)
        with open(b, "r+b") as f:
            f.seek(100_000)
            f.write(b"edit")
        os.utime(b, ns=(info.st_atime_ns, info.st_mtime_ns))    # same size and date
        dup.recycle(self.task, self.db, [(group, list(group.copies[1:]))])
        self.assertEqual(self.files("Downloads"), ["a.pdf", "b.pdf"])


class CleanupPageTests(CleanCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("gui.app_window.detect_drives",
                             return_value=[drive("C:", is_system=True)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = AppWindow(AppPaths(), Settings(self.dir / "settings.json"), self.db)
        self.window.withdraw()
        self.addCleanup(self.destroy_window)
        self.wait()

    def destroy_window(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass    # the test closed it

    @property
    def page(self):
        return self.window.pages["Cleanup Manager"]

    def wait(self):
        deadline = time.time() + 15
        while (self.window._busy or self.window.cleanup.running) and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.window.update()
        self.assertFalse(self.window.cleanup.running)

    def asked(self, answer):
        return mock.patch.object(ui.messagebox, "askokcancel", return_value=answer)

    def test_tick_confirm_and_clean(self):
        self.make("Roaming/Code/Cache/x")
        self.make("Roaming/discord/Cache/x")
        self.make("Downloads/setup.exe")
        self.running.add("discord.exe")
        self.window.open_file_task(cm.CLEAN)
        self.wait()
        self.assertEqual(self.window.cleanup.ticked, set())     # nothing preselected
        self.assertTrue(self.page.clean_button.instate(["disabled"]))
        names = [i.name for i in self.window.cleanup.items]
        self.page._toggle_item(str(names.index("Discord: cache")))
        self.assertEqual(self.window.cleanup.ticked, set())     # it is running
        self.page.low_button.invoke()
        self.assertEqual(self.window.cleanup.ticked, {names.index("Visual Studio Code: cache")})
        self.window.change_theme("light")
        with self.asked(False) as ask:
            self.page.clean_button.invoke()
        self.assertIn("Visual Studio Code: cache", ask.call_args[0][1])
        self.assertEqual(ask.call_args[1]["default"], "cancel")
        self.assertEqual(len(self.files("Roaming")), 2)
        with self.asked(True):
            self.page.clean_button.invoke()
            self.wait()
        self.assertEqual(self.files("Roaming"), ["discord/Cache/x"])
        self.assertEqual(self.files("Downloads"), ["setup.exe"])
        self.assertIn("Removed 2.0 MB", self.page.details.cget("text"))
        self.window.show_page("File Manager")
        self.window.update()
        files = self.window.pages["File Manager"]
        files._load_history()       # happens by itself when the window is visible
        files.history.view.selection_set(files.history.view.get_children()[0])
        files._selected()
        self.assertTrue(files.undo_button.instate(["disabled"]))
        self.assertIn("Removed 2.0 MB", files.details.cget("text"))

    def test_duplicates(self):
        data = os.urandom(2 * MB)
        for name in ("a.pdf", "b.pdf"):
            self.make(f"Downloads/{name}", data=data)
        self.window.open_file_task(dup.DUPLICATES, str(self.downloads))
        self.wait()
        rows = list(self.page._copies)
        self.page._toggle_copy(rows[0])
        self.page._toggle_copy(rows[1])
        self.assertEqual(len(self.window.cleanup.chosen), 1)
        self.assertIn("One copy of each file must stay", self.page.summary.cget("text"))
        self.page._toggle_copy(rows[0])
        self.assertEqual(self.window.cleanup.chosen, set())
        self.page.extra_button.invoke()
        with self.asked(False):
            self.page.recycle_button.invoke()
        self.assertEqual(self.binned, [])
        with self.asked(True):
            self.page.recycle_button.invoke()
            self.wait()
        self.assertEqual(len(self.binned), 1)
        self.assertEqual(self.files("Downloads"), ["a.pdf"])

    def test_closing_while_pages_are_waiting(self):
        """Every page may have a timer running; closing must not trip over them."""
        release = threading.Event()
        self.addCleanup(release.set)
        for session in (self.window.files, self.window.cleanup):
            session.task = Task(lambda _t: release.wait(20)).start()
            session.stage = "check"
        self.window.scan_job = mock.Mock(running=True, cancelling=False, root="X", result=None)
        self.window.scan_job.progress = mock.Mock(files=1, size=1)
        self.window._build("Dashboard")
        waiting = [n for n, p in self.window.pages.items() if getattr(p, "_timer", None)]
        self.assertTrue({"Storage Scanner", "File Manager", "Cleanup Manager"} <= set(waiting))
        self.window.close()
        with self.assertRaises(tk.TclError):
            self.window.winfo_exists()      # really gone

    def test_not_during_a_file_operation(self):
        self.make("Roaming/Code/Cache/x")
        self.window.open_file_task(cm.CLEAN)
        self.wait()
        self.page.low_button.invoke()
        with mock.patch.object(type(self.window), "changing_files", True), \
                mock.patch.object(ui.messagebox, "showinfo") as info, self.asked(True):
            self.page.clean_button.invoke()
        info.assert_called_once()
        self.assertEqual(len(self.files("Roaming")), 1)


class RealWindowsTests(unittest.TestCase):
    def test_read_only_calls(self):
        self.assertIn("python.exe", {n.replace("pythonw", "python")
                                     for n in winfile.running_programs()})
        size, count = winfile.recycle_bin(safety.OWN_FOLDER[:2])
        self.assertGreaterEqual(size, 0)
        self.assertGreaterEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
