"""Settings page: theme choice and where application data is stored."""
import tkinter as tk
from tkinter import messagebox, ttk

PERIODS = {90: "90 days", 365: "1 year", 730: "2 years"}


class SettingsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=app.px(24))
        px = app.px
        ttk.Label(self, text="Settings", style="Title.TLabel").pack(anchor="w")

        ttk.Label(self, text="Theme", style="Heading.TLabel").pack(
            anchor="w", pady=(px(20), px(4)))
        self._theme = tk.StringVar(self, app.settings["theme"])
        for name in ("dark", "light"):
            ttk.Radiobutton(self, text=name.capitalize(), value=name,
                            variable=self._theme,
                            command=lambda: app.change_theme(self._theme.get())
                            ).pack(anchor="w", pady=px(2))

        ttk.Label(self, text="Where this app stores its data",
                  style="Heading.TLabel").pack(anchor="w", pady=(px(20), px(4)))
        grid = ttk.Frame(self)
        grid.pack(anchor="w")
        for row, (name, path) in enumerate(app.paths.locations()):
            ttk.Label(grid, text=name, style="Muted.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, px(24)), pady=px(2))
            ttk.Label(grid, text=str(path)).grid(row=row, column=1, sticky="w")
        ttk.Label(self, style="Muted.TLabel", text="Nothing is sent over a network.").pack(
            anchor="w", pady=(px(8), 0))

        ttk.Label(self, text="Keep history for", style="Heading.TLabel").pack(
            anchor="w", pady=(px(20), px(4)))
        self._app = app
        self.keep = ttk.Combobox(self, state="readonly", width=12,
                                 values=list(PERIODS.values()))
        self.keep.pack(anchor="w")
        self.keep.bind("<<ComboboxSelected>>", lambda _e: self._keep_chosen())
        self._show_keep()
        ttk.Label(self, style="Muted.TLabel", text=(
            "Drive readings, scans, warnings and the list of actions.")).pack(
                anchor="w", pady=(px(6), 0))

    def _show_keep(self) -> None:
        days = self._app.settings["history_retention_days"]
        self.keep.set(PERIODS.get(days, f"{days} days"))

    def _keep_chosen(self) -> None:
        days = next(d for d, name in PERIODS.items() if name == self.keep.get())
        shorter = days < self._app.settings["history_retention_days"]
        if not shorter or messagebox.askokcancel(
                "Local PC Assistant", f"This app's own history older than {PERIODS[days]} will "
                "be deleted for good. Your files are not affected. Continue?", parent=self,
                default="cancel"):
            try:
                self._app.settings.update("history_retention_days", days)
            except OSError as exc:
                messagebox.showerror("Local PC Assistant",
                                     f"The setting could not be saved:\n{exc}", parent=self)
        self._show_keep()
