import copy
import os
from contextlib import contextmanager
from typing import Optional

from poe2bot import storage
from poe2bot.gui import dialogs as messagebox
from poe2bot.hotkeys import display_name
from poe2bot.log_setup import get_logger
from poe2bot.models import Rotation, validate_rotation


log = get_logger()

_AUTOSAVE_DEBOUNCE_MS = 300  # coalesces a burst of keystrokes into one save (deepcopy + validate + write)


class AutosaveMixin:
    """Saves every edit to disk; there are no Save buttons.

    `_autosave_on_change(var)` makes a Tk variable schedule a debounced
    `_autosave()` on change, except inside `_autosave_suppressed()`, which
    code uses when it fills fields itself so that never saves onto the
    previous selection. Structural changes (Add/Remove/Move/drag/paste)
    call `_autosave()` directly, with no debounce."""

    @contextmanager
    def _autosave_suppressed(self):
        self._autosave_suppress_depth += 1
        try:
            yield
        finally:
            self._autosave_suppress_depth -= 1

    def _autosave_on_change(self, var):
        def on_write(*_args):
            if not self._autosave_suppress_depth:
                self._schedule_autosave()
        var.trace_add("write", on_write)

    def _schedule_autosave(self):
        """(Re)schedules one _autosave() _AUTOSAVE_DEBOUNCE_MS from now."""
        if self._autosave_after_id is not None:
            self.after_cancel(self._autosave_after_id)
        self._autosave_after_id = self.after(_AUTOSAVE_DEBOUNCE_MS, self._run_scheduled_autosave)

    def _run_scheduled_autosave(self):
        self._autosave_after_id = None
        self._autosave()

    def _discard_pending_autosave(self):
        """Drops a pending save without running it, for callers about to make
        it stale (e.g. delete, where it would recreate the trashed file)."""
        if self._autosave_after_id is not None:
            self.after_cancel(self._autosave_after_id)
            self._autosave_after_id = None

    def _flush_pending_autosave(self):
        """Runs a pending save now, before the form switches rotation or the
        app closes, so the last keystroke isn't lost."""
        if self._autosave_after_id is not None:
            self._discard_pending_autosave()
            self._autosave()

    def _autosave(self) -> bool:
        """Applies the step and gate forms, then saves the whole rotation.
        A form that fails to apply leaves its object at the last valid state,
        so invalid text stays on screen but never reaches disk. Returns False
        if the save or either apply failed."""
        self._discard_pending_autosave()
        step_ok = self._apply_pending_step_edits()
        gate_ok = self._apply_pending_gate_edits()
        self._record_undo_point()
        return self._persist_rotation_to_disk() and step_ok and gate_ok

    def _persist_rotation_to_disk(self) -> bool:
        """Validates the on-screen rotation and writes it if valid. Problems
        show inline, not in a dialog, since this runs after most keystrokes."""
        name = self.name_var.get().strip()
        # Needed now so _build_rotation_from_form can keep its alt_* keys.
        old_rotation = self.rotations.get(self.editing_original_name) if self.editing_original_name else None
        rotation = self._build_rotation_from_form(name, old_rotation)
        if rotation is None:
            return False

        problems = self._rotation_save_problems(rotation)
        if problems:
            self._show_rotation_form_error(" ".join(problems))
            return False

        hotkeys_should_be_live = self._rotation_hotkeys_should_be_live(rotation)
        # Rebind before any rename/move, so a conflict can't leave the old file
        # deleted with nothing saved. Skipped when the hotkeys shouldn't be live.
        if hotkeys_should_be_live and not self._rebind_hotkey_for_save(rotation):
            return False
        self._clear_rotation_form_error()

        # Only these fields show in the rotation list (a hotkey change can alter
        # another row's "shared" badge too), so most saves skip the rebuild.
        needs_tree_refresh = (
            old_rotation is None
            or old_rotation.name != rotation.name
            or old_rotation.folder != rotation.folder
            or old_rotation.enabled != rotation.enabled
            or old_rotation.hotkey != rotation.hotkey
            or old_rotation.trigger_mode != rotation.trigger_mode)

        try:
            self._write_rotation_to_disk(rotation, old_rotation)
        except OSError as e:
            # A windowed build has no console, so show it inline, and restore
            # the trigger binding so live hotkeys match what's on disk.
            log.exception(f"saving rotation '{rotation.name}' failed")
            if hotkeys_should_be_live:
                if old_rotation is not None and old_rotation.name != rotation.name:
                    self.hotkey_manager.unbind(rotation.name)
                if old_rotation is not None:
                    self.hotkey_manager.rebind(self._live_trigger_hotkey(old_rotation), old_rotation.name)
            self._show_rotation_form_error(f"Could not save to disk: {e}")
            return False
        self._sync_rotation_hotkeys(rotation, hotkeys_should_be_live)

        # No form reload: `rotation` came from the form, and reloading would wipe
        # the tree selection on every keystroke.
        self.editing_original_name = rotation.name
        self._update_title()
        if needs_tree_refresh:
            self._refresh_rotation_tree()
        return True

    def _build_rotation_from_form(self, name: str, old_rotation: Optional[Rotation]) -> Optional[Rotation]:
        """Builds a Rotation from the form, or None (inline error shown) if a
        number field is invalid. The alt_* keys have no UI, so they come from
        `old_rotation`, or pending_alt_keys for an unsaved rotation."""
        if old_rotation is not None:
            alt_hotkey, alt_cancel_key, alt_reset_key, alt_pause_key = (
                old_rotation.alt_hotkey, old_rotation.alt_cancel_key,
                old_rotation.alt_reset_key, old_rotation.alt_pause_key)
        else:
            alt_hotkey, alt_cancel_key, alt_reset_key, alt_pause_key = self.pending_alt_keys
        try:
            pause_duration_ms = int(self.pause_duration_var.get())
            reset_delay_ms = int(self.reset_delay_var.get())
        except ValueError:
            self._show_rotation_form_error("Pause duration and reset delay must be whole numbers.")
            return None
        return Rotation(
            name=name,
            mode=self.mode_var.get(),
            enabled=self.rotation_enabled_var.get(),
            trigger_mode=self.trigger_mode_var.get(),
            hotkey=self.pending_hotkey,
            alt_hotkey=alt_hotkey,
            cancel_key=self.pending_cancel_key,
            alt_cancel_key=alt_cancel_key,
            reset_key=self.pending_reset_key,
            alt_reset_key=alt_reset_key,
            reset_delay_ms=reset_delay_ms,
            pause_key=self.pending_pause_key,
            alt_pause_key=alt_pause_key,
            pause_mode=self.pause_mode_var.get(),
            pause_duration_ms=pause_duration_ms,
            folder=self.folder_var.get().strip(),
            steps=copy.deepcopy(self.editing_steps),
        )

    def _rotation_save_problems(self, rotation: Rotation) -> list:
        """Every reason `rotation` can't be saved: field problems, name or
        filename collisions, or a hotkey that is the panic key."""
        problems = validate_rotation(rotation)
        if rotation.name != self.editing_original_name and rotation.name in self.rotations:
            problems.append(f"A rotation named '{rotation.name}' already exists.")
        else:
            # Distinct names can slugify to one file ("Fire Ball"/"Fire-Ball"), and
            # saving would silently overwrite the other -- so compare real paths.
            new_path = os.path.normcase(os.path.normpath(storage.path_for(rotation.name, rotation.folder)))
            for other_name, other_rotation in self.rotations.items():
                if other_name == self.editing_original_name:
                    continue
                other_path = os.path.normcase(os.path.normpath(
                    storage.path_for(other_name, other_rotation.folder)))
                if other_path == new_path:
                    problems.append(
                        f"'{rotation.name}' would save to the same file as existing rotation '{other_name}' "
                        f"(both simplify to the same filename) -- choose a more distinct name.")
                    break
        if rotation.trigger_mode == "zone":
            return problems  # the trigger hotkeys aren't bound, so can't clash with the panic key
        if rotation.hotkey and rotation.hotkey == self.hotkey_manager.panic_key:
            problems.append(f"'{display_name(rotation.hotkey)}' is reserved as the panic/stop-all key.")
        if rotation.alt_hotkey and rotation.alt_hotkey == self.hotkey_manager.panic_key:
            problems.append(f"'{display_name(rotation.alt_hotkey)}' (alt) is reserved as the panic/stop-all key.")
        return problems

    def _rebind_hotkey_for_save(self, rotation: Rotation) -> bool:
        """Applies rotation.hotkey live. False (inline error shown) if
        HotkeyManager rejects it; a defensive guard, as save problems are
        checked first."""
        try:
            self.hotkey_manager.rebind(self._live_trigger_hotkey(rotation), rotation.name)
            return True
        except ValueError as e:
            self._show_rotation_form_error(str(e))
            return False

    def _write_rotation_to_disk(self, rotation: Rotation, old_rotation: Optional[Rotation]):
        """Saves `rotation`, moving the file if its name or folder changed,
        and syncs self.rotations and the rotation manager."""
        renamed = old_rotation is not None and old_rotation.name != rotation.name
        moved = old_rotation is not None and (renamed or old_rotation.folder != rotation.folder)
        unchanged = old_rotation is not None and not moved and old_rotation.to_dict() == rotation.to_dict()
        # Disk first, bookkeeping after: if the write raises (see the caller),
        # nothing in memory has been changed to match a save that never happened.
        if moved:
            # Writes the new file before removing the old, so a crash leaves a
            # duplicate rather than nothing.
            storage.move_rotation(rotation, old_rotation.name, old_rotation.folder)
        else:
            storage.save_rotation(rotation)
        if renamed:
            # Rename only: for a folder-only move the name is the same, and clearing
            # would undo the rebind just made.
            self._clear_rotation_hotkeys(old_rotation.name)
        if moved:
            self.rotation_manager.unload(old_rotation.name)
            del self.rotations[old_rotation.name]
        if unchanged:
            # Keep the runner's object: reloading would stop a running rotation
            # on every no-op save (e.g. Test Run's).
            return
        self.rotation_manager.load(rotation)
        self.rotations[rotation.name] = rotation

    def _sync_rotation_hotkeys(self, rotation: Rotation, hotkeys_should_be_live: bool):
        """Binds rotation's cancel/reset/pause keys if its hotkeys should be
        live, else releases any left from before."""
        if hotkeys_should_be_live:
            self.hotkey_manager.set_cancel_key(rotation.name, rotation.cancel_key)
            self.hotkey_manager.set_reset_key(rotation.name, rotation.reset_key)
            self.hotkey_manager.set_pause_key(rotation.name, rotation.pause_key)
        else:
            self._clear_rotation_hotkeys(rotation.name)

    def _confirm_leave_unsaveable_rotation(self) -> bool:
        """Call before leaving the on-screen rotation. Flushes pending edits;
        if any still can't be saved, asks whether to discard them. True = go
        ahead."""
        self._flush_pending_autosave()
        problems = [text for text in (
            self.rotation_form_error_var.get().strip(),
            # An invalid step/condition field never applies, so it's lost too.
            self.step_form_error_var.get().strip() and f"Selected step: {self.step_form_error_var.get().strip()}",
            self.gate_form_error_var.get().strip() and f"Condition: {self.gate_form_error_var.get().strip()}",
        ) if text]
        if not problems:
            return True
        problem = "\n".join(problems)
        shown_name = self.name_var.get().strip() or "This rotation"
        return messagebox.askyesno(
            "Discard unsaved changes?",
            f"'{shown_name}' has changes that can't be saved yet:\n\n{problem}\n\n"
            "Discard them and continue?", danger=True)

    def _show_rotation_form_error(self, message: str):
        self.rotation_form_error_var.set(message)
        self.rotation_form_error_label.pack(anchor="w", pady=(4, 0))

    def _clear_rotation_form_error(self):
        self.rotation_form_error_var.set("")
        self.rotation_form_error_label.pack_forget()
