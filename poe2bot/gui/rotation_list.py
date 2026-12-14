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
    """The left-hand rotation/folder tree, and loading, creating, copying,
    deleting, importing and exporting rotations. Mixed into App."""

    def _on_rotation_filter_key_release(self, _event):
        """Debounces the filter so fast typing causes one tree rebuild."""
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
            """Tree item id for folder_path ("" for ungrouped), creating it and
            any missing parents on first use."""
            if not folder_path:
                return ""
            if folder_path in self._folder_nodes:
                return self._folder_nodes[folder_path]
            parent_path, _, label = folder_path.rpartition("/")
            parent_id = ensure_folder_node(parent_path)
            # While filtering, open every folder so no match is hidden.
            is_open = folder_path in previously_open or bool(filter_text)
            item_id = self.rotation_tree.insert(
                parent_id, tk.END, iid=f"folder:{folder_path}", text=label, open=is_open)
            self._folder_nodes[folder_path] = item_id
            return item_id

        # Folders first, then ungrouped rotations, each alphabetical.
        for name in sorted(self.rotations, key=lambda n: (
                self.rotations[n].folder == "", self.rotations[n].folder.lower(), n.lower())):
            if name not in matching_names:
                continue
            rotation = self.rotations[name]
            parent_id = ensure_folder_node(rotation.folder)
            shared_suffix = ""
            if rotation.trigger_mode == "zone":
                shared_suffix = " (on zone entry)"
            elif rotation.hotkey and len(self.hotkey_manager.bound_to(rotation.hotkey)) > 1:
                shared_suffix = f" (shared {display_name(rotation.hotkey)})"
            status = self.rotation_manager.status(name)
            status_text = STATUS_LABELS.get(status, "").strip(" ()").capitalize()
            tags = (status, "rotation_disabled") if not rotation.enabled else (status,)
            self.rotation_tree.insert(
                parent_id, tk.END, iid=f"rotation:{name}", text=f"{name}{shared_suffix}",
                values=(status_text,), tags=tags)

        # Empty folders (the loop above only reaches folders via rotations).
        # Skipped while filtering, since they can't contain a match.
        if not filter_text:
            for folder_path in sorted(storage.list_all_folders()):
                ensure_folder_node(folder_path)

        # Every rotation-set change refreshes the tree, so the combo is synced here.
        self.active_folder_combo["values"] = ("(All Folders)",) + tuple(self._known_folder_prefixes())

        if selected:
            item_id = f"rotation:{selected}"
            if self.rotation_tree.exists(item_id):
                self.rotation_tree.see(item_id)
                self.rotation_tree.selection_set(item_id)

    def _update_rotation_row_status(self, name: str):
        """Updates one row's status in place, avoiding a full rebuild on every
        status change. No-op if the row is filtered out."""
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
        """Name of the single selected rotation, else None."""
        selection = self.rotation_tree.selection()
        if len(selection) != 1 or not selection[0].startswith("rotation:"):
            return None
        return selection[0][len("rotation:"):]

    def _selected_rotation_names(self) -> list:
        """Names of every selected rotation; folders are ignored."""
        return [item_id[len("rotation:"):] for item_id in self.rotation_tree.selection()
                if item_id.startswith("rotation:")]

    def _selected_folder_path(self):
        """Path of the single selected folder node, else None."""
        selection = self.rotation_tree.selection()
        if len(selection) != 1 or not selection[0].startswith("folder:"):
            return None
        return selection[0][len("folder:"):]

    def _on_select_rotation(self, _event):
        name = self._selected_rotation_name()
        # The `!=` guard matters: _refresh_rotation_tree re-selects the open
        # rotation, re-firing <<TreeviewSelect>>, which must not reload the form.
        if name is not None and name in self.rotations and name != self.editing_original_name:
            if not self._confirm_leave_unsaveable_rotation():
                # Put the selection back on what the form still shows.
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
        # One reused menu; a new tk.Menu per click would leak.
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
        # Always shown: a global action, not tied to the row under the cursor.
        menu.add_command(
            label="Restore Last Deleted...", command=self._on_restore_last_deleted_clicked,
            state=("normal" if storage.peek_trashed_rotation() is not None else "disabled"))
        menu.tk_popup(event.x_root, event.y_root)

    def _folder_move_collisions(self, planned_folders: dict) -> list:
        """planned_folders: rotation name -> new folder. Returns (name_a,
        name_b) pairs that would share an on-disk file after the move,
        checked against all rotations, moving or not."""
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
        """Renames folder_path, moving every rotation and subfolder in it."""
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
        # The Active Folder follows the rename, but each rotation's previous
        # scope must be judged against the pre-rename value.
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
        # Move any empty (sub)folders left behind, or the old path still shows.
        storage.move_folder_remainder(folder_path, new_path)
        self._persist_app_state()
        self._refresh_rotation_tree()

    def _abort_folder_rename(self, moved: list, old_active_folder):
        """After a partly failed rename: restores the Active Folder and
        re-reconciles hotkeys of the rotations that did move."""
        if self.active_folder == old_active_folder:
            return
        renamed_active = self.active_folder
        self.active_folder = old_active_folder
        self.active_folder_var.set(self.active_folder or "(All Folders)")
        for rotation in moved:
            self._reconcile_hotkey_scope(
                rotation, folder_in_scope(rotation.folder, renamed_active) and rotation.enabled)

    def _move_selected_to_folder(self):
        """Moves every selected rotation to one destination folder."""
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
        # Save the previous rotation's pending edit before the form is repointed.
        self._flush_pending_autosave()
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
            self.trigger_mode_var.set(rotation.trigger_mode)
            self.hotkey_label_var.set(display_name(rotation.hotkey))
            self.cancel_key_label_var.set(display_name(rotation.cancel_key))
            self.reset_key_label_var.set(display_name(rotation.reset_key))
            self.reset_delay_var.set(str(rotation.reset_delay_ms))
            self.pause_key_label_var.set(display_name(rotation.pause_key))
            self.pause_mode_var.set(rotation.pause_mode)
            self.pause_duration_var.set(str(rotation.pause_duration_ms))
            # Clear the old rotation's step selection first, or
            # _reset_step_core_fields resolves its index against the new
            # editing_steps (IndexError or the wrong step).
            self.tree.selection_remove(*self.tree.selection())
            self._reset_step_core_fields()
            self._refresh_steps_tree()
            self._reset_undo_history()
            # Any inline error belonged to the rotation being left, not this one.
            self._clear_rotation_form_error()
        self._update_title()
        # The flush may have refreshed the tree and reselected the previous
        # rotation; reselect the one now loaded.
        item_id = f"rotation:{rotation.name}"
        if self.rotation_tree.exists(item_id) and self.rotation_tree.selection() != (item_id,):
            self.rotation_tree.selection_set(item_id)

    def _new_rotation(self):
        # Loads a default Rotation, then sets editing_original_name to None
        # (= unsaved), which autosave/rename logic keys off. Folder defaults to
        # the folder selected in the tree.
        folder = self._selected_folder_path() or ""
        self._load_rotation_into_form(Rotation(name="New Rotation", folder=folder))
        self.editing_original_name = None
        with self._autosave_suppressed():
            self.rotation_tree.selection_remove(*self.rotation_tree.selection())

    def _new_folder(self):
        """Creates an empty folder on disk and selects it in the tree."""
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
            trigger_mode=original.trigger_mode,
            enabled=original.enabled,  # a copy of a disabled rotation must not go live on its own
            hotkey=None,  # can't share the original's hotkey -- bind a new one before saving
            alt_hotkey=None,
            cancel_key=original.cancel_key,  # cancel/reset/pause keys can be shared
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
        # Save the copy now rather than on its first edit.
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
        # Discard, not flush: _new_rotation below would otherwise flush it and
        # recreate the deleted file.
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
            return  # unreachable: the menu item is disabled
        # Rotations are keyed by name everywhere, so a same name in any folder
        # blocks the restore, as does a name that maps to the same file.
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
        """Deep copy with Keyboard keys in hotkey/key and Controller keys in
        alt_*: the orientation trash and export files use, so restore/import
        can swap to the device active then."""
        oriented = copy.deepcopy(rotation)
        if self.active_device != "keyboard":
            self._swap_device_keys(oriented)
        return oriented

    def _on_export_rotation_clicked(self):
        """Exports the selected rotation and its templates as a zip."""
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
        """Imports an Export bundle. All its keys are cleared, since someone
        else's binds could collide with this user's rotations."""
        if not self._confirm_leave_unsaveable_rotation():
            return
        src_path = filedialog.askopenfilename(
            parent=self, title="Import Rotation", filetypes=[("Rotation bundle", "*.zip"), ("All files", "*.*")])
        if not src_path:
            return
        try:
            rotation, oriented = storage.import_rotation_bundle(src_path)
        except Exception as e:
            # Broad on purpose: an arbitrary file can fail in many ways.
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
