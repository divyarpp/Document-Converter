"""details_dialog.py - the small window for the optional details.

It opens over the main window and must be closed before going on. The
values are only passed back when the person clicks Save.
"""

from typing import Callable

import customtkinter as ctk

from .details import FIELDS, clean_details
from .model import UserMetadata


class DetailsDialog(ctk.CTkToplevel):
    def __init__(self, master, current: UserMetadata | None,
                 on_save: Callable[[UserMetadata], None]) -> None:
        super().__init__(master)
        self.on_save = on_save
        self.title("Details (optional)")
        self.geometry("560x560")
        self.resizable(False, True)
        self.transient(master)                  # stays in front of the main window

        font = ctk.CTkFont(size=15)
        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self, font=font, justify="left", anchor="w", wraplength=500,
                     text="Fill in only what you know. These details are saved with "
                          "the converted file, kept apart from the document's own "
                          "words.").grid(row=0, column=0, columnspan=2, sticky="ew",
                                         padx=16, pady=(16, 8))

        self.entries: dict[str, ctk.CTkEntry] = {}
        row = 1
        for name, label, _ in FIELDS:
            if name == "notes":
                continue
            ctk.CTkLabel(self, text=label, font=font, anchor="w").grid(
                row=row, column=0, sticky="w", padx=(16, 8), pady=4)
            entry = ctk.CTkEntry(self, font=font)
            entry.grid(row=row, column=1, sticky="ew", padx=(0, 16), pady=4)
            value = getattr(current, name, None) if current else None
            if value:
                entry.insert(0, value)
            self.entries[name] = entry
            row += 1

        ctk.CTkLabel(self, text="Notes", font=font, anchor="w").grid(
            row=row, column=0, sticky="nw", padx=(16, 8), pady=4)
        self.notes = ctk.CTkTextbox(self, font=font, height=120, wrap="word")
        self.notes.grid(row=row, column=1, sticky="nsew", padx=(0, 16), pady=4)
        if current and current.notes:
            self.notes.insert("1.0", current.notes)
        self.grid_rowconfigure(row, weight=1)

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=row + 1, column=0, columnspan=2, sticky="e", padx=16, pady=16)
        ctk.CTkButton(buttons, text="Clear all", width=110, font=font,
                      fg_color="gray60", command=self._clear).grid(row=0, column=0)
        ctk.CTkButton(buttons, text="Cancel", width=110, font=font, fg_color="gray60",
                      command=self.destroy).grid(row=0, column=1, padx=(10, 0))
        ctk.CTkButton(buttons, text="Save", width=110, font=font,
                      command=self._save).grid(row=0, column=2, padx=(10, 0))

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        # On Windows a new window can open behind the main one; bring it forward,
        # then keep the main window waiting until this one closes.
        self.after(150, self._take_focus)

    def _take_focus(self) -> None:
        self.lift()
        self.focus_force()
        try:
            self.grab_set()
        except Exception:                       # the window was closed very quickly
            pass
        first = next(iter(self.entries.values()), None)
        if first is not None:
            first.focus_set()

    def _clear(self) -> None:
        for entry in self.entries.values():
            entry.delete(0, "end")
        self.notes.delete("1.0", "end")

    def _save(self) -> None:
        values = {name: entry.get() for name, entry in self.entries.items()}
        values["notes"] = self.notes.get("1.0", "end-1c")
        self.on_save(clean_details(values))
        self.destroy()
