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

_AUTOSAVE_DEBOUNCE_MS = 300  # batches a tracked field's rapid-fire edits (typing, an OS
                             # key-repeat) into one _autosave() after the user pauses,
                             # instead of paying for a full deepcopy + validate + atomic
                             # disk write on every single keystroke -- see _schedule_autosave


class AutosaveMixin:
    """Every field/structural change reaches disk with no Save/Update
    buttons anywhere. `_autosave_on_change(var)` wires a Tk variable so any
    change to it (typing, a Radiobutton/Combobox selection, a Checkbutton
    toggle) schedules a debounced `_autosave()` (see `_schedule_autosave`),
    unless the change is happening while `_autosave_suppressed()` is active
    -- used by every place that *programmatically* repopulates a field from
    a Step/Condition/ConditionGroup/Rotation object (switching the selected
    step, loading a different rotation, blanking the form) rather than the
    user actually editing something, so that repopulating never misfires an
    autosave onto whatever was selected a moment ago. A structural change
    (Add/Remove/Move/drag/paste/recalibrate) calls `_autosave()` directly
    instead, bypassing the debounce -- each of those is already one
    discrete user action, not a rapid-fire stream of them, so it should
    still reach disk immediately like it always has. Mixed into App (see
    poe2bot/gui/app.py) -- freely calls into StepEditorMixin/
    ConditionsMixin/ConditionGroupsMixin/RotationListMixin/HotkeysMixin
    methods, the same cross-mixin pattern every other mixin here already
    uses."""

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
        """Reschedules (cancelling whatever was already pending) a single
        _autosave() call _AUTOSAVE_DEBOUNCE_MS from now -- typing several
        characters in a row keeps pushing this back so only the last one in
        a burst actually runs, exactly like RotationListMixin's own filter
        debounce (_on_rotation_filter_key_release)."""
        if self._autosave_after_id is not None:
            self.after_cancel(self._autosave_after_id)
        self._autosave_after_id = self.after(_AUTOSAVE_DEBOUNCE_MS, self._run_scheduled_autosave)

    def _run_scheduled_autosave(self):
        self._autosave_after_id = None
        self._autosave()

    def _discard_pending_autosave(self):
        """Drops a pending debounced save without running it -- for a caller
        about to invalidate whatever it would have written, where actually
        running it would just resurrect stale data (e.g.
        RotationListMixin._delete_rotation, right before trashing the very
        rotation a pending save still targets -- running it there would
        silently recreate the file trash_rotation just moved aside).
        Contrast _flush_pending_autosave, which runs it instead. A no-op if
        nothing is currently scheduled."""
        if self._autosave_after_id is not None:
            self.after_cancel(self._autosave_after_id)
            self._autosave_after_id = None

    def _flush_pending_autosave(self):
        """Runs a pending debounced save right now instead of waiting out
        the rest of _AUTOSAVE_DEBOUNCE_MS -- called right before switching
        which rotation is loaded into the form (_load_rotation_into_form)
        or closing the app (App._on_close), so a keystroke made just before
        either is never silently lost to a debounce window that never gets
        to fire. A no-op if nothing is currently scheduled."""
        if self._autosave_after_id is not None:
            self._discard_pending_autosave()
            self._autosave()

    def _autosave(self) -> bool:
        """The single entry point a tracked field's debounced trace
        eventually reaches (see _run_scheduled_autosave/_flush_pending_autosave),
        and every structural mutation (Add/Remove/Move/drag/paste/recalibrate)
        calls directly. Drops any still-pending debounced call first -- a
        structural mutation calling this directly makes one redundant, and
        _run_scheduled_autosave/_flush_pending_autosave have already cleared
        it themselves before ever reaching here -- so this is always safe to
        call from anywhere without leaving a stale extra save scheduled.
        Always attempts both "apply the form onto whatever's selected"
        steps -- at most one is ever relevant to whatever's currently
        selected in the tree, the other no-ops via its own guard clauses --
        then persists the whole rotation. An apply that fails (e.g. a
        currently-non-numeric Delay field, mid-edit) leaves editing_steps
        holding the last *valid* state of that object -- exactly what still
        gets persisted below, so the invalid text stays visible in its own
        widget with an inline error, but nothing invalid ever reaches disk.
        Returns whether the save actually succeeded -- most callers ignore
        it, but a few (e.g. App._on_test_run_clicked) need to know before
        acting on the just-saved rotation. False too if a step/condition
        field didn't apply (its inline error says why)."""
        self._discard_pending_autosave()
        step_ok = self._apply_pending_step_edits()
        gate_ok = self._apply_pending_gate_edits()
        return self._persist_rotation_to_disk() and step_ok and gate_ok

    def _persist_rotation_to_disk(self) -> bool:
        """Validates the rotation currently on screen and writes it to disk
        if valid -- the non-interactive core of what used to be the "Save
        Rotation" button (App._save_rotation). Any problem (invalid
        fields, a name collision, the trigger hotkey being the panic key)
        is shown inline via rotation_form_error_label instead of a blocking
        dialog, since this runs after nearly every keystroke (debounced --
        see _schedule_autosave -- but still far too often for a popup).
        The one genuinely
        interactive decision that used to live here (this hotkey is already
        bound elsewhere -- share it?) has moved to
        HotkeysMixin._confirm_hotkey_share_if_needed, resolved once at the
        moment a hotkey is actually bound, not re-asked here on every
        unrelated field change."""
        name = self.name_var.get().strip()
        # Looked up early (not just later for the rename/move check) so the
        # alt_* fields the form has no editing UI for -- only ever touched by
        # the Active Device toggle -- get preserved by _build_rotation_from_form
        # rather than silently reset to None.
        old_rotation = self.rotations.get(self.editing_original_name) if self.editing_original_name else None
        rotation = self._build_rotation_from_form(name, old_rotation)
        if rotation is None:
            return False

        problems = self._rotation_save_problems(rotation)
        if problems:
            self._show_rotation_form_error(" ".join(problems))
            return False

        hotkeys_should_be_live = self._rotation_hotkeys_should_be_live(rotation)
        # Rebind hotkey first (release whatever this rotation held before, bind the new
        # choice) -- before any destructive rename/move step, so a conflict here (shouldn't
        # happen -- sharing was already confirmed at bind time, see
        # HotkeysMixin._confirm_hotkey_share_if_needed -- but kept as a defensive guard)
        # can't leave the old file deleted with nothing saved in its place. Skipped
        # entirely when this rotation isn't currently supposed to have live hotkeys
        # (out of the Active Folder's scope, or disabled) -- it has nothing live to
        # conflict with.
        if hotkeys_should_be_live and not self._rebind_hotkey_for_save(rotation):
            return False
        self._clear_rotation_form_error()

        # Whether the rotation LIST's own row for this rotation needs touching at all --
        # its text (name), which folder node it sits under, its enabled-grayout tag, or
        # the "(shared ...)" hotkey-badge suffix (which a hotkey change can also affect on
        # some OTHER row, e.g. the rotation this one just started/stopped sharing a key
        # with, so that case needs the full rebuild too, not just this row). Everything
        # else about a rotation (its steps, conditions, timing fields, ...) has no
        # representation in this tree at all, so the overwhelming majority of keystrokes
        # -- editing a step/condition field -- can skip rebuilding it entirely instead of
        # a full delete-and-reinsert-every-row rebuild on every single one.
        needs_tree_refresh = (
            old_rotation is None
            or old_rotation.name != rotation.name
            or old_rotation.folder != rotation.folder
            or old_rotation.enabled != rotation.enabled
            or old_rotation.hotkey != rotation.hotkey)

        try:
            self._write_rotation_to_disk(rotation, old_rotation)
        except OSError as e:
            # Disk full, file locked by antivirus/sync, permissions... Escaping
            # here would surface nowhere under a windowed build -- show it
            # inline instead, and put back the live trigger binding the rebind
            # above already changed, so hotkeys match what's still on disk.
            log.exception(f"saving rotation '{rotation.name}' failed")
            if hotkeys_should_be_live:
                if old_rotation is not None and old_rotation.name != rotation.name:
                    self.hotkey_manager.unbind(rotation.name)
                if old_rotation is not None:
                    self.hotkey_manager.rebind(old_rotation.hotkey, old_rotation.name)
            self._show_rotation_form_error(f"Could not save to disk: {e}")
            return False
        self._sync_rotation_hotkeys(rotation, hotkeys_should_be_live)

        # No _load_rotation_into_form(rotation) here -- rotation was just built FROM
        # the live form/editing_steps, so there's nothing to reload; doing so would
        # also wipe the current tree selection and any mid-edit state on every single
        # keystroke (this runs that often now). Just keep the bookkeeping current.
        self.editing_original_name = rotation.name
        self._update_title()
        if needs_tree_refresh:
            self._refresh_rotation_tree()
        return True

    def _build_rotation_from_form(self, name: str, old_rotation: Optional[Rotation]) -> Optional[Rotation]:
        """Builds a Rotation from the form's current contents, or None
        (having already shown the inline error) if the numeric fields
        aren't valid whole numbers. `old_rotation`'s alt_* fields are
        preserved -- they have no editing UI of their own, only ever
        touched by the Active Device toggle, and would otherwise be
        silently reset to None by this fresh Rotation(...) call. With no
        saved rotation yet (new/copied/imported), they come from
        self.pending_alt_keys instead."""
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
        """Every reason `rotation` can't be saved as-is: validate_rotation()'s
        own field-level problems, a name collision with another in-memory
        rotation, a filename collision after sanitizing, and either hotkey
        being the reserved panic key."""
        problems = validate_rotation(rotation)
        if rotation.name != self.editing_original_name and rotation.name in self.rotations:
            problems.append(f"A rotation named '{rotation.name}' already exists.")
        else:
            # Two different display names can still sanitize to the same filename
            # (storage._slugify folds case/punctuation, e.g. "Fire Ball" and
            # "Fire-Ball" both become fire_ball.json) -- saving would silently
            # overwrite whichever rotation got there first, with no warning, so
            # this is checked by comparing actual on-disk paths, not just names.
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
        if rotation.hotkey and rotation.hotkey == self.hotkey_manager.panic_key:
            problems.append(f"'{display_name(rotation.hotkey)}' is reserved as the panic/stop-all key.")
        if rotation.alt_hotkey and rotation.alt_hotkey == self.hotkey_manager.panic_key:
            problems.append(f"'{display_name(rotation.alt_hotkey)}' (alt) is reserved as the panic/stop-all key.")
        return problems

    def _rebind_hotkey_for_save(self, rotation: Rotation) -> bool:
        """Applies rotation.hotkey to the live HotkeyManager. True on
        success; False (having already shown the inline error) if the
        hotkey turned out to be the reserved panic key -- shouldn't happen,
        since sharing was already confirmed at bind time (see
        HotkeysMixin._confirm_hotkey_share_if_needed), but kept as a
        defensive guard."""
        try:
            self.hotkey_manager.rebind(rotation.hotkey, rotation.name)
            return True
        except ValueError as e:
            self._show_rotation_form_error(str(e))
            return False

    def _write_rotation_to_disk(self, rotation: Rotation, old_rotation: Optional[Rotation]):
        """Saves `rotation` to disk, handling the rename/move case -- a
        rotation's file path depends on both its name and its folder, so
        either changing means the old file needs to go, not just a plain
        rename -- and keeps self.rotations/self.rotation_manager in sync
        either way."""
        renamed = old_rotation is not None and old_rotation.name != rotation.name
        moved = old_rotation is not None and (renamed or old_rotation.folder != rotation.folder)
        unchanged = old_rotation is not None and not moved and old_rotation.to_dict() == rotation.to_dict()
        # Disk first, bookkeeping after: if the write raises (see the caller),
        # nothing in memory has been changed to match a save that never happened.
        if moved:
            # move_rotation writes the new file before removing the old one, so a
            # crash in between leaves a recoverable stray duplicate rather than
            # losing the rotation outright.
            storage.move_rotation(rotation, old_rotation.name, old_rotation.folder)
        else:
            storage.save_rotation(rotation)
        if renamed:
            # Only a genuine rename needs the OLD name's live bindings released -- a
            # folder-only move keeps the same name, and the (possibly skipped) rebind
            # in _rebind_hotkey_for_save already replaced whatever was live under it;
            # clearing here too in that case would immediately undo it, since
            # old_rotation.name == rotation.name then.
            self._clear_rotation_hotkeys(old_rotation.name)
        if moved:
            self.rotation_manager.unload(old_rotation.name)
            del self.rotations[old_rotation.name]
        if unchanged:
            # Nothing the runner uses changed: keep old_rotation (the object
            # the runner holds) rather than reloading, which would stop a
            # running rotation on every unrelated save (e.g. Test Run's).
            return
        self.rotation_manager.load(rotation)
        self.rotations[rotation.name] = rotation

    def _sync_rotation_hotkeys(self, rotation: Rotation, hotkeys_should_be_live: bool):
        """Applies rotation's cancel/reset/pause keys live if it's currently
        supposed to have them (in the Active Folder's scope AND enabled), or
        releases them if it just stopped being so (covers the case where it
        had live bindings from before this edit -- e.g. it used to be
        in-scope, or was just disabled)."""
        if hotkeys_should_be_live:
            self.hotkey_manager.set_cancel_key(rotation.name, rotation.cancel_key)
            self.hotkey_manager.set_reset_key(rotation.name, rotation.reset_key)
            self.hotkey_manager.set_pause_key(rotation.name, rotation.pause_key)
        else:
            self._clear_rotation_hotkeys(rotation.name)

    def _confirm_leave_unsaveable_rotation(self) -> bool:
        """Call before navigating away from the rotation on screen (switching
        rotations, New Rotation, Copy, closing the app). Flushes any pending
        edit; if the rotation then still can't be saved -- the inline error is
        up, so nothing since it appeared has reached disk -- asks whether to
        discard those edits. Without this, leaving silently threw them away.
        True = go ahead."""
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
