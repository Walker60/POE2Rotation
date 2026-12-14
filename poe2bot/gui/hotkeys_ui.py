import threading

from poe2bot import controller_input
from poe2bot.gui import dialogs as messagebox
from poe2bot.gui.controller_map_window import ControllerMapWindow
from poe2bot.hotkeys import display_name


class HotkeysMixin:
    """Binding UI for a rotation's hotkey, cancel, reset and pause keys,
    parameterized by _KEY_BIND_SPECS. Mixed into App.

    "Bind..." runs the blocking capture_next_key() on a worker thread, which
    posts the spec's sentinel to status_queue; App._CAPTURE_SENTINEL_HANDLERS
    in app.py maps it back to an _on_*_captured method, so keep the sentinel
    names in sync there. "Map..." picks a controller button from a list
    instead, since a Steam Deck's built-in controls can't be captured unless
    launched through Steam.
    """

    # ---- hotkey binding ----------------------------------------------------

    def _set_bind_buttons_enabled(self, enabled: bool):
        """Captures share one lock (HotkeyManager._capture_lock), so all
        capture buttons are disabled together rather than letting a second
        click queue silently. Map... buttons are included for consistency."""
        state = "normal" if enabled else "disabled"
        for spec in self._KEY_BIND_SPECS.values():
            getattr(self, spec["button_attr"]).config(state=state)
            getattr(self, spec["map_button_attr"]).config(state=state)
        self.unbind_hotkey_btn.config(state=state)
        self.capture_step_mouse_btn.config(state=state)
        if enabled:
            self._refresh_trigger_mode_widgets()  # keep the Hotkey row greyed out in zone mode

    def _on_bind_hotkey_clicked(self):
        self._on_bind_key_clicked("hotkey")

    def _confirm_hotkey_share_if_needed(self, hotkey) -> bool:
        """True if `hotkey` is unused or the user confirms sharing it. Asked
        at bind time, not from autosave, which would re-prompt on every
        keystroke."""
        if not hotkey:
            return True
        folder = self.folder_var.get().strip()
        # bound_to() sees only live bindings; also warn about same-folder
        # rotations, which conflict once that folder is active.
        same_folder_conflicts = [
            r.name for r in self.rotations.values()
            if r.name != self.editing_original_name and r.folder == folder and r.hotkey == hotkey]
        sharing_with = list(dict.fromkeys(
            [n for n in self.hotkey_manager.bound_to(hotkey) if n != self.editing_original_name]
            + same_folder_conflicts))
        if not sharing_with:
            return True
        return messagebox.askyesno(
            "Hotkey already in use",
            f"'{display_name(hotkey)}' is already bound to {', '.join(sharing_with)}. "
            "Also bind it to this rotation?")

    def _on_hotkey_captured(self, key: str):
        spec = self._KEY_BIND_SPECS["hotkey"]
        getattr(self, spec["button_attr"]).config(text=spec["bound_label"])
        self._set_bind_buttons_enabled(True)
        if not self._confirm_hotkey_share_if_needed(key):
            return  # declined -- keep the old hotkey
        # If the rotation isn't valid yet, _autosave shows the inline error and
        # the key stays pending.
        self.pending_hotkey = key
        self.hotkey_label_var.set(display_name(key))
        self._autosave()

    def _on_unbind_clicked(self):
        self._on_clear_key("hotkey")

    # ---- cancel/reset/pause keys --------------------------------------------
    # Shared machinery, parameterized by _KEY_BIND_SPECS. The trigger hotkey
    # has its own _on_hotkey_captured for the sharing confirmation.

    _KEY_BIND_SPECS = {
        "hotkey": dict(button_attr="bind_hotkey_btn", map_button_attr="map_hotkey_btn",
                       label_var_attr="hotkey_label_var", pending_attr="pending_hotkey",
                       sentinel="__capture__", bound_label="Bind Hotkey..."),
        "cancel": dict(button_attr="bind_cancel_btn", map_button_attr="map_cancel_btn",
                       label_var_attr="cancel_key_label_var", pending_attr="pending_cancel_key",
                       sentinel="__cancel_capture__", bound_label="Bind Cancel Key..."),
        "reset": dict(button_attr="bind_reset_btn", map_button_attr="map_reset_btn",
                      label_var_attr="reset_key_label_var", pending_attr="pending_reset_key",
                      sentinel="__reset_capture__", bound_label="Bind Reset Key..."),
        "pause": dict(button_attr="bind_pause_btn", map_button_attr="map_pause_btn",
                      label_var_attr="pause_key_label_var", pending_attr="pending_pause_key",
                      sentinel="__pause_capture__", bound_label="Bind Pause Key..."),
    }

    # kind -> handler that applies a chosen key, so a Map... pick takes the
    # same path as a physical capture (including the hotkey share prompt).
    _MAP_CAPTURE_HANDLERS = {
        "hotkey": "_on_hotkey_captured",
        "cancel": "_on_cancel_key_captured",
        "reset": "_on_reset_key_captured",
        "pause": "_on_pause_key_captured",
    }

    def _maybe_show_no_gamepad_hint(self):
        """Once per session, on Linux only: warns before a physical capture
        that evdev sees no gamepad (the Steam Deck's controls are invisible
        unless launched through Steam). Also used by the Screen Grab Bind."""
        if not self._no_gamepad_hint_shown and controller_input.linux_no_gamepad_visible():
            self._no_gamepad_hint_shown = True
            messagebox.showinfo(
                "No gamepad-like device found",
                "evdev doesn't currently see any gamepad-like /dev/input device on this "
                "system. If you're trying to physically press one of the Steam Deck's own "
                "built-in buttons, this is expected unless poe2bot is launched through Steam "
                "(or Handheld Daemon is running) -- see README's Steam Deck section. A real "
                "USB/Bluetooth controller doesn't have this problem. In the meantime, click "
                "\"Map...\" instead to choose a controller button from a list, or just press "
                "a keyboard key/mouse button here.",
                parent=self)

    def _on_bind_key_clicked(self, kind: str):
        self._maybe_show_no_gamepad_hint()
        getattr(self, self._KEY_BIND_SPECS[kind]["button_attr"]).config(text="Press a key or click...")
        self._set_bind_buttons_enabled(False)
        threading.Thread(target=self._capture_key_worker, args=(kind,), daemon=True).start()

    def _capture_key_worker(self, kind: str):
        key = self.hotkey_manager.capture_next_key()
        self.status_queue.put((self._KEY_BIND_SPECS[kind]["sentinel"], key))

    def _on_map_key_clicked(self, kind: str):
        """Opens the modal controller button picker; the pick goes through
        the kind's *_captured handler. No worker thread or capture lock. The
        buttons are re-enabled by on_close, which also fires on Cancel."""
        self._set_bind_buttons_enabled(False)
        handler = getattr(self, self._MAP_CAPTURE_HANDLERS[kind])
        ControllerMapWindow(self, self.controller_type, handler,
                             on_close=lambda: self._set_bind_buttons_enabled(True))

    def _on_key_captured(self, kind: str, key: str):
        spec = self._KEY_BIND_SPECS[kind]
        setattr(self, spec["pending_attr"], key)
        getattr(self, spec["label_var_attr"]).set(display_name(key))
        getattr(self, spec["button_attr"]).config(text=spec["bound_label"])
        self._set_bind_buttons_enabled(True)
        self._autosave()

    def _on_clear_key(self, kind: str):
        spec = self._KEY_BIND_SPECS[kind]
        setattr(self, spec["pending_attr"], None)
        getattr(self, spec["label_var_attr"]).set(display_name(None))
        self._autosave()

    def _on_bind_cancel_clicked(self):
        self._on_bind_key_clicked("cancel")

    def _on_cancel_key_captured(self, key: str):
        self._on_key_captured("cancel", key)

    def _on_clear_cancel_key(self):
        self._on_clear_key("cancel")

    def _on_bind_reset_clicked(self):
        self._on_bind_key_clicked("reset")

    def _on_reset_key_captured(self, key: str):
        self._on_key_captured("reset", key)

    def _on_clear_reset_key(self):
        self._on_clear_key("reset")

    def _on_bind_pause_clicked(self):
        self._on_bind_key_clicked("pause")

    def _on_pause_key_captured(self, key: str):
        self._on_key_captured("pause", key)

    def _on_clear_pause_key(self):
        self._on_clear_key("pause")
