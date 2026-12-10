import copy
import os

import tkinter as tk
from tkinter import filedialog

from poe2bot import storage
from poe2bot.hotkeys import display_name
from poe2bot.models import Rotation, folder_path_problem, folder_in_scope
from poe2bot.gui import dialogs as messagebox
from poe2bot.gui import theme
from poe2bot.gui.constants import STATUS_LABELS


class RotationListMixin:
    """The left-hand rotation list/folder tree, and loading/creating/copying/
    deleting a rotation into the step-editing form. Mixed into App (see
    poe2bot/gui/app.py) -- methods here freely reference self.xxx attributes
    defined in App.__init__ or other mixins (e.g. self.rotation_tree,
    self.rotations, self._refresh_steps_tree from StepEditorMixin), which is
    the whole point of splitting a big class across files this way."""

    def _on_rotation_filter_key_release(self, _event):
        """Debounces the filter Entry's own <KeyRelease> -- typing several
        characters quickly reschedules the same pending _refresh_rotation_tree()
        call rather than running a fresh full tree rebuild after every single
        one, since that's what actually costs something here, not the cheap
        string comparison the filter itself does."""
        if self._rotation_filter_after_id is not None:
            self.after_cancel(self._rotation_filter_after_id)
        self._rotation_filter_after_id = self.after(150, self._on_rotation_filter_settled)

    def _on_rotation_filter_settled(self):
        self._rotation_filter_after_id = None
        self._refresh_rotation_tree()

    def _refresh_rotation_tree(self):
        selected = self.editing_original_name
        previously_open = {
            path for path, item_id in self._folder_nodes.items()
            if self.rotation_tree.exists(item_id) and self.rotation_tree.item(item_id, "open")
        }
        self.rotation_tree.delete(*self.rotation_tree.get_children())
        self._folder_nodes = {}

        filter_text = self.rotation_filter_var.get().strip().lower()
        matching_names = {name for name in self.rotations if not filter_text or filter_text in name.lower()}

        def ensure_folder_node(folder_path: str) -> str:
            """Return the tree item id for folder_path (the root tree item id,
            "", for an ungrouped rotation), creating it -- and any missing
            parent folders -- on first use."""
            if not folder_path:
                return ""
            if folder_path in self._folder_nodes:
                return self._folder_nodes[folder_path]
            parent_path, _, label = folder_path.rpartition("/")
            parent_id = ensure_folder_node(parent_path)
            # While filtering, force every visible folder open (it must contain
            # a match, or it wouldn't be inserted below) rather than respecting
            # its remembered state, so a match is never hidden behind a
            # collapsed folder.
            is_open = folder_path in previously_open or bool(filter_text)
            item_id = self.rotation_tree.insert(
                parent_id, tk.END, iid=f"folder:{folder_path}", text=label, open=is_open)
            self._folder_nodes[folder_path] = item_id
            return item_id

        # Folders first, then ungrouped rotations, each group alphabetical -- avoids
        # ungrouped rotations (folder == "") sorting before every folder name.
        for name in sorted(self.rotations, key=lambda n: (
                self.rotations[n].folder == "", self.rotations[n].folder.lower(), n.lower())):
            if name not in matching_names:
                continue
            rotation = self.rotations[name]
            parent_id = ensure_folder_node(rotation.folder)
            shared_suffix = ""
            if rotation.hotkey and len(self.hotkey_manager.bound_to(rotation.hotkey)) > 1:
                shared_suffix = f" (shared {display_name(rotation.hotkey)})"
            status = self.rotation_manager.status(name)
            status_text = STATUS_LABELS.get(status, "").strip(" ()").capitalize()
            tags = (status, "rotation_disabled") if not rotation.enabled else (status,)
            self.rotation_tree.insert(
                parent_id, tk.END, iid=f"rotation:{name}", text=f"{name}{shared_suffix}",
                values=(status_text,), tags=tags)

        # Folders with no rotations in them yet (e.g. just created via New
        # Folder) aren't reachable through the loop above -- it only ever
        # visits a folder by way of a rotation inside it. Skipped while
        # filtering: an empty folder can never contain a name match, so it
        # would only ever clutter a filtered view, never usefully appear in one.
        if not filter_text:
            for folder_path in sorted(storage.list_all_folders()):
                ensure_folder_node(folder_path)

        # Keeps the Active Folder combobox's options current with whatever folders
        # actually exist -- called after every rotation-set mutation (add/delete/
        # move/rename/copy), so this is the one place that needs to stay in sync.
        self.active_folder_combo["values"] = ("(All Folders)",) + tuple(self._known_folder_prefixes())

        if selected:
            item_id = f"rotation:{selected}"
            if self.rotation_tree.exists(item_id):
                self.rotation_tree.see(item_id)
                self.rotation_tree.selection_set(item_id)

    def _update_rotation_row_status(self, name: str):
        """Patches one rotation's row status text/tag in place instead of a
        full _refresh_rotation_tree() rebuild -- used by App._poll_status_queue,
        which runs every 200ms and would otherwise rebuild the ENTIRE tree on
        every single status transition (start/stop/pause/...) of every
        running rotation, not just the one that actually changed. A no-op if
        the row isn't currently in the tree at all (e.g. filtered out by the
        Filter field) -- it'll show the right status the next time it's
        rebuilt and becomes visible again, same as any other filtered-out
        row already misses live updates until then."""
        iid = f"rotation:{name}"
        if not self.rotation_tree.exists(iid):
            return
        rotation = self.rotations.get(name)
        if rotation is None:
            return
        status = self.rotation_manager.status(name)
        status_text = STATUS_LABELS.get(status, "").strip(" ()").capitalize()
        tags = (status, "rotation_disabled") if not rotation.enabled else (status,)
        self.rotation_tree.item(iid, values=(status_text,), tags=tags)

    def _selected_rotation_name(self):
        """Name of the single currently-selected rotation, or None if nothing,
        a folder, or more than one item is selected."""
        selection = self.rotation_tree.selection()
        if len(selection) != 1 or not selection[0].startswith("rotation:"):
            return None
        return selection[0][len("rotation:"):]

    def _selected_rotation_names(self) -> list:
        """Names of every currently-selected rotation (folders in the
        selection are ignored), for actions that support multi-select."""
        return [item_id[len("rotation:"):] for item_id in self.rotation_tree.selection()
                if item_id.startswith("rotation:")]

    def _selected_folder_path(self):
        """The folder path of the single currently-selected folder node, or
        None if nothing, a rotation, or more than one item is selected --
        used by _new_rotation to auto-fill Folder from whatever folder the
        user was browsing when they clicked New Rotation."""
        selection = self.rotation_tree.selection()
        if len(selection) != 1 or not selection[0].startswith("folder:"):
            return None
        return selection[0][len("folder:"):]

    def _on_select_rotation(self, _event):
        name = self._selected_rotation_name()
        # The `!= self.editing_original_name` guard also matters for autosave:
        # AutosaveMixin._persist_rotation_to_disk re-selects the current rotation
        # at the end of every _refresh_rotation_tree() call it makes (which runs
        # on every keystroke), and selection_set() re-fires <<TreeviewSelect>> --
        # without this guard, that would reload the whole form (wiping the
        # current tree selection/mid-edit state) on every single keystroke.
        if name is not None and name in self.rotations and name != self.editing_original_name:
            if not self._confirm_leave_unsaveable_rotation():
                # Put the selection back on what the form still shows (a no-op
                # reload when it re-fires, thanks to the guard above).
                with self._autosave_suppressed():
                    current = f"rotation:{self.editing_original_name}"
                    if self.editing_original_name and self.rotation_tree.exists(current):
                        self.rotation_tree.selection_set(current)
                    else:
                        self.rotation_tree.selection_remove(*self.rotation_tree.selection())
                return
            self._load_rotation_into_form(self.rotations[name])

    def _on_rotation_tree_right_click(self, event):
        item_id = self.rotation_tree.identify_row(event.y)
        # One reused menu, emptied each time -- a fresh tk.Menu per right-click
        # was never destroyed, so they piled up over a session.
        menu = getattr(self, "_rotation_context_menu", None)
        if menu is None:
            menu = self._rotation_context_menu = tk.Menu(self, tearoff=0, **theme.menu_colors())
        menu.delete(0, "end")
        item_specific = True
        if item_id.startswith("folder:"):
            self.rotation_tree.selection_set(item_id)
            folder_path = item_id[len("folder:"):]
            menu.add_command(label="Rename Folder...", command=lambda: self._rename_folder(folder_path))
        elif item_id.startswith("rotation:"):
            if item_id not in self.rotation_tree.selection():
                self.rotation_tree.selection_set(item_id)
            menu.add_command(label="Move to Folder...", command=self._move_selected_to_folder)
        else:
            item_specific = False  # empty space -- still worth a menu, for Restore Last Deleted below
        if item_specific:
            menu.add_separator()
        # Always present (though disabled with nothing to restore), not just on a
        # rotation/folder row -- it's a global recovery action, not scoped to
        # whatever happens to be under the cursor.
        menu.add_command(
            label="Restore Last Deleted...", command=self._on_restore_last_deleted_clicked,
            state=("normal" if storage.peek_trashed_rotation() is not None else "disabled"))
        menu.tk_popup(event.x_root, event.y_root)

    def _folder_move_collisions(self, planned_folders: dict) -> list:
        """planned_folders: rotation name -> new folder, for a batch of
        rotations about to move/rename. Returns a list of (name_a, name_b)
        pairs that would resolve to the same on-disk file once these changes
        are applied -- checked against every currently-known rotation
        (substituting in each mover's *new* folder), so this catches both
        "two rotations being moved together collide with each other" and
        "a moved rotation collides with one that's staying put" -- the same
        kind of check AutosaveMixin._persist_rotation_to_disk already does for
        a single save."""
        paths = {}
        collisions = []
        for name, rotation in self.rotations.items():
            folder = planned_folders.get(name, rotation.folder)
            path = os.path.normcase(os.path.normpath(storage.path_for(name, folder)))
            if path in paths:
                collisions.append((paths[path], name))
            else:
                paths[path] = name
        return collisions

    def _rename_folder(self, folder_path: str):
        """Renames/moves folder_path to a new path, taking every rotation in it
        (and any nested subfolders) along -- a bulk operation, unlike editing a
        single rotation's Folder field one at a time."""
        new_path = messagebox.askstring(
            "Rename Folder", "New folder path:", initialvalue=folder_path, parent=self)
        if new_path is None:
            return
        new_path = new_path.strip().strip("/")
        problem = folder_path_problem(new_path)
        if problem:
            messagebox.showerror("Invalid folder", problem)
            return
        if not new_path or new_path == folder_path:
            return
        affected = [r for r in self.rotations.values()
                    if r.folder == folder_path or r.folder.startswith(folder_path + "/")]
        planned = {r.name: new_path + r.folder[len(folder_path):] for r in affected}
        collisions = self._folder_move_collisions(planned)
        if collisions:
            a, b = collisions[0]
            messagebox.showerror(
                "Cannot rename folder",
                f"'{a}' and '{b}' would both save to the same file after this rename "
                "-- rename or move one of them out of the way first.")
            return
        # Captured before any mutation: if the renamed folder IS (or contains) the
        # Active Folder, that scope needs to follow the rename too, but each
        # rotation's "was it in scope before" must still be judged against this
        # pre-rename value, not the already-updated one.
        old_active_folder = self.active_folder
        if old_active_folder is not None and (
                old_active_folder == folder_path or old_active_folder.startswith(folder_path + "/")):
            self.active_folder = new_path + old_active_folder[len(folder_path):]
            self.active_folder_var.set(self.active_folder or "(All Folders)")
        moved = []
        for rotation in affected:
            old_folder = rotation.folder
            was_active = folder_in_scope(old_folder, old_active_folder) and rotation.enabled
            new_folder = planned[rotation.name]
            rotation.folder = new_folder
            try:
                storage.move_rotation(rotation, rotation.name, old_folder)
            except OSError as e:
                rotation.folder = old_folder
                self._abort_folder_rename(moved, old_active_folder)
                messagebox.showerror(
                    "Rename Folder failed",
                    f"Could not move '{rotation.name}': {e}\n\n"
                    + (f"{len(moved)} rotation(s) already moved to '{new_path}' stay there; "
                       "the rest are still in the old folder." if moved else "Nothing was moved."))
                self._refresh_rotation_tree()
                return
            moved.append(rotation)
            if rotation.name == self.editing_original_name:
                self.folder_var.set(new_folder)
            self._reconcile_hotkey_scope(rotation, was_active)
        # Whatever's left under the old path holds no rotations (an empty
        # folder made with New Folder, or empty subfolders) -- move that too,
        # or the rename is a no-op for an empty folder and leaves the old
        # path showing in the tree.
        storage.move_folder_remainder(folder_path, new_path)
        self._persist_app_state()
        self._refresh_rotation_tree()

    def _abort_folder_rename(self, moved: list, old_active_folder):
        """A partly-failed _rename_folder: puts the Active Folder back (its
        rename only made sense if everything moved), re-reconciling the
        rotations that did move, whose hotkeys were judged against the new
        scope."""
        if self.active_folder == old_active_folder:
            return
        renamed_active = self.active_folder
        self.active_folder = old_active_folder
        self.active_folder_var.set(self.active_folder or "(All Folders)")
        for rotation in moved:
            self._reconcile_hotkey_scope(
                rotation, folder_in_scope(rotation.folder, renamed_active) and rotation.enabled)

    def _move_selected_to_folder(self):
        """Moves every currently-selected rotation to one destination folder in
        a single action, instead of opening each one to edit its Folder field."""
        names = self._selected_rotation_names()
        if not names:
            messagebox.showinfo("No rotations selected", "Select one or more rotations in the list first.")
            return
        current_folder = self.rotations[names[0]].folder
        new_path = messagebox.askstring(
            "Move to Folder", "Destination folder (blank = ungrouped):",
            initialvalue=current_folder, parent=self)
        if new_path is None:
            return
        new_path = new_path.strip().strip("/")
        problem = folder_path_problem(new_path)
        if problem:
            messagebox.showerror("Invalid folder", problem)
            return
        planned = {name: new_path for name in names}
        collisions = self._folder_move_collisions(planned)
        if collisions:
            a, b = collisions[0]
            messagebox.showerror(
                "Cannot move",
                f"'{a}' and '{b}' would both save to the same file in the destination folder "
                "-- rename one of them or choose a different destination.")
            return
        for name in names:
            rotation = self.rotations[name]
            if rotation.folder == new_path:
                continue
            old_folder = rotation.folder
            was_active = self._folder_in_scope(old_folder) and rotation.enabled
            rotation.folder = new_path
            try:
                storage.move_rotation(rotation, name, old_folder)
            except OSError as e:
                rotation.folder = old_folder
                messagebox.showerror(
                    "Move failed", f"Could not move '{name}': {e}\n\nRotations after it were not moved.")
                break
            if name == self.editing_original_name:
                self.folder_var.set(new_path)
            self._reconcile_hotkey_scope(rotation, was_active)
        self._refresh_rotation_tree()

    def _load_rotation_into_form(self, rotation: Rotation):
        # Flushed before anything else below overwrites editing_original_name/
        # editing_steps/etc -- a keystroke made just before switching rotations
        # would otherwise sit in AutosaveMixin's debounce window and never get
        # saved at all once this call repoints the form at `rotation` instead.
        self._flush_pending_autosave()
        # Wrapped in _autosave_suppressed() -- every .set() below is code
        # populating the form from `rotation`, not the user editing it, and
        # must never misfire an autosave onto whatever rotation was open a
        # moment ago (see AutosaveMixin, poe2bot/gui/autosave.py).
        with self._autosave_suppressed():
            self.editing_original_name = rotation.name
            self.pending_hotkey = rotation.hotkey
            self.pending_cancel_key = rotation.cancel_key
            self.pending_reset_key = rotation.reset_key
            self.pending_pause_key = rotation.pause_key
            self.pending_alt_keys = (rotation.alt_hotkey, rotation.alt_cancel_key,
                                     rotation.alt_reset_key, rotation.alt_pause_key)
            self.editing_steps = copy.deepcopy(rotation.steps)
            self.name_var.set(rotation.name)
            self.folder_var.set(rotation.folder)
            self.mode_var.set(rotation.mode)
            self.rotation_enabled_var.set(rotation.enabled)
            self.hotkey_label_var.set(display_name(rotation.hotkey))
            self.cancel_key_label_var.set(display_name(rotation.cancel_key))
            self.reset_key_label_var.set(display_name(rotation.reset_key))
            self.reset_delay_var.set(str(rotation.reset_delay_ms))
            self.pause_key_label_var.set(display_name(rotation.pause_key))
            self.pause_mode_var.set(rotation.pause_mode)
            self.pause_duration_var.set(str(rotation.pause_duration_ms))
            # The steps tree still holds the PREVIOUS rotation's rows (and
            # selection) until _refresh_steps_tree below -- clear the selection
            # first, or _reset_step_core_fields' Disable/Enable Step refresh
            # resolves an old row's index against the new editing_steps
            # (IndexError when the new rotation has fewer steps, a wrong step
            # otherwise).
            self.tree.selection_remove(*self.tree.selection())
            self._reset_step_core_fields()
            self._refresh_steps_tree()
            # Any inline error belonged to the rotation being left, not this one.
            self._clear_rotation_form_error()
        self._update_title()
        # The flush above can itself trigger _refresh_rotation_tree() (if the
        # flushed edit changed the PREVIOUS rotation's own name/folder/enabled/
        # hotkey -- see _persist_rotation_to_disk), which reselects whatever
        # rotation that flush just saved -- undoing the tree's own click
        # handling that's what got `rotation` selected in the first place.
        # Reassert the row that's actually loaded now, so the tree's
        # selection always agrees with what the form is showing. No-op for a
        # brand new, never-saved rotation (e.g. New Rotation), which has no
        # row of its own yet.
        item_id = f"rotation:{rotation.name}"
        if self.rotation_tree.exists(item_id) and self.rotation_tree.selection() != (item_id,):
            self.rotation_tree.selection_set(item_id)

    def _new_rotation(self):
        # Delegates field-population to _load_rotation_into_form via a fresh,
        # never-saved Rotation() (its dataclass defaults are exactly this
        # form's blank state), then restores editing_original_name to None --
        # "new/unsaved", not the literal string "New Rotation" -- since that
        # distinction is what autosave/rename/hotkey-sharing logic elsewhere
        # actually keys off (see self.editing_original_name's docstring in
        # App.__init__). Safe to fix up afterward: nothing between
        # _load_rotation_into_form returning and the reassignment below runs
        # any Tk callback that could observe the transient wrong value.
        # folder defaults to whatever folder was selected in the tree (if
        # any), so starting a new rotation from inside a folder doesn't
        # require re-typing/re-picking that same folder by hand.
        folder = self._selected_folder_path() or ""
        self._load_rotation_into_form(Rotation(name="New Rotation", folder=folder))
        self.editing_original_name = None
        with self._autosave_suppressed():
            self.rotation_tree.selection_remove(*self.rotation_tree.selection())

    def _new_folder(self):
        """Creates an on-disk (but still rotation-less) folder and shows it in
        the tree, so it's there to pick from (or auto-fill from -- see
        _new_rotation) before anything has actually been saved into it yet."""
        initial = self._selected_folder_path() or ""
        new_path = messagebox.askstring(
            "New Folder", "Folder path:", initialvalue=initial, parent=self)
        if new_path is None:
            return
        new_path = new_path.strip().strip("/")
        if not new_path:
            return
        problem = folder_path_problem(new_path)
        if problem:
            messagebox.showerror("Invalid folder", problem)
            return
        storage.create_folder(new_path)
        self._refresh_rotation_tree()
        item_id = f"folder:{new_path}"
        if self.rotation_tree.exists(item_id):
            self.rotation_tree.see(item_id)
            self.rotation_tree.selection_set(item_id)

    def _on_new_rotation_clicked(self):
        if self._confirm_leave_unsaveable_rotation():
            self._new_rotation()

    def _copy_rotation(self):
        if self._selected_rotation_name() is None:
            messagebox.showinfo("No rotation selected", "Select a rotation in the list first.")
            return
        if not self._confirm_leave_unsaveable_rotation():
            return
        # Read only now: the flush above may have renamed the selected rotation.
        name = self._selected_rotation_name()
        if name not in self.rotations:
            return
        original = self.rotations[name]
        duplicate = Rotation(
            name=self._unique_rotation_name(f"{original.name} (copy)"),
            mode=original.mode,
            enabled=original.enabled,  # a copy of a disabled rotation must not go live on its own
            hotkey=None,  # can't share the original's hotkey -- bind a new one before saving
            alt_hotkey=None,  # same reasoning as hotkey=None above
            cancel_key=original.cancel_key,  # cancel/reset/pause keys CAN be shared, so these carry over as-is
            alt_cancel_key=original.alt_cancel_key,
            reset_key=original.reset_key,
            alt_reset_key=original.alt_reset_key,
            reset_delay_ms=original.reset_delay_ms,
            pause_key=original.pause_key,
            alt_pause_key=original.alt_pause_key,
            pause_mode=original.pause_mode,
            pause_duration_ms=original.pause_duration_ms,
            folder=original.folder,
            steps=copy.deepcopy(original.steps),
        )
        self._load_rotation_into_form(duplicate)
        self.rotation_tree.selection_remove(*self.rotation_tree.selection())
        # A duplicate should exist on disk immediately, same as everything else --
        # not stay phantom until some later field edit happens to trigger a save.
        self._autosave()

    def _unique_rotation_name(self, base_name: str) -> str:
        if base_name not in self.rotations:
            return base_name
        n = 2
        while f"{base_name} {n}" in self.rotations:
            n += 1
        return f"{base_name} {n}"

    def _delete_rotation(self):
        name = self._selected_rotation_name()
        if name is None:
            return
        if not messagebox.askyesno(
                "Delete rotation",
                f"Delete '{name}'? Right-click > Restore Last Deleted can bring it back, but only until "
                "you delete something else.", danger=True):
            return
        # Discarded, not flushed -- name is about to be popped/trashed below, and
        # _new_rotation()'s own _load_rotation_into_form call further down would
        # otherwise flush a pending debounced edit straight back onto disk under
        # this same (just-deleted) name, silently undoing the delete.
        self._discard_pending_autosave()
        rotation = self.rotations[name]
        try:
            # Trashed in keyboard orientation, recorded so restore can match the live device.
            storage.trash_rotation(name, rotation.folder,
                                   rotation_data=self._keyboard_oriented_copy(rotation).to_dict(),
                                   keys_oriented="keyboard")
        except OSError as e:
            messagebox.showerror("Delete failed", f"Could not delete '{name}': {e}")
            return
        self.rotations.pop(name)
        self._clear_rotation_hotkeys(name)
        self.rotation_manager.unload(name)
        self._refresh_rotation_tree()
        self._new_rotation()
        self._sweep_templates()

    def _on_restore_last_deleted_clicked(self):
        pending = storage.peek_trashed_rotation()
        if pending is None:
            return  # the menu item is disabled in this state -- shouldn't be reachable
        # Rotations are keyed by name everywhere (self.rotations, the runner,
        # hotkey bindings), so a same-named rotation in ANY folder blocks the
        # restore -- it would otherwise be silently replaced in memory while its
        # hotkeys stayed bound. And a different name that maps to the same file
        # ("Fire Ball" vs "Fire-Ball") would have its file overwritten on disk.
        if pending.name in self.rotations:
            existing = self.rotations[pending.name]
            messagebox.showerror(
                "Cannot restore",
                f"A rotation named '{pending.name}' already exists in "
                f"'{existing.folder or '(ungrouped)'}' -- rename it first.")
            return
        pending_path = os.path.normcase(os.path.normpath(storage.path_for(pending.name, pending.folder)))
        for other in self.rotations.values():
            if os.path.normcase(os.path.normpath(storage.path_for(other.name, other.folder))) == pending_path:
                messagebox.showerror(
                    "Cannot restore",
                    f"'{pending.name}' would save to the same file as '{other.name}' in "
                    f"'{other.folder or '(ungrouped)'}' -- rename or move that one first.")
                return
        # A trash file without the orientation marker predates it: it holds the
        # keys as they were live then, most likely the current device -- no swap.
        oriented = storage.trashed_rotation_keys_oriented()
        needs_swap = oriented is not None and oriented != self.active_device
        try:
            restored = storage.restore_last_trashed(
                prepare=self._swap_device_keys if needs_swap else None)
        except OSError as e:
            messagebox.showerror("Restore failed", f"Could not restore '{pending.name}': {e}")
            return
        if restored is None:
            return
        self.rotations[restored.name] = restored
        self.rotation_manager.load(restored)
        if self._rotation_hotkeys_should_be_live(restored):
            self._bind_rotation_hotkeys(restored)
        self._refresh_rotation_tree()
        messagebox.showinfo("Restored", f"'{restored.name}' restored to '{restored.folder or '(ungrouped)'}'.")

    def _keyboard_oriented_copy(self, rotation: Rotation) -> Rotation:
        """A deep copy of `rotation` with its Keyboard keys in hotkey/key and
        Controller keys in alt_* -- the orientation the trash slot and export
        bundles are written in (recorded as storage.KEYS_ORIENTED_KEY), so
        restore/import can swap to whichever device is active then."""
        oriented = copy.deepcopy(rotation)
        if self.active_device != "keyboard":
            self._swap_device_keys(oriented)
        return oriented

    def _on_export_rotation_clicked(self):
        """Bundles the selected rotation's JSON plus every image-match
        template it references into one zip file the user picks a
        destination for -- see storage.export_rotation_bundle. Native
        (unthemed) file-save dialog: platform file pickers are expected to
        look like the OS, not the app."""
        # Export what's on screen, not what was last saved; read the name
        # after, since the flush may rename it.
        self._flush_pending_autosave()
        name = self._selected_rotation_name()
        if name is None or name not in self.rotations:
            messagebox.showinfo("No rotation selected", "Select a rotation in the list first.")
            return
        dest_path = filedialog.asksaveasfilename(
            parent=self, title="Export Rotation", initialfile=f"{name}.zip",
            defaultextension=".zip", filetypes=[("Rotation bundle", "*.zip")])
        if not dest_path:
            return
        try:
            storage.export_rotation_bundle(self._keyboard_oriented_copy(self.rotations[name]), dest_path,
                                           keys_oriented="keyboard")
        except OSError as e:
            messagebox.showerror("Export failed", f"Could not write '{dest_path}':\n{e}")
            return
        messagebox.showinfo("Export complete", f"'{name}' exported to:\n{dest_path}")

    def _on_import_rotation_clicked(self):
        """Imports a bundle written by Export -- see
        storage.import_rotation_bundle. Hotkey/cancel/reset/pause keys are
        cleared regardless of what the bundle carried: another person's
        keybinds mean nothing on this machine, and silently reusing them
        risks colliding with (or shadowing) whatever those same keys
        already do for one of this user's OWN rotations."""
        if not self._confirm_leave_unsaveable_rotation():
            return
        src_path = filedialog.askopenfilename(
            parent=self, title="Import Rotation", filetypes=[("Rotation bundle", "*.zip"), ("All files", "*.*")])
        if not src_path:
            return
        try:
            rotation, oriented = storage.import_rotation_bundle(src_path)
        except Exception as e:
            # Deliberately broad -- this accepts an arbitrary externally-sourced
            # file, which can fail in any of zipfile's/json's/Rotation.from_dict's
            # own exception types for something that isn't actually a bundle at
            # all, not just the couple storage.py's own loaders normally guard
            # against.
            messagebox.showerror("Import failed", f"Could not import '{src_path}':\n{e}")
            return
        rotation.name = self._unique_rotation_name(rotation.name)
        # A bundle without the marker predates it; its keys are left as they are.
        if oriented is not None and oriented != self.active_device:
            self._swap_device_keys(rotation)
        rotation.hotkey = rotation.alt_hotkey = None
        rotation.cancel_key = rotation.alt_cancel_key = None
        rotation.reset_key = rotation.alt_reset_key = None
        rotation.pause_key = rotation.alt_pause_key = None
        self._load_rotation_into_form(rotation)
        self.rotation_tree.selection_remove(*self.rotation_tree.selection())
        self._autosave()
        self._sweep_templates()
        messagebox.showinfo(
            "Import complete",
            f"Imported as '{rotation.name}'. Bind its Hotkey (and Cancel/Reset/Pause, if you want them) before "
            "using it -- none carried over from the export.")
