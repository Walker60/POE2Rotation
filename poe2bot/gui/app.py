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
from poe2bot.gui.updater_ui import UpdaterMixin
from poe2bot.gui.controller_driver_ui import ControllerDriverMixin
from poe2bot.gui.widgets import CollapsibleSection, make_scrollable_area
from poe2bot.gui.constants import STATUS_COLORS

log = get_logger()


def _version_label() -> str:
    """'v<version>' for packaged builds (see updater.current_version);
    from a source checkout, the checkout's own SHA if git is available."""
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
          HotkeysMixin, AutosaveMixin, UpdaterMixin, ControllerDriverMixin):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)

        state = app_state.load_state()
        theme.apply_theme(self)
        self._app_icon = icon.set_app_icon(self)

        # Any of these five saved (non-None) overrides config.py's own env-var-or-
        # builtin default -- applied to the shared config module itself (not just
        # kept as an App attribute) so every other module that reads config.XXX
        # fresh (focus.py, executor.py, controller_input.py) picks it up too,
        # without needing its own copy of this same load-time fallback logic.
        self.game_process_name = state["game_process_name"] or config.GAME_PROCESS_NAME
        self.panic_key = state["panic_key"] or config.PANIC_KEY
        self.controller_min_tap_ms = (
            config.CONTROLLER_MIN_TAP_MS if state["controller_min_tap_ms"] is None
            else state["controller_min_tap_ms"])
        self.controller_index = (
            config.CONTROLLER_INDEX if state["controller_index"] is None else state["controller_index"])
        # `is None`, not `or` -- False is a real, meaningful saved value here (unlike
        # game_process_name/panic_key above, where only a truthy string is ever valid).
        self.require_game_focus = (
            config.REQUIRE_GAME_FOCUS if state["require_game_focus"] is None else state["require_game_focus"])
        # Unlike the four above, None is a genuinely valid, expected steady state here --
        # "no Screen Grab Hotkey configured yet" -- not just "no override saved". See
        # CalibrationMixin's screen-grab-hotkey methods (poe2bot/gui/calibration.py).
        self.screen_grab_hotkey = state["screen_grab_hotkey"]
        # Same steady-state meaning as screen_grab_hotkey above -- None means
        # "no Start/Stop Hotkey configured yet". See _toggle_bot below.
        self.bot_toggle_hotkey = state["bot_toggle_hotkey"]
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
        # panic_key passed explicitly (not left to HotkeyManager's own default arg)
        # since that default was captured at hotkeys.py's import time -- before
        # the override above ever had a chance to apply.
        self.hotkey_manager = HotkeyManager(
            self.rotation_manager, panic_key=self.panic_key, screen_grab_hotkey=self.screen_grab_hotkey,
            bot_toggle_hotkey=self.bot_toggle_hotkey,
            on_bot_toggle=lambda: self.status_queue.put(("__bot_toggle_fired__", None)))
        self.bot_enabled = True

        self.active_folder = state["active_folder"]  # None = "(All Folders)" -- no scoping restriction
        self.active_device = state["active_device"]  # "keyboard" or "controller"
        self.controller_type = state["controller_type"]  # "xbox" or "steam_deck" -- see controller_layouts.py

        # See controller.warm_up's own docstring for the hot-plug-timing problem this
        # avoids. Always attempted on Linux (harmless/silent if it fails); on Windows,
        # only once Active Device is already Controller, so a keyboard-only user is
        # never handed an unasked-for virtual Xbox controller device (or ViGEmBus
        # dependency) just for starting the app. Threaded so a slow/failed setup never
        # delays the window actually appearing.
        if sys.platform != "win32" or self.active_device == "controller":
            threading.Thread(target=controller.warm_up, daemon=True).start()
        # See controller.py's own module docstring for what passthrough mode is
        # and why it exists -- both platforms, straight from Active Device's
        # saved value, so a rotation's own button presses are already merging
        # with the real controller's live state from the moment the window
        # opens, not just after the user later flips Active Device by hand.
        controller.set_passthrough_enabled(self.active_device == "controller")

        self.rotations = {}          # name -> Rotation, mirrors what's on disk
        self.editing_original_name = None    # name of rotation being edited, or None if new/unsaved
        self.editing_steps = []              # working list[Step] for the form
        self.pending_hotkey = None            # hotkey chosen in this edit session (may be unchanged)
        self.pending_cancel_key = None        # cancel key chosen in this edit session (may be unchanged)
        self.pending_reset_key = None         # reset key chosen in this edit session (may be unchanged)
        self.pending_pause_key = None         # pause key chosen in this edit session (may be unchanged)
        # The other device's (hotkey, cancel, reset, pause) for a form not yet backed by a
        # saved rotation -- see AutosaveMixin._build_rotation_from_form.
        self.pending_alt_keys = (None, None, None, None)
        # A Settings Bind... capture thread is in flight -- SettingsWindow builds those
        # buttons disabled while set, so reopening it can't start a second capture.
        self._bot_toggle_capture_busy = False
        self._screen_grab_capture_busy = False
        # Snapshot of the form's core fields as of the last _on_select_step -- lets
        # Add Step/Add Sleep tell whether the user has touched them since selecting
        # (see _discard_selected_step_edits).
        self._selected_step_core_snapshot = None
        self._autosave_suppress_depth = 0     # >0 while code (not the user) is populating a
                                               # tracked field -- see AutosaveMixin._autosave_suppressed
        self._autosave_after_id = None        # pending debounced _autosave() call, or None --
                                               # see AutosaveMixin._schedule_autosave
        self._steps_tree_row_objs = {}        # steps-tree iid -> the Step/group object rendered there by the
                                               # last _refresh_steps_tree, so a manual row collapse/expand can be
                                               # re-attached to the right object (by identity) even after a reorder
        self._step_clipboard = []             # list[Step], set by Copy -- lives on the App, so it
                                               # survives switching rotations (enables cross-rotation paste)
        self._condition_clipboard = []        # list[Condition], set by Copy Conditions -- same
                                               # cross-rotation-paste lifetime as _step_clipboard above
        self._drag_candidate = None    # list[(step_idx, cond_idx_or_None)] being dragged, or None
        self._drag_active = False      # True once the mouse has moved past the drag threshold
        self._drag_start_xy = (0, 0)
        self._drop_target_iid = None   # currently tag-highlighted row during a drag, if any
        self._selected_step_ref = None        # the actual Step object currently loaded into the
                                               # Selected Step form, or None -- tracked by identity
                                               # (not index) so navigating to a different tree row
                                               # can auto-commit an in-progress edit onto the right
                                               # object even after a reorder (see _on_select_step)
        self._selected_group_ref = None       # the actual ConditionGroup object currently loaded
                                               # into the Rotation Conditions section's fields, or
                                               # None -- mutually exclusive with _selected_step_ref
        self._selected_skill_group_ref = None  # the actual SkillConditionGroup object currently loaded
                                                # into the Skill Condition Groups section's fields, or
                                                # None -- mutually exclusive with _selected_group_ref
        self._section_collapse_overrides = {}  # id(step) -> {"conditions": bool}, in-session only
                                                # (not persisted) manual override of the Conditions
                                                # section's smart per-step default
        self._gate_editor_kind = None      # None/"condition"/"skill_group"/"rotation_group" -- whichever
                                            # kind the unified Conditions detail editor is currently
                                            # showing -- see GateEditorMixin, poe2bot/gui/gate_editor.py
        self._gate_editor_obj = None       # the object the gate editor is currently showing -- see
                                            # GateEditorMixin._apply_pending_gate_edits
        self._gate_editor_nested = False   # only meaningful when _gate_editor_kind == "condition"
        self.rotation_filter_var = tk.StringVar()  # substring filter for the rotation list
        self._rotation_filter_after_id = None  # pending debounced _refresh_rotation_tree() call, or
                                                # None -- see _on_rotation_filter_key_release
        self._calibration_hint_shown = False  # show the "here's how calibration works" popup
                                               # at most once per session -- see CalibrationMixin
        self._no_gamepad_hint_shown = False  # show the "evdev sees no gamepad-like device" popup
                                              # at most once per session -- see HotkeysMixin
        self._last_calib_rect = None  # (left, top, width, height) of the game window's client area as of
                                       # the most recent screenshot, or None -- see CalibrationMixin._calib_size_kwargs
        self._grab_waiting_dialog = None      # the "Waiting for Screen Grab" Toplevel, or None -- see CalibrationMixin
        self._pending_grab_capture_fn = None  # the capture to run once the screen grab hotkey fires, or None
        self._pending_grab_cancel_fn = None  # run if the screen grab wait is cancelled, or None

        self._build_widgets()
        has_unparseable = self._load_rotations_from_disk()
        self._sweep_templates(known_unparseable=has_unparseable)
        self._refresh_rotation_tree()
        self._new_rotation()
        geometry.size_window_to_contents(self)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self._poll_status_queue)

    # ---- startup -----------------------------------------------------

    def _persist_app_state(self):
        """Writes every currently-in-effect app-wide preference to
        app_state.json in one call -- the single place that lists all of
        them, so adding a new one only means updating this method and
        app_state.py, not hunting down every save_state(...) call site."""
        app_state.save_state(
            self.active_folder, self.active_device, self.controller_type, "dark",
            self.game_process_name, self.panic_key,
            self.controller_min_tap_ms, self.controller_index, self.require_game_focus,
            self.screen_grab_hotkey, self.bot_toggle_hotkey)

    def _load_rotations_from_disk(self) -> bool:
        """Loads every rotation file into self.rotations, returning whether
        any rotation file failed to parse -- storage.load_all_rotations_and_check()
        does the walk+parse pass once and reports both, so the startup-only
        template sweep right after (see __init__) doesn't have to redo that
        same full walk+parse again just to answer the same question (see
        ConditionsMixin._sweep_templates's known_unparseable parameter)."""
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
        """True if `rotation`'s hotkeys should currently be bound: its folder
        is in the Active Folder's scope AND it hasn't been disabled via its
        own Enabled checkbox. Everywhere hotkey binding used to be gated on
        _folder_in_scope(rotation.folder) alone now also checks
        rotation.enabled, so disabling a rotation frees its keys up for
        another rotation to use exactly the way an out-of-scope one already
        does."""
        return self._folder_in_scope(rotation.folder) and rotation.enabled

    def _known_folder_prefixes(self) -> list:
        """Every folder path AND all of its ancestor prefixes, across every
        loaded rotation -- so a character organized as "Warrior/Boss" +
        "Warrior/Farm" with nothing directly in "Warrior" can still be
        picked as one combined Active Folder scope."""
        prefixes = set()
        for rotation in self.rotations.values():
            if not rotation.folder:
                continue
            parts = rotation.folder.split("/")
            for i in range(1, len(parts) + 1):
                prefixes.add("/".join(parts[:i]))
        return sorted(prefixes)

    def _bind_rotation_hotkeys(self, rotation: Rotation):
        """Applies rotation's own already-saved hotkey/cancel/reset/pause
        fields to HotkeyManager -- used at load time and whenever a
        rotation newly enters the active folder's scope. bind() (unlike
        set_*_key) isn't falsy-safe -- an unguarded bind(None, name) leaks
        a permanent, never-matching keyboard hook -- so the trigger key
        alone needs the truthiness guard."""
        if rotation.hotkey:
            try:
                self.hotkey_manager.bind(rotation.hotkey, rotation.name)
            except ValueError as e:
                messagebox.showwarning("Hotkey conflict", str(e))
        if rotation.cancel_key:
            self.hotkey_manager.set_cancel_key(rotation.name, rotation.cancel_key)
        if rotation.reset_key:
            self.hotkey_manager.set_reset_key(rotation.name, rotation.reset_key)
        if rotation.pause_key:
            self.hotkey_manager.set_pause_key(rotation.name, rotation.pause_key)

    def _clear_rotation_hotkeys(self, name: str):
        """Releases every live HotkeyManager registration for `name` --
        trigger, cancel, reset, and pause alike -- without touching the
        Rotation object's own saved fields (those stay exactly as
        persisted; this only affects what's currently enforced). Safe to
        call even if nothing is currently bound."""
        self.hotkey_manager.unbind(name)
        self.hotkey_manager.set_cancel_key(name, None)
        self.hotkey_manager.set_reset_key(name, None)
        self.hotkey_manager.set_pause_key(name, None)

    def _reconcile_hotkey_scope(self, rotation: Rotation, was_active: bool):
        """Call after rotation.folder or rotation.enabled changes, or after
        self.active_folder changes, to bring HotkeyManager's live
        registrations in line with whichever of those currently determines
        whether `rotation`'s hotkeys should be live (see
        _rotation_hotkeys_should_be_live). Newly-inactive rotations get
        stopped (if running) and unbound; newly-active rotations get
        (re-)bound from their own already-saved fields -- no retyping
        needed either way."""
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
        """Swaps every keyboard<->controller field pair of `rotation` in
        place (hotkey/cancel/reset/pause and every step's key). Its own
        inverse."""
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
        # Save any pending edit BEFORE swapping: flushed afterward (by the
        # _load_rotation_into_form below), it would combine the form's pre-swap
        # hotkey/steps with the already-swapped alt_* fields -- hotkey ==
        # alt_hotkey, and the other device's keys lost. An unsaveable edit is
        # confirmed first, same as leaving the rotation.
        if not self._confirm_leave_unsaveable_rotation():
            self.active_device_var.set(self.active_device)
            return
        # Avoid swapping a step's key (or a rotation's hotkey) out from under
        # a RotationRunner mid-fire -- the object mutated below is the exact
        # same one a running thread reads -- so wait for them to finish too.
        self.rotation_manager.stop_all()
        self.rotation_manager.join_all()
        swapped = []
        for rotation in self.rotations.values():
            self._swap_device_keys(rotation)
            try:
                storage.save_rotation(rotation)
            except OSError as e:
                # Roll back: un-swap everything (this one's file was never
                # replaced -- save_rotation writes a temp file first) and stay
                # on the old device.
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
        # Same hot-plug-timing reasoning as __init__'s own warm_up() call (see
        # controller.warm_up's docstring) -- switching into Controller mode mid-session,
        # with the game already running, is exactly the scenario that call at startup
        # can't cover on its own. _get_pad() is already cached, so this is an instant
        # no-op if __init__ (Linux, or Windows already in Controller mode) got there first.
        if self.active_device == "controller" and sys.platform == "win32":
            threading.Thread(target=controller.warm_up, daemon=True).start()
        # See controller.py's own module docstring for passthrough mode -- toggled
        # live here so switching device mid-session (game already running) takes
        # effect immediately, the same as the startup call in __init__.
        controller.set_passthrough_enabled(self.active_device == "controller")

    def _swap_unsaved_form_device_keys(self):
        """The Active Device swap for a form with no saved rotation behind it
        (new/copied/imported, not yet saved): swaps editing_steps' keys and
        pending_* with pending_alt_keys, then reshows them."""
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
        """Live -- config.REQUIRE_GAME_FOCUS is read fresh by
        RotationRunner._wait_for_focus_or_stop() on every step/group, so a
        rotation already running picks this up on its very next check, no
        restart/re-bind needed."""
        new_value = self.require_game_focus_var.get()
        if new_value == self.require_game_focus:
            return
        self.require_game_focus = new_value
        config.REQUIRE_GAME_FOCUS = new_value
        self._persist_app_state()

    def _on_controller_type_changed(self, _event=None):
        """Purely cosmetic -- picks which labels/layout the step editor's
        Map Controller Button window shows (see controller_layouts.py), not
        which real device is read or which button names get encoded into a
        step's Key field. Nothing needs re-binding or re-registering."""
        new_type = controller_type_from_label(self.controller_type_var.get())
        if new_type == self.controller_type:
            return
        self.controller_type = new_type
        self._persist_app_state()

    def _on_advanced_settings_changed(self, game_process_name: str, panic_key: str,
                                       controller_min_tap_ms: int, controller_index: int):
        """Applies and persists a new Target Process Name/Panic Key/
        Controller Min Tap/Controller Index -- called from SettingsWindow
        only after it's already validated all four parse correctly. Every
        one of these takes effect immediately, live, without restarting the
        app; see poe2bot/config.py for what each one actually controls."""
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

        if controller_index != self.controller_index:
            self.controller_index = controller_index
            config.CONTROLLER_INDEX = controller_index
            existing_reader = peek_controller_reader()
            if existing_reader is not None:
                existing_reader.set_index(controller_index)

        self._persist_app_state()

    # ---- widget layout -------------------------------------------------

    def _build_widgets(self):
        # Each _build_*_section below packs into the window/scroll_body left to
        # right / top to bottom as it's called -- split out of one originally
        # ~420-line method purely for readability, not because any section is
        # reusable on its own; see each one's own docstring for what it owns.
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
        """The Stop/Start Bot button, its status label, and the Settings...
        button -- the full-width strip along the bottom of the window."""
        # Packed first (before left/right below) and side="bottom", so it claims a
        # full-width strip at the bottom of the window while the cavity still has
        # its full width -- packing it last (as originally written) let the
        # side="left" panels' cavity carving claim the full window width first,
        # squeezing this bar into a thin sliver instead of spanning edge-to-edge
        # (verified empirically: mixing pack sides only behaves as expected when
        # the differently-sided widget is packed before its same-axis siblings).
        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x")
        self.toggle_btn = ttk.Button(bottom, text="Stop Bot", command=self._toggle_bot)
        self.toggle_btn.pack(side="left")
        self.status_var = tk.StringVar(value="Bot running. Hotkeys are live.")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left", padx=8)
        # Bound to the "Keyboard"/"Controller" radio buttons in SettingsWindow --
        # created here, unconditionally, since _on_active_device_changed reads it
        # regardless of whether Settings has ever been opened this session.
        self.active_device_var = tk.StringVar(value=self.active_device)
        # Same reasoning as active_device_var above -- bound to SettingsWindow's
        # "Controller type" Combobox, but owned here so it (and therefore
        # self.controller_type) survives Settings being closed and reopened.
        self.controller_type_var = tk.StringVar(value=CONTROLLER_TYPE_LABELS[self.controller_type])
        # Same reasoning again -- bound to SettingsWindow's "Require game focus"
        # Checkbutton.
        self.require_game_focus_var = tk.BooleanVar(value=self.require_game_focus)
        ttk.Label(bottom, text=_version_label(), style=theme.FOOTER_LABEL_STYLE).pack(
            side="right", padx=(8, 0), anchor="s")
        ttk.Button(bottom, text="Settings...", command=self._on_show_settings_clicked).pack(side="right")

    def _build_menu_bar(self):
        """A File menu like PoE MultiTool's: Settings, Check for updates
        (packaged builds only, see updater.IS_SUPPORTED) and Quit. Built as a
        themed in-window bar (a ttk.Menubutton) rather than a native Tk
        menubar, because Windows draws the native one in the system's light
        colors and Tk can't change that."""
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
        self.bind("<Control-comma>", lambda _e: self._on_show_settings_clicked())
        self.bind("<Control-q>", lambda _e: self._on_close())
        self.bind("<Control-Q>", lambda _e: self._on_close())

    def _build_rotation_list_panel(self):
        """The left-hand column: Active Folder scope combo, the name filter,
        the rotation/folder tree itself, and the New Folder/New Rotation/
        Copy/Delete buttons."""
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
        """The right-hand panel's always-visible header: Name/Folder/Mode
        fields and the rotation-level inline error label. Returns `right`,
        the panel every later _build_*_section call packs into."""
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
        # Not packed here -- only shown while there's an actual problem preventing
        # a save, see AutosaveMixin._show_rotation_form_error/_clear_rotation_form_error.
        return right

    def _build_editor_scroll_area(self, right: ttk.Frame) -> ttk.Frame:
        """The scrollable body every section below (hotkeys, the steps list,
        step fields, conditions) packs into -- together they can add up to
        more space (vertically, and horizontally on a narrow/small screen --
        e.g. the Steam Deck) than the window has. Name/Folder/Mode stay
        outside this canvas (built by _build_rotation_form_header) so they're
        always visible. Returns scroll_body, the frame every later section
        packs into. See widgets.make_scrollable_area for the actual
        Canvas + Scrollbar(s) mechanics, shared with SettingsWindow's own
        scroll area."""
        editor_canvas, scroll_body = make_scrollable_area(right, horizontal=True)
        self.editor_canvas = editor_canvas
        return scroll_body

    def _build_hotkeys_section(self, scroll_body: ttk.Frame):
        """The collapsible "Hotkeys" section: the trigger/cancel/reset/pause
        bind grid, reset delay, and pause behavior fields."""
        # ---- key bindings: one compact grid instead of 4 near-duplicate rows ----
        self.hotkey_label_var = tk.StringVar(value="(unbound)")
        self.cancel_key_label_var = tk.StringVar(value="(unbound)")
        self.reset_key_label_var = tk.StringVar(value="(unbound)")
        self.pause_key_label_var = tk.StringVar(value="(unbound)")
        self.hotkeys_section = CollapsibleSection(scroll_body, title="Hotkeys", padding=6)
        self.hotkeys_section.pack(fill="x", pady=(6, 4))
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
            # "Map..." picks a controller button by clicking its name (see
            # ControllerMapWindow) instead of physically pressing it -- the
            # only reliable way to bind a Steam Deck's own built-in controls.
            map_btn = ttk.Button(keys_frame, text="Map...", width=8,
                                  command=lambda k=kind: self._on_map_key_clicked(k))
            map_btn.grid(row=row_i, column=3, padx=(0, 2), pady=4)
            setattr(self, spec["map_button_attr"], map_btn)
            ttk.Button(keys_frame, text="Unbind", style=theme.DANGER_BUTTON_STYLE,
                       command=unbind_cmd).grid(row=row_i, column=4, padx=(0, 0), pady=4, sticky="w")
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

    def _build_steps_tree(self, scroll_body: ttk.Frame):
        """The Skill Steps tree itself (steps/groups/conditions rows), its
        column headers, scrollbar, and drag/selection/copy-paste bindings."""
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
        # A plain Treeview clips silently once its rows outgrow either its own
        # `height` or a manually shrunk window (see _size_to_fit_contents's
        # free-resize note above) -- a scrollbar makes the overflow reachable
        # again instead of just invisible.
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select_step)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        # Bound on the tree itself (not the window) so Ctrl+C/Ctrl+V/Delete still behave
        # as normal text editing inside the Name/Key/etc. entries, which is where keyboard
        # focus usually is instead -- these only fire while the tree itself has focus.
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
        """The collapsible "Skill Steps" section: Add/Copy/Paste/Remove/
        Move/Disable buttons, and the Selected Step form's Name/Key/timing/
        repeat fields."""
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
        # Label toggles between "Disable Step"/"Enable Step" and the button is
        # disabled entirely with nothing (or a condition group) selected -- see
        # StepEditorMixin._update_toggle_step_enabled_button, called on every
        # selection change to keep it in sync.
        self.toggle_step_enabled_btn = ttk.Button(
            step_btns, text="Disable Step", state="disabled", command=self._on_toggle_step_enabled_clicked)
        self.toggle_step_enabled_btn.pack(side="left", padx=(0, 4))

        step_fields_group = ttk.LabelFrame(self.skill_steps_section.body, text="Selected Step", padding=6)
        self.step_fields_group = step_fields_group
        step_fields_group.pack(fill="x", pady=(0, 6))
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
        ttk.Entry(identity_row, textvariable=self.step_name_var, width=14).grid(
            row=0, column=1, padx=(4, 12), sticky="w")
        ttk.Label(identity_row, text="Key").grid(row=0, column=2, sticky="w")
        ttk.Entry(identity_row, textvariable=self.step_key_var, width=10).grid(
            row=0, column=3, padx=(4, 8), sticky="w")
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
            step_fields_group, textvariable=self.step_form_error_var, foreground=theme.DANGER_COLOR)
        # Not packed here -- only shown while there's an actual error, see _read_step_form.

    def _build_gate_editor_section(self, scroll_body: ttk.Frame):
        """The single collapsible "Conditions" section: three separate,
        genuinely different Add-button rows -- Add Image/Pixel/Timer
        Condition + Copy/Paste Conditions (a step's own plain Conditions,
        see poe2bot/gui/conditions.py), Add Skill Condition Group (see
        poe2bot/gui/skill_condition_groups.py), Add Rotation Condition
        (Image)/(Pixel) (a rotation-level ConditionGroup, called a "Rotation
        Condition" in the UI to distinguish it from a Skill Condition
        Group -- see poe2bot/gui/condition_groups.py) -- plus ONE shared
        detail editor below them (Name/Action/Negate-or-Match-Logic/
        Timeout-or-Hold+Delay/match summary) for whichever single
        Condition/SkillConditionGroup/ConditionGroup is currently selected.
        See GateEditorMixin (poe2bot/gui/gate_editor.py) for the populate/
        apply/visibility logic this feeds."""
        self.gate_editor_section = CollapsibleSection(
            scroll_body, title="Conditions", padding=6, start_collapsed=True,
            on_toggle=lambda collapsed: self._on_section_toggled("conditions", collapsed))
        self.gate_editor_section.pack(fill="x", pady=(0, 6))
        body = self.gate_editor_section.body

        condition_btns = ttk.Frame(body)
        condition_btns.pack(fill="x")
        ttk.Button(condition_btns, text="Add Image Condition...",
                   command=self._on_add_image_condition_clicked).pack(side="left", padx=(0, 4))
        ttk.Button(condition_btns, text="Add Pixel Condition...",
                   command=self._on_add_pixel_condition_clicked).pack(side="left", padx=(0, 4))
        ttk.Button(condition_btns, text="Add Timer Condition...",
                   command=self._on_add_timer_condition_clicked).pack(side="left", padx=(0, 4))
        ttk.Button(condition_btns, text="Copy Conditions",
                   command=self._on_copy_conditions_clicked).pack(side="left", padx=(8, 4))
        ttk.Button(condition_btns, text="Paste Conditions",
                   command=self._on_paste_conditions_clicked).pack(side="left", padx=(0, 4))
        ttk.Label(condition_btns,
                  text="(with a condition selected, Add Image/Pixel/Timer Condition recalibrates it"
                       " instead of adding a new one -- same as double-clicking it;"
                       " use Move Up/Move Down in Skill Steps to reorder it)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(8, 0))

        skill_group_btns = ttk.Frame(body)
        skill_group_btns.pack(fill="x", pady=(6, 0))
        ttk.Button(skill_group_btns, text="Add Skill Condition Group",
                   command=self._on_add_skill_condition_group_clicked).pack(side="left", padx=(0, 4))
        ttk.Label(skill_group_btns,
                  text="(combines several of this skill's own conditions with an All/Any rule and one"
                       " shared Action -- select it, then use Add Image/Pixel/Timer Condition above to"
                       " add conditions to it, or drag an existing condition onto its row)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(8, 0))

        group_btns = ttk.Frame(body)
        group_btns.pack(fill="x", pady=(6, 0))
        ttk.Button(group_btns, text="Add Rotation Condition (Image)...",
                   command=self._on_add_image_condition_group_clicked).pack(side="left", padx=(0, 4))
        ttk.Button(group_btns, text="Add Rotation Condition (Pixel)...",
                   command=self._on_add_pixel_condition_group_clicked).pack(side="left", padx=(0, 4))
        ttk.Label(group_btns,
                  text="(gates a whole block of steps at once -- select it, then Add Step/Add Sleep in"
                       " Skill Steps, or drag an existing step onto it, to nest steps under it; drag a"
                       " rotation condition onto another one's row to nest it inside; with one selected,"
                       " these buttons recalibrate it instead of adding a new one)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left", padx=(8, 0))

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
        # Packed/unpacked by _refresh_gate_extra_visibility -- only "condition" and
        # "rotation_group" have a Negate of their own (a SkillConditionGroup's own
        # Negate is per-child, not on the group itself -- see models.py).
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
        # None of these three packed yet -- _refresh_gate_extra_visibility (see
        # poe2bot/gui/gate_editor.py) shows whichever is relevant to the current
        # kind/Action.
        for gate_numeric_var in (self.gate_timeout_var, self.gate_hold_var, self.gate_delay_var):
            self._autosave_on_change(gate_numeric_var)

        self.gate_summary_row = ttk.Frame(body)
        self.gate_match_summary_var = tk.StringVar()
        ttk.Label(self.gate_summary_row, textvariable=self.gate_match_summary_var).pack(side="left")
        ttk.Label(self.gate_summary_row, text="  (double-click this row in the list to recalibrate its match)",
                  style=theme.HINT_LABEL_STYLE).pack(side="left")
        # Not packed here -- only shown for kind == "rotation_group".

        self.gate_nested_hint_label = ttk.Label(
            body,
            text="This condition is inside a Skill Condition Group -- its own Action/Timeout/Hold/Delay"
                 " are ignored; the group's own Action (above) applies instead.",
            style=theme.HINT_LABEL_STYLE)
        # Not packed here -- only shown for a condition nested inside a Skill
        # Condition Group, see GateEditorMixin._refresh_gate_extra_visibility.

        self.gate_form_error_var = tk.StringVar(value="")
        self.gate_form_error_label = ttk.Label(body, textvariable=self.gate_form_error_var, foreground=theme.DANGER_COLOR)
        # Not packed here -- only shown while _apply_gate_numeric_fields (see
        # poe2bot/gui/gate_editor.py) finds Wait timeout/Hold/Delay override invalid.

    # ---- appearance -----------------------------------------------------------

    # ---- title ----------------------------------------------------------------

    def _update_title(self):
        shown_name = self.editing_original_name or "New Rotation"
        self.title(f"{APP_TITLE} \u2014 {shown_name}")

    # ---- save ---------------------------------------------------------------

    def _apply_pending_step_edits(self) -> bool:
        """Writes the step-editing form's current contents back into whichever
        step is currently selected (or owns the selected condition) -- called
        on every keystroke via AutosaveMixin._autosave, as well as before a
        mutating action (Paste/Move/drag-drop) so it can't silently discard
        what's currently on screen. This is a different code path from the
        auto-commit-on-navigate in StepEditorMixin._commit_previous_step_edits_if_changed:
        that one fires when the selection is about to move to a *different*
        step (and resolves the target by identity, since the tree selection
        has already moved on by then); this one fires while the *same* step
        is still selected. Applies via _update_step_row (patches just this
        one row's tree label in place) rather than a full _refresh_steps_tree
        rebuild, which would otherwise drop the tree's current selection on
        every single keystroke -- see poe2bot/gui/autosave.py's module
        docstring for why that matters here. Returns False (leaving the
        inline field error up from _read_step_form) if the form doesn't
        parse; True if there was nothing to apply (no step, or more than one
        row, selected -- with several selected there's no single clear
        target to apply the form to) or the apply succeeded."""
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
            # The form isn't showing this step yet: <<TreeviewSelect>> arrives
            # asynchronously, so right after a programmatic selection_set (Paste,
            # drag-drop, Add...) the tree already points at the new row while the
            # form still holds the previous step's values. Applying now would
            # overwrite the new step with them. The select event repopulates the
            # form momentarily; nothing is pending for this step until then.
            return True
        step = self._read_step_form(
            conditions=existing.conditions, is_new_step=False,
            original_key=existing.key, alt_key=existing.alt_key, enabled=existing.enabled)
        if step is None:
            return False
        # In place, preserving identity -- so a manually collapsed/expanded tree
        # row or CollapsibleSection override (both tracked by id(step)) doesn't
        # spring back to its default state on every apply, even one with no
        # actual field changes.
        replace_step_fields(existing, step)
        # Applied -- the form now matches the step, so Add Step won't treat it as a fresh edit.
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

    def _on_bot_toggle_hotkey_pressed(self, _payload):
        """The configured Start/Stop Hotkey was physically pressed (dispatched
        here via _CAPTURE_SENTINEL_HANDLERS/_poll_status_queue, from whichever
        thread the keyboard/mouse/controller library called back on). Just
        calls _toggle_bot -- this hotkey is wired independently of
        HotkeyManager._enabled (see set_bot_toggle_hotkey), so it keeps
        firing even while the bot is stopped, which is the entire point."""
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
        """Checks a newly captured app-wide hotkey (`what`) against the panic
        key (refused -- True), every other app-wide hotkey in `others`
        (label -> key) and live rotation trigger hotkeys (warned, like
        _on_advanced_settings_changed does)."""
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
        """Fires the currently-open rotation directly through the same
        RotationManager.trigger() every real hotkey press goes through --
        without needing a hotkey bound first, and regardless of Active
        Folder scope or this rotation's own Enabled checkbox (a deliberate
        bypass -- this is a test, not a real trigger). Autosaves first so
        what's on screen right now is what actually runs; if that fails
        (e.g. a currently-invalid field), the usual inline
        rotation_form_error_label is already showing why, so this just
        stops rather than firing something stale or nonexistent."""
        if not self._autosave():
            return
        self._ensure_activity_window()
        self.activity_window.deiconify()
        self.activity_window.lift()
        self.rotation_manager.trigger(self.editing_original_name)
        # A button click has no physical key-up to report, so release the
        # "hold" straight away -- otherwise a "once" rotation would treat this
        # as a trigger held forever and keep repeating (see end_hold()).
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
            self.activity_window = ActivityWindow(self)

    def _ensure_settings_window(self):
        if self.settings_window is None or not self.settings_window.winfo_exists():
            self.settings_window = SettingsWindow(self)

    def _on_show_settings_clicked(self):
        # Recreated if closed, or just raised if merely hidden behind another
        # window -- same convention as _on_show_activity_window_clicked below.
        self._ensure_settings_window()
        self.settings_window.deiconify()
        self.settings_window.lift()
        self.settings_window.focus_force()

    def _on_show_activity_window_clicked(self):
        # The window otherwise only (re)appears on a rotation's next
        # STATUS_RUNNING transition -- for a Loop rotation with no
        # pause/reset/focus-loss in between, that may never happen again for
        # the rest of its run, so closing it had no way back short of
        # stopping and restarting the rotation. This recreates it (fresh) if
        # it was closed, or just raises it if it's merely hidden behind
        # another window.
        self._ensure_activity_window()
        self.activity_window.deiconify()
        self.activity_window.lift()
        self.activity_window.focus_force()

    def _ensure_hotkey_map_window(self):
        if self.hotkey_map_window is None or not self.hotkey_map_window.winfo_exists():
            self.hotkey_map_window = HotkeyMapWindow(self)
        else:
            self.hotkey_map_window.refresh()

    def _on_show_hotkey_map_clicked(self):
        # Recreated if closed, or refreshed-and-raised if merely hidden behind
        # another window -- refreshed either way, since it's a snapshot (see
        # HotkeyMapWindow), not a live view like the Activity window.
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

    # The "__*_capture__" sentinels are pushed by HotkeysMixin's/StepEditorMixin's
    # _capture_*_worker methods (poe2bot/gui/hotkeys_ui.py, poe2bot/gui/
    # step_editor.py) from a background thread -- _poll_status_queue below is
    # where that hop back to the Tk thread actually gets consumed and dispatched
    # to the matching _on_*_captured method name (looked up via getattr, not
    # called directly, since this dict is built before those bound methods --
    # defined on mixins applied to this very class -- exist as plain values).
    _CAPTURE_SENTINEL_HANDLERS = {
        "__capture__": "_on_hotkey_captured",
        "__cancel_capture__": "_on_cancel_key_captured",
        "__reset_capture__": "_on_reset_key_captured",
        "__pause_capture__": "_on_pause_key_captured",
        "__step_mouse_capture__": "_on_step_mouse_captured",
        # CalibrationMixin (poe2bot/gui/calibration.py) -- the Screen Grab Hotkey.
        "__screen_grab_fired__": "_on_screen_grab_hotkey_pressed",
        "__screen_grab_bind_captured__": "_on_screen_grab_hotkey_bind_captured",
        # Start/Stop Hotkey -- see "global start/stop" section below.
        "__bot_toggle_fired__": "_on_bot_toggle_hotkey_pressed",
        "__bot_toggle_bind_captured__": "_on_bot_toggle_hotkey_bind_captured",
        # UpdaterMixin (poe2bot/gui/updater_ui.py) -- Linux/Steam Deck only.
        "__update_check_failed__": "_on_update_check_failed",
        "__update_check_done__": "_on_update_check_done",
        "__update_install_progress__": "_on_update_install_progress",
        "__update_install_failed__": "_on_update_install_failed",
        "__update_install_done__": "_on_update_install_done",
        # ControllerDriverMixin (poe2bot/gui/controller_driver_ui.py) -- Windows only.
        "__vigembus_install_failed__": "_on_vigembus_install_failed",
        "__vigembus_install_done__": "_on_vigembus_install_done",
    }

    def _poll_status_queue(self):
        # Every item is dispatched in its own try, and the reschedule is in a
        # finally: one handler raising (e.g. a capture result arriving after the
        # Settings window it updates was closed) must never kill this loop --
        # it's the only path for rotation status, Activity, every Bind capture,
        # the Start/Stop and Screen Grab hotkeys, and updater results.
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
            # Drained only after status_queue is fully drained above, so a
            # rotation's pane (created on its STATUS_RUNNING status message) always
            # exists by the time its own activity messages -- necessarily enqueued
            # after that status change -- are processed.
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
        self.rotation_manager.stop_all()
        self.rotation_manager.join_all()  # let any mid-hold runner release its key before exit
        keyboard.unhook_all()
        controller.release_all()
        # An update downloaded this session whose "Restart now?"
        # was declined gets swapped in once this process has exited.
        updater.apply_staged_update_on_exit()
        self.destroy()
