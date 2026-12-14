import sys

import keyboard
import tkinter as tk
from tkinter import ttk

from poe2bot import app_state, updater
from poe2bot.gui import dialogs as messagebox
from poe2bot.gui import geometry, theme
from poe2bot.gui.controller_layouts import CONTROLLER_TYPE_LABELS
from poe2bot.gui.widgets import make_scrollable_area
from poe2bot.hotkeys import display_name


class SettingsWindow(tk.Toplevel):
    """App-wide settings (active device, focus requirement, controller type,
    app hotkeys, overlay, updates, Advanced config values). `master` is the
    App; every control drives App state, so closing this window loses
    nothing."""

    def __init__(self, master):
        super().__init__(master)
        self._master = master
        self.title(f"{theme.APP_TITLE} — Settings")
        self._canvas = None  # set below -- the plain tk.Canvas backing the scroll area
        self.configure(bg=theme.PALETTE["bg"])

        container = self._build_scroll_area()

        device_frame = ttk.LabelFrame(container, text="Active Device", padding=8)
        device_frame.pack(fill="x")
        ttk.Radiobutton(device_frame, text="Keyboard", variable=master.active_device_var,
                        value="keyboard", command=master._on_active_device_changed).pack(anchor="w")
        ttk.Radiobutton(device_frame, text="Controller", variable=master.active_device_var,
                        value="controller", command=master._on_active_device_changed).pack(anchor="w")

        self._build_bot_toggle_section(container)

        safety_frame = ttk.LabelFrame(container, text="Safety", padding=8)
        safety_frame.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(safety_frame, text="Require game window focus to fire",
                         variable=master.require_game_focus_var,
                         command=master._on_require_game_focus_changed).pack(anchor="w")
        ttk.Label(safety_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                  text="Off lets every rotation fire no matter what window is focused -- only turn "
                       "this off for testing against a target that never takes OS focus itself, or "
                       "if the focus check is unreliable on your setup.").pack(anchor="w", pady=(4, 0))

        controller_frame = ttk.LabelFrame(container, text="Controller", padding=8)
        controller_frame.pack(fill="x", pady=(8, 0))
        ttk.Label(controller_frame, text="Controller type:").pack(anchor="w")
        controller_type_combo = ttk.Combobox(
            controller_frame, textvariable=master.controller_type_var,
            values=list(CONTROLLER_TYPE_LABELS.values()), state="readonly")
        controller_type_combo.pack(fill="x", pady=(2, 0))
        controller_type_combo.bind("<<ComboboxSelected>>", master._on_controller_type_changed)
        ttk.Label(controller_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                  text="Which labels/layout every controller button map (the step editor's \"Map "
                       "Controller Button\" and each hotkey row's \"Map...\") shows -- doesn't change "
                       "which controller is actually read.").pack(anchor="w", pady=(4, 0))
        if sys.platform == "win32":
            self._vigembus_btn = ttk.Button(
                controller_frame, text="Install ViGEmBus Driver...",
                command=master._on_install_vigembus_clicked)
            self._vigembus_btn.pack(fill="x", pady=(8, 0))
            ttk.Label(controller_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                      text="Needed for a step to press a virtual controller button -- a "
                           "from-source run already installs this as a side effect of `pip install "
                           "-r requirements.txt`; this button covers the packaged .exe build, which "
                           "has no such install step of its own. Safe to click even if it's already "
                           "installed.").pack(anchor="w", pady=(4, 0))

        window_frame = ttk.LabelFrame(container, text="Windows", padding=8)
        window_frame.pack(fill="x", pady=(8, 0))
        overlay_btns = ttk.Frame(window_frame)
        overlay_btns.pack(fill="x")
        overlay_btns.columnconfigure((0, 1, 2), weight=1)
        ttk.Button(overlay_btns, text="Show Activity Overlay",
                   command=master._on_show_activity_window_clicked).grid(row=0, column=0, sticky="ew")
        ttk.Button(overlay_btns, text="Hide",
                   command=master._on_hide_activity_window_clicked).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(overlay_btns, text="Reset Position",
                   command=master._on_reset_activity_overlay_clicked).grid(row=0, column=2, sticky="ew")
        opacity_row = ttk.Frame(window_frame)
        opacity_row.pack(fill="x", pady=(6, 0))
        ttk.Label(opacity_row, text="Overlay opacity").pack(side="left")
        opacity = ttk.Scale(opacity_row, from_=app_state.OVERLAY_MIN_OPACITY, to=1.0,
                            variable=master.overlay_opacity_var, command=master._on_overlay_opacity_changed)
        opacity.pack(side="left", fill="x", expand=True, padx=(8, 0))
        opacity.bind("<ButtonRelease-1>", lambda _e: master._persist_app_state_quietly())
        click_through = ttk.Checkbutton(
            window_frame, text="Clicks pass through the overlay (to the game)",
            variable=master.overlay_click_through_var, command=master._on_overlay_click_through_changed)
        click_through.pack(anchor="w", pady=(4, 0))
        if sys.platform != "win32":
            click_through.state(["disabled"])
        ttk.Label(window_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                  text="While clicks pass through, the overlay can't be dragged or closed by "
                       "clicking -- use Hide/Reset Position here, or turn this off to move it."
                       + ("" if sys.platform == "win32" else " (Windows only.)")).pack(anchor="w", pady=(2, 6))
        ttk.Button(window_frame, text="Show Hotkey Map...",
                   command=master._on_show_hotkey_map_clicked).pack(fill="x", pady=(4, 0))
        ttk.Button(window_frame, text="Open Logs Folder",
                   command=master._on_view_logs_clicked).pack(fill="x", pady=(4, 0))

        if updater.IS_SUPPORTED:
            self._build_updates_section(container)

        self._build_screen_grab_section(container)
        self._build_advanced_section(container)

        # A Canvas doesn't size to its content, so request the content's size
        # or size_window_to_contents falls back to the minimums.
        container.update_idletasks()
        self._canvas.configure(width=container.winfo_reqwidth(), height=container.winfo_reqheight())
        geometry.size_window_to_contents(self, min_width=380, min_height=300)

    def _build_scroll_area(self) -> ttk.Frame:
        """Returns a scrollable frame for the sections, so the window can
        shrink to fit a small screen like the Steam Deck's."""
        canvas, container = make_scrollable_area(self, padding=12)
        self._canvas = canvas
        return container

    def _build_updates_section(self, container):
        """Packaged builds only (updater.IS_SUPPORTED); a source run has
        nothing to replace."""
        updates_frame = ttk.LabelFrame(container, text="Updates", padding=8)
        updates_frame.pack(fill="x", pady=(8, 0))
        ttk.Label(updates_frame, text=f"Current version: {updater.current_version()}",
                  style=theme.HINT_LABEL_STYLE).pack(anchor="w")
        self._update_btn = ttk.Button(
            updates_frame, text="Check for Updates...", command=self._master._on_check_for_updates_clicked)
        self._update_btn.pack(fill="x", pady=(4, 0))
        # Packed only during a download -- see set_update_progress.
        self._update_progress = ttk.Progressbar(updates_frame, orient="horizontal", mode="determinate", maximum=100)

    def set_update_button_state(self, state: str, text: str):
        """Called by UpdaterMixin as a check/download progresses."""
        self._update_btn.config(state=state, text=text)

    def set_update_progress(self, fraction: "float | None"):
        """Shows the progress bar at `fraction` (0..1), or hides it for None.
        UpdaterMixin passes a fraction only while downloading with a known size."""
        if fraction is None:
            self._update_progress.pack_forget()
            return
        if not self._update_progress.winfo_ismapped():
            self._update_progress.pack(fill="x", pady=(4, 0))
        self._update_progress.config(value=max(0.0, min(1.0, fraction)) * 100)

    def set_vigembus_button_state(self, state: str, text: str):
        """Called by ControllerDriverMixin. The button exists only on Windows."""
        if sys.platform == "win32":
            self._vigembus_btn.config(state=state, text=text)

    def _build_bot_toggle_section(self, container):
        """The Start/Stop Hotkey, which toggles the bot from anywhere. Unlike
        other hotkeys it stays live while the bot is stopped, so it can
        restart it."""
        toggle_frame = ttk.LabelFrame(container, text="Start/Stop Hotkey", padding=8)
        toggle_frame.pack(fill="x", pady=(8, 0))

        self._bot_toggle_label_var = tk.StringVar(value=display_name(self._master.bot_toggle_hotkey))
        row = ttk.Frame(toggle_frame)
        row.pack(fill="x")
        ttk.Label(row, textvariable=self._bot_toggle_label_var, width=14, anchor="w").pack(side="left")
        self._bot_toggle_bind_btn = ttk.Button(
            row, text="Bind...", command=self._master._on_bind_bot_toggle_hotkey_clicked)
        self._bot_toggle_bind_btn.pack(side="left", padx=(4, 0))
        self._bot_toggle_map_btn = ttk.Button(
            row, text="Map...", command=self._master._on_map_bot_toggle_hotkey_clicked)
        self._bot_toggle_map_btn.pack(side="left", padx=(4, 0))
        self._bot_toggle_unbind_btn = ttk.Button(
            row, text="Unbind", command=self._master._on_unbind_bot_toggle_hotkey_clicked)
        self._bot_toggle_unbind_btn.pack(side="left", padx=(4, 0))
        ttk.Label(toggle_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                  text="Starts/stops the bot's own hotkey listening, same as the Start/Stop Bot "
                       "button -- and unlike every other hotkey, keeps working even while the bot "
                       "is stopped.").pack(anchor="w", pady=(4, 0))
        # A capture started before this window was last closed may still be waiting.
        self.set_bot_toggle_buttons_enabled(not self._master._bot_toggle_capture_busy)

    def set_bot_toggle_buttons_enabled(self, enabled: bool):
        """Called by App while a capture for this row is in flight."""
        state = "normal" if enabled else "disabled"
        self._bot_toggle_bind_btn.config(state=state)
        self._bot_toggle_map_btn.config(state=state)
        self._bot_toggle_unbind_btn.config(state=state)

    def refresh_bot_toggle_label(self):
        self._bot_toggle_label_var.set(display_name(self._master.bot_toggle_hotkey))

    def _build_screen_grab_section(self, container):
        """The Screen Grab Hotkey: when set, adding or recalibrating an
        Image/Pixel condition waits for it instead of capturing at once (see
        CalibrationMixin._await_grab_hotkey_or_capture_now)."""
        grab_frame = ttk.LabelFrame(container, text="Screen Grab Hotkey", padding=8)
        grab_frame.pack(fill="x", pady=(8, 0))

        self._screen_grab_label_var = tk.StringVar(value=display_name(self._master.screen_grab_hotkey))
        row = ttk.Frame(grab_frame)
        row.pack(fill="x")
        ttk.Label(row, textvariable=self._screen_grab_label_var, width=14, anchor="w").pack(side="left")
        self._screen_grab_bind_btn = ttk.Button(
            row, text="Bind...", command=self._master._on_bind_screen_grab_hotkey_clicked)
        self._screen_grab_bind_btn.pack(side="left", padx=(4, 0))
        self._screen_grab_map_btn = ttk.Button(
            row, text="Map...", command=self._master._on_map_screen_grab_hotkey_clicked)
        self._screen_grab_map_btn.pack(side="left", padx=(4, 0))
        self._screen_grab_unbind_btn = ttk.Button(
            row, text="Unbind", command=self._master._on_unbind_screen_grab_hotkey_clicked)
        self._screen_grab_unbind_btn.pack(side="left", padx=(4, 0))
        ttk.Label(grab_frame, style=theme.HINT_LABEL_STYLE, wraplength=320, justify="left",
                  text="Used when adding or recalibrating an Image or Pixel condition -- arms a "
                       "screen grab you can trigger from anywhere, instead of capturing immediately "
                       "when you click Add.").pack(anchor="w", pady=(4, 0))
        self.set_screen_grab_buttons_enabled(not self._master._screen_grab_capture_busy)

    def set_screen_grab_buttons_enabled(self, enabled: bool):
        """Called by CalibrationMixin while a capture for this row is in flight."""
        state = "normal" if enabled else "disabled"
        self._screen_grab_bind_btn.config(state=state)
        self._screen_grab_map_btn.config(state=state)
        self._screen_grab_unbind_btn.config(state=state)

    def refresh_screen_grab_label(self):
        self._screen_grab_label_var.set(display_name(self._master.screen_grab_hotkey))

    def _build_advanced_section(self, container):
        """The four config.py values otherwise set by environment variables,
        plus the Client.txt path. Applied live and persisted on Save."""
        advanced = ttk.LabelFrame(container, text="Advanced", padding=8)
        advanced.pack(fill="x", pady=(8, 0))

        self._process_var = tk.StringVar(value=self._master.game_process_name)
        self._panic_key_var = tk.StringVar(value=self._master.panic_key)
        self._min_tap_var = tk.StringVar(value=str(self._master.controller_min_tap_ms))
        self._controller_index_var = tk.StringVar(value=str(self._master.controller_index))
        self._client_log_var = tk.StringVar(value=self._master.client_log_path or "")

        rows = (
            ("Target process:", self._process_var,
             "Exact .exe name from Task Manager > Details -- e.g. PathOfExileSteam.exe"),
            ("Panic key:", self._panic_key_var,
             "Instantly stops every running rotation -- a keyboard key name, e.g. f12"),
            ("Controller min tap (ms):", self._min_tap_var,
             "Floor for an instant controller-encoded tap with no Hold configured"),
            ("Controller index:", self._controller_index_var,
             "Which controller is your real, physically-held one -- an XInput slot (0-3) on "
             "Windows, or a position in the list of detected gamepads on Linux"),
            ("Client.txt path:", self._client_log_var,
             "The game log zone triggers read. Blank = find it beside the running game "
             "(<game folder>/logs/Client.txt)"),
        )
        for label, var, hint in rows:
            row = ttk.Frame(advanced)
            row.pack(fill="x", pady=(0, 6))
            ttk.Label(row, text=label, width=22, anchor="w").pack(side="left")
            ttk.Entry(row, textvariable=var, width=20).pack(side="left")
            ttk.Label(advanced, text=hint, style=theme.HINT_LABEL_STYLE).pack(anchor="w", pady=(0, 6))

        self._advanced_error_var = tk.StringVar(value="")
        self._advanced_error_label = ttk.Label(
            advanced, textvariable=self._advanced_error_var, foreground=theme.DANGER_COLOR, wraplength=320, justify="left")
        # Packed only while there's a validation problem.

        ttk.Button(advanced, text="Save", command=self._on_save_advanced_clicked).pack(fill="x", pady=(4, 0))

    def _on_save_advanced_clicked(self):
        process_name = self._process_var.get().strip()
        panic_key = self._panic_key_var.get().strip()
        problems = []
        if not process_name:
            problems.append("Target process cannot be blank.")
        if not panic_key:
            problems.append("Panic key cannot be blank.")
        else:
            try:
                keyboard.parse_hotkey(panic_key)
            except ValueError:
                problems.append(f"'{panic_key}' is not a recognized key name.")
        try:
            min_tap_ms = int(self._min_tap_var.get())
            if min_tap_ms < 0:
                problems.append("Controller min tap (ms) cannot be negative.")
        except ValueError:
            problems.append("Controller min tap (ms) must be a whole number.")
            min_tap_ms = None
        try:
            controller_index = int(self._controller_index_var.get())
            # XInput has 4 slots; on Linux it indexes the gamepads evdev finds.
            max_index = 3 if sys.platform == "win32" else None
            if controller_index < 0 or (max_index is not None and controller_index > max_index):
                problems.append(
                    "Controller index must be between 0 and 3 (XInput supports exactly 4 slots)."
                    if max_index is not None else "Controller index cannot be negative.")
        except ValueError:
            problems.append("Controller index must be a whole number.")
            controller_index = None

        if problems:
            self._advanced_error_var.set(" ".join(problems))
            self._advanced_error_label.pack(anchor="w", pady=(0, 6))
            return
        self._advanced_error_var.set("")
        self._advanced_error_label.pack_forget()

        client_log_path = self._client_log_var.get().strip().strip('"') or None
        self._master._on_advanced_settings_changed(
            process_name, panic_key, min_tap_ms, controller_index, client_log_path)
        messagebox.showinfo("Settings saved", "Advanced settings applied.", parent=self)
