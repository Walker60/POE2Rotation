import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import keyboard

from poe2bot import app_state, config, controller, storage, updater
from poe2bot.zone_watcher import ZoneWatcher
from poe2bot.controller_input import peek_controller_reader
from poe2bot.executor import RotationManager, STATUS_RUNNING
from poe2bot.focus import reset_process_cache
from poe2bot.hotkeys import HotkeyManager, display_name
from poe2bot.log_setup import get_logger
from poe2bot.models import Rotation, replace_step_fields, folder_in_scope, iter_steps

from poe2bot.gui import dialogs as messagebox
from poe2bot.gui import geometry, icon, theme
from poe2bot.gui.theme import APP_TITLE
from poe2bot.gui.activity_window import ActivityWindow
from poe2bot.gui.controller_layouts import CONTROLLER_TYPE_LABELS, controller_type_from_label
from poe2bot.gui.controller_map_window import ControllerMapWindow
from poe2bot.gui.hotkey_map_window import HotkeyMapWindow
from poe2bot.gui.settings_window import SettingsWindow
from poe2bot.gui.rotation_list import RotationListMixin
from poe2bot.gui.step_editor import StepEditorMixin
from poe2bot.gui.drag_drop import DragDropMixin
from poe2bot.gui.calibration import CalibrationMixin
from poe2bot.gui.conditions import ConditionsMixin
from poe2bot.gui.condition_groups import ConditionGroupsMixin
from poe2bot.gui.skill_condition_groups import SkillConditionGroupsMixin
from poe2bot.gui.gate_editor import GateEditorMixin
from poe2bot.gui.action_labels import ACTION_LABELS
from poe2bot.gui.hotkeys_ui import HotkeysMixin
from poe2bot.gui.autosave import AutosaveMixin
from poe2bot.gui.undo import UndoMixin
from poe2bot.gui.updater_ui import UpdaterMixin
from poe2bot.gui.controller_driver_ui import ControllerDriverMixin
from poe2bot.gui.widgets import CollapsibleSection, Tooltip, make_scrollable_area
from poe2bot.gui.constants import STATUS_COLORS

log = get_logger()


def _version_label() -> str:
    """'v<version>' for packaged builds; 'dev <sha>' from a source checkout."""
    version = updater.current_version()
    if version != "dev":
        return f"v{version}"
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=os.path.dirname(os.path.abspath(__file__)),
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        sha = ""
    return f"dev {sha}" if sha else "dev"


class App(tk.Tk, RotationListMixin, StepEditorMixin, DragDropMixin,
          CalibrationMixin, ConditionsMixin, ConditionGroupsMixin, SkillConditionGroupsMixin, GateEditorMixin,
          HotkeysMixin, AutosaveMixin, UndoMixin, UpdaterMixin, ControllerDriverMixin):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)

        state = app_state.load_state()
        theme.apply_theme(self)
        self._app_icon = icon.set_app_icon(self)

        # A saved value overrides config.py's default. Written back onto the config
        # module below so modules that read config.XXX at use time see it too.
        self.game_process_name = state["game_process_name"] or config.GAME_PROCESS_NAME
        self.panic_key = state["panic_key"] or config.PANIC_KEY
        self.controller_min_tap_ms = (
            config.CONTROLLER_MIN_TAP_MS if state["controller_min_tap_ms"] is None
            else state["controller_min_tap_ms"])
        self.controller_index = (
            config.CONTROLLER_INDEX if state["controller_index"] is None else state["controller_index"])
        # `is None`, not `or`: False is a meaningful saved value.
        self.require_game_focus = (
            config.REQUIRE_GAME_FOCUS if state["require_game_focus"] is None else state["require_game_focus"])
        # For these two hotkeys None just means "not configured"; there is no config default.
        self.screen_grab_hotkey = state["screen_grab_hotkey"]
        self.bot_toggle_hotkey = state["bot_toggle_hotkey"]
        self.client_log_path = state["client_log_path"]  # None = auto-detect
        self.overlay_geometry = state["overlay_geometry"]
        self.overlay_opacity_var = tk.DoubleVar(value=state["overlay_opacity"])
        self.overlay_click_through_var = tk.BooleanVar(value=state["overlay_click_through"])
        config.GAME_PROCESS_NAME = self.game_process_name
        config.PANIC_KEY = self.panic_key
        config.CONTROLLER_MIN_TAP_MS = self.controller_min_tap_ms
        config.CONTROLLER_INDEX = self.controller_index
        config.REQUIRE_GAME_FOCUS = self.require_game_focus

        self.status_queue = queue.Queue()
        self.activity_queue = queue.Queue()
        self.activity_window = None  # ActivityWindow, created lazily on first STATUS_RUNNING
        self.settings_window = None  # SettingsWindow, created lazily on first "Settings..." click
        self.hotkey_map_window = None  # HotkeyMapWindow, created lazily on first "Show Hotkey Map..." click
        self.rotation_manager = RotationManager(
            on_status_change=self._queue_status, on_activity=self._queue_activity)
        # panic_key passed explicitly: HotkeyManager's default arg was bound at
        # import time, before the saved override above applied.
        self.hotkey_manager = HotkeyManager(
            self.rotation_manager, panic_key=self.panic_key, screen_grab_hotkey=self.screen_grab_hotkey,
            bot_toggle_hotkey=self.bot_toggle_hotkey,
            on_bot_toggle=lambda: self.status_queue.put(("__bot_toggle_fired__", None)))
        self.bot_enabled = True
        # Last area seen in Client.txt and whether it's a town/hideout; None until
        # the first one is read. Drives rotations with trigger_mode "zone".
        self.current_area = None
        self.current_area_is_safe = True
        self.zone_watcher = ZoneWatcher(
            lambda area, safe: self.status_queue.put(("__zone_changed__", (area, safe))),
            override_path=self.client_log_path)

        self.active_folder = state["active_folder"]  # None = "(All Folders)" -- no scoping restriction
        self.active_device = state["active_device"]  # "keyboard" or "controller"
        self.controller_type = state["controller_type"]  # "xbox" or "steam_deck" -- see controller_layouts.py

        # Create the virtual pad early (see controller.warm_up for the hot-plug timing
        # issue). On Windows only in Controller mode, so keyboard users never get a
        # virtual Xbox pad. Threaded so a slow setup can't delay the window.
        if sys.platform != "win32" or self.active_device == "controller":
            threading.Thread(target=controller.warm_up, daemon=True).start()
        # Passthrough (see controller.py) follows Active Device from startup.
        controller.set_passthrough_enabled(self.active_device == "controller")

        self.rotations = {}          # name -> Rotation, mirrors what's on disk
        self.editing_original_name = None    # name of rotation being edited, or None if new/unsaved
        self.editing_steps = []              # working list[Step] for the form
        self._undo_stack = []                 # step-list snapshots -- see UndoMixin
        self._redo_stack = []
        self._undo_baseline = None
        self.pending_hotkey = None            # hotkey chosen in this edit session (may be unchanged)
        self.pending_cancel_key = None        # cancel key chosen in this edit session (may be unchanged)
        self.pending_reset_key = None         # reset key chosen in this edit session (may be unchanged)
        self.pending_pause_key = None         # pause key chosen in this edit session (may be unchanged)
        # The other device's (hotkey, cancel, reset, pause) for an unsaved form.
        self.pending_alt_keys = (None, None, None, None)
        # A Settings Bind... capture is in flight; blocks starting a second one.
        self._bot_toggle_capture_busy = False
        self._screen_grab_capture_busy = False
        # Form's core fields as of the last step selection, to detect user edits.
        self._selected_step_core_snapshot = None
        self._bulk_step_refs = None           # Steps shown together when several are selected --
        self._bulk_step_baseline = None       # see StepEditorMixin._populate_bulk_step_form
        self._autosave_suppress_depth = 0     # >0 while code (not the user) fills tracked fields
        self._autosave_after_id = None        # pending debounced _autosave() call, or None
        self._steps_tree_row_objs = {}        # steps-tree iid -> Step/group object (by identity, survives reorder)
        self._step_clipboard = []             # list[Step]; on the App so paste works across rotations
        self._condition_clipboard = []        # list[Condition]; same lifetime as _step_clipboard
        self._drag_candidate = None    # list[(step_idx, cond_idx_or_None)] being dragged, or None
        self._drag_active = False      # True once the mouse has moved past the drag threshold
        self._drag_start_xy = (0, 0)
        self._drop_target_iid = None   # currently tag-highlighted row during a drag, if any
        # The objects loaded into the editor, tracked by identity (not index) so an
        # in-progress edit commits to the right object even after a reorder. At most
        # one of the three is set.
        self._selected_step_ref = None         # Step in the Selected Step form
        self._selected_group_ref = None        # ConditionGroup (Section Gate)
        self._selected_skill_group_ref = None  # SkillConditionGroup (Condition Group)
        self._section_collapse_overrides = {}  # id(step) -> {"conditions": bool}; session-only manual override
        self._gate_editor_kind = None      # None/"condition"/"skill_group"/"rotation_group" -- see GateEditorMixin
        self._gate_editor_obj = None       # the object the gate editor is showing
        self._gate_editor_nested = False   # only meaningful when _gate_editor_kind == "condition"
        self.rotation_filter_var = tk.StringVar()  # substring filter for the rotation list
        self._rotation_filter_after_id = None  # pending debounced _refresh_rotation_tree() call, or None
        self._calibration_hint_shown = False  # once-per-session calibration help popup
        self._no_gamepad_hint_shown = False  # once-per-session "evdev sees no gamepad" popup
        self._last_calib_rect = None  # game client rect (left, top, width, height) at the last screenshot
        self._grab_waiting_dialog = None      # the "Waiting for Screen Grab" Toplevel, or None
        self._pending_grab_capture_fn = None  # the capture to run once the screen grab hotkey fires, or None
        self._pending_grab_cancel_fn = None  # run if the screen grab wait is cancelled, or None

        self._build_widgets()
        has_unparseable = self._load_rotations_from_disk()
        self._sweep_templates(known_unparseable=has_unparseable)
        self._refresh_rotation_tree()
        self._new_rotation()
        geometry.size_window_to_contents(self)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.zone_watcher.start()  # after the rotations load, so the first event finds them
        self.after(200, self._poll_status_queue)

    # ---- startup -----------------------------------------------------

    def _persist_app_state(self):
        """Writes every app-wide preference to app_state.json. The one place
        that lists them all."""
        app_state.save_state(
            self.active_folder, self.active_device, self.controller_type, "dark",
            self.game_process_name, self.panic_key,
            self.controller_min_tap_ms, self.controller_index, self.require_game_focus,
            self.screen_grab_hotkey, self.bot_toggle_hotkey,
            self.overlay_geometry, round(self.overlay_opacity_var.get(), 2), self.overlay_click_through_var.get(),
            self.client_log_path)

    def _load_rotations_from_disk(self) -> bool:
        """Loads every rotation file into self.rotations. Returns whether any
        failed to parse, so the template sweep needn't re-parse to find out."""
        rotations, has_unparseable = storage.load_all_rotations_and_check()
        for name, rotation in rotations.items():
            self.rotations[name] = rotation
            self.rotation_manager.load(rotation)
            if self._rotation_hotkeys_should_be_live(rotation):
                self._bind_rotation_hotkeys(rotation)
        return has_unparseable

    # ---- Active Folder / Active Device scoping --------------------------------

    def _folder_in_scope(self, folder: str) -> bool:
        return folder_in_scope(folder, self.active_folder)

    def _rotation_hotkeys_should_be_live(self, rotation: Rotation) -> bool:
        """True if `rotation`'s hotkeys should be bound: in Active Folder scope
        and Enabled. Unbound keys are free for other rotations to use."""
        return self._folder_in_scope(rotation.folder) and rotation.enabled

    def _known_folder_prefixes(self) -> list:
        """Every rotation folder plus its ancestors, so "Warrior" is pickable as
        an Active Folder even if only "Warrior/Boss" holds rotations."""
        prefixes = set()
        for rotation in self.rotations.values():
            if not rotation.folder:
                continue
            parts = rotation.folder.split("/")
            for i in range(1, len(parts) + 1):
                prefixes.add("/".join(parts[:i]))
        return sorted(prefixes)

    @staticmethod
    def _live_trigger_hotkey(rotation: Rotation):
        """The key that should start `rotation`: its hotkey, or None in zone
        mode, where entering a zone starts it instead (the saved hotkey is
        kept for switching back)."""
        return None if rotation.trigger_mode == "zone" else rotation.hotkey

    def _bind_rotation_hotkeys(self, rotation: Rotation):
        """Registers rotation's saved hotkey/cancel/reset/pause keys with
        HotkeyManager. bind(None, ...) would leak a never-matching keyboard
        hook, so the trigger key must be guarded."""
        trigger_hotkey = self._live_trigger_hotkey(rotation)
        if trigger_hotkey:
            try:
                self.hotkey_manager.bind(trigger_hotkey, rotation.name)
            except ValueError as e:
                messagebox.showwarning("Hotkey conflict", str(e))
        if rotation.cancel_key:
            self.hotkey_manager.set_cancel_key(rotation.name, rotation.cancel_key)
        if rotation.reset_key:
            self.hotkey_manager.set_reset_key(rotation.name, rotation.reset_key)
        if rotation.pause_key:
            self.hotkey_manager.set_pause_key(rotation.name, rotation.pause_key)

    def _clear_rotation_hotkeys(self, name: str):
        """Releases all live registrations for `name`; the Rotation's saved
        keys are untouched. Safe if nothing is bound."""
        self.hotkey_manager.unbind(name)
        self.hotkey_manager.set_cancel_key(name, None)
        self.hotkey_manager.set_reset_key(name, None)
        self.hotkey_manager.set_pause_key(name, None)

    def _reconcile_hotkey_scope(self, rotation: Rotation, was_active: bool):
        """Call after rotation.folder/enabled or active_folder changes.
        Newly inactive rotations are stopped and unbound; newly active ones
        are bound from their saved keys."""
        now_active = self._rotation_hotkeys_should_be_live(rotation)
        if was_active and not now_active:
            self.rotation_manager.cancel(rotation.name)
            self._clear_rotation_hotkeys(rotation.name)
        elif now_active and not was_active:
            self._bind_rotation_hotkeys(rotation)

    def _on_active_folder_changed(self, _event=None):
        selected = self.active_folder_var.get()
        new_active = None if selected == "(All Folders)" else selected
        if new_active == self.active_folder:
            return
        old_active = self.active_folder
        self.active_folder = new_active
        for rotation in self.rotations.values():
            self._reconcile_hotkey_scope(
                rotation, folder_in_scope(rotation.folder, old_active) and rotation.enabled)
        self._persist_app_state()
        self._refresh_rotation_tree()

    @staticmethod
    def _swap_device_keys(rotation: Rotation):
        """Swaps every keyboard<->controller key pair of `rotation` in place.
        Its own inverse."""
        rotation.hotkey, rotation.alt_hotkey = rotation.alt_hotkey, rotation.hotkey
        rotation.cancel_key, rotation.alt_cancel_key = rotation.alt_cancel_key, rotation.cancel_key
        rotation.reset_key, rotation.alt_reset_key = rotation.alt_reset_key, rotation.reset_key
        rotation.pause_key, rotation.alt_pause_key = rotation.alt_pause_key, rotation.pause_key
        for step in iter_steps(rotation.steps):
            step.key, step.alt_key = step.alt_key, step.key

    def _on_active_device_changed(self):
        new_device = self.active_device_var.get()
        if new_device == self.active_device:
            return
        # Save any pending edit BEFORE swapping; flushed afterward it would mix the
        # form's pre-swap keys with the swapped alt_* fields and lose a device's keys.
        if not self._confirm_leave_unsaveable_rotation():
            self.active_device_var.set(self.active_device)
            return
        # Runners read these same objects, so stop and join them before mutating.
        self.rotation_manager.stop_all()
        self.rotation_manager.join_all()
        swapped = []
        for rotation in self.rotations.values():
            self._swap_device_keys(rotation)
            try:
                storage.save_rotation(rotation)
            except OSError as e:
                # Roll back and stay on the old device. This file was never
                # replaced (save_rotation writes a temp file first).
                self._swap_device_keys(rotation)
                not_restored = []
                for done in swapped:
                    self._swap_device_keys(done)
                    try:
                        storage.save_rotation(done)
                    except OSError:
                        not_restored.append(done.name)
                self.active_device_var.set(self.active_device)
                extra = (f"\n\nThese could not be written back and still have their keys swapped on "
                         f"disk: {', '.join(not_restored)}." if not_restored else "")
                messagebox.showerror(
                    "Active Device switch failed",
                    f"Could not save '{rotation.name}' after swapping its keys: {e}\n\n"
                    f"Nothing was changed; still using {self.active_device.capitalize()}.{extra}")
                return
            swapped.append(rotation)
        self.active_device = new_device
        # Release everything first, then bind, so one rotation's new key can't
        # collide with another's not-yet-swapped old one.
        live = [r for r in self.rotations.values() if self._rotation_hotkeys_should_be_live(r)]
        for rotation in live:
            self._clear_rotation_hotkeys(rotation.name)
        for rotation in live:
            self._bind_rotation_hotkeys(rotation)
        if self.editing_original_name in self.rotations:
            self._load_rotation_into_form(self.rotations[self.editing_original_name])
        else:
            self._swap_unsaved_form_device_keys()
        self._persist_app_state()
        self._refresh_rotation_tree()
        # Same warm-up as __init__, for switching to Controller mid-session on
        # Windows. A no-op if the pad already exists.
        if self.active_device == "controller" and sys.platform == "win32":
            threading.Thread(target=controller.warm_up, daemon=True).start()
        controller.set_passthrough_enabled(self.active_device == "controller")

    def _swap_unsaved_form_device_keys(self):
        """Active Device swap for an unsaved form: swaps editing_steps' keys
        and pending_* with pending_alt_keys, then redisplays them."""
        for step in iter_steps(self.editing_steps):
            step.key, step.alt_key = step.alt_key, step.key
        current = (self.pending_hotkey, self.pending_cancel_key, self.pending_reset_key, self.pending_pause_key)
        (self.pending_hotkey, self.pending_cancel_key,
         self.pending_reset_key, self.pending_pause_key) = self.pending_alt_keys
        self.pending_alt_keys = current
        with self._autosave_suppressed():
            self.hotkey_label_var.set(display_name(self.pending_hotkey))
            self.cancel_key_label_var.set(display_name(self.pending_cancel_key))
            self.reset_key_label_var.set(display_name(self.pending_reset_key))
            self.pause_key_label_var.set(display_name(self.pending_pause_key))
            # The step form shows the old device's key -- reload it from the tree.
            self.tree.selection_remove(*self.tree.selection())
            self._reset_step_core_fields()
            self._refresh_steps_tree()

    def _on_require_game_focus_changed(self):
        """Takes effect live: runners read config.REQUIRE_GAME_FOCUS on every
        step."""
        new_value = self.require_game_focus_var.get()
        if new_value == self.require_game_focus:
            return
        self.require_game_focus = new_value
        config.REQUIRE_GAME_FOCUS = new_value
        self._persist_app_state()

    def _on_controller_type_changed(self, _event=None):
        """Cosmetic only: picks the labels/layout the Map Controller Button
        window shows. Stored button names are unaffected."""
        new_type = controller_type_from_label(self.controller_type_var.get())
        if new_type == self.controller_type:
            return
        self.controller_type = new_type
        self._persist_app_state()

    def _on_advanced_settings_changed(self, game_process_name: str, panic_key: str,
                                       controller_min_tap_ms: int, controller_index: int,
                                       client_log_path=None):
        """Applies and persists the Advanced settings, already validated by
        SettingsWindow. All take effect live."""
        if panic_key != self.panic_key:
            conflicts = self.hotkey_manager.bound_to(panic_key)
            if conflicts:
                messagebox.showwarning(
                    "Panic key already in use",
                    f"'{display_name(panic_key)}' is currently bound as the trigger hotkey for "
                    f"{', '.join(conflicts)}. It'll still become the new panic key, but pressing "
                    "it will now only stop every rotation instead of also triggering "
                    f"{'that one' if len(conflicts) == 1 else 'those'} -- rebind "
                    f"{'it' if len(conflicts) == 1 else 'them'} to a different key.")
            self.hotkey_manager.set_panic_key(panic_key)
            self.panic_key = panic_key
            config.PANIC_KEY = panic_key

        if game_process_name != self.game_process_name:
            self.game_process_name = game_process_name
            config.GAME_PROCESS_NAME = game_process_name
            reset_process_cache()

        if controller_min_tap_ms != self.controller_min_tap_ms:
            self.controller_min_tap_ms = controller_min_tap_ms
            config.CONTROLLER_MIN_TAP_MS = controller_min_tap_ms

        if client_log_path != self.client_log_path:
            self.client_log_path = client_log_path
            self.zone_watcher.set_path(client_log_path)

        if controller_index != self.controller_index:
            self.controller_index = controller_index
            config.CONTROLLER_INDEX = controller_index
            existing_reader = peek_controller_reader()
            if existing_reader is not None:
                existing_reader.set_index(controller_index)

        self._persist_app_state()

    # ---- widget layout -------------------------------------------------

    def _build_widgets(self):
        # Order matters: each builder packs into the window/scroll_body as it runs.
        self._build_menu_bar()
        self._build_bottom_bar()
        self._build_rotation_list_panel()
        right = self._build_rotation_form_header()
        scroll_body = self._build_editor_scroll_area(right)
        self._build_hotkeys_section(scroll_body)
        self._build_steps_tree(scroll_body)
        self._build_step_fields_section(scroll_body)
        self._build_gate_editor_section(scroll_body)

    def _build_bottom_bar(self):
        """The full-width bottom strip: Stop/Start Bot, status, version, Settings."""
        # Must be packed before the side="left" panels, or they take full-height
        # columns and leave this bar only a sliver of width.
        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x")
        self.toggle_btn = ttk.Button(bottom, text="Stop Bot", command=self._toggle_bot)
        self.toggle_btn.pack(side="left")
        self.status_var = tk.StringVar(value="Bot running. Hotkeys are live.")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left", padx=8)
        # Settings widgets bind to these vars; owned here so they exist before
        # Settings is ever opened and survive it being closed.
        self.active_device_var = tk.StringVar(value=self.active_device)
        self.controller_type_var = tk.StringVar(value=CONTROLLER_TYPE_LABELS[self.controller_type])
        self.require_game_focus_var = tk.BooleanVar(value=self.require_game_focus)
        ttk.Label(bottom, text=_version_label(), style=theme.FOOTER_LABEL_STYLE).pack(
            side="right", padx=(8, 0), anchor="s")
        ttk.Button(bottom, text="Settings...", command=self._on_show_settings_clicked).pack(side="right")

    def _build_menu_bar(self):
        """File and Edit menus. An in-window bar of ttk.Menubuttons rather than a
        native menubar, which Windows always draws in light colors."""
        bar = ttk.Frame(self, style=theme.MENU_BAR_STYLE, padding=(4, 2))
        bar.pack(side="top", fill="x")
        file_button = ttk.Menubutton(bar, text="File", style=theme.MENU_BUTTON_STYLE)
        file_button.pack(side="left")
        file_menu = tk.Menu(file_button, tearoff=0, **theme.menu_colors())
        file_menu.add_command(label="Settings\u2026", accelerator="Ctrl+,",
                              command=self._on_show_settings_clicked)
        if updater.IS_SUPPORTED:
            file_menu.add_command(label="Check for updates", command=self._on_check_for_updates_clicked)
        file_menu.add_separator()
        file_menu.add_command(label=f"Quit {theme.APP_TITLE}", accelerator="Ctrl+Q", command=self._on_close)
        file_button.configure(menu=file_menu)
        edit_button = ttk.Menubutton(bar, text="Edit", style=theme.MENU_BUTTON_STYLE)
        edit_button.pack(side="left")
        edit_menu = tk.Menu(edit_button, tearoff=0, **theme.menu_colors())
        edit_menu.add_command(label="Undo", accelerator="Ctrl+Z", command=self._on_undo)
        edit_menu.add_command(label="Redo", accelerator="Ctrl+Y", command=self._on_redo)
        edit_button.configure(menu=edit_menu)
        for sequence in ("<Control-z>", "<Control-Z>"):
            self.bind(sequence, self._on_redo if sequence == "<Control-Z>" else self._on_undo)
        self.bind("<Control-y>", self._on_redo)
        self.bind("<Control-comma>", lambda _e: self._on_show_settings_clicked())
        self.bind("<Control-q>", lambda _e: self._on_close())
        self.bind("<Control-Q>", lambda _e: self._on_close())

    def _build_rotation_list_panel(self):
        """Left column: Active Folder, filter, rotation tree and its buttons."""
        left = ttk.Frame(self, padding=8)
        left.pack(side="left", fill="y")

        folder_scope_row = ttk.Frame(left)
        folder_scope_row.pack(fill="x", pady=(0, 4))
        ttk.Label(folder_scope_row, text="Active Folder:").pack(side="left")
        self.active_folder_var = tk.StringVar(value=self.active_folder or "(All Folders)")
        self.active_folder_combo = ttk.Combobox(
            folder_scope_row, textvariable=self.active_folder_var, state="readonly", width=16)
        self.active_folder_combo.pack(side="left", padx=(4, 0))
        self.active_folder_combo.bind("<<ComboboxSelected>>", self._on_active_folder_changed)

        ttk.Label(left, text="Rotations", style=theme.TITLE_LABEL_STYLE).pack(anchor="w", pady=(4, 2))
        filter_row = ttk.Frame(left)
        filter_row.pack(fill="x", pady=(2, 4))
        ttk.Label(filter_row, text="Filter:").pack(side="left")
        filter_entry = ttk.Entry(filter_row, textvariable=self.rotation_filter_var)
        filter_entry.pack(side="left", fill="x", expand=True, padx=(4, 0))
        filter_entry.bind("<KeyRelease>", self._on_rotation_filter_key_release)

        self.rotation_tree = ttk.Treeview(
            left, columns=("status",), show="tree headings", height=20, selectmode="extended")
        self.rotation_tree.heading("#0", text="Name")
        self.rotation_tree.column("#0", width=180)
        self.rotation_tree.heading("status", text="Status")
        self.rotation_tree.column("status", width=110, anchor="w")
        self.rotation_tree.pack(fill="both", expand=True)
        self.rotation_tree.bind("<<TreeviewSelect>>", self._on_select_rotation)
        self.rotation_tree.bind("<Button-3>", self._on_rotation_tree_right_click)
        for status, color in STATUS_COLORS.items():
            if color:
                self.rotation_tree.tag_configure(status, foreground=color)
        self.rotation_tree.tag_configure("rotation_disabled", foreground=theme.MUTED_COLOR)
        self._folder_nodes = {}   # folder path -> tree item id, rebuilt each _refresh_rotation_tree()

        new_btns = ttk.Frame(left)
        new_btns.pack(fill="x", pady=(4, 2))
        ttk.Button(new_btns, text="New Folder", command=self._new_folder).pack(
            side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(new_btns, text="New Rotation", command=self._on_new_rotation_clicked).pack(
            side="left", expand=True, fill="x")

        btns = ttk.Frame(left)
        btns.pack(fill="x", pady=(0, 4))
        ttk.Button(btns, text="Copy", command=self._copy_rotation).pack(
            side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(btns, text="Delete", style=theme.DANGER_BUTTON_STYLE,
                   command=self._delete_rotation).pack(side="left", expand=True, fill="x")

        import_export_btns = ttk.Frame(left)
        import_export_btns.pack(fill="x")
        ttk.Button(import_export_btns, text="Export...", command=self._on_export_rotation_clicked).pack(
            side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(import_export_btns, text="Import...", command=self._on_import_rotation_clicked).pack(
            side="left", expand=True, fill="x")

    def _build_rotation_form_header(self) -> ttk.Frame:
        """The right panel's always-visible Name/Folder/Mode header. Returns the
        right panel."""
        right = ttk.Frame(self, padding=8)
        right.pack(side="left", fill="both", expand=True)

        name_row = ttk.Frame(right)
        name_row.pack(fill="x")
        ttk.Label(name_row, text="Name:").pack(side="left")
        self.name_var = tk.StringVar()
        ttk.Entry(name_row, textvariable=self.name_var).pack(side="left", fill="x", expand=True, padx=4)
        self._autosave_on_change(self.name_var)

        folder_row = ttk.Frame(right)
        folder_row.pack(fill="x", pady=(4, 0))
        ttk.Label(folder_row, text="Folder:").pack(side="left")
        self.folder_var = tk.StringVar()
        ttk.Entry(folder_row, textvariable=self.folder_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Label(folder_row, text="e.g. Bosses/HardMode (blank = ungrouped)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left")
        self._autosave_on_change(self.folder_var)

        mode_row = ttk.Frame(right)
        mode_row.pack(fill="x", pady=4)
        ttk.Label(mode_row, text="Mode:").pack(side="left", padx=(0, 8))
        self.mode_var = tk.StringVar(value="once")
        ttk.Radiobutton(mode_row, text="Once", variable=self.mode_var, value="once").pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_row, text="Loop", variable=self.mode_var, value="loop").pack(side="left")
        self._autosave_on_change(self.mode_var)
        self.rotation_enabled_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            mode_row, text="Enabled", variable=self.rotation_enabled_var).pack(side="left", padx=(20, 0))
        self._autosave_on_change(self.rotation_enabled_var)
        ttk.Button(mode_row, text="Test Run", command=self._on_test_run_clicked).pack(side="right")

        self.rotation_form_error_var = tk.StringVar(value="")
        self.rotation_form_error_label = ttk.Label(
            right, textvariable=self.rotation_form_error_var, foreground=theme.DANGER_COLOR)
        # Packed only while a save is blocked -- see AutosaveMixin._show_rotation_form_error.
        return right

    def _build_editor_scroll_area(self, right: ttk.Frame) -> ttk.Frame:
        """Returns the scrollable frame the editor sections pack into. Scrolls
        both ways because they can outgrow a small screen like the Steam Deck."""
        editor_canvas, scroll_body = make_scrollable_area(right, horizontal=True)
        self.editor_canvas = editor_canvas
        return scroll_body

    def _build_hotkeys_section(self, scroll_body: ttk.Frame):
        """The collapsible "Hotkeys" section: key bind grid, reset delay, pause behavior."""
        self.hotkey_label_var = tk.StringVar(value="(unbound)")
        self.cancel_key_label_var = tk.StringVar(value="(unbound)")
        self.reset_key_label_var = tk.StringVar(value="(unbound)")
        self.pause_key_label_var = tk.StringVar(value="(unbound)")
        self.hotkeys_section = CollapsibleSection(scroll_body, title="Hotkeys", padding=6)
        self.hotkeys_section.pack(fill="x", pady=(6, 4))
        trigger_row = ttk.Frame(self.hotkeys_section.body)
        trigger_row.pack(fill="x", pady=(0, 4))
        ttk.Label(trigger_row, text="Start on:").pack(side="left", padx=(0, 8))
        self.trigger_mode_var = tk.StringVar(value="hotkey")
        ttk.Radiobutton(trigger_row, text="Hotkey", variable=self.trigger_mode_var,
                         value="hotkey").pack(side="left", padx=(0, 12))
        ttk.Radiobutton(trigger_row, text="Entering a zone", variable=self.trigger_mode_var,
                         value="zone").pack(side="left")
        self._autosave_on_change(self.trigger_mode_var)
        self.trigger_mode_var.trace_add("write", lambda *_a: self._refresh_trigger_mode_widgets())
        self.trigger_mode_hint_var = tk.StringVar(value="")
        ttk.Label(trigger_row, textvariable=self.trigger_mode_hint_var,
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(12, 0))
        keys_frame = ttk.Frame(self.hotkeys_section.body)
        keys_frame.pack(fill="x")
        key_bind_rows = (
            ("Hotkey:", self.hotkey_label_var, "hotkey",
             self._on_bind_hotkey_clicked, self._on_unbind_clicked),
            ("Cancel Key:", self.cancel_key_label_var, "cancel",
             self._on_bind_cancel_clicked, self._on_clear_cancel_key),
            ("Reset Key:", self.reset_key_label_var, "reset",
             self._on_bind_reset_clicked, self._on_clear_reset_key),
            ("Pause Key:", self.pause_key_label_var, "pause",
             self._on_bind_pause_clicked, self._on_clear_pause_key),
        )
        for row_i, (label, var, kind, bind_cmd, unbind_cmd) in enumerate(key_bind_rows):
            spec = self._KEY_BIND_SPECS[kind]
            ttk.Label(keys_frame, text=label).grid(row=row_i, column=0, sticky="w", padx=(0, 2), pady=4)
            ttk.Label(keys_frame, textvariable=var, width=10).grid(
                row=row_i, column=1, padx=(0, 2), pady=4, sticky="w")
            btn = ttk.Button(keys_frame, text="Bind...", width=10, command=bind_cmd)
            btn.grid(row=row_i, column=2, padx=(0, 2), pady=4)
            setattr(self, spec["button_attr"], btn)
            # "Map..." picks a controller button by name instead of pressing it --
            # the only reliable way to bind a Steam Deck's built-in controls.
            map_btn = ttk.Button(keys_frame, text="Map...", width=8,
                                  command=lambda k=kind: self._on_map_key_clicked(k))
            map_btn.grid(row=row_i, column=3, padx=(0, 2), pady=4)
            setattr(self, spec["map_button_attr"], map_btn)
            unbind_btn = ttk.Button(keys_frame, text="Unbind", style=theme.DANGER_BUTTON_STYLE,
                                     command=unbind_cmd)
            unbind_btn.grid(row=row_i, column=4, padx=(0, 0), pady=4, sticky="w")
            if kind == "hotkey":
                self.unbind_hotkey_btn = unbind_btn
        ttk.Label(keys_frame,
                  text="Cancel = e.g. your dodge key, stops instantly. Reset restarts from step 1. "
                       "Pause freezes in place.",
                  style=theme.HINT_LABEL_STYLE).grid(row=4, column=0, columnspan=5, sticky="w", pady=(2, 0))

        reset_delay_row = ttk.Frame(self.hotkeys_section.body)
        reset_delay_row.pack(fill="x", pady=(8, 0))
        ttk.Label(reset_delay_row, text="Reset delay (ms)").pack(side="left", padx=(0, 4))
        self.reset_delay_var = tk.StringVar(value="0")
        ttk.Entry(reset_delay_row, textvariable=self.reset_delay_var, width=6).pack(side="left")
        self._autosave_on_change(self.reset_delay_var)

        pause_mode_row = ttk.Frame(self.hotkeys_section.body)
        pause_mode_row.pack(fill="x", pady=(8, 0))
        ttk.Label(pause_mode_row, text="Pause behavior:").pack(side="left")
        self.pause_mode_var = tk.StringVar(value="duration")
        ttk.Radiobutton(pause_mode_row, text="For", variable=self.pause_mode_var, value="duration").pack(side="left")
        self.pause_duration_var = tk.StringVar(value="1000")
        ttk.Entry(pause_mode_row, textvariable=self.pause_duration_var, width=6).pack(side="left")
        ttk.Label(pause_mode_row, text="ms").pack(side="left", padx=(2, 8))
        ttk.Radiobutton(pause_mode_row, text="Until pressed again",
                         variable=self.pause_mode_var, value="toggle").pack(side="left")
        self._autosave_on_change(self.pause_mode_var)
        self._autosave_on_change(self.pause_duration_var)
        ttk.Label(pause_mode_row, text="freezes this rotation in place, resuming the same step",
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(8, 0))

    def _refresh_trigger_mode_widgets(self):
        """In zone mode the Hotkey row does nothing, so grey it out."""
        zone = self.trigger_mode_var.get() == "zone"
        self.trigger_mode_hint_var.set(
            "starts when you enter a zone, stops in a town or hideout" if zone else "")
        state = "disabled" if zone else "normal"
        for btn in (self.bind_hotkey_btn, self.map_hotkey_btn, self.unbind_hotkey_btn):
            btn.config(state=state)

    def _build_steps_tree(self, scroll_body: ttk.Frame):
        """The steps tree with its scrollbar and selection/drag/copy-paste bindings."""
        tree_frame = ttk.Frame(scroll_body)
        tree_frame.pack(fill="both", expand=True, pady=(8, 4))
        self.tree = ttk.Treeview(
            tree_frame, columns=("key", "delay", "jitter", "hold", "hold_jitter", "repeat"),
            show="tree headings", height=10)
        self.tree.heading("#0", text="Name")
        self.tree.column("#0", width=140)
        for col, label, width in (
            ("key", "Key", 60), ("delay", "Delay (ms)", 90),
            ("jitter", "Jitter (ms)", 90), ("hold", "Hold (ms)", 90),
            ("hold_jitter", "Hold Jitter (ms)", 100), ("repeat", "Repeat", 60),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="center")
        # Without a scrollbar, rows beyond `height` or a shrunk window are unreachable.
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select_step)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        # Bound on the tree, not the window, so these keys still edit text in the entries.
        self.tree.bind("<Control-c>", lambda _e: self._on_copy_clicked())
        self.tree.bind("<Control-v>", lambda _e: self._on_paste_clicked())
        self.tree.bind("<Delete>", lambda _e: self._remove_selected_step())
        self.tree.bind("<ButtonPress-1>", self._on_tree_press)
        self.tree.bind("<B1-Motion>", self._on_tree_motion)
        self.tree.bind("<ButtonRelease-1>", self._on_tree_release)
        self.tree.tag_configure("drop_target", background=self._drop_target_color())
        self.tree.tag_configure("step_disabled", foreground=theme.MUTED_COLOR)

        ttk.Separator(scroll_body, orient="horizontal").pack(fill="x", pady=(0, 8))

    def _build_step_fields_section(self, scroll_body: ttk.Frame):
        """The collapsible "Skill Steps" section: step buttons and the Selected Step form."""
        self.skill_steps_section = CollapsibleSection(scroll_body, title="Skill Steps", padding=6)
        self.skill_steps_section.pack(fill="x", pady=(0, 6))
        step_btns = ttk.Frame(self.skill_steps_section.body)
        step_btns.pack(fill="x")
        for text, cmd, style in (
            ("Add Step", self._add_step, None), ("Add Sleep", self._add_sleep_step, None),
            ("Copy", self._on_copy_clicked, None), ("Paste", self._on_paste_clicked, None),
            ("Remove Selected", self._remove_selected_step, theme.DANGER_BUTTON_STYLE),
            ("Move Up", self._move_step_up, None), ("Move Down", self._move_step_down, None),
        ):
            kwargs = {"style": style} if style else {}
            ttk.Button(step_btns, text=text, command=cmd, **kwargs).pack(side="left", padx=(0, 4))
        # Label and state follow the selection -- see _update_toggle_step_enabled_button.
        self.toggle_step_enabled_btn = ttk.Button(
            step_btns, text="Disable Step", state="disabled", command=self._on_toggle_step_enabled_clicked)
        self.toggle_step_enabled_btn.pack(side="left", padx=(0, 4))

        outer_fields_group = ttk.LabelFrame(self.skill_steps_section.body, text="Selected Step", padding=6)
        self.step_fields_group = outer_fields_group
        outer_fields_group.pack(fill="x", pady=(0, 6))
        # Shown instead of the fields while no step is selected -- see
        # StepEditorMixin._set_step_form_target.
        self.step_form_placeholder = ttk.Label(
            outer_fields_group, style=theme.HINT_LABEL_STYLE,
            text="No step selected. Click a step in the list above to edit it, "
                 "or click Add Step / Add Sleep to create one.")
        self.step_form_placeholder.pack(anchor="w")
        step_fields_group = ttk.Frame(outer_fields_group)
        self.step_fields_body = step_fields_group
        self.step_name_var = tk.StringVar(value="Skill")
        self.step_key_var = tk.StringVar()
        self.step_delay_var = tk.StringVar(value="20")
        self.step_jitter_var = tk.StringVar(value="10")
        self.step_hold_var = tk.StringVar(value="30")
        self.step_hold_jitter_var = tk.StringVar(value="10")
        self.step_repeat_var = tk.StringVar(value="1")
        for step_var in (self.step_name_var, self.step_key_var, self.step_delay_var, self.step_jitter_var,
                         self.step_hold_var, self.step_hold_jitter_var, self.step_repeat_var):
            self._autosave_on_change(step_var)

        identity_row = ttk.Frame(step_fields_group)
        identity_row.pack(fill="x")
        ttk.Label(identity_row, text="Name").grid(row=0, column=0, sticky="w")
        self.step_name_entry = ttk.Entry(identity_row, textvariable=self.step_name_var, width=14)
        self.step_name_entry.grid(row=0, column=1, padx=(4, 12), sticky="w")
        ttk.Label(identity_row, text="Key").grid(row=0, column=2, sticky="w")
        self.step_key_entry = ttk.Entry(identity_row, textvariable=self.step_key_var, width=10)
        self.step_key_entry.grid(row=0, column=3, padx=(4, 8), sticky="w")
        self.map_step_key_btn = ttk.Button(
            identity_row, text="Map Controller Button", command=self._on_map_step_key_clicked)
        self.map_step_key_btn.grid(row=0, column=4, padx=(0, 4))
        self.capture_step_mouse_btn = ttk.Button(
            identity_row, text="Capture Mouse Button", command=self._on_capture_step_mouse_clicked)
        self.capture_step_mouse_btn.grid(row=0, column=5, padx=(0, 4))

        def add_timing_field(parent, col, label, var, width):
            ttk.Label(parent, text=label).grid(row=0, column=col * 2, sticky="w", padx=(0 if col == 0 else 10, 2))
            entry = ttk.Entry(parent, textvariable=var, width=width)
            entry.grid(row=0, column=col * 2 + 1, sticky="w")
            return entry

        timing_row = ttk.Frame(step_fields_group)
        timing_row.pack(fill="x", pady=(6, 0))
        self.step_delay_entry = add_timing_field(timing_row, 0, "Delay", self.step_delay_var, 6)
        self.step_jitter_entry = add_timing_field(timing_row, 1, "Jitter", self.step_jitter_var, 6)
        self.step_hold_entry = add_timing_field(timing_row, 2, "Hold", self.step_hold_var, 6)
        self.step_hold_jitter_entry = add_timing_field(timing_row, 3, "Hold Jitter", self.step_hold_jitter_var, 6)
        self.step_repeat_entry = add_timing_field(timing_row, 4, "Repeat", self.step_repeat_var, 4)

        repeat_row = ttk.Frame(step_fields_group)
        repeat_row.pack(fill="x", pady=(6, 0))
        self.step_repeat_combine_hold_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(repeat_row, text="Combine Hold",
                         variable=self.step_repeat_combine_hold_var).pack(side="left")
        self._autosave_on_change(self.step_repeat_combine_hold_var)
        ttk.Label(repeat_row,
                  text="(hold the key once for Hold × Repeat ms, then a single Delay, instead of "
                       "repeating press/release + Delay Repeat times)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(8, 0))

        self.step_form_error_var = tk.StringVar(value="")
        self.step_form_error_label = ttk.Label(
            outer_fields_group, textvariable=self.step_form_error_var, foreground=theme.DANGER_COLOR)
        # Packed only while there's an error -- see _read_step_form.

    def _build_gate_editor_section(self, scroll_body: ttk.Frame):
        """The collapsible "Conditions" section: an Add menu (Conditions,
        Condition Groups, Section Gates), Copy/Paste Conditions, and one
        shared detail editor for the selected item. GateEditorMixin
        (gate_editor.py) populates and applies it."""
        self.gate_editor_section = CollapsibleSection(
            scroll_body, title="Conditions", padding=6, start_collapsed=True,
            on_toggle=lambda collapsed: self._on_section_toggled("conditions", collapsed))
        self.gate_editor_section.pack(fill="x", pady=(0, 6))
        body = self.gate_editor_section.body

        condition_btns = ttk.Frame(body)
        condition_btns.pack(fill="x")
        add_button = ttk.Menubutton(condition_btns, text="Add \u25be")
        add_button.pack(side="left", padx=(0, 4))
        add_menu = tk.Menu(add_button, tearoff=0, **theme.menu_colors())
        add_menu.add_command(label="Image Condition\u2026", command=self._on_add_image_condition_clicked)
        add_menu.add_command(label="Pixel Condition\u2026", command=self._on_add_pixel_condition_clicked)
        add_menu.add_command(label="Timer Condition\u2026", command=self._on_add_timer_condition_clicked)
        add_menu.add_command(label="Condition Group (All / Any)", command=self._on_add_skill_condition_group_clicked)
        add_menu.add_separator()
        add_menu.add_command(label="Section Gate (Image)\u2026", command=self._on_add_image_condition_group_clicked)
        add_menu.add_command(label="Section Gate (Pixel)\u2026", command=self._on_add_pixel_condition_group_clicked)
        add_menu.add_command(label="While Loop (Image)\u2026", command=self._on_add_image_while_clicked)
        add_menu.add_command(label="While Loop (Pixel)\u2026", command=self._on_add_pixel_while_clicked)
        add_menu.add_command(label="Else (after selected Section Gate)", command=self._on_add_else_clicked)
        add_button.configure(menu=add_menu)
        Tooltip(add_button,
                "Conditions decide whether the selected step fires. A new one is added to the selected "
                "step (or into the selected Condition Group). Adding never changes an existing "
                "condition -- select it and use the Match buttons below for that.")
        copy_btn = ttk.Button(condition_btns, text="Copy Conditions", command=self._on_copy_conditions_clicked)
        copy_btn.pack(side="left", padx=(8, 4))
        Tooltip(copy_btn, "Copies the selected condition rows (Ctrl/Shift-click to pick several). "
                          "With only step rows selected, copies all of their conditions.")
        paste_btn = ttk.Button(condition_btns, text="Paste Conditions", command=self._on_paste_conditions_clicked)
        paste_btn.pack(side="left", padx=(0, 4))
        Tooltip(paste_btn, "Adds a copy of the copied conditions to every selected step.")
        help_label = ttk.Label(condition_btns, text="What are these?", style=theme.HINT_LABEL_STYLE,
                               cursor="question_arrow")
        help_label.pack(side="left", padx=(12, 0))
        Tooltip(help_label,
                "Condition -- an image, pixel or timer check on one step: it can make the step wait "
                "for it, skip, or use a different hold time.\n\n"
                "Condition Group -- several of a step's conditions combined with All or Any and one "
                "shared Action. Select it, then Add, or drag conditions onto it.\n\n"
                "Section Gate -- one image/pixel check that runs or skips a whole section of steps. "
                "Select it and Add Step to put steps inside, or drag steps onto it; drag a gate onto "
                "another to nest it.\n\n"
                "While Loop -- like a Section Gate, but repeats its steps for as long as the check "
                "keeps matching (rechecked before every pass).\n\n"
                "Else -- select a Section Gate and Add > Else: its steps run when that gate's check "
                "did not pass.")

        ttk.Separator(body, orient="horizontal").pack(fill="x", pady=(8, 6))

        kind_row = ttk.Frame(body)
        kind_row.pack(fill="x")
        self.gate_kind_var = tk.StringVar()
        ttk.Label(kind_row, textvariable=self.gate_kind_var).pack(side="left")
        ttk.Button(kind_row, text="Test Match", command=self._on_gate_test_match_clicked).pack(
            side="left", padx=(12, 0))

        name_row = ttk.Frame(body)
        name_row.pack(fill="x", pady=(6, 0))
        ttk.Label(name_row, text="Name:").pack(side="left")
        self.gate_name_var = tk.StringVar()
        ttk.Entry(name_row, textvariable=self.gate_name_var, width=16).pack(side="left", padx=(2, 12))
        ttk.Label(name_row, text="Action:").pack(side="left")
        self.gate_action_var = tk.StringVar(value=ACTION_LABELS["fire"])
        self.gate_action_combo = ttk.Combobox(
            name_row, textvariable=self.gate_action_var, state="readonly", width=22)
        self.gate_action_combo.pack(side="left", padx=(2, 12))
        self.gate_action_combo.bind("<<ComboboxSelected>>", self._on_gate_action_changed)
        self.gate_negate_var = tk.BooleanVar(value=False)
        self.gate_negate_check = ttk.Checkbutton(
            name_row, text="Negate (invert the match)", variable=self.gate_negate_var)
        # Packed by _refresh_gate_extra_visibility. A Condition Group has no Negate
        # of its own (only its children do).
        self.gate_match_logic_frame = ttk.Frame(name_row)
        ttk.Label(self.gate_match_logic_frame, text="Require:").pack(side="left")
        self.gate_match_logic_var = tk.StringVar(value="All")
        ttk.Combobox(self.gate_match_logic_frame, textvariable=self.gate_match_logic_var,
                     values=["All", "Any"], state="readonly", width=6).pack(side="left", padx=(2, 0))
        for gate_var in (self.gate_name_var, self.gate_action_var, self.gate_negate_var, self.gate_match_logic_var):
            self._autosave_on_change(gate_var)

        extra_row = ttk.Frame(body)
        extra_row.pack(fill="x", pady=(4, 0))
        self.gate_timeout_frame = ttk.Frame(extra_row)
        ttk.Label(self.gate_timeout_frame, text="Wait up to (ms)").pack(side="left")
        self.gate_timeout_var = tk.StringVar(value="0")
        ttk.Entry(self.gate_timeout_frame, textvariable=self.gate_timeout_var, width=6).pack(
            side="left", padx=(2, 0))
        self.gate_hold_frame = ttk.Frame(extra_row)
        ttk.Label(self.gate_hold_frame, text="Hold override (ms)").pack(side="left")
        self.gate_hold_var = tk.StringVar(value="")
        ttk.Entry(self.gate_hold_frame, textvariable=self.gate_hold_var, width=6).pack(side="left", padx=(2, 8))
        ttk.Label(self.gate_hold_frame, text="Delay override (ms)").pack(side="left")
        self.gate_delay_var = tk.StringVar(value="")
        ttk.Entry(self.gate_hold_frame, textvariable=self.gate_delay_var, width=6).pack(side="left", padx=(2, 0))
        # Packed by _refresh_gate_extra_visibility per kind/Action.
        for gate_numeric_var in (self.gate_timeout_var, self.gate_hold_var, self.gate_delay_var):
            self._autosave_on_change(gate_numeric_var)

        # What the selected condition matches, and buttons that change only that.
        # Packed for "condition"/"rotation_group" by _refresh_gate_extra_visibility.
        self.gate_summary_row = ttk.Frame(body)
        self.gate_match_summary_var = tk.StringVar()
        summary_line = ttk.Frame(self.gate_summary_row)
        summary_line.pack(fill="x")
        ttk.Label(summary_line, text="Match:").pack(side="left")
        ttk.Label(summary_line, textvariable=self.gate_match_summary_var).pack(side="left", padx=(4, 0))
        # Match threshold (0-1), image/pixel only -- packed by _refresh_gate_match_buttons.
        self.gate_confidence_frame = ttk.Frame(summary_line)
        ttk.Label(self.gate_confidence_frame, text="Confidence").pack(side="left")
        self.gate_confidence_var = tk.StringVar(value="0.90")
        ttk.Entry(self.gate_confidence_frame, textvariable=self.gate_confidence_var, width=5).pack(
            side="left", padx=(4, 0))
        self._autosave_on_change(self.gate_confidence_var)
        match_btns = ttk.Frame(self.gate_summary_row)
        match_btns.pack(fill="x", pady=(4, 0))
        self.gate_recapture_image_btn = ttk.Button(
            match_btns, text="Recapture Image...", command=lambda: self._on_recapture_condition_clicked("image"))
        self.gate_recapture_pixel_btn = ttk.Button(
            match_btns, text="Recapture Pixel...", command=lambda: self._on_recapture_condition_clicked("pixel"))
        self.gate_edit_timer_btn = ttk.Button(
            match_btns, text="Edit Timer...", command=self._on_edit_timer_clicked)
        self.gate_set_search_area_btn = ttk.Button(
            match_btns, text="Set Search Area...", command=self._on_set_search_area_clicked)
        self.gate_clear_search_area_btn = ttk.Button(
            match_btns, text="Use Exact Spot", command=self._on_clear_search_area_clicked)
        # Extra checks ("x or y"): combined with the main one by the Require combo above.
        self.gate_extra_frame = ttk.Frame(self.gate_summary_row)
        extra_header = ttk.Frame(self.gate_extra_frame)
        extra_header.pack(fill="x")
        ttk.Label(extra_header, text="Also check:").pack(side="left")
        for text, command in (("Add Image...", lambda: self._on_add_extra_check_clicked("image")),
                              ("Add Pixel...", lambda: self._on_add_extra_check_clicked("pixel")),
                              ("Toggle NOT", self._on_toggle_extra_check_not_clicked),
                              ("Remove", self._on_remove_extra_check_clicked)):
            ttk.Button(extra_header, text=text, command=command).pack(side="left", padx=(6, 0))
        self.gate_extra_list = tk.Listbox(
            self.gate_extra_frame, height=3, exportselection=False, activestyle="none",
            bg=theme.PALETTE["list"], fg=theme.PALETTE["text"], selectbackground=theme.PALETTE["selected"],
            selectforeground=theme.PALETTE["text"], highlightthickness=1,
            highlightbackground=theme.PALETTE["list_border"], relief="flat")
        self.gate_extra_list.pack(fill="x", pady=(4, 0))
        Tooltip(self.gate_extra_list,
                "More checks combined with the one above. Set Require to Any for \"x OR y\", or All "
                "for \"x AND y\". Remove and re-add to change one.")
        self.gate_match_buttons = (self.gate_recapture_image_btn, self.gate_recapture_pixel_btn,
                                   self.gate_edit_timer_btn, self.gate_set_search_area_btn,
                                   self.gate_clear_search_area_btn)
        Tooltip(self.gate_recapture_image_btn, "Capture a new icon for this condition (keeps its Name/Action). "
                                               "Double-clicking the row does the same.")
        Tooltip(self.gate_recapture_pixel_btn, "Pick a new pixel for this condition (keeps its Name/Action).")
        Tooltip(self.gate_set_search_area_btn, "Draw where the icon may appear, so it's still found if it "
                                               "shifts. Keeps the captured icon.")
        Tooltip(self.gate_clear_search_area_btn, "Match only the exact spot the icon was captured at.")

        self.gate_nested_hint_label = ttk.Label(
            body,
            text="This condition is inside a Condition Group -- its own Action/Timeout/Hold/Delay"
                 " are ignored; the group's own Action (above) applies instead.",
            style=theme.HINT_LABEL_STYLE)
        # Packed only for a condition inside a Condition Group.

        self.gate_form_error_var = tk.StringVar(value="")
        self.gate_form_error_label = ttk.Label(body, textvariable=self.gate_form_error_var, foreground=theme.DANGER_COLOR)
        # Packed only while _apply_gate_numeric_fields finds a field invalid.

    # ---- title ----------------------------------------------------------------

    def _update_title(self):
        shown_name = self.editing_original_name or "New Rotation"
        self.title(f"{APP_TITLE} \u2014 {shown_name}")

    # ---- save ---------------------------------------------------------------

    def _apply_pending_step_edits(self) -> bool:
        """Writes the step form back into the selected step. Runs on every
        autosave and before Paste/Move/drag-drop. Patches only that tree row,
        since a full refresh would drop the selection on every keystroke.
        Returns False if the form doesn't parse (its inline error stays up),
        else True, including when there is no single step to apply to."""
        if self._bulk_step_refs:
            return self._apply_bulk_step_edits()  # several steps shown at once
        selection = self.tree.selection()
        if not selection or len(selection) > 1:
            return True
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None:
            return True
        group_path, step_idx, _cond_idx, _subcond_idx = parsed
        if step_idx is None:
            return True  # a condition group's own header row is selected -- no step form pending
        existing = self._steps_list_for(group_path)[step_idx]
        if existing is not self._selected_step_ref:
            # <<TreeviewSelect>> is async: after a programmatic selection_set the
            # form still holds the previous step's values. Applying them here
            # would overwrite the newly selected step.
            return True
        step = self._read_step_form(
            conditions=existing.conditions, is_new_step=False,
            original_key=existing.key, alt_key=existing.alt_key, enabled=existing.enabled)
        if step is None:
            return False
        # In place, so per-step state keyed by id(step) (row/section collapse) survives.
        replace_step_fields(existing, step)
        # The form now matches the step, so Add Step won't treat it as a fresh edit.
        self._selected_step_core_snapshot = self._core_step_form_snapshot()
        self._update_step_row((group_path, step_idx))
        return True

    # ---- global start/stop --------------------------------------------------

    def _toggle_bot(self):
        if self.bot_enabled:
            self.rotation_manager.stop_all()
            self.hotkey_manager.disable_all()
            self.bot_enabled = False
            self.toggle_btn.config(text="Start Bot", style=theme.ACCENT_BUTTON_STYLE)
            self.status_var.set("Bot stopped. Hotkeys are inactive.")
        else:
            self.hotkey_manager.enable_all()
            self.bot_enabled = True
            self.toggle_btn.config(text="Stop Bot", style="TButton")
            self.status_var.set("Bot running. Hotkeys are live.")
            if self.current_area is not None and not self.current_area_is_safe:
                self._start_zone_rotations()

    # ---- zone triggers --------------------------------------------------------

    def _zone_triggered_rotations(self):
        return [r for r in self.rotations.values()
                if r.trigger_mode == "zone" and self._rotation_hotkeys_should_be_live(r)]

    def _start_zone_rotations(self):
        for rotation in self._zone_triggered_rotations():
            self.rotation_manager.start(rotation.name)

    def _on_zone_changed(self, payload):
        """Client.txt logged a new area (see ZoneWatcher). Starts zone-mode
        rotations in a combat zone; stops them in a town or hideout."""
        area, is_safe = payload
        self.current_area, self.current_area_is_safe = area, is_safe
        if not self.bot_enabled:
            return
        rotations = self._zone_triggered_rotations()
        for rotation in rotations:
            if is_safe:
                self.rotation_manager.cancel(rotation.name)
            else:
                self.rotation_manager.start(rotation.name)
        if rotations:
            where = "town/hideout" if is_safe else "zone"
            self.status_var.set(f"Entered {where} '{area}': "
                                f"{'stopped' if is_safe else 'started'} zone-triggered rotations.")

    def _on_bot_toggle_hotkey_pressed(self, _payload):
        """Start/Stop Hotkey pressed (relayed via the status queue). It is wired
        outside HotkeyManager._enabled, so it still fires while the bot is stopped."""
        self._toggle_bot()

    # ---- Start/Stop Hotkey: configuring which key/button it is (Settings) ---

    def _set_bot_toggle_settings_buttons_enabled(self, enabled: bool):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.set_bot_toggle_buttons_enabled(enabled)

    def _refresh_bot_toggle_settings_label(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.refresh_bot_toggle_label()

    def _on_bind_bot_toggle_hotkey_clicked(self):
        if self._bot_toggle_capture_busy:
            return
        self._bot_toggle_capture_busy = True
        self._set_bot_toggle_settings_buttons_enabled(False)
        threading.Thread(target=self._capture_bot_toggle_hotkey_worker, daemon=True).start()

    def _capture_bot_toggle_hotkey_worker(self):
        key = self.hotkey_manager.capture_next_key()
        self.status_queue.put(("__bot_toggle_bind_captured__", key))

    def _on_bot_toggle_hotkey_bind_captured(self, key: str):
        self._bot_toggle_capture_busy = False
        self._set_bot_toggle_settings_buttons_enabled(True)
        if self._app_hotkey_conflict_refused(key, "Start/Stop Hotkey", {
                "the Screen Grab Hotkey": self.screen_grab_hotkey}):
            return
        self.bot_toggle_hotkey = key
        self.hotkey_manager.set_bot_toggle_hotkey(key)
        self._persist_app_state()
        self._refresh_bot_toggle_settings_label()

    def _app_hotkey_conflict_refused(self, key: str, what: str, others: dict) -> bool:
        """Returns True (refused) if `key` is the panic key. Clashes with
        `others` (label -> key) or rotation hotkeys only warn."""
        parent = self.settings_window if self.settings_window is not None and \
            self.settings_window.winfo_exists() else None
        if key and key == self.hotkey_manager.panic_key:
            messagebox.showerror(
                f"{what} not changed", f"'{display_name(key)}' is reserved as the panic/stop-all key.",
                parent=parent)
            return True
        clashes = [label for label, other in others.items() if other and other == key]
        rotations = self.hotkey_manager.bound_to(key) if key else []
        if rotations:
            clashes.append(f"the trigger hotkey for {', '.join(rotations)}")
        if clashes:
            messagebox.showwarning(
                f"{what} already in use",
                f"'{display_name(key)}' is also {' and '.join(clashes)} -- pressing it will do both. "
                "Bind a different key if that's not what you want.", parent=parent)
        return False

    def _on_map_bot_toggle_hotkey_clicked(self):
        if self._bot_toggle_capture_busy:
            return
        self._bot_toggle_capture_busy = True
        self._set_bot_toggle_settings_buttons_enabled(False)

        def on_close():
            self._bot_toggle_capture_busy = False
            self._set_bot_toggle_settings_buttons_enabled(True)
        ControllerMapWindow(
            self, self.controller_type, self._on_bot_toggle_hotkey_bind_captured, on_close=on_close)

    def _on_unbind_bot_toggle_hotkey_clicked(self):
        self.bot_toggle_hotkey = None
        self.hotkey_manager.set_bot_toggle_hotkey(None)
        self._persist_app_state()
        self._refresh_bot_toggle_settings_label()

    def _on_test_run_clicked(self):
        """Runs the open rotation as if its hotkey were pressed, ignoring Active
        Folder scope and Enabled. Autosaves first; if that fails the form's
        inline error already says why."""
        if not self._autosave():
            return
        self._ensure_activity_window()
        self.activity_window.show()
        self.rotation_manager.trigger(self.editing_original_name)
        # No key-up follows a click; without this a "once" rotation would see a
        # held trigger and keep repeating.
        self.rotation_manager.trigger_released(self.editing_original_name)

    # ---- status queue / thread bridge ----------------------------------------

    def _queue_status(self, name: str, status: str):
        # Called from a RotationRunner's worker thread -- never touch widgets here.
        self.status_queue.put((name, status))

    def _queue_activity(self, name: str, message: str):
        # Called from a RotationRunner's worker thread -- never touch widgets here.
        self.activity_queue.put((name, message, time.time()))

    def _ensure_activity_window(self):
        if self.activity_window is None or not self.activity_window.winfo_exists():
            self.activity_window = ActivityWindow(
                self, saved_geometry=self.overlay_geometry, opacity=self.overlay_opacity_var.get(),
                click_through=self.overlay_click_through_var.get(),
                on_geometry_changed=self._on_activity_overlay_geometry_changed)

    def _on_activity_overlay_geometry_changed(self, geometry_text: str):
        self.overlay_geometry = geometry_text
        self._persist_app_state_quietly()

    def _persist_app_state_quietly(self):
        try:
            self._persist_app_state()
        except OSError as e:
            log.warning(f"could not save app settings: {e}")

    def _on_overlay_opacity_changed(self, _value=None):
        if self.activity_window is not None and self.activity_window.winfo_exists():
            self.activity_window.set_opacity(self.overlay_opacity_var.get())
        # Saved when the slider is released, not on every tick of a drag.

    def _on_overlay_click_through_changed(self):
        if self.activity_window is not None and self.activity_window.winfo_exists():
            self.activity_window.set_click_through(self.overlay_click_through_var.get())
        self._persist_app_state_quietly()

    def _on_hide_activity_window_clicked(self):
        if self.activity_window is not None and self.activity_window.winfo_exists():
            self.activity_window.withdraw()

    def _on_reset_activity_overlay_clicked(self):
        self._ensure_activity_window()
        self.activity_window.place_default()
        self.activity_window.show()

    def _ensure_settings_window(self):
        if self.settings_window is None or not self.settings_window.winfo_exists():
            self.settings_window = SettingsWindow(self)

    def _on_show_settings_clicked(self):
        # Recreated if closed, else raised.
        self._ensure_settings_window()
        self.settings_window.deiconify()
        self.settings_window.lift()
        self.settings_window.focus_force()

    def _on_show_activity_window_clicked(self):
        # Otherwise the overlay only reappears on the next STATUS_RUNNING, which
        # a running Loop rotation may never hit again.
        self._ensure_activity_window()
        self.activity_window.show()

    def _ensure_hotkey_map_window(self):
        if self.hotkey_map_window is None or not self.hotkey_map_window.winfo_exists():
            self.hotkey_map_window = HotkeyMapWindow(self)
        else:
            self.hotkey_map_window.refresh()

    def _on_show_hotkey_map_clicked(self):
        # Always refreshed: the map is a snapshot, not a live view.
        self._ensure_hotkey_map_window()
        self.hotkey_map_window.deiconify()
        self.hotkey_map_window.lift()
        self.hotkey_map_window.focus_force()

    def _on_view_logs_clicked(self):
        try:
            os.makedirs(config.LOGS_DIR, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(config.LOGS_DIR)
            else:  # os.startfile is Windows-only
                subprocess.Popen(["xdg-open", config.LOGS_DIR],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            messagebox.showerror("Could not open logs folder", str(e))

    # Status-queue sentinels pushed from worker threads -> Tk-thread handler.
    # Method names, resolved with getattr at dispatch time.
    _CAPTURE_SENTINEL_HANDLERS = {
        "__capture__": "_on_hotkey_captured",
        "__cancel_capture__": "_on_cancel_key_captured",
        "__reset_capture__": "_on_reset_key_captured",
        "__pause_capture__": "_on_pause_key_captured",
        "__step_mouse_capture__": "_on_step_mouse_captured",
        # Screen Grab Hotkey (CalibrationMixin).
        "__screen_grab_fired__": "_on_screen_grab_hotkey_pressed",
        "__screen_grab_bind_captured__": "_on_screen_grab_hotkey_bind_captured",
        # Start/Stop Hotkey -- see "global start/stop" above.
        "__bot_toggle_fired__": "_on_bot_toggle_hotkey_pressed",
        "__bot_toggle_bind_captured__": "_on_bot_toggle_hotkey_bind_captured",
        # ZoneWatcher -- see "zone triggers" above.
        "__zone_changed__": "_on_zone_changed",
        # UpdaterMixin.
        "__update_check_failed__": "_on_update_check_failed",
        "__update_check_done__": "_on_update_check_done",
        "__update_install_progress__": "_on_update_install_progress",
        "__update_install_failed__": "_on_update_install_failed",
        "__update_install_done__": "_on_update_install_done",
        # ControllerDriverMixin (Windows only).
        "__vigembus_install_failed__": "_on_vigembus_install_failed",
        "__vigembus_install_done__": "_on_vigembus_install_done",
    }

    def _poll_status_queue(self):
        # Per-item try plus a finally reschedule: one failing handler must never
        # kill this loop, the only worker-to-Tk path in the app.
        try:
            while True:
                try:
                    name, payload = self.status_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._dispatch_status_item(name, payload)
                except Exception:
                    log.exception(f"status queue handler for {name!r} failed")
            # After status_queue, so a rotation's pane (made on STATUS_RUNNING)
            # exists before its activity messages arrive.
            while True:
                try:
                    name, message, ts = self.activity_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    if self.activity_window is not None and self.activity_window.winfo_exists():
                        self.activity_window.append(name, message, ts)
                except Exception:
                    log.exception("activity window append failed")
        finally:
            self.after(200, self._poll_status_queue)

    def _dispatch_status_item(self, name, payload):
        handler_name = self._CAPTURE_SENTINEL_HANDLERS.get(name)
        if handler_name is not None:
            getattr(self, handler_name)(payload)
            return
        status = payload
        self._update_rotation_row_status(name)
        if status == STATUS_RUNNING:
            self._ensure_activity_window()
            self.activity_window.ensure_pane(name)
        if self.activity_window is not None and self.activity_window.winfo_exists():
            self.activity_window.set_pane_state(name, status)

    # ---- shutdown -------------------------------------------------------------

    def _on_close(self):
        try:
            if not self._confirm_leave_unsaveable_rotation():
                return
        except Exception:
            # Never let a failed final save (disk full, file locked) make the
            # window impossible to close.
            log.exception("final autosave on close failed")
        self.zone_watcher.stop()
        self.rotation_manager.stop_all()
        self.rotation_manager.join_all()  # let any mid-hold runner release its key before exit
        keyboard.unhook_all()
        controller.release_all()
        # Swaps in an update whose "Restart now?" was declined, after exit.
        updater.apply_staged_update_on_exit()
        self.destroy()
