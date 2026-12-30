"""Monitoring page, the timer behind it, and the notice shown for a warning."""
from __future__ import annotations

import ctypes
import logging
import sqlite3
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import messagebox, ttk

from core.drive_manager import format_size
from core.monitor import GB, WATCHED, Event, Limits
from core.storage_history import format_time
from gui.investigation import ChangeList
from gui.theme import FONT

log = logging.getLogger(__name__)

INTERVALS = {5: "5 minutes", 15: "15 minutes", 30: "30 minutes", 60: "1 hour"}
CHANGES = {n: f"{n} GB" for n in (1, 2, 5, 10, 20)}
LIMITS = CHANGES
PERIODS = {"Last day": 1, "Last 7 days": 7, "Last 30 days": 30, "Last year": 365}
NOTICE_LINES = 4


class MonitorSession:
    """The timer. When monitoring is off there is no timer and nothing runs."""

    def __init__(self, app):
        self.app = app
        self.timer = None
        self.next_at = 0.0
        self.last_at = 0.0
        self.notice: Notice | None = None
        self._told: list[str] = []

    @property
    def enabled(self) -> bool:
        return self.app.settings["monitoring_enabled"]

    @property
    def limits(self) -> Limits | None:
        """What to compare with during a drive check, or None if monitoring is off."""
        s = self.app.settings
        return Limits(s["alert_change_gb"] * GB, s["alert_low_gb"] * GB) if self.enabled else None

    def restart(self, check_now: bool = True) -> None:
        """Apply the current settings."""
        if self.timer:
            self.app.after_cancel(self.timer)
            self.timer = None
        if not self.enabled:
            self.last_at = 0.0
            return
        if check_now:
            self._tick()
        else:
            self._wait(self.app.settings["monitoring_interval_minutes"] * 60)

    def _wait(self, seconds: float) -> None:
        self.next_at = time.time() + seconds
        self.timer = self.app.after(int(seconds * 1000), self._tick)

    def _tick(self) -> None:
        self.timer = None
        if self.app.refresh_drives():
            self._wait(self.app.settings["monitoring_interval_minutes"] * 60)
        else:
            self._wait(2)       # another check is still running

    def received(self, events: list[Event] | None, checked_at: float) -> None:
        """Take in a finished check. Events is None if it was made with monitoring off."""
        if events is None or not self.enabled:
            return
        self.last_at = checked_at
        news = [f"{e.message}" for e in events if e.notify]
        if news:
            if not (self.notice and self.notice.winfo_exists()):
                self._told = []
            else:
                self.notice.destroy()
            self._told = (self._told + news)[-NOTICE_LINES:]
            self.notice = Notice(self.app, self._told)


def _work_area() -> wintypes.RECT:
    """The main screen without the taskbar."""
    area = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)
    return area


class Notice(tk.Toplevel):
    """A small window in the corner of the screen. It takes no focus and waits for no answer."""

    def __init__(self, app, lines: list[str]):
        super().__init__(app)
        self._app = app
        px, p = app.px, app.palette
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(background=p["accent"])
        body = ttk.Frame(self, padding=px(14))
        body.pack(fill="both", expand=True, padx=px(2), pady=px(2))
        ttk.Label(body, text="Local PC Assistant: storage warning",
                  style="Heading.TLabel").pack(anchor="w")
        self.text = ttk.Label(body, text="\n\n".join(lines), justify="left",
                              wraplength=px(340))
        self.text.pack(anchor="w", pady=px(8))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right")
        self.look_button = ttk.Button(buttons, text="Investigate", command=self._look)
        self.look_button.pack(side="right", padx=px(8))
        self.update_idletasks()
        area = _work_area()
        self.geometry(f"+{area.right - self.winfo_reqwidth() - px(16)}"
                      f"+{area.bottom - self.winfo_reqheight() - px(16)}")
        self.deiconify()

    def _look(self) -> None:
        self.destroy()
        self._app.deiconify()
        self._app.lift()
        self._app.show_page("Storage Investigation")


def _step(span: float) -> float:
    """A round distance between grid lines, for about four of them."""
    rough = max(span, 1024 ** 2) / 4
    unit = GB if rough >= GB / 10 else 1024 ** 2
    power = 0.1 if unit == GB else 1.0
    while True:
        for factor in (1, 2, 5):
            if factor * power * unit >= rough:
                return factor * power * unit
        power *= 10


class FreeSpaceChart(tk.Canvas):
    """Free space of one drive over time. Hover to read a point."""

    def __init__(self, parent, app):
        self._px, self._palette = app.px, app.palette
        super().__init__(parent, background=app.palette["card"], highlightthickness=0,
                         height=app.px(130))
        self.readings: list[tuple[int, int]] = []
        self.points: list[tuple[float, float]] = []
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", lambda e: self._hover(e.x))
        self.bind("<Leave>", lambda _e: self.delete("hover"))

    def show(self, readings: list[tuple[int, int]]) -> None:
        self.readings = readings
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        self.points = []
        px, p, r = self._px, self._palette, self.readings
        width, height = self.winfo_width(), self.winfo_height()
        if width < px(200) or height < px(80):
            return
        muted = {"fill": p["muted"], "font": (FONT, 9)}
        if not r:
            self.create_text(width / 2, height / 2, text="No readings in this period yet.",
                             **muted)
            return
        left, right, top, bottom = px(70), width - px(24), px(24), height - px(26)
        low, high = min(f for _t, f in r), max(f for _t, f in r)
        step = _step(high - low)
        low = low // step * step
        high = max((high // step + 1) * step, low + step)
        first, last = r[0][0], r[-1][0]
        span = max(last - first, 1)

        def x(at): return left + (right - left) * ((at - first) / span if last > first else .5)
        def y(free): return bottom - (bottom - top) * (free - low) / (high - low)

        line = low
        while line <= high + step / 2:
            self.create_line(left, y(line), right, y(line), fill=p["track"])
            self.create_text(left - px(8), y(line), anchor="e", text=format_size(int(line)),
                             **muted)
            line += step
        self.points = [(x(at), y(free)) for at, free in r]
        ticks = [(first, "nw"), ((first + last) // 2, "n"), (last, "ne")] if (
            last - first >= 60) else [(first, "n")]
        for at, anchor in ticks:
            self.create_text(x(at), bottom + px(6), anchor=anchor, text=format_time(at), **muted)
        if len(self.points) > 1:
            self.create_line(*[v for point in self.points for v in point], fill=p["accent"],
                             width=px(2), joinstyle="round", capstyle="round")
        self._dot(*self.points[-1])
        self.create_text(left, px(6), anchor="nw", text="Free space", **muted)

    def _dot(self, x: float, y: float, tag: str = "") -> None:
        size = self._px(4)
        self.create_oval(x - size, y - size, x + size, y + size, tags=tag,
                         fill=self._palette["accent"], outline=self._palette["card"],
                         width=self._px(2))

    def _hover(self, x: int) -> None:
        self.delete("hover")
        if not self.points:
            return
        px, p = self._px, self._palette
        index = min(range(len(self.points)), key=lambda i: abs(self.points[i][0] - x))
        at, free = self.readings[index]
        point = self.points[index]
        self.create_line(point[0], px(24), point[0], self.winfo_height() - px(26),
                         fill=p["muted"], tags="hover")
        self._dot(*point, "hover")
        on_left = point[0] > self.winfo_width() / 2
        text = self.create_text(
            point[0] + (-px(14) if on_left else px(14)), px(32),
            anchor="ne" if on_left else "nw", fill=p["text"], font=(FONT, 10), tags="hover",
            text=f"{format_size(free)} free\n{format_time(at)}")
        x1, y1, x2, y2 = self.bbox(text)
        box = self.create_rectangle(x1 - px(6), y1 - px(4), x2 + px(6), y2 + px(4),
                                    fill=p["selected"], outline=p["track"], tags="hover")
        self.tag_lower(box, text)


class MonitoringPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self._serials: dict[str, str] = {}
        px = app.px
        ttk.Label(self, text="Monitoring", style="Title.TLabel").pack(anchor="w")
        ttk.Label(self, style="Muted.TLabel", text=(
            "Only reads free space, never files. Runs while this app is open or minimised.")
            ).pack(anchor="w", pady=(px(2), px(6)))

        self.enabled = tk.BooleanVar(self, app.settings["monitoring_enabled"])
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.switch = ttk.Checkbutton(
            row, text="Check free space every", variable=self.enabled,
            command=lambda: self._save("monitoring_enabled", self.enabled.get()))
        self.switch.pack(side="left")
        self.interval = self._choice(row, "monitoring_interval_minutes", INTERVALS)
        self.now_button = ttk.Button(row, text="Check now", command=app.refresh_drives)
        self.now_button.pack(side="right")
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(px(4), px(10)))
        ttk.Label(row, text="Warn me when a drive loses").pack(side="left")
        self.change = self._choice(row, "alert_change_gb", CHANGES)
        ttk.Label(row, text="in a day, or the Windows drive has less than").pack(side="left")
        self.low = self._choice(row, "alert_low_gb", LIMITS)
        ttk.Label(row, text="free").pack(side="left")
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.drive = ttk.Combobox(bar, state="readonly", width=8)
        self.drive.pack(side="left")
        self.period = ttk.Combobox(bar, state="readonly", width=14, values=list(PERIODS))
        self.period.set("Last 7 days")
        self.period.pack(side="left", padx=px(8))
        self.status = ttk.Label(bar, style="Muted.TLabel")
        self.status.pack(side="left", padx=px(4))
        for box in (self.drive, self.period):
            box.bind("<<ComboboxSelected>>", lambda _e: self._show_chart())
        self.chart = FreeSpaceChart(self, app)
        self.chart.pack(fill="x", pady=(px(8), px(8)))

        self.details = ttk.Label(self, justify="left", anchor="nw")
        self.details.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.details.bind("<Configure>",
                          lambda e: self.details.configure(wraplength=e.width))
        self.events = ChangeList(self, px, [
            ("Noticed", 330, "w", lambda e: e.message, lambda e: e.message),
            ("Kind", 110, "w", lambda e: e.kind, lambda e: e.kind),
            ("Free", 90, "e", lambda e: e.free, lambda e: format_size(e.free)),
            ("When", 125, "w", lambda e: e.at, lambda e: format_time(e.at))], self._select)
        self.events.sort("When")
        self.events.pack(fill="both", expand=True)
        self.bind("<Map>", lambda _e: self.reload())

    def _choice(self, parent, setting: str, names: dict[int, str]) -> ttk.Combobox:
        value = self._app.settings[setting]
        names = names if value in names else {**names, value: f"{value} (custom)"}
        box = ttk.Combobox(parent, state="readonly", width=max(map(len, names.values())),
                           values=list(names.values()))
        box.set(names[value])
        box.pack(side="left", padx=self._app.px(8))
        values = {name: number for number, name in names.items()}
        box.bind("<<ComboboxSelected>>", lambda _e: self._save(setting, values[box.get()]))
        return box

    def _save(self, setting: str, value) -> None:
        try:
            self._app.settings.update(setting, value)
        except OSError as exc:
            log.error("Could not save settings: %s", exc)
            messagebox.showerror("Local PC Assistant",
                                 f"The setting could not be saved:\n{exc}", parent=self)
            self.enabled.set(self._app.settings["monitoring_enabled"])
            return
        self._app.monitor.restart()
        self._show_status()

    def set_drives(self, drives) -> None:
        self._serials = {d.letter: d.serial for d in drives
                         if d.available and d.kind in WATCHED}
        self.drive.configure(values=list(self._serials))
        if self.drive.get() not in self._serials:
            self.drive.set(next((d.letter for d in drives if d.is_system),
                                next(iter(self._serials), "")))
        if self.winfo_ismapped():
            self.reload()

    def reload(self) -> None:
        self._show_status()
        self._show_chart()
        try:
            self.events.show(self._app.database.events())
        except sqlite3.Error as exc:
            self._fail(exc)

    def _show_status(self) -> None:
        monitor = self._app.monitor
        if not monitor.enabled:
            text = "Monitoring is off. Nothing runs in the background."
        else:
            text = "Monitoring is on. "
            if monitor.last_at:
                text += f"Last check {time.strftime('%H:%M', time.localtime(monitor.last_at))}. "
            text += f"Next check {time.strftime('%H:%M', time.localtime(monitor.next_at))}."
        self.status.configure(text=text)

    def _show_chart(self) -> None:
        letter = self.drive.get()
        if letter not in self._serials:
            self.chart.show([])
            return
        since = int(time.time()) - PERIODS[self.period.get()] * 86400
        try:
            readings = self._app.database.drive_readings(letter, self._serials[letter], since)
        except sqlite3.Error as exc:
            self._fail(exc)
            return
        self.chart.show([(at, free) for at, _total, free in readings])

    def _fail(self, exc: Exception) -> None:
        log.error("Could not read history: %s", exc)
        self.status.configure(text=f"The saved history could not be read: {exc}")

    def _select(self, event: Event | None) -> None:
        self.details.configure(text=(event.message if event else
                                     "Select a row to read it in full."))
