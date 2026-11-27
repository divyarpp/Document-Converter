r"""updater.py - installs DocConv on this computer and installs newer versions.

Where things live (no administrator rights are needed):

    %LOCALAPPDATA%\DocConv\versions\0.9.0\DocConv\DocConv.exe   one folder per version
    %LOCALAPPDATA%\DocConv\settings.json                       small settings
    %LOCALAPPDATA%\DocConv\docconv-log.txt                     error log for Venu

A release is one ZIP file, DocConv-0.9.1.zip, holding the folder DocConv\
with DocConv.exe and release.json inside. DocConv looks for newer releases in:

  1. a folder chosen in settings.json ("update_folder"), if any;
  2. "DocConv updates" in Google Drive, if the Google Drive app is installed
     (G:\My Drive\DocConv updates, or another drive letter);
  3. the Downloads folder, so a release downloaded from a Drive link works too.

A new version is unpacked into its own folder; the running version is never
touched, so a failed update cannot break DocConv. A folder counts as
installed only when its last file, install-complete.txt, is written. The desktop and Start menu
icons are then pointed at the new version, and DocConv restarts. The ZIP's
own checksums are tested first, so a half-downloaded file is refused.

Nothing here uses the internet: DocConv only reads folders on this computer.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from . import APP_VERSION

EXE_NAME = "DocConv.exe"
FOLDER = "DocConv"                      # the folder inside every release ZIP
UPDATES_FOLDER = "DocConv updates"      # the shared Google Drive folder's name
KEEP_VERSIONS = 2                       # the current one and the one before
_RELEASE = re.compile(r"^DocConv-(\d+)\.(\d+)\.(\d+)(?: \(\d+\))?\.zip$", re.IGNORECASE)

Progress = Callable[[float, str], None]


class UpdateError(Exception):
    """Something stopped an install; the message is for the person using DocConv."""


@dataclass
class Release:
    path: Path
    version: tuple[int, int, int]

    @property
    def label(self) -> str:
        return ".".join(map(str, self.version))


# ---------- Where things are ----------

def app_home() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "DocConv" if base else Path.home() / ".docconv"


def versions_dir() -> Path:
    return app_home() / "versions"


def running_exe() -> Path:
    return Path(sys.executable).resolve()


def can_install() -> bool:
    """Only the packaged DocConv.exe on Windows installs itself or updates."""
    return bool(getattr(sys, "frozen", False)) and os.name == "nt"


def is_installed() -> bool:
    """True when this DocConv.exe runs from the versions folder."""
    try:
        return running_exe().is_relative_to(versions_dir().resolve())
    except OSError:
        return False


def parse_version(text: str) -> tuple[int, int, int]:
    parts = [int(p) for p in re.findall(r"\d+", text)[:3]]
    return tuple(parts + [0] * (3 - len(parts)))   # type: ignore[return-value]


def current_version() -> tuple[int, int, int]:
    return parse_version(APP_VERSION)


# ---------- Settings ----------

def load_settings() -> dict:
    try:
        return json.loads((app_home() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    temporary = home / "settings.json.tmp"
    temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    temporary.replace(home / "settings.json")


# ---------- Finding a newer release ----------

def update_folders() -> list[Path]:
    """Every folder where a release may be waiting, most specific first."""
    folders: list[Path] = []
    chosen = load_settings().get("update_folder")
    if chosen:
        folders.append(Path(chosen))
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        folders.append(Path(f"{letter}:\\") / "My Drive" / UPDATES_FOLDER)
    home = Path.home()
    folders += [home / "My Drive" / UPDATES_FOLDER,      # Google Drive "mirror" mode
                home / "Downloads"]
    return folders


def find_newer_release(folders: list[Path] | None = None) -> Release | None:
    """The newest release newer than this version, or None."""
    best: Release | None = None
    for folder in folders if folders is not None else update_folders():
        try:
            if not folder.is_dir():
                continue
            names = [entry.name for entry in os.scandir(folder) if entry.is_file()]
        except OSError:
            continue                               # a drive that is not ready
        for name in names:
            match = _RELEASE.match(name)
            if not match:
                continue
            version = tuple(int(g) for g in match.groups()[:3])
            if version > current_version() and (best is None or version > best.version):
                best = Release(folder / name, version)    # type: ignore[arg-type]
    return best


# ---------- Installing ----------

def install_release(release: Release, progress: Progress) -> Path:
    """Unpack a release ZIP into its own version folder. Returns its DocConv.exe."""
    progress(0.05, "Checking the new version…")
    try:
        with zipfile.ZipFile(release.path) as archive:
            names = archive.namelist()
            _check_names(names)
            damaged = archive.testzip()             # reads everything, checks each CRC
            if damaged:
                raise UpdateError(f"The file {release.path.name} is damaged "
                                  f"({damaged}). Download it again.")
            info = json.loads(archive.read(f"{FOLDER}/release.json").decode("utf-8"))
            version = parse_version(str(info.get("version", "")))
            if version != release.version:
                raise UpdateError(f"{release.path.name} holds version "
                                  f"{'.'.join(map(str, version))}, not {release.label}.")
            target = versions_dir() / release.label
            if not is_complete(target):
                _start_folder(target)
                members = archive.infolist()
                for number, member in enumerate(members, start=1):
                    archive.extract(member, target)
                    if number % 50 == 0:
                        progress(0.1 + 0.8 * number / len(members),
                                 f"Installing version {release.label}…")
                _mark_complete(target)
    except zipfile.BadZipFile:
        raise UpdateError(f"{release.path.name} is not a complete ZIP file. It may still "
                          "be downloading; try again in a few minutes.")
    except (OSError, ValueError, KeyError) as exc:
        raise UpdateError(f"The new version could not be installed ({exc}).") from exc
    return _finish(target / FOLDER / EXE_NAME, release.label, progress)


def install_this_copy(progress: Progress) -> Path:
    """First run from an unzipped folder: copy that folder into the versions folder."""
    source = running_exe().parent
    target = versions_dir() / APP_VERSION
    if not is_complete(target):
        files = [p for p in source.rglob("*") if p.is_file()]
        try:
            _start_folder(target)
            for number, file in enumerate(files, start=1):
                destination = target / FOLDER / file.relative_to(source)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, destination)
                if number % 50 == 0:
                    progress(0.05 + 0.85 * number / len(files), "Installing DocConv…")
            _mark_complete(target)
        except OSError as exc:
            raise UpdateError(f"DocConv could not be installed ({exc}).") from exc
    return _finish(target / FOLDER / EXE_NAME, APP_VERSION, progress)


# A version folder counts only once this small file is written, as the very
# last step. (Renaming a finished folder instead is refused by Windows while
# its virus checker is still reading the new files: "Access is denied".)
_COMPLETE = "install-complete.txt"


def is_complete(folder: Path) -> bool:
    return (folder / _COMPLETE).is_file() and (folder / FOLDER / EXE_NAME).is_file()


def _start_folder(folder: Path) -> None:
    """Begin a version folder, clearing what an interrupted install left there."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)


def _mark_complete(folder: Path) -> None:
    (folder / _COMPLETE).write_text("This version was installed completely.\n",
                                    encoding="utf-8")


def _check_names(names: list[str]) -> None:
    """Refuse a ZIP that would write outside its folder, or that is not a release."""
    for name in names:
        parts = PurePosixPath(name).parts
        if name.startswith(("/", "\\")) or ":" in name or ".." in parts \
                or not parts or parts[0] != FOLDER:
            raise UpdateError("This ZIP file is not a DocConv release.")
    for needed in (f"{FOLDER}/{EXE_NAME}", f"{FOLDER}/release.json"):
        if needed not in names:
            raise UpdateError("This ZIP file is not a DocConv release.")


def _finish(exe: Path, label: str, progress: Progress) -> Path:
    progress(0.95, "Putting the DocConv icon on the desktop…")
    make_shortcuts(exe)
    settings = load_settings()
    settings["installed_version"] = label
    save_settings(settings)
    progress(1.0, "Installed.")
    return exe


def make_shortcuts(exe: Path) -> None:
    """Point the desktop and Start menu icons at this DocConv.exe.

    Windows makes shortcuts through PowerShell's WScript.Shell; the path is
    passed in an environment variable, so no quoting can go wrong.
    """
    script = (
        "$shell = New-Object -ComObject WScript.Shell; "
        "foreach ($place in @([Environment]::GetFolderPath('Desktop'), "
        "[Environment]::GetFolderPath('Programs'))) { "
        "$link = $shell.CreateShortcut((Join-Path $place 'DocConv.lnk')); "
        "$link.TargetPath = $env:DOCCONV_EXE; "
        "$link.WorkingDirectory = Split-Path $env:DOCCONV_EXE; "
        "$link.Description = 'DocConv - convert documents'; "
        "$link.Save() }")
    environment = dict(os.environ, DOCCONV_EXE=str(exe))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                        "Bypass", "-Command", script], env=environment, check=True,
                       capture_output=True, timeout=60, creationflags=flags)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError("DocConv was installed, but the desktop icon could not be "
                          f"made. Open it from {exe}.") from exc


def start(exe: Path) -> None:
    """Start another DocConv.exe on its own; the caller then closes."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | \
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=flags, close_fds=True)


def remove_old_versions() -> list[str]:
    """Keep the running version and the one before it; remove older ones."""
    folder = versions_dir()
    if not folder.is_dir():
        return []
    found = []
    running = running_exe()
    for entry in folder.iterdir():
        if not entry.is_dir() or running.is_relative_to(entry.resolve()):
            continue
        if entry.name.endswith(".partial") or not is_complete(entry):
            shutil.rmtree(entry, ignore_errors=True)    # an interrupted install
        elif re.fullmatch(r"\d+\.\d+\.\d+", entry.name):
            found.append(entry)
    found.sort(key=lambda p: parse_version(p.name), reverse=True)
    older = [entry for entry in found
             if parse_version(entry.name) < current_version()
             and not running.is_relative_to(entry.resolve())]
    removed = []
    for entry in older[KEEP_VERSIONS - 1:]:           # keep the newest older one
        shutil.rmtree(entry, ignore_errors=True)
        removed.append(entry.name)
    return removed
