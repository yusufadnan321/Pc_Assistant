"""Dashboard page: one card per drive, plus details of the selected drive."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

from core.drive_manager import CRITICAL, WARNING, DriveInfo, format_size
from gui.theme import FONT


class DriveCard(tk.Frame):
    def __init__(self, parent, drive: DriveInfo, palette: dict, px, on_select):
        super().__init__(parent, background=palette["card"], takefocus=True,
                         highlightthickness=px(2), cursor="hand2",
                         highlightbackground=palette["card"],
                         highlightcolor=palette["accent"],
                         padx=px(16), pady=px(12))
        self.drive = drive
        self._palette = palette
        colour = palette[drive.status]

        top = tk.Frame(self)
        top.pack(fill="x")
        name = f"{drive.label or drive.kind} ({drive.letter})"
        if drive.is_system:
            name += "  –  Windows drive"
        tk.Label(top, text=name, font=(FONT, 12, "bold"),
                 foreground=palette["text"]).pack(side="left")
        tk.Label(top, text=drive.status, font=(FONT, 11, "bold"),
                 foreground=colour).pack(side="right")

        if drive.available:
            self._bar = tk.Canvas(self, height=px(12), highlightthickness=0)
            self._bar.pack(fill="x", pady=px(8))
            self._bar.bind("<Configure>", lambda e: self._draw_bar(e, colour))
            bottom = tk.Frame(self)
            bottom.pack(fill="x")
            tk.Label(bottom, foreground=palette["text"], font=(FONT, 10),
                     text=f"{format_size(drive.free)} free of "
                          f"{format_size(drive.total)}").pack(side="left")
            tk.Label(bottom, foreground=palette["muted"], font=(FONT, 10),
                     text=f"{format_size(drive.used)} used "
                          f"({drive.percent_used:.1f}%)").pack(side="right")
        else:
            tk.Label(self, text=drive.error or "No capacity information.",
                     foreground=palette["muted"], font=(FONT, 10)
                     ).pack(anchor="w", pady=(px(6), 0))

        self.bind("<Return>", lambda _e: on_select(drive.letter))
        self.bind("<space>", lambda _e: on_select(drive.letter))
        for widget in self._widgets():
            widget.bind("<Button-1>", lambda _e: on_select(drive.letter))
        self.set_selected(False)

    def _widgets(self) -> list[tk.Widget]:
        found = [self]
        for widget in found:
            found.extend(widget.winfo_children())
        return found

    def _draw_bar(self, event, colour: str) -> None:
        self._bar.delete("all")
        self._bar.create_rectangle(0, 0, event.width, event.height, width=0,
                                   fill=self._palette["track"])
        self._bar.create_rectangle(
            0, 0, event.width * self.drive.percent_used / 100, event.height,
            width=0, fill=colour)

    def set_selected(self, selected: bool) -> None:
        background = self._palette["selected" if selected else "card"]
        for widget in self._widgets():
            widget.configure(background=background)


class DashboardPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        self._app = app
        self.cards: dict[str, DriveCard] = {}
        self.selected: str | None = None
        self._advanced = False
        px = app.px

        header = ttk.Frame(self)
        header.pack(fill="x")
        ttk.Label(header, text="Dashboard", style="Title.TLabel").pack(side="left")
        self.refresh_button = ttk.Button(header, text="Refresh (F5)",
                                         command=app.refresh_drives)
        self.refresh_button.pack(side="right")
        self._updated = ttk.Label(self, text="Checking drives…", style="Muted.TLabel")
        self._updated.pack(anchor="w", pady=(px(2), px(8)))
        self._alert = ttk.Label(self, style="Alert.TLabel", justify="left")
        self._alert.pack(anchor="w", fill="x", pady=(0, px(8)))
        self._alert.bind("<Configure>",
                         lambda e: self._alert.configure(wraplength=e.width))

        # Packed before the list so the list, not the details, shrinks.
        self._details = ttk.Frame(self)
        self._details.pack(side="bottom", fill="x", pady=(px(12), 0))

        area = ttk.Frame(self)
        area.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(area, highlightthickness=0,
                                 background=app.palette["bg"], height=px(120))
        scrollbar = ttk.Scrollbar(area, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        self._list = ttk.Frame(self._canvas)
        window = self._canvas.create_window(0, 0, anchor="nw", window=self._list)
        self._list.bind("<Configure>", lambda _e: self._canvas.configure(
            scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(
            window, width=e.width - px(8)))
        self.bind("<Map>", lambda _e: self.bind_all("<MouseWheel>", self._on_wheel))
        self.bind("<Unmap>", lambda _e: self.unbind_all("<MouseWheel>"))

    def _on_wheel(self, event) -> None:
        if self._list.winfo_height() > self._canvas.winfo_height():
            self._canvas.yview_scroll(-event.delta // 120, "units")

    def set_busy(self, busy: bool) -> None:
        self.refresh_button.state(["disabled" if busy else "!disabled"])

    def show_error(self, message: str) -> None:
        self._alert.configure(text=message)

    def show_drives(self, drives: list[DriveInfo], checked_at: float) -> None:
        for card in self.cards.values():
            card.destroy()
        self.cards = {}
        for drive in drives:
            card = DriveCard(self._list, drive, self._app.palette, self._app.px,
                             self.select)
            card.pack(fill="x", pady=(0, self._app.px(10)))
            self.cards[drive.letter] = card

        self._updated.configure(
            text=f"{len(drives)} drive(s) found. Last checked at "
                 + time.strftime("%H:%M:%S", time.localtime(checked_at)))
        self._alert.configure(text="\n".join(
            f"{d.letter} is {'critically' if d.status == CRITICAL else 'getting'} full: "
            f"only {format_size(d.free)} free."
            for d in drives if d.status in (CRITICAL, WARNING)))

        if self.selected not in self.cards:
            self.selected = next((d.letter for d in drives if d.is_system), None)
        self.select(self.selected)

    def select(self, letter: str | None) -> None:
        self.selected = letter
        for card in self.cards.values():
            card.set_selected(card.drive.letter == letter)
        self._show_details()

    def _toggle_advanced(self) -> None:
        self._advanced = not self._advanced
        self._show_details()

    def _show_details(self) -> None:
        for child in self._details.winfo_children():
            child.destroy()
        card = self.cards.get(self.selected)
        if card is None:
            return
        drive, px = card.drive, self._app.px
        header = ttk.Frame(self._details)
        header.pack(fill="x")
        ttk.Label(header, text=f"Selected drive: {drive.letter}",
                  style="Heading.TLabel").pack(side="left")
        ttk.Button(header, command=self._toggle_advanced,
                   text="Hide advanced details" if self._advanced
                   else "Show advanced details").pack(side="right")
        ttk.Button(header, text="Scan this drive",
                   state="normal" if drive.available else "disabled",
                   command=lambda: self._app.scan_place(drive.letter + "\\")).pack(side="right", padx=px(8))
        if not self._advanced:
            return
        grid = ttk.Frame(self._details)
        grid.pack(fill="x", pady=(px(8), 0))
        rows = [
            ("Drive type", drive.kind),
            ("File system", drive.filesystem or "Unknown"),
            ("Volume serial", drive.serial or "Unknown"),
        ]
        if drive.available:
            rows += [("Total", f"{drive.total:,} bytes"),
                     ("Used", f"{drive.used:,} bytes"),
                     ("Free", f"{drive.free:,} bytes")]
        for row, (name, value) in enumerate(rows):
            ttk.Label(grid, text=name, style="Muted.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, px(24)))
            ttk.Label(grid, text=value).grid(row=row, column=1, sticky="w")
