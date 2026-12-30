"""Where the application keeps its data: always inside its own folder."""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.drive_manager import system_drive

# In the packaged program the code is inside the .exe, so its folder counts instead.
FROZEN = getattr(sys, "frozen", False)
PROJECT_ROOT = Path(sys.executable if FROZEN else __file__).resolve().parent
if not FROZEN:
    PROJECT_ROOT = PROJECT_ROOT.parent
ICON = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)) / "assets" / "app.ico"


class StorageLocationError(Exception):
    """Application data would end up somewhere it must not."""


@dataclass(frozen=True)
class AppPaths:
    root: Path = PROJECT_ROOT

    @property
    def settings_file(self) -> Path:
        return self.root / "config" / "settings.json"

    @property
    def database_file(self) -> Path:
        return self.root / "data" / "assistant.db"

    @property
    def log_file(self) -> Path:
        return self.root / "logs" / "app.log"

    @property
    def temp_dir(self) -> Path:
        return self.root / "data" / "tmp"

    @property
    def reports_dir(self) -> Path:
        return self.root / "data" / "reports"

    def locations(self) -> list[tuple[str, Path]]:
        return [
            ("Settings", self.settings_file),
            ("Database", self.database_file),
            ("Logs", self.log_file.parent),
            ("Saved reports", self.reports_dir),
            ("Temporary files", self.temp_dir),
        ]

    @property
    def on_windows_drive(self) -> bool:
        return self.root.resolve().drive.upper() == system_drive()

    def check(self) -> None:
        """Raise if a link would send data to the Windows drive although the app is not there.

        An app folder on the Windows drive itself is allowed, as many PCs have no other
        drive; the first start then says so and asks.
        """
        if self.on_windows_drive:
            return
        forbidden = system_drive()
        for name, path in self.locations():
            real = path.resolve()
            if real.drive.upper() == forbidden:
                raise StorageLocationError(
                    f"{name} would be stored on the Windows drive:\n{real}\n\n"
                    "Remove the link that leads there.")

    def prepare(self) -> None:
        """Create the folders and send this process's temporary files there."""
        self.check()
        for folder in (self.settings_file.parent, self.log_file.parent, self.temp_dir):
            folder.mkdir(parents=True, exist_ok=True)
        os.environ["TEMP"] = os.environ["TMP"] = str(self.temp_dir)
        tempfile.tempdir = str(self.temp_dir)
