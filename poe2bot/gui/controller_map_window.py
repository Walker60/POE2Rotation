import tkinter as tk
from tkinter import ttk

from poe2bot.controller import encode_controller_key
from poe2bot.gui import geometry, theme
from poe2bot.gui.controller_layouts import CONTROLLER_LAYOUTS, CONTROLLER_TYPE_LABELS


class ControllerMapWindow(tk.Toplevel):
    """Modal picker: choose a controller button by clicking its label
    instead of pressing it. This is the reliable way to bind a Steam Deck's
    built-in controls, which Steam Input keeps from evdev unless poe2bot is
    launched through Steam.

    Labels follow Settings > Controller Type (see controller_layouts.py).
    Clicking calls on_select("controller:<name>") and closes the window.
    `on_close` runs whenever the window closes, picked or cancelled, so
    callers can re-enable UI they disabled.
    """

    def __init__(self, master, controller_type: str, on_select, on_close=None):
        super().__init__(master)
        self._on_select = on_select
        self._on_close = on_close
        self.title(f"{theme.APP_TITLE} — Map Controller Button ({CONTROLLER_TYPE_LABELS[controller_type]})")
        self.resizable(False, False)
        bg = ttk.Style().lookup("TFrame", "background")
        if bg:
            self.configure(bg=bg)

        container = ttk.Frame(self, padding=12)
        container.pack(fill="both", expand=True)
        ttk.Label(container, text="Click the button to use.",
                  style=theme.HINT_LABEL_STYLE).pack(anchor="w", pady=(0, 8))

        groups_row = ttk.Frame(container)
        groups_row.pack()
        for title, buttons in CONTROLLER_LAYOUTS[controller_type]:
            group = ttk.LabelFrame(groups_row, text=title, padding=8)
            group.pack(side="left", padx=(0, 8), fill="y")
            for name, label, row, col in buttons:
                ttk.Button(group, text=label, width=9,
                           command=lambda n=name: self._choose(n)).grid(
                    row=row, column=col, padx=2, pady=2)

        ttk.Button(container, text="Cancel", command=self._cancel).pack(pady=(10, 0))
        geometry.size_window_to_contents(self)
        # Modal: a one-shot picker, unlike Settings/Activity/Hotkey Map.
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.grab_set()
        self.focus_force()

    def _choose(self, name: str):
        self._on_select(encode_controller_key(name))
        self.destroy()
        if self._on_close:
            self._on_close()

    def _cancel(self):
        self.destroy()
        if self._on_close:
            self._on_close()
