"""app.py - the DocConv window.

The window never does slow work itself. A background thread converts,
and sends messages through a queue. The window reads the queue every
100 ms and updates itself, so it never freezes.
"""

import os
import queue
import shutil
import tempfile
import threading
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from tkinterdnd2 import DND_FILES, TkinterDnD

from . import APP_NAME, APP_VERSION, updater
from .convert import ConversionResult, available_outputs, convert
from .details import filled_count
from .details_dialog import DetailsDialog
from .errorlog import log_error, log_path
from .errors import ConversionError
from .files import check_input_file, human_size
from .formats import KIND_LABELS, OUTPUT_LABELS
from .model import UserMetadata

POLL_MS = 100
_CHECKING = "Checking that DocConv works on this computer…"
COLOR_TEXT = ("gray10", "gray90")     # (light mode, dark mode)
COLOR_OK = "#1a7f37"
COLOR_WARN = "#9a6700"
COLOR_ERROR = "#cf222e"
OPEN_FILE_TYPES = [
    ("Supported documents", "*.pdf *.docx *.txt *.md *.markdown *.png *.jpg *.jpeg"),
    ("All files", "*.*"),
]


class DocConvApp(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self) -> None:
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)   # switch on drag-and-drop

        self.title(f"{APP_NAME} {APP_VERSION}")
        icon = Path(__file__).with_name("icon.ico")
        if os.name == "nt" and icon.is_file():
            try:
                self.iconbitmap(str(icon))              # the blue DocConv icon
            except Exception:                           # Tk refused it: keep the default
                pass
        self.geometry("920x720")
        self.minsize(860, 620)

        self.input_path: Path | None = None
        self.result: ConversionResult | None = None
        self.saved_path: Path | None = None
        self.busy = False
        self.format_codes: dict[str, str] = {}          # menu label -> format code
        self.details: UserMetadata | None = None        # typed in by the person
        self.messages: queue.Queue = queue.Queue()
        self.session_dir = Path(tempfile.mkdtemp(prefix="docconv_"))

        self.font = ctk.CTkFont(size=15)
        self.font_bold = ctk.CTkFont(size=15, weight="bold")
        self.font_title = ctk.CTkFont(size=22, weight="bold")

        self._build_widgets()
        self.drop_target_register(DND_FILES)            # accept files dropped anywhere
        self.dnd_bind("<<Drop>>", self._on_drop)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(POLL_MS, self._poll_messages)
        self.after(800, self._startup_checks)

    # ---------- Layout ----------

    def _build_widgets(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(8, weight=1)             # the preview grows
        pad = {"padx": 20, "pady": (10, 0)}

        ctk.CTkLabel(self, text="Convert a document", font=self.font_title).grid(
            row=0, column=0, sticky="w", padx=20, pady=(16, 0))

        file_box = ctk.CTkFrame(self)
        file_box.grid(row=1, column=0, sticky="ew", **pad)
        file_box.grid_columnconfigure(1, weight=1)
        self.choose_button = ctk.CTkButton(file_box, text="Choose file…", font=self.font,
                                           command=self._choose_file)
        self.choose_button.grid(row=0, column=0, padx=12, pady=12)
        self.file_label = ctk.CTkLabel(
            file_box, font=self.font, anchor="w",
            text="No file chosen. You can also drag a file into this window.")
        self.file_label.grid(row=0, column=1, sticky="ew", padx=(0, 12))

        action_box = ctk.CTkFrame(self, fg_color="transparent")
        action_box.grid(row=2, column=0, sticky="w", **pad)
        ctk.CTkLabel(action_box, text="Convert to:", font=self.font).grid(
            row=0, column=0, padx=(0, 10))
        self.format_menu = ctk.CTkOptionMenu(action_box, values=["Choose a file first"],
                                             font=self.font, width=240, state="disabled")
        self.format_menu.grid(row=0, column=1)
        self.convert_button = ctk.CTkButton(action_box, text="Convert", width=140,
                                            font=self.font_bold, state="disabled",
                                            command=self._start_conversion)
        self.convert_button.grid(row=0, column=2, padx=(16, 0))
        self.details_button = ctk.CTkButton(action_box, text="Details (optional)…",
                                            width=170, font=self.font, state="disabled",
                                            fg_color="gray45",
                                            command=self._edit_details)
        self.details_button.grid(row=0, column=3, padx=(16, 0))
        self.details_label = ctk.CTkLabel(action_box, text="", font=self.font)
        self.details_label.grid(row=0, column=4, padx=(10, 0))

        self.progress = ctk.CTkProgressBar(self)
        self.progress.set(0)
        self.progress.grid(row=3, column=0, sticky="ew", **pad)
        self.status_label = ctk.CTkLabel(self, text="", font=self.font, anchor="w")
        self.status_label.grid(row=4, column=0, sticky="ew", padx=20)

        ctk.CTkLabel(self, text="Messages", font=self.font_bold).grid(
            row=5, column=0, sticky="w", **pad)
        self.message_box = ctk.CTkTextbox(self, height=110, font=self.font,
                                          wrap="word", state="disabled")
        self.message_box.grid(row=6, column=0, sticky="ew", padx=20, pady=(4, 0))

        ctk.CTkLabel(self, text="Preview", font=self.font_bold).grid(
            row=7, column=0, sticky="w", **pad)
        self.preview_box = ctk.CTkTextbox(self, wrap="word", state="disabled",
                                          font=ctk.CTkFont(family="Consolas", size=14))
        self.preview_box.grid(row=8, column=0, sticky="nsew", padx=20, pady=(4, 0))

        save_box = ctk.CTkFrame(self, fg_color="transparent")
        save_box.grid(row=9, column=0, sticky="e", padx=20, pady=16)
        self.save_button = ctk.CTkButton(save_box, text="Save as…", width=140,
                                         font=self.font_bold, state="disabled",
                                         command=self._save)
        self.save_button.grid(row=0, column=0)
        self.open_button = ctk.CTkButton(save_box, text="Open saved file", width=160,
                                         font=self.font, state="disabled",
                                         command=self._open_saved)
        self.open_button.grid(row=0, column=1, padx=(12, 0))

    # ---------- Small helpers ----------

    @staticmethod
    def _set_text(box: ctk.CTkTextbox, text: str, color=COLOR_TEXT) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(text_color=color, state="disabled")

    def _show_error(self, message: str) -> None:
        messagebox.showerror(APP_NAME, message, parent=self)

    def _reset_output(self) -> None:
        self.result = None
        self.saved_path = None
        self.progress.set(0)
        self._set_text(self.message_box, "")
        self._set_text(self.preview_box, "")
        self.save_button.configure(state="disabled")
        self.open_button.configure(state="disabled")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        can_convert = not busy and bool(self.format_codes)
        self.choose_button.configure(state="disabled" if busy else "normal")
        self.format_menu.configure(state="normal" if can_convert else "disabled")
        self.convert_button.configure(state="normal" if can_convert else "disabled")
        self.details_button.configure(state="normal" if can_convert else "disabled")

    # ---------- Optional details ----------

    def _edit_details(self) -> None:
        if not self.busy:
            DetailsDialog(self, self.details, self._details_saved)

    def _details_saved(self, details: UserMetadata) -> None:
        self.details = details if filled_count(details) else None
        self._show_details_count()
        if self.result is not None:
            self.status_label.configure(text="Details changed. Click Convert again to "
                                             "include them in the result.")

    def _show_details_count(self) -> None:
        count = filled_count(self.details)
        self.details_label.configure(text=f"{count} filled in" if count else "")

    # ---------- Choosing a file ----------

    def _choose_file(self) -> None:
        chosen = filedialog.askopenfilename(parent=self, title="Choose a document",
                                            filetypes=OPEN_FILE_TYPES)
        if chosen:
            self._load_file(Path(chosen))

    def _on_drop(self, event):
        if self.busy:
            self.status_label.configure(text="Please wait for the current conversion to finish.")
            return event.action
        paths = self.tk.splitlist(event.data)           # handles names with spaces
        if len(paths) != 1:
            self._show_error("Please drop one file at a time.")
        else:
            self._load_file(Path(paths[0]))
        return event.action

    def _load_file(self, path: Path) -> None:
        try:
            kind = check_input_file(path)
        except ConversionError as exc:
            self._show_error(str(exc))
            return

        self.input_path = path
        self._reset_output()
        self.details = None                      # details belong to one document
        self._show_details_count()
        size = human_size(path.stat().st_size)
        self.file_label.configure(text=f"{path.name}   ({KIND_LABELS[kind]}, {size})")

        outputs = available_outputs(kind)
        self.format_codes = {OUTPUT_LABELS[code]: code for code in outputs}
        if outputs:
            labels = list(self.format_codes)
            self.format_menu.configure(values=labels)
            self.format_menu.set(labels[0])
            self.status_label.configure(text="Choose a format, then click Convert.")
        else:
            self.format_menu.configure(values=["Not available yet"])
            self.format_menu.set("Not available yet")
            self.status_label.configure(
                text=f"{KIND_LABELS[kind]} conversion will be added in a later phase.")
        self._set_busy(False)

    # ---------- Converting ----------

    def _start_conversion(self) -> None:
        code = self.format_codes.get(self.format_menu.get())
        if self.input_path is None or code is None or self.busy:
            return
        self._reset_output()
        self._set_busy(True)
        self.status_label.configure(text="Starting…")
        work_dir = Path(tempfile.mkdtemp(dir=self.session_dir))
        threading.Thread(target=self._worker,
                         args=(self.input_path, code, work_dir, self.details),
                         daemon=True).start()

    def _worker(self, input_path: Path, code: str, work_dir: Path,
                details: UserMetadata | None) -> None:
        """Runs in the background thread. Never touches the window directly."""
        def report(fraction: float, text: str) -> None:
            self.messages.put(("progress", fraction, text))

        try:
            result = convert(input_path, code, work_dir, report, details)
            self.messages.put(("done", result))
        except ConversionError as exc:
            self.messages.put(("error", str(exc)))
        except Exception:
            log = log_error(f"Converting a {input_path.suffix} file to {code}")
            where = f" The details were saved in {log}." if log else ""
            self.messages.put(("error", "An unexpected problem stopped the conversion. "
                                        "Nothing was saved. Please keep this file "
                                        f"and report the problem.{where}"))

    def _poll_messages(self) -> None:
        try:
            while True:
                message = self.messages.get_nowait()
                if message[0] == "progress":
                    self.progress.set(message[1])
                    self.status_label.configure(text=message[2])
                elif message[0] == "done":
                    self._show_result(message[1])
                elif message[0] == "error":
                    self._show_failure(message[1])
                elif message[0] == "call":             # run on the window's thread
                    message[1](*message[2:])
        except queue.Empty:
            pass
        self.after(POLL_MS, self._poll_messages)

    def _show_result(self, result: ConversionResult) -> None:
        self.result = result
        self._set_busy(False)
        self.progress.set(1)

        if result.warnings:
            text = "Please check the converted file:\n\n" + "\n\n".join(
                f"⚠  {warning}" for warning in result.warnings)
            self._set_text(self.message_box, text, COLOR_WARN)
            self.status_label.configure(text="Converted, with points to check.")
        else:
            self._set_text(self.message_box,
                           "✓  Conversion complete. No issues detected.", COLOR_OK)
            self.status_label.configure(text="Converted.")

        preview = result.preview
        if result.preview_truncated:
            preview += "\n\n… The preview shows only the beginning. The saved file is complete."
        self._set_text(self.preview_box, preview)
        self.save_button.configure(state="normal")

    def _show_failure(self, message: str) -> None:
        self._set_busy(False)
        self.progress.set(0)
        self.status_label.configure(text="Conversion failed. Nothing was saved.")
        self._set_text(self.message_box, f"✗  {message}", COLOR_ERROR)
        self._show_error(message)

    # ---------- Saving ----------

    def _save(self) -> None:
        if self.result is None or self.input_path is None:
            return
        source = self.result.output_path
        # Markdown and XML with pictures come as a ZIP; say so in the dialog.
        label = OUTPUT_LABELS[self.result.output_format]
        if source.suffix == ".zip" and not label.endswith("(.zip)"):
            label = f"{label.split(' (')[0]} with pictures (.zip)"
        target = filedialog.asksaveasfilename(
            parent=self, title="Save the converted file",
            initialdir=str(self.input_path.parent), initialfile=source.name,
            defaultextension=source.suffix,
            filetypes=[(label, f"*{source.suffix}")])
        if not target:
            return

        target_path = Path(target)
        if target_path.resolve() == self.input_path.resolve():
            self._show_error("Please choose a different name. "
                             "Saving here would replace the original file.")
            return
        try:
            shutil.copyfile(source, target_path)
        except PermissionError:
            self._show_error("The file could not be saved. It may be open in another "
                             "program, such as Word. Close it and try again.")
            return
        except OSError as exc:
            self._show_error(f"The file could not be saved: {exc.strerror}")
            return

        self.saved_path = target_path
        self.open_button.configure(state="normal")
        self.status_label.configure(text=f"Saved to {target_path}")

    def _open_saved(self) -> None:
        if self.saved_path is None:
            return
        try:
            os.startfile(self.saved_path)               # opens with the Windows default program
        except OSError:
            self._show_error(f"Windows has no program set to open "
                             f"{self.saved_path.suffix} files. Try opening it with Notepad.")

    # ---------- Installing, updating and checking ----------

    def _startup_checks(self) -> None:
        """Only DocConv.exe on Windows installs itself, updates, and checks itself."""
        if not updater.can_install():
            return
        if not updater.is_installed():
            if messagebox.askyesno(
                    APP_NAME, "Install DocConv on this computer?\n\nIt is copied into "
                    "your own user folder (no administrator password is needed) and a "
                    "DocConv icon is put on the desktop. This takes about a minute.",
                    parent=self):
                self._run_install(updater.install_this_copy, "DocConv is installed.")
            return
        threading.Thread(target=self._look_for_update, daemon=True).start()

    def _look_for_update(self) -> None:
        """Runs in the background: tidy old versions, then look for a newer one."""
        try:
            updater.remove_old_versions()
            release = updater.find_newer_release()
        except Exception:                               # never stop DocConv starting
            log_error("Looking for a newer version")
            release = None
        if release is not None:
            self.messages.put(("call", self._offer_update, release))
        else:
            self.messages.put(("call", self._check_this_version))

    def _offer_update(self, release: updater.Release) -> None:
        if self.busy:
            return
        if messagebox.askyesno(
                APP_NAME, f"A new version of DocConv ({release.label}) is ready.\n\n"
                "Install it now? DocConv will restart. Your documents are not changed.",
                parent=self):
            self._run_install(lambda report: updater.install_release(release, report),
                              f"Version {release.label} is installed.")
        else:
            self._check_this_version()

    def _run_install(self, install, done_text: str) -> None:
        self._reset_output()
        self._set_busy(True)

        def work() -> None:
            def report(fraction: float, text: str) -> None:
                self.messages.put(("progress", fraction, text))
            try:
                exe = install(report)
                self.messages.put(("call", self._installed, exe, done_text))
            except updater.UpdateError as exc:
                self.messages.put(("call", self._install_failed, str(exc)))
            except Exception:
                log_error("Installing DocConv")
                self.messages.put(("call", self._install_failed,
                                   f"An unexpected problem. The details are in {log_path()}."))
        threading.Thread(target=work, daemon=True).start()

    def _installed(self, exe: Path, done_text: str) -> None:
        self._set_busy(False)
        messagebox.showinfo(APP_NAME, f"{done_text}\n\nDocConv will now restart.",
                            parent=self)
        try:
            updater.start(exe)
        except OSError:
            self._show_error("Please start DocConv again from its desktop icon.")
        self._on_close()

    def _install_failed(self, message: str) -> None:
        self._set_busy(False)
        self.progress.set(0)
        self.status_label.configure(text="")
        self._show_error(f"The installation did not finish.\n\n{message}\n\n"
                         "You can keep using DocConv as it is.")

    def _check_this_version(self) -> None:
        """The first time a version starts, check that it works on this computer."""
        if updater.load_settings().get("checked_version") == APP_VERSION:
            return
        self.status_label.configure(text=_CHECKING)
        threading.Thread(target=self._self_check, daemon=True).start()

    def _self_check(self) -> None:
        from .selftest import run_checks
        try:
            problems = run_checks()
        except Exception:
            log_error("Self check")
            problems = ["The self check itself stopped with an error."]
        self.messages.put(("call", self._self_check_done, problems))

    def _self_check_done(self, problems: list[str]) -> None:
        if not problems:
            settings = updater.load_settings()
            settings["checked_version"] = APP_VERSION
            updater.save_settings(settings)
            if self.status_label.cget("text") == _CHECKING:
                self.status_label.configure(text="DocConv works on this computer. "
                                                 "Choose a file to start.")
            return
        listed = "\n".join(f"•  {problem}" for problem in problems)
        self._show_error(f"DocConv found a problem on this computer:\n\n{listed}\n\n"
                         "Please tell the person who set up DocConv, and send them the "
                         f"file {log_path()}.")

    # ---------- Closing ----------

    def _on_close(self) -> None:
        if self.busy and not messagebox.askyesno(
                APP_NAME, "A conversion is still running. Close anyway?", parent=self):
            return
        shutil.rmtree(self.session_dir, ignore_errors=True)  # delete temporary files
        self.destroy()


def main() -> None:
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    app = DocConvApp()
    app.mainloop()