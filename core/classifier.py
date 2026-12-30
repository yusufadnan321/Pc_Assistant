"""Decides what a file or folder probably is, from its name and location only.

Paths are given as lower-case parts below the drive root:
C:\\Users\\Ann\\Downloads -> ("users", "ann", "downloads")
"""
from __future__ import annotations

from dataclasses import dataclass

LOW, MEDIUM, HIGH, FORBIDDEN = "Low", "Medium", "High", "Do not touch"


@dataclass(frozen=True)
class Rule:
    category: str
    risk: str               # of moving or deleting it
    advice: str
    review: bool = False    # worth listing as possibly unnecessary
    strong: bool = False    # everything inside is the same category


OTHER = Rule("Other", HIGH, "Purpose unknown. Check what it is before doing anything with it.")
SYSTEM = Rule("Windows system", FORBIDDEN,
              "Managed by Windows. Do not move or delete it.", strong=True)
INSTALLED = Rule("Installed applications", FORBIDDEN,
                 "Do not move or delete by hand. To free this space, uninstall the program "
                 "in Windows Settings, then reinstall it on another drive if you need it.",
                 strong=True)
APP_DATA = Rule("Application data", HIGH,
                "Settings and data used by programs. Leave it unless you know the program.")
PERSONAL = Rule("Personal files", HIGH,
                "Your own files. Keep them. Large ones may be suitable to move to another drive.")
DATABASE = Rule("Database files", HIGH,
                "Holds a program's data. Do not move or delete it by hand.")
TEMP = Rule("Temporary files", LOW,
            "Usually disposable once the programs using it are closed. Some may be in use.",
            review=True, strong=True)
LOOSE_TEMP = Rule("Temporary files", MEDIUM,
                  "Looks like a temporary or unfinished file. Check that no program or "
                  "download still needs it.", review=True)
APP_CACHE = Rule("Application cache", MEDIUM,
                 "Programs normally rebuild this. Prefer the program's own clear-cache option.",
                 review=True, strong=True)
BROWSER_CACHE = Rule("Browser cache", LOW,
                     "Clear it from the browser's privacy settings. Sites load slower at first.",
                     review=True, strong=True)
UPDATES = Rule("Windows update files", MEDIUM,
               "Remove only through Windows Settings > System > Storage > Temporary files.",
               review=True, strong=True)
OLD_WINDOWS = Rule("Previous Windows version", MEDIUM,
                   "Lets you go back to the earlier Windows version. Remove only through "
                   "Windows Settings > System > Storage > Temporary files.",
                   review=True, strong=True)
RECYCLE_BIN = Rule("Recycle Bin", MEDIUM,
                   "Files you deleted that still use space. Look through the Recycle Bin, "
                   "then empty it.", review=True, strong=True)
LOGS = Rule("Logs and crash reports", LOW,
            "Usually only needed to diagnose problems. Some may be in use.", review=True)
DOWNLOADS = Rule("Downloads", MEDIUM,
                 "Check for anything you want to keep. Suitable to move to another drive.",
                 review=True)
INSTALLERS = Rule("Installers and disk images", MEDIUM,
                  "Often not needed after installation, if you can download it again.",
                  review=True)
INSTALLER_CACHE = Rule("Installed applications", FORBIDDEN,
                       "Windows needs these files to repair or uninstall programs.",
                       strong=True)
BACKUPS = Rule("Backup files", HIGH,
               "May be your only copy of something. Open or verify it before deciding.",
               review=True)
DEVELOPMENT = Rule("Development files", MEDIUM,
                   "Tools, packages or project dependencies. Many can be downloaded again, but "
                   "projects stop working until they are. Use the tool's own cleanup command.",
                   review=True, strong=True)
VIRTUAL = Rule("Virtual machine files", HIGH,
               "A virtual disk (WSL, Docker, Hyper-V...) that can hold a whole system. Manage "
               "it only from the program that created it.", review=True)

_ROOT = {
    "windows": SYSTEM, "$recycle.bin": RECYCLE_BIN, "windows.old": OLD_WINDOWS,
    "$windows.~bt": UPDATES, "$windows.~ws": UPDATES, "$getcurrent": UPDATES,
    "system volume information": SYSTEM, "recovery": SYSTEM, "boot": SYSTEM, "efi": SYSTEM,
    "$winreagent": SYSTEM, "program files": INSTALLED, "program files (x86)": INSTALLED,
    "programdata": APP_DATA, "msocache": INSTALLER_CACHE,
}
_WINDOWS = {
    ("temp",): TEMP, ("softwaredistribution", "download"): UPDATES,
    ("logs",): LOGS, ("minidump",): LOGS, ("livekernelreports",): LOGS,
}
_PROGRAM_DATA = {
    ("package cache",): INSTALLER_CACHE,
    ("microsoft", "windows", "wer"): LOGS,
}
_USER = {  # below C:\Users\<name>
    ("appdata",): APP_DATA, ("downloads",): DOWNLOADS, ("documents",): PERSONAL,
    ("pictures",): PERSONAL, ("videos",): PERSONAL, ("music",): PERSONAL,
    ("desktop",): PERSONAL, ("onedrive",): PERSONAL, (".cache",): APP_CACHE,
    ("appdata", "local", "temp"): TEMP,
    ("appdata", "local", "programs"): INSTALLED,
    ("appdata", "local", "crashdumps"): LOGS,
    ("appdata", "local", "microsoft", "windows", "wer"): LOGS,
    ("appdata", "local", "microsoft", "windows", "inetcache"): BROWSER_CACHE,
    ("appdata", "local", "android", "sdk"): DEVELOPMENT,
    ("appdata", "local", "pip"): DEVELOPMENT,
    ("appdata", "local", "npm-cache"): DEVELOPMENT,
    ("appdata", "local", "yarn"): DEVELOPMENT,
    ("appdata", "local", "pnpm"): DEVELOPMENT,
    ("appdata", "roaming", "npm"): DEVELOPMENT,
}
_DEVELOPMENT_NAMES = {
    "node_modules", ".venv", "venv", "__pycache__", ".gradle", ".m2", ".nuget", ".npm",
    ".cargo", ".rustup", ".conda", "anaconda3", "miniconda3", ".pnpm-store", ".vscode",
    ".vscode-server", ".cursor", ".android", ".git",
}
_CACHE_NAMES = {
    "cache", "caches", "cache2", "code cache", "gpucache", "cacheddata", "cachestorage",
    "shadercache", "grshadercache", "dxcache", "glcache", "d3dscache", "dawncache",
    "cachedextensionvsixs", "component_crx_cache",
}
_BROWSERS = {"chrome", "edge", "firefox", "brave-browser", "chromium", "vivaldi",
             "opera software"}
_GAME_NAMES = {"steamapps", "epic games", "xboxgames"}

_SYSTEM_FILES = {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt",
                 "ntuser.dat", "usrclass.dat"}


def _by_extension(rule: Rule, names: str) -> dict[str, Rule]:
    return {"." + name: rule for name in names.split()}


_EXTENSIONS = {
    **_by_extension(VIRTUAL, "vhd vhdx avhdx vmdk vdi qcow2 vmem ova"),
    **_by_extension(LOGS, "log etl dmp mdmp hdmp"),
    **_by_extension(LOOSE_TEMP, "tmp temp crdownload partial"),
    **_by_extension(BACKUPS, "bak old backup bkf gho tib mrimg"),
    **_by_extension(INSTALLERS, "iso msi msix msixbundle appx appxbundle msu"),
    **_by_extension(DATABASE, "db sqlite sqlite3 mdf ldf ibd accdb mdb pst ost"),
}
_PERSONAL_EXTENSIONS = set(_by_extension(PERSONAL, (
    "mp4 mkv mov avi wmv webm m4v mp3 wav flac m4a jpg jpeg png heic raw cr2 nef tif tiff "
    "psd ai pdf doc docx xls xlsx ppt pptx txt")))


def classify_folder(parts: tuple[str, ...], context: Rule) -> Rule:
    """Category of a folder, given its parent's category."""
    rule = None
    if len(parts) == 1:
        rule = _ROOT.get(parts[0])
    elif parts[0] == "windows":
        rule = _WINDOWS.get(parts[1:])
    elif parts[0] == "programdata":
        rule = _PROGRAM_DATA.get(parts[1:])
    elif parts[0] == "users":
        rule = _USER.get(parts[2:])
        if rule is None and len(parts) == 3 and parts[2].startswith("onedrive - "):
            rule = PERSONAL
    if rule:
        return rule
    if context.strong:
        return context
    name = parts[-1]
    if name in _DEVELOPMENT_NAMES:
        return DEVELOPMENT
    if name in ("android-sdk", "androidsdk") or parts[-2:] == ("android", "sdk"):
        return DEVELOPMENT
    if name in _GAME_NAMES:
        return INSTALLED
    if context is APP_DATA:
        if name in _CACHE_NAMES:
            return APP_CACHE if _BROWSERS.isdisjoint(parts) else BROWSER_CACHE
        if name in ("temp", "tmp"):
            return TEMP
    elif name == "downloads":
        return DOWNLOADS
    return context


def classify_file(name: str, context: Rule) -> Rule:
    """Category of a file, given its folder's category."""
    if context.strong:
        return context
    name = name.lower()
    if name in _SYSTEM_FILES:
        return SYSTEM
    dot = name.rfind(".")
    extension = name[dot:] if dot >= 0 else ""
    rule = _EXTENSIONS.get(extension)
    if rule:
        return rule
    if extension == ".exe" and context in (DOWNLOADS, PERSONAL):
        return INSTALLERS
    if context is OTHER and extension in _PERSONAL_EXTENSIONS:
        return PERSONAL
    return context


def classify_path(path: str, is_folder: bool) -> Rule:
    """Category of a full path such as C:\\Users\\Ann\\file.txt."""
    parts = tuple(p for p in path[3:].split("\\") if p)
    folders = tuple(p.lower() for p in (parts if is_folder else parts[:-1]))
    rule = OTHER
    for depth in range(1, len(folders) + 1):
        rule = classify_folder(folders[:depth], rule)
    return rule if is_folder else classify_file(parts[-1], rule)


def windows_access(parts: tuple[str, ...]) -> str:
    """How an ordinary scan treats a folder in \\Windows.

    "full": scan it. "partial": only pass through it. "skip": leave it out.
    """
    inside = parts[1:]
    for target in _WINDOWS:
        if inside[:len(target)] == target:
            return "full"
        if target[:len(inside)] == inside:
            return "partial"
    return "skip"
