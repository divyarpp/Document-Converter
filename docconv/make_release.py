r"""make_release.py - builds a DocConv release for your father's laptop.

Run from C:\dev\docconv (with the virtual environment active):

    python make_release.py

Steps (it stops at the first problem):
  1. Read the version from docconv\__init__.py (change it there first).
  2. Run the test suite. Every rule and fact check must pass.
  3. Build dist\DocConv with PyInstaller (DocConv.spec), Tesseract included.
  4. Start the built DocConv.exe --selftest: typed text, OCR, Word and JSON
     must work from the built folder, without your development setup.
  5. Pack it as releases\DocConv-<version>.zip and check the ZIP.

Then put that one ZIP file in the shared Google Drive folder "DocConv updates".

Options:
    --skip-tests    skip step 2 (only when you have just run the tests)
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist" / "DocConv"
RELEASES = ROOT / "releases"
TESSERACT = Path(os.environ.get("TESSERACT_DIR", r"C:\Program Files\Tesseract-OCR"))


def step(number: int, text: str) -> None:
    print(f"\n[{number}/5] {text}", flush=True)


def fail(text: str) -> int:
    print(f"\nSTOPPED: {text}")
    return 1


def read_version() -> str:
    namespace: dict = {}
    exec((ROOT / "docconv" / "__init__.py").read_text(encoding="utf-8"), namespace)
    return namespace["APP_VERSION"]


def check_tesseract() -> str | None:
    """Returns a problem, or None if Tesseract has everything DocConv needs."""
    needed = [TESSERACT / "tesseract.exe",
              TESSERACT / "tessdata" / "eng.traineddata",
              TESSERACT / "tessdata" / "osd.traineddata",
              TESSERACT / "tessdata" / "configs" / "tsv"]
    missing = [str(path) for path in needed if not path.exists()]
    return f"missing Tesseract file(s): {', '.join(missing)}" if missing else None


def build_zip(version: str) -> Path:
    RELEASES.mkdir(exist_ok=True)
    target = RELEASES / f"DocConv-{version}.zip"
    temporary = target.with_suffix(".zip.partial")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=6) as archive:
        for file in sorted(DIST.rglob("*")):
            if file.is_file():
                archive.write(file, f"DocConv/{file.relative_to(DIST).as_posix()}")
    with zipfile.ZipFile(temporary) as archive:
        damaged = archive.testzip()
        if damaged:
            raise OSError(f"the new ZIP is damaged at {damaged}")
    temporary.replace(target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a DocConv release.")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()
    started = time.time()

    version = read_version()
    step(1, f"Version {version}")
    if (RELEASES / f"DocConv-{version}.zip").exists():
        return fail(f"releases\\DocConv-{version}.zip already exists. Change APP_VERSION "
                    "in docconv\\__init__.py to a higher number first (for example "
                    "0.9.0 -> 0.9.1), so your father's DocConv sees it as new.")
    problem = check_tesseract()
    if problem:
        return fail(problem)

    step(2, "Running the test suite…")
    if args.skip_tests:
        print("Skipped (--skip-tests).")
    elif subprocess.run([sys.executable, str(ROOT / "run_tests.py")], cwd=ROOT).returncode:
        return fail("the test suite found problems. Fix them, or accept changes with "
                    "python run_tests.py --record, then try again.")

    step(3, "Building with PyInstaller (this takes a few minutes)…")
    shutil.rmtree(ROOT / "build", ignore_errors=True)
    shutil.rmtree(ROOT / "dist", ignore_errors=True)
    result = subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm",
                             "--log-level", "WARN", str(ROOT / "DocConv.spec")],
                            cwd=ROOT, env=dict(os.environ, TESSERACT_DIR=str(TESSERACT)))
    if result.returncode or not (DIST / "DocConv.exe").is_file():
        return fail("PyInstaller did not finish. Copy the last 20 lines above for Venu's "
                    "mentor.")
    tesseract_version = subprocess.run(
        [str(TESSERACT / "tesseract.exe"), "--version"], capture_output=True,
        text=True).stdout.splitlines()[:1]
    (DIST / "release.json").write_text(json.dumps({
        "version": version,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "built_on": platform.platform(),
        "python": platform.python_version(),
        "tesseract": tesseract_version[0] if tesseract_version else "unknown",
    }, indent=2), encoding="utf-8")

    step(4, "Checking the built DocConv.exe on its own (--selftest)…")
    try:
        check = subprocess.run([str(DIST / "DocConv.exe"), "--selftest"], timeout=600)
    except subprocess.TimeoutExpired:
        return fail("the built DocConv.exe did not finish its self check in 10 minutes.")
    if check.returncode:
        return fail("the built DocConv.exe failed its self check. The details are in "
                    "%LOCALAPPDATA%\\DocConv\\error_log.txt")
    print("Self check passed: typed text, OCR, Word and JSON work from the built folder.")

    step(5, "Packing the ZIP…")
    target = build_zip(version)
    size = target.stat().st_size / 1024 / 1024
    print(f"\nDONE in {time.time() - started:.0f} seconds:")
    print(f"   {target}   ({size:.0f} MB)")
    print("Put this one file in the shared Google Drive folder \"DocConv updates\".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
