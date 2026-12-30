"""JSON settings: validated on load, written atomically."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULTS = {
    "location_confirmed": False,
    "theme": "dark",
    "history_retention_days": 365,
    "monitoring_enabled": False,
    "monitoring_interval_minutes": 15,
    "alert_change_gb": 2,
    "alert_low_gb": 5,
}


def _valid(key: str, value: object) -> bool:
    if key in ("location_confirmed", "monitoring_enabled"):
        return isinstance(value, bool)
    if key == "theme":
        return value in ("dark", "light")
    if key == "history_retention_days":
        return type(value) is int and 7 <= value <= 3650
    if key == "monitoring_interval_minutes":
        return type(value) is int and 5 <= value <= 1440
    if key in ("alert_change_gb", "alert_low_gb"):
        return type(value) is int and 1 <= value <= 1000
    return False


class Settings:
    def __init__(self, path: Path):
        self._path = path
        self._values = dict(DEFAULTS)
        self._load()

    def _load(self) -> None:
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("Settings unreadable, using defaults: %s", exc)
            return
        if not isinstance(stored, dict):
            log.warning("Settings file has the wrong structure, using defaults")
            return
        for key, value in stored.items():
            if _valid(key, value):
                self._values[key] = value
            else:
                log.warning("Ignoring invalid setting: %s", key)

    def __getitem__(self, key: str):
        return self._values[key]

    def update(self, key: str, value: object) -> None:
        """Save a setting. On a write error the old value stays in effect."""
        if not _valid(key, value):
            raise ValueError(f"Invalid value for setting {key!r}: {value!r}")
        values = {**self._values, key: value}
        temporary = self._path.with_suffix(".json.new")
        temporary.write_text(json.dumps(values, indent=2), encoding="utf-8")
        os.replace(temporary, self._path)
        self._values = values
