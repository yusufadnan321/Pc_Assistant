"""Writes the version details that Windows shows in the properties of the .exe."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import VERSION


def text(version: str) -> str:
    numbers = tuple([*map(int, version.split(".")), 0, 0, 0][:4])
    fields = {"CompanyName": "Yusuf Adnan",
              "FileDescription": "Local PC Assistant", "FileVersion": version,
              "InternalName": "LocalPCAssistant", "LegalCopyright": "Copyright (c) 2026 Yusuf Adnan, MIT License",
              "OriginalFilename": "LocalPCAssistant.exe",
              "ProductName": "Local PC Assistant", "ProductVersion": version}
    strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=["
            f"StringFileInfo([StringTable('040904B0', [{strings}])]), "
            "VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(text(VERSION), encoding="utf-8")
