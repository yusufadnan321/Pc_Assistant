"""Monitoring, history and report tests. Drives are pretended; no files are examined."""
import os
import time
import tkinter as tk
import unittest
from unittest import mock

from core import monitor, reports
from core.app_paths import AppPaths
from core.cleanup_manager import CLEAN, DELETE, RECYCLE
from core.duplicates import DUPLICATES
from core.file_manager import CANCELLED, COPY, DONE, FAILED, MOVE, UNDONE
from core.monitor import BETTER, GAINED, GB, LOST, LOW, Limits
from core.settings import Settings
from core.storage_history import SavedScan, ScanInfo
from database import database_manager
from database.database_manager import DatabaseManager
from gui import history_ui, monitoring, settings_ui
from gui.app_window import AppWindow
from tests.test_phase1 import TempCase, drive

LIMITS = Limits(2 * GB, 5 * GB)
NOW = int(time.time())
HOUR = 3600


def with_free(gb, letter="C:", total=100, **extra):
    return drive(letter, total=total * GB, free=int(gb * GB),
                 **{"is_system": letter == "C:", **extra})


class MonitorTests(TempCase):
    def setUp(self):
        super().setUp()
        self.db = DatabaseManager(self.dir / "t.db")
        self.now = NOW - 100 * HOUR

    def check(self, *drives, after=HOUR, limits=LIMITS):
        """One drive check, as the window does it."""
        self.now += after
        drives = [with_free(d) if isinstance(d, (int, float)) else d for d in drives]
        self.db.save_drive_readings(drives, 365, self.now)
        return monitor.check(self.db, drives, limits, 365, self.now)

    def kinds(self, *drives, **extra):
        return [(e.kind, e.level, e.notify) for e in self.check(*drives, **extra)]

    def test_enough_space_is_silent(self):
        self.assertEqual(self.check(50), [])
        self.assertEqual(self.check(49), [])
        self.assertEqual(self.db.events(), [])

    def test_levels_rise_once_and_survive_a_restart(self):
        big = Limits(1000 * GB, 5 * GB)     # no change events here
        for free, level in [(15, 1), (7, 2), (5, 2), (4.9, 4)]:
            found = self.kinds(free, limits=big)
            self.assertEqual(found, [] if free == 5 else [(LOW, level, True)], free)
        self.db = DatabaseManager(self.dir / "t.db")
        self.assertEqual(self.check(4.8, limits=big), [])

    def test_critical_on_another_drive_ignores_the_windows_limit(self):
        self.assertEqual(self.kinds(with_free(1, "D:", total=10)), [(LOW, 1, True)])
        self.assertEqual(self.kinds(with_free(4, "E:", total=100)), [(LOW, 3, True)])

    def test_hovering_around_a_limit_warns_once(self):
        self.assertEqual(self.kinds(14.9), [(LOW, 1, True)])
        for free in (15.1, 14.9, 15.5, 14.8):
            self.assertEqual(self.check(free), [])
        self.assertEqual(self.kinds(16.5), [(BETTER, 0, False)])
        self.assertEqual(self.kinds(14.9), [(LOW, 1, True)])

    def test_sudden_loss_is_reported_once(self):
        self.check(50)
        event, = self.check(47.5, after=300)
        self.assertEqual((event.kind, event.notify), (LOST, True))
        self.assertIn("2.5 GB less", event.message)
        self.assertEqual(self.check(47.4, after=300), [])
        self.assertEqual(self.kinds(45.4, after=300), [(LOST, None, True)])

    def test_loss_in_steps_adds_up_only_within_a_day(self):
        for free in (50, 49.3, 48.6):
            self.assertEqual(self.check(free), [])
        self.assertEqual(self.kinds(47.9), [(LOST, None, True)])
        self.db = DatabaseManager(self.dir / "slow.db")
        for free in (50, 48.5, 47, 45.5):
            self.assertEqual(self.check(free, after=23 * HOUR + 2 * HOUR), [])

    def test_gain_is_listed_without_notice(self):
        self.check(50)
        self.assertEqual(self.kinds(53), [(GAINED, None, False)])
        self.assertEqual(self.check(53), [])

    def test_own_work_gives_no_notice(self):
        self.check(with_free(50, "D:"))
        with mock.patch.object(database_manager.time, "time", return_value=self.now + 60):
            self.db.begin_operation(MOVE, "C:\\a", "D:\\a", 5, 1, DONE)
        event, = self.check(with_free(40, "D:"))
        self.assertFalse(event.notify)
        self.assertIn("This app moved", event.message)

    def test_own_work_on_another_drive_does_not_hide_a_loss(self):
        self.check(50)
        with mock.patch.object(database_manager.time, "time", return_value=self.now + 60):
            op = self.db.begin_operation(CLEAN, "npm", "", 5, 1, DONE)
        self.db.update_operation(op, DONE, "", {"items": [{"location": "D:\\x"}]})
        self.assertEqual(self.kinds(40), [(LOST, None, True)])

    def test_swapped_and_unwatched_drives(self):
        self.check(with_free(50, "E:", serial="ONE"))
        self.assertEqual(self.check(with_free(20, "E:", serial="TWO")), [])
        self.assertEqual(self.check(
            with_free(0, "F:", kind="CD/DVD drive"),
            drive("G:", error="Not readable", total=0, free=0)), [])

    def test_clock_set_back(self):
        self.check(50)
        self.assertEqual(self.check(50, after=-50 * HOUR), [])
        self.assertEqual(self.kinds(40), [(LOST, None, True)])

    def test_event_keeps_the_exact_reading(self):
        self.check(50)
        self.check(40, after=60)        # within the hour, so normally not saved
        self.assertEqual([r[2] // GB for r in self.db.drive_readings("C:")], [50, 40])

    def test_events_are_limited(self):
        make = lambda i, kind=LOST: monitor.Event(NOW + i, "C:", "S", kind, 1, 2, "m")
        self.db.save_events([monitor.Event(NOW, "C:", "S", LOW, 1, 2, "low", 3)], 365)
        self.db.save_events([make(i) for i in range(1100)], 365)
        self.assertEqual(len(self.db.events()), database_manager.EVENTS_KEPT + 1)
        self.assertEqual(self.db.last_level("C:", "S"), 3)      # still remembered
        self.db.save_events([make(400 * 86400)], 365)
        self.assertEqual(len(self.db.events()), 2)

    def test_upgrade_keeps_data(self):
        path = self.dir / "old.db"
        with mock.patch.object(database_manager, "MIGRATIONS",
                               database_manager.MIGRATIONS[:4]):
            DatabaseManager(path).save_drive_readings([with_free(50)], 365, NOW)
        db = DatabaseManager(path)
        self.assertEqual(len(db.drive_readings("C:")), 1)
        self.assertEqual(db.events(), [])

    def test_settings(self):
        path = self.dir / "s.json"
        path.write_text('{"monitoring_enabled": 1, "monitoring_interval_minutes": 0,'
                        ' "alert_change_gb": true, "alert_low_gb": 10}')
        s = Settings(path)
        self.assertEqual((s["monitoring_enabled"], s["monitoring_interval_minutes"],
                          s["alert_change_gb"], s["alert_low_gb"]), (False, 15, 2, 10))


class ReportTests(TempCase):
    def setUp(self):
        super().setUp()
        self.db = DatabaseManager(self.dir / "t.db")

    def operate(self, kind, source, destination, size, status, items=None):
        op = self.db.begin_operation(kind, source, destination, size, 1, status)
        self.db.update_operation(op, status, "msg", {"items": items} if items else None)

    def text(self, days=30):
        return {heading: "\n".join(lines) for heading, lines in reports.build(self.db, days)}

    def test_empty(self):
        text = self.text()
        self.assertEqual(len(text), 6)
        self.assertIn("changed no files", text["Recovered and moved"])

    def test_totals(self):
        self.operate(CLEAN, "npm, setup", "", 5 * GB, DONE, [
            {"name": "npm", "location": "C:\\npm", "freed": 3 * GB, "method": DELETE},
            {"name": "setup", "location": "C:\\s", "freed": 2 * GB, "method": RECYCLE}])
        self.operate(DUPLICATES, "1 extra copies", "", GB, DONE, [
            {"removed": "C:\\b", "kept": "C:\\a", "size": GB}])
        self.operate(MOVE, "C:\\v", "D:\\v", 7 * GB, UNDONE)
        self.operate(MOVE, "D:\\v", "C:\\v", 7 * GB, DONE)
        self.operate(MOVE, "D:\\x", "D:\\y\\x", 9 * GB, DONE)   # same drive
        self.operate(COPY, "C:\\c", "D:\\c", 9 * GB, DONE)
        self.operate(MOVE, "C:\\w", "D:\\w", 9 * GB, FAILED)
        self.operate(MOVE, "C:\\w", "D:\\w", 9 * GB, CANCELLED)
        operations = self.db.operations(-1)
        self.assertEqual(reports.recovered(operations), (3 * GB, 3 * GB))
        self.assertEqual(reports.moved(operations),
                         {("C:", "D:"): 7 * GB, ("D:", "C:"): 7 * GB})
        text = self.text()
        self.assertIn("cleaning: 3.0 GB", text["Recovered and moved"])
        self.assertIn("Actions you confirmed: 8", text["Recovered and moved"])
        self.assertEqual(text["Failed or not completely done"].count("msg"), 2)

    def test_free_space_and_period(self):
        for days, free in ((40, 90), (10, 50), (5, 20), (0, 30)):
            self.db.save_drive_readings([with_free(free)], 365, NOW - days * 86400)
        text = self.text()["Free space, now and before"]
        self.assertIn("30.0 GB free of 100.0 GB (70.0% used)", text)
        self.assertIn("Before: 50.0 GB", text)
        self.assertIn("−20.0 GB", text)
        self.assertIn("Lowest: 20.0 GB", text)

    def test_largest_folders_do_not_repeat(self):
        scan = SavedScan(ScanInfo(1, "C:\\", False, NOW, 100, 1), folders={
            "C:\\U": 90, "C:\\U\\me": 88, "C:\\U\\me\\a": 40, "C:\\U\\me\\b": 40,
            "C:\\U\\me\\a\\x": 10, "C:\\P": 9})
        self.assertEqual(reports.largest_folders(scan), [("C:\\U\\me", 88), ("C:\\P", 9)])

    def test_saved_reports_never_replace_each_other(self):
        folder = self.dir / "reports"
        paths = {reports.save([("Kopf ü", ["−1 GB"])], "Last 7 days", folder, NOW)
                 for _ in range(3)}
        self.assertEqual(len(paths), 3)
        self.assertIn("−1 GB", min(paths).read_text(encoding="utf-8"))


class PageTests(TempCase):
    def setUp(self):
        super().setUp()
        self.db = DatabaseManager(self.dir / "t.db")
        self.settings = Settings(self.dir / "settings.json")
        self.drives = [with_free(50), with_free(60, "D:")]
        patcher = mock.patch("gui.app_window.detect_drives", side_effect=lambda: self.drives)
        self.detect = patcher.start()
        self.addCleanup(patcher.stop)
        self.open()

    def open(self):
        paths = AppPaths(self.dir)
        self.window = AppWindow(paths, self.settings, self.db)
        self.window.withdraw()
        self.addCleanup(self.close, self.window)
        self.wait()

    @staticmethod
    def close(window):
        try:
            window.destroy()
        except tk.TclError:
            pass

    def wait(self):
        deadline = time.time() + 10
        while self.window._busy and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.window.update()
        self.assertFalse(self.window._busy)

    def timers(self):
        return self.window.tk.splitlist(self.window.tk.call("after", "info"))

    @property
    def page(self):
        return self.window.pages["Monitoring"]

    def test_off_means_nothing_runs(self):
        self.assertFalse(self.window.monitor.enabled)
        self.assertEqual(self.timers(), ())
        self.drives = [with_free(1)]
        self.window.refresh_drives()
        self.wait()
        self.assertEqual(self.db.events(), [])
        self.assertIsNone(self.window.monitor.notice)

    def test_switch_on_warn_and_off(self):
        self.page.switch.invoke()
        self.wait()
        self.assertTrue(Settings(self.dir / "settings.json")["monitoring_enabled"])
        self.assertEqual(self.timers(), (self.window.monitor.timer,))
        self.assertAlmostEqual(self.window.monitor.next_at - time.time(), 900, delta=20)
        self.assertIsNone(self.window.monitor.notice)
        self.drives = [with_free(3), with_free(60, "D:")]
        self.window.monitor.restart()       # as when the time has come
        self.wait()
        notice = self.window.monitor.notice
        text = notice.text.cget("text")
        self.assertIn("less than your limit of 5.0 GB", text)
        self.assertIn("less free space than", text)
        self.page.reload()
        self.assertEqual(len(self.page.events.table.view.get_children()), 2)
        self.window.monitor.restart()
        self.wait()
        self.assertIs(self.window.monitor.notice, notice)   # nothing new to say
        with mock.patch.object(self.window, "deiconify"):
            notice.look_button.invoke()
        self.assertFalse(notice.winfo_exists())
        self.assertTrue(self.window.pages["Storage Investigation"].winfo_manager())
        self.page.switch.invoke()
        self.wait()
        self.assertEqual(self.timers(), ())
        self.assertIn("off", self.page.status.cget("text"))

    def test_runs_again_by_itself_and_after_theme_change(self):
        self.settings.update("monitoring_enabled", True)
        self.window.monitor.restart()
        self.wait()
        calls = self.detect.call_count
        self.window.change_theme("light")
        self.window.after_cancel(self.window.monitor.timer)
        self.window.monitor._wait(0.05)
        deadline = time.time() + 5
        while self.detect.call_count == calls and time.time() < deadline:
            self.window.update()
            time.sleep(0.01)
        self.wait()
        self.assertEqual(self.detect.call_count, calls + 1)
        self.assertEqual(self.timers(), (self.window.monitor.timer,))

    def test_starts_with_the_app_when_on(self):
        self.window.destroy()
        self.settings.update("monitoring_enabled", True)
        self.drives = [with_free(3)]
        self.open()
        self.assertTrue(self.window.monitor.notice.winfo_exists())
        self.assertEqual(len(self.timers()), 1)
        self.window.close()     # closes with a notice and a timer waiting

    def test_choices_are_saved(self):
        self.page.interval.set("1 hour")
        self.page.interval.event_generate("<<ComboboxSelected>>")
        self.page.low.set("10 GB")
        self.page.low.event_generate("<<ComboboxSelected>>")
        self.assertEqual((self.settings["monitoring_interval_minutes"],
                          self.settings["alert_low_gb"]), (60, 10))
        self.assertEqual(self.timers(), ())     # still off

    def test_chart(self):
        chart = self.page.chart
        size = {"winfo_width": lambda: 600, "winfo_height": lambda: 150}
        with mock.patch.multiple(chart, **size):
            for readings in ([], [(NOW, GB)], [(NOW, GB), (NOW, GB)], [(NOW, 0), (NOW + 9, 0)],
                             [(NOW - 9000, 50 * GB), (NOW - 50, 3 * GB), (NOW, 2000 * GB)]):
                chart.show(readings)
                chart._hover(590)
                self.assertEqual(len(chart.points), len(readings))
                self.assertTrue(all(24 <= y <= 150 for _x, y in chart.points))
            self.assertIn("1.95 TB",
                          " ".join(chart.itemcget(i, "text") for i in chart.find_withtag("hover")
                                   if chart.type(i) == "text"))

    def test_history_page(self):
        op = self.db.begin_operation(CLEAN, "npm", "", GB, 1, DONE)
        self.db.update_operation(op, DONE, "Removed 1.0 GB.", {"items": [
            {"name": "npm", "location": "C:\\npm", "freed": GB, "method": DELETE}]})
        self.db.begin_operation(MOVE, "C:\\a", "D:\\a", 5, 1, FAILED)
        page = self.window.pages["History"]
        page.reload()
        self.assertIn("cleaning: 1.0 GB", page.report.get("1.0", "end"))
        view = page.actions.table.view
        for name, count in [("All actions", 2), ("Cleanups", 1), ("Moves and other changes", 1),
                            ("Failed or not finished", 1)]:
            page.filter.set(name)
            page._show_actions()
            self.assertEqual(len(view.get_children()), count, name)
        page.filter.set("Cleanups")
        page._show_actions()
        view.selection_set(view.get_children()[0])
        page.actions.report_selection()
        self.assertIn("1.0 GB from C:\\npm", page.details.cget("text"))
        with mock.patch.object(history_ui, "show_in_explorer") as shown:
            page.save_button.invoke()
        saved = shown.call_args[0][0]
        self.assertTrue(saved.startswith(str(self.dir / "data" / "reports")))
        self.assertTrue(os.path.exists(saved))

    def test_shorter_history_needs_confirmation(self):
        page = self.window.pages["Settings"]
        for answer, days in ((False, 365), (True, 90)):
            page.keep.set("90 days")
            with mock.patch.object(settings_ui.messagebox, "askokcancel",
                                   return_value=answer) as asked:
                page._keep_chosen()
            asked.assert_called_once()
            self.assertEqual(self.settings["history_retention_days"], days)
        self.assertEqual(page.keep.get(), "90 days")


if __name__ == "__main__":
    unittest.main()
