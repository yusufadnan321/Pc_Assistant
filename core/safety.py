"""Rules on what may be moved, copied, renamed or organised, and where to.

Every operation is checked here when it is planned and again just before it runs.
"""
from __future__ import annotations

import os
import re
import winreg
from pathlib import Path

from core import classifier as c
from core.app_paths import PROJECT_ROOT
from core.drive_manager import DRIVE_REMOTE, drive_type
from core.winfile import long_path

OWN_FOLDER = str(PROJECT_ROOT)
_LINK_TAG = 0x20000000
_RESERVED = {"con", "prn", "aux", "nul", *(f"{d}{n}" for d in ("com", "lpt") for n in range(10))}
_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
_UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
# Registry value -> name people use
_KNOWN = {
    "Desktop": "desktop", "Personal": "documents", "My Pictures": "pictures",
    "My Music": "music", "My Video": "videos",
    "{374DE290-123F-4565-9164-39C4925E467B}": "downloads",
    "AppData": "appdata", "Local AppData": "local appdata", "Favorites": "favorites",
    "Start Menu": "start menu",
}
_PROFILE_FOLDERS = {
    "desktop", "documents", "pictures", "music", "videos", "downloads", "appdata", "onedrive",
    "favorites", "contacts", "links", "searches", "saved games", "3d objects"}
_NEVER_MOVED = (c.SYSTEM, c.INSTALLED, c.INSTALLER_CACHE, c.APP_DATA, c.UPDATES, c.OLD_WINDOWS,
                c.RECYCLE_BIN, c.TEMP, c.APP_CACHE, c.BROWSER_CACHE)
PROJECT_MARKERS = {
    ".git", ".svn", ".hg", ".vs", ".idea", ".vscode", "package.json", "pyproject.toml",
    "requirements.txt", "cargo.toml", "go.mod", "pom.xml", "build.gradle", "composer.json",
    "makefile", "cmakelists.txt", "source.properties",
}


class Refused(Exception):
    """The operation is not allowed. The message is for the user."""


def is_same_or_inside(path: str, folder: str) -> bool:
    path, folder = path.lower().rstrip("\\"), folder.lower().rstrip("\\")
    return path == folder or path.startswith(folder + "\\")


def is_link(path: str) -> bool:
    return bool(os.stat(long_path(path), follow_symlinks=False).st_reparse_tag & _LINK_TAG)


def resolve(path: str) -> str:
    """Real absolute path of something that exists on a drive of this PC."""
    path = path.strip().strip('"')
    if not re.match(r"[A-Za-z]:[\\/]", path):
        raise Refused("Give a full path that starts with a drive, such as D:\\Projects.")
    if drive_type(path[:2]) == DRIVE_REMOTE:
        raise Refused("Network drives are not used by this offline app.")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("Its name has damaged characters that this app cannot record. Rename it "
                      "in Explorer first.") from None
    if "\0" in path:
        raise Refused("This is not a valid path.")
    path = os.path.abspath(path)
    try:
        if is_link(path):
            raise Refused(f"{path} is a link to another place. Choose the real folder.")
        real = os.path.realpath(path, strict=True)
    except OSError as exc:
        raise Refused(f"{path} cannot be opened: {exc.strerror or exc}") from exc
    real = real.removeprefix("\\\\?\\")
    if not re.match(r"[A-Za-z]:\\", real) or drive_type(real[:2]) == DRIVE_REMOTE:
        raise Refused(f"{path} is not on a drive of this PC.")
    return real[0].upper() + real[1:]


def check_not_redirected(path: str) -> None:
    """Refuse if the path, or a folder above it, was replaced by a link since it was
    resolved. What it now leads to is not what the user agreed to."""
    if os.path.normcase(resolve(path)) != os.path.normcase(path):
        raise Refused(f"{path} now leads to another place. Nothing was done there.")


def check_name(name: str) -> str:
    """A valid new file or folder name, or Refused."""
    name = name.strip()
    if not name or name in (".", ".."):
        raise Refused("Type a name.")
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', name):
        raise Refused('A name cannot contain \\ / : * ? " < > |')
    if name.endswith(".") or len(name) > 200:
        raise Refused("A name cannot end with a dot or be longer than 200 characters.")
    if name.split(".")[0].strip().lower() in _RESERVED:
        raise Refused(f"Windows reserves the name {name}.")
    return name


def known_folders() -> dict[str, str]:
    """Where Windows currently keeps Documents, Downloads and so on."""
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_FOLDERS) as key:
            for value, name in _KNOWN.items():
                try:
                    found[name] = os.path.normpath(
                        os.path.expandvars(winreg.QueryValueEx(key, value)[0]))
                except OSError:
                    continue
    except OSError:
        pass
    return found


def installed_programs() -> list[tuple[str, str]]:
    """(name, folder) of programs that told Windows where they are installed."""
    found = []
    for hive, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                       (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                       (winreg.HKEY_CURRENT_USER, 0)):
        try:
            root = winreg.OpenKey(hive, _UNINSTALL, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                        values = {}
                        for name in ("DisplayName", "InstallLocation", "DisplayIcon"):
                            try:
                                values[name] = str(winreg.QueryValueEx(key, name)[0])
                            except OSError:
                                values[name] = ""
                except OSError:
                    continue
                folder = values["InstallLocation"].strip(' "')
                if not folder:
                    icon = values["DisplayIcon"].split(",")[0].strip(' "')
                    folder = os.path.dirname(icon)
                # Ignore entries as broad as a drive.
                if re.match(r"[A-Za-z]:[\\/][^\\/]", folder):
                    found.append((values["DisplayName"] or "a program",
                                  os.path.normpath(folder)))
    return found


def _check_own_folder(path: str) -> None:
    if is_same_or_inside(path, OWN_FOLDER) or is_same_or_inside(OWN_FOLDER, path):
        raise Refused("This is, or contains, the folder this app runs from.")


def _parts(path: str) -> list[str]:
    return [p for p in path[3:].lower().split("\\") if p]


def check_can_leave(path: str) -> None:
    """Raise Refused if moving or renaming this item could break something."""
    parts = _parts(path)
    if not parts:
        raise Refused("A whole drive cannot be moved or renamed.")
    _check_own_folder(path)
    known = {os.path.normcase(p) for p in known_folders().values()}
    in_profile = parts[0] == "users"
    if os.path.normcase(path) in known or (
            in_profile and len(parts) == 3 and parts[2] in _PROFILE_FOLDERS):
        raise Refused(
            "Windows and programs expect this folder where it is. To relocate it, open its "
            "Properties in Explorer and use the Location tab, if it has one. You can move "
            "folders and files inside it.")
    if in_profile and len(parts) <= 2:
        raise Refused("User profile folders cannot be moved by hand.")
    if in_profile and len(parts) >= 3 and parts[2].startswith("."):
        raise Refused("Programs keep their settings in this folder and expect it here.")
    # Judged both as a folder and as a file, and refused if either is protected.
    rule = next((r for r in (c.classify_path(path, True), c.classify_path(path, False))
                 if r in _NEVER_MOVED), None)
    if rule is None and ("appdata" in parts[2:3] or parts[0] == "programdata"):
        rule = c.APP_DATA
    if rule:
        raise Refused(f"{rule.category}: {rule.advice}")
    for folder in known:
        if is_same_or_inside(folder, path):
            raise Refused(f"It contains {folder}, which Windows uses.")

    for name, folder in installed_programs():
        if is_same_or_inside(folder, path) or is_same_or_inside(path, folder):
            raise Refused(f"It seems to belong to the installed program {name}. Uninstall it "
                          "and reinstall it on the other drive instead.")
    for name, value in os.environ.items():
        for entry in value.split(";"):
            entry = entry.strip(' "')
            if re.match(r"[A-Za-z]:\\", entry) and is_same_or_inside(entry, path):
                raise Refused(f"The Windows setting {name} points to {entry}. Programs would "
                              "stop finding it.")


def check_can_copy(path: str) -> None:
    if not _parts(path):
        raise Refused("A whole drive cannot be copied.")
    if is_same_or_inside(OWN_FOLDER, path):
        raise Refused("It contains the folder this app runs from.")
    rule = c.classify_path(path, os.path.isdir(long_path(path)))
    if rule in (c.SYSTEM, c.RECYCLE_BIN):
        raise Refused(f"{rule.category}: {rule.advice}")


def check_can_receive(folder: str) -> None:
    """Raise Refused unless user files may be put in this folder."""
    if not os.path.isdir(long_path(folder)):
        raise Refused(f"{folder} is not a folder.")
    parts = _parts(folder)
    if parts:
        if is_same_or_inside(folder, OWN_FOLDER):
            raise Refused("This folder belongs to this app.")
        rule = c.classify_path(folder, True)
        if rule in _NEVER_MOVED or "appdata" in parts[2:3] or parts == ["users"]:
            raise Refused(f"Files should not be put in {folder}, which belongs to Windows or "
                          "to programs.")


def check_can_organise(folder: str) -> None:
    if not os.path.isdir(long_path(folder)):
        raise Refused(f"{folder} is not a folder.")
    # Its files move into subfolders, so standard folders such as Downloads are fine.
    if os.path.normcase(folder) not in {
            os.path.normcase(p) for n, p in known_folders().items()
            if n in ("desktop", "documents", "pictures", "music", "videos", "downloads")}:
        check_can_leave(folder)
    if c.classify_path(folder, True) is c.DEVELOPMENT:
        raise Refused("Development files must stay where their tools put them.")
    names = {n.lower() for n in os.listdir(long_path(folder))}
    marker = names & PROJECT_MARKERS
    if marker:
        raise Refused(f"It looks like a software project (it contains {min(marker)}). "
                      "Sorting its files would break it.")


def shortcuts_to(path: str) -> list[str]:
    """Names of desktop, Start menu and taskbar shortcuts that point to or into `path`."""
    folders = [os.path.expandvars(p) for p in (
        r"%USERPROFILE%\Desktop", r"%PUBLIC%\Desktop",
        r"%APPDATA%\Microsoft\Windows\Start Menu",
        r"%PROGRAMDATA%\Microsoft\Windows\Start Menu",
        r"%APPDATA%\Microsoft\Internet Explorer\Quick Launch")]
    folders.append(known_folders().get("desktop", ""))
    text = path.lower()
    needles = [(text + end).encode(encoding, "replace")
               for end in ("\\", "\0") for encoding in ("utf-16-le", "mbcs")]
    found = set()
    for folder in filter(None, set(folders)):
        for shortcut in Path(folder).rglob("*.lnk"):
            try:
                if shortcut.stat().st_size > 100_000:
                    continue
                data = shortcut.read_bytes().lower()
            except OSError:
                continue
            if any(needle in data for needle in needles):
                found.add(shortcut.stem)
    return sorted(found)
