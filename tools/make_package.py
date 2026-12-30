"""Makes a ZIP of the source code to run with Python. Personal data is never included.

The installer and the version that needs no Python are made by .github/workflows/build.yml.
"""
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))

from core import VERSION
from core.drive_manager import system_drive

# Only what is listed here goes in, so settings, history, logs and reports cannot.
FILES = ("main.py", "start.bat", "README.md", "LICENSE", "docs/GUIDE.md",
         "docs/DEVELOPMENT.md", "assets/app.ico")
FOLDERS = ("core", "database", "gui", "tests", "tools")


def contents(root: Path = ROOT) -> list[Path]:
    found = [root / name for name in FILES]
    for folder in FOLDERS:
        found += sorted((root / folder).glob("*.py"))
    return found


def build(target: Path, root: Path = ROOT) -> str:
    """Write a new ZIP and return its SHA-256 checksum."""
    if target.resolve().drive.upper() == system_drive() != root.resolve().drive.upper():
        raise SystemExit("Choose a folder on a drive other than the Windows drive.")
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as package:
        for path in contents(root):
            package.write(path, Path("LocalPCAssistant") / path.relative_to(root))
    with zipfile.ZipFile(target) as package:
        damaged = package.testzip()
    if damaged:
        raise SystemExit(f"The ZIP is damaged: {damaged}")
    return hashlib.sha256(target.read_bytes()).hexdigest()


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent
    file = folder / f"LocalPCAssistant-{VERSION}.zip"
    if file.exists():
        raise SystemExit(f"{file} already exists. Delete or rename it first.")
    print(f"SHA-256 {build(file)}\nSaved as {file}")
