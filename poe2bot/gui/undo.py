import copy

_MAX_UNDO = 100


class UndoMixin:
    """Undo/Redo (Ctrl+Z / Ctrl+Y) for the open rotation's step list.
    Rotation-level fields (name, folder, hotkeys) aren't covered, since
    renaming moves files on disk.

    Snapshot-based: each autosave calls _record_undo_point, which pushes the
    previous snapshot if the step list changed. Typing is debounced into one
    autosave, so a burst of keystrokes undoes as one change. History resets
    when another rotation is loaded. Mixed into App."""

    def _reset_undo_history(self):
        self._undo_stack = []
        self._redo_stack = []
        self._undo_baseline = copy.deepcopy(self.editing_steps)

    def _record_undo_point(self):
        """Called by AutosaveMixin._autosave after the form has been applied
        to editing_steps and before it is saved."""
        baseline = getattr(self, "_undo_baseline", None)
        if baseline is None:
            self._reset_undo_history()
            return
        if self.editing_steps == baseline:
            return
        self._undo_stack.append(baseline)
        del self._undo_stack[:-_MAX_UNDO]
        self._redo_stack.clear()
        self._undo_baseline = copy.deepcopy(self.editing_steps)

    def _on_undo(self, _event=None):
        self._step_history(self._undo_stack, self._redo_stack, "Undid", "Nothing to undo.")
        return "break"

    def _on_redo(self, _event=None):
        self._step_history(self._redo_stack, self._undo_stack, "Redid", "Nothing to redo.")
        return "break"

    def _step_history(self, source, target, verb, empty_message):
        # Lands any pending (debounced) edit first, so it's part of history.
        self._flush_pending_autosave()
        self._record_undo_point()
        if not source:
            self.status_var.set(empty_message)
            return
        target.append(copy.deepcopy(self.editing_steps))
        snapshot = source.pop()
        self._restore_steps_snapshot(snapshot)
        self.status_var.set(f"{verb} the last change to the step list.")

    def _restore_steps_snapshot(self, snapshot):
        """Swaps in `snapshot` as the step list and saves it. The form is
        blanked first so nothing still pointing at the old objects (the
        step form, the condition editor) can write back onto them."""
        with self._autosave_suppressed():
            self.tree.selection_remove(*self.tree.selection())
            self._reset_step_core_fields()
            self.editing_steps = copy.deepcopy(snapshot)
            self._refresh_steps_tree()
        self._undo_baseline = copy.deepcopy(snapshot)
        self._persist_rotation_to_disk()
