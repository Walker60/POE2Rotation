"""Dark-themed replacements for tkinter.messagebox/simpledialog, whose
native dialogs are always light. Signatures mirror the stdlib, so callers
can `from poe2bot.gui import dialogs as messagebox`.
"""
import tkinter as tk
from tkinter import ttk

from poe2bot.gui import theme

_WRAPLENGTH = 360   # message/prompt label wrap width


def _build_dialog(title, parent):
    parent = parent or tk._default_root
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.transient(parent)
    dialog.resizable(False, False)
    bg, _fg, _select_bg, _select_fg = theme.colors()
    dialog.configure(bg=bg)
    return dialog, parent


def _center_over_parent(dialog, parent):
    dialog.update_idletasks()
    if parent is not None:
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
    else:
        px, py = 0, 0
        pw, ph = dialog.winfo_screenwidth(), dialog.winfo_screenheight()
    dw, dh = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x = px + max(0, (pw - dw) // 2)
    y = py + max(0, (ph - dh) // 2)
    dialog.geometry(f"+{x}+{y}")


def _run_modal(dialog, parent):
    _center_over_parent(dialog, parent)
    previous_grab = dialog.grab_current()  # e.g. a calling preview dialog's own modal grab
    dialog.grab_set()
    dialog.focus_force()
    dialog.wait_window(dialog)
    if previous_grab is not None and previous_grab.winfo_exists():
        try:
            previous_grab.grab_set()
            previous_grab.focus_force()
        except tk.TclError:
            pass


def _build_prompt_label(dialog, text, pady_bottom=8, anchor=None):
    """Wrapped message/prompt label at the top of each dialog."""
    label = ttk.Label(dialog, text=text, wraplength=_WRAPLENGTH, justify="left",
                       padding=(16, 16, 16, pady_bottom))
    label.pack(anchor=anchor) if anchor else label.pack()


def _build_ok_cancel_buttons(dialog, container, submit):
    """OK (calls `submit`) and Cancel (closes) buttons."""
    ttk.Button(container, text="OK", style=theme.ACCENT_BUTTON_STYLE, command=submit).pack(side="left", padx=(0, 6))
    ttk.Button(container, text="Cancel", command=dialog.destroy).pack(side="left")


def _message_dialog(title, message, parent, button_style):
    dialog, parent = _build_dialog(title, parent)
    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.bind("<Escape>", lambda _e: dialog.destroy())
    dialog.bind("<Return>", lambda _e: dialog.destroy())

    _build_prompt_label(dialog, message)
    btns = ttk.Frame(dialog, padding=(0, 0, 16, 16))
    btns.pack()
    ok_btn = ttk.Button(btns, text="OK", style=button_style, command=dialog.destroy)
    ok_btn.pack()
    ok_btn.focus_set()

    _run_modal(dialog, parent)


def showinfo(title, message, parent=None) -> None:
    _message_dialog(title, message, parent, theme.ACCENT_BUTTON_STYLE)


def showerror(title, message, parent=None) -> None:
    _message_dialog(title, message, parent, theme.DANGER_BUTTON_STYLE)


def showwarning(title, message, parent=None) -> None:
    _message_dialog(title, message, parent, theme.ACCENT_BUTTON_STYLE)


def askyesno(title, message, parent=None, danger: bool = False) -> bool:
    dialog, parent = _build_dialog(title, parent)
    result = {"value": False}

    def respond(value):
        result["value"] = value
        dialog.destroy()

    dialog.protocol("WM_DELETE_WINDOW", lambda: respond(False))
    dialog.bind("<Escape>", lambda _e: respond(False))

    _build_prompt_label(dialog, message)
    btns = ttk.Frame(dialog, padding=(0, 0, 16, 16))
    btns.pack()
    yes_style = theme.DANGER_BUTTON_STYLE if danger else theme.ACCENT_BUTTON_STYLE
    yes_btn = ttk.Button(btns, text="Yes", style=yes_style, command=lambda: respond(True))
    yes_btn.pack(side="left", padx=(0, 6))
    no_btn = ttk.Button(btns, text="No", command=lambda: respond(False))
    no_btn.pack(side="left")
    # A destructive Yes never becomes the Enter-key default, so an accidental
    # Enter press can't confirm a delete.
    dialog.bind("<Return>", (lambda _e: respond(False)) if danger else (lambda _e: respond(True)))
    (no_btn if danger else yes_btn).focus_set()

    _run_modal(dialog, parent)
    return result["value"]


def askstring(title, prompt, initialvalue=None, parent=None):
    dialog, parent = _build_dialog(title, parent)
    result = {"value": None}

    _build_prompt_label(dialog, prompt, pady_bottom=4, anchor="w")
    var = tk.StringVar(value=initialvalue or "")
    entry = ttk.Entry(dialog, textvariable=var, width=32)
    entry.pack(padx=16, pady=(0, 8), fill="x")
    entry.select_range(0, "end")
    entry.focus_set()

    def submit():
        result["value"] = var.get()
        dialog.destroy()

    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.bind("<Return>", lambda _e: submit())
    dialog.bind("<Escape>", lambda _e: dialog.destroy())

    btns = ttk.Frame(dialog, padding=(0, 0, 0, 16))
    btns.pack()
    _build_ok_cancel_buttons(dialog, btns, submit)

    _run_modal(dialog, parent)
    return result["value"]


def askfloat(title, prompt, initialvalue=None, minvalue=None, maxvalue=None, parent=None):
    dialog, parent = _build_dialog(title, parent)
    result = {"value": None}

    _build_prompt_label(dialog, prompt, pady_bottom=4, anchor="w")
    var = tk.StringVar(value="" if initialvalue is None else f"{initialvalue:g}")
    entry = ttk.Entry(dialog, textvariable=var, width=12)
    entry.pack(padx=16, anchor="w")
    entry.select_range(0, "end")
    entry.focus_set()
    error_var = tk.StringVar(value="")
    ttk.Label(dialog, textvariable=error_var, foreground=theme.DANGER_COLOR,
              padding=(16, 4, 16, 0)).pack(anchor="w")

    def submit():
        text = var.get().strip()
        try:
            value = float(text)
        except ValueError:
            error_var.set("Enter a number.")
            return
        if minvalue is not None and value < minvalue:
            error_var.set(f"Must be at least {minvalue:g}.")
            return
        if maxvalue is not None and value > maxvalue:
            error_var.set(f"Must be at most {maxvalue:g}.")
            return
        result["value"] = value
        dialog.destroy()

    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.bind("<Return>", lambda _e: submit())
    dialog.bind("<Escape>", lambda _e: dialog.destroy())

    btns = ttk.Frame(dialog, padding=16)
    btns.pack()
    _build_ok_cancel_buttons(dialog, btns, submit)

    _run_modal(dialog, parent)
    return result["value"]


def asktimer(title, seconds=5.0, jitter=0.0, parent=None):
    """Prompt for a Timer condition's seconds and +/- jitter. Returns
    (seconds, jitter), or None if cancelled."""
    dialog, parent = _build_dialog(title, parent)
    result = {"value": None}

    fields = ttk.Frame(dialog, padding=(16, 16, 16, 0))
    fields.pack(fill="x")
    seconds_var = tk.StringVar(value=f"{seconds:g}")
    jitter_var = tk.StringVar(value=f"{jitter:g}")
    rows = (("Minimum seconds since this step's last use:", seconds_var),
            ("Random jitter, +/- seconds (0 = none):", jitter_var))
    entries = []
    for row, (label, var) in enumerate(rows):
        ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
        entry = ttk.Entry(fields, textvariable=var, width=8)
        entry.grid(row=row, column=1, sticky="w", pady=2)
        entries.append(entry)
    entries[0].select_range(0, "end")
    entries[0].focus_set()
    error_var = tk.StringVar(value="")
    ttk.Label(dialog, textvariable=error_var, foreground=theme.DANGER_COLOR,
              padding=(16, 4, 16, 0)).pack(anchor="w")

    def submit():
        try:
            seconds_value = float(seconds_var.get().strip())
            jitter_value = float(jitter_var.get().strip() or 0)
        except ValueError:
            error_var.set("Enter a number in both fields.")
            return
        if seconds_value < 0.1:
            error_var.set("Seconds must be at least 0.1.")
            return
        if jitter_value < 0:
            error_var.set("Jitter cannot be negative.")
            return
        result["value"] = (seconds_value, jitter_value)
        dialog.destroy()

    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    dialog.bind("<Return>", lambda _e: submit())
    dialog.bind("<Escape>", lambda _e: dialog.destroy())

    btns = ttk.Frame(dialog, padding=16)
    btns.pack()
    _build_ok_cancel_buttons(dialog, btns, submit)

    _run_modal(dialog, parent)
    return result["value"]
