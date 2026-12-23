"""TrCraft.exe'nin Özellikler > Ayrıntılar bölümünü yazar (PyInstaller --version-file)."""

import re
import sys
from pathlib import Path

version = re.search(r'__version__ = "(.+?)"', Path(__file__).parents[1].joinpath("trcraft/__init__.py").read_text("utf-8")).group(1)
numbers = tuple(int(n) for n in version.split(".")) + (0,)
fields = {
    "CompanyName": "TrCraft",
    "FileDescription": "TrCraft",
    "FileVersion": version,
    "InternalName": "TrCraft",
    "OriginalFilename": "TrCraft.exe",
    "ProductName": "TrCraft",
    "ProductVersion": version,
}
strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
Path(sys.argv[1]).write_text(
    f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[\n"
    f"  StringFileInfo([StringTable('041f04b0', [{strings}])]),\n"
    "  VarFileInfo([VarStruct('Translation', [0x041F, 1200])]),\n])\n",
    "utf-8",
)
