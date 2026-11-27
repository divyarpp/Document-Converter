# DocConv.spec - how PyInstaller builds the DocConv folder.
#
# Do not run this directly; run  python make_release.py  which checks
# everything first. The result is dist\DocConv\DocConv.exe with an _internal
# folder holding Python, the libraries, and Tesseract with its English files.

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH)
TESSERACT = Path(os.environ.get("TESSERACT_DIR", r"C:\Program Files\Tesseract-OCR"))
PROGRAM = "tesseract.exe"

datas = [(str(ROOT / "docconv" / "icon.ico"), "docconv")]
binaries = []
hiddenimports = collect_submodules("pdf2docx")

# Files that are not Python code must be named here to be included:
# CustomTkinter's colour themes, tkinterdnd2's drag-and-drop library, and
# python-docx's Word templates (found missing by the self check).
for package in ("customtkinter", "tkinterdnd2", "docx"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports

# Tesseract: the program, the libraries beside it, the English and
# orientation language files, and the small config files (such as "tsv").
if not (TESSERACT / PROGRAM).is_file():
    sys.exit(f"Tesseract was not found in {TESSERACT}.")
binaries.append((str(TESSERACT / PROGRAM), "tesseract"))
binaries += [(str(dll), "tesseract") for dll in TESSERACT.glob("*.dll")]
for language in ("eng.traineddata", "osd.traineddata"):
    datas.append((str(TESSERACT / "tessdata" / language), "tesseract/tessdata"))
datas.append((str(TESSERACT / "tessdata" / "configs"), "tesseract/tessdata/configs"))

analysis = Analysis(
    [str(ROOT / "start_docconv.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["matplotlib", "pandas", "scipy", "IPython", "pytest", "PyQt5", "PySide6"],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="DocConv",
    icon=str(ROOT / "docconv" / "icon.ico"),
    console=False,          # no black window
    upx=False,              # packed programs upset some virus checkers
)
COLLECT(exe, analysis.binaries, analysis.datas, name="DocConv", upx=False)
