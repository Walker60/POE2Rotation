import copy

from poe2bot import storage, templates
from poe2bot.gui import dialogs as messagebox
from poe2bot.gui.gate_editor import group_editor_kind
from poe2bot.log_setup import get_logger
from poe2bot.models import Condition, iter_conditions

log = get_logger()


class ConditionsMixin:
    """A step's Conditions: adding, recapturing/editing the match, copy/paste,
    and tracking which template files are still referenced so the sweep
    keeps them. Also handles Conditions inside a Condition Group (one level
    deeper in the address tuple). Captures go through CalibrationMixin;
    Name/Action/etc. are edited in GateEditorMixin's detail editor. Mixed
    into App."""

    def _selected_condition_location(self):
        """The location of the single selected plain Condition row, else None
        (a Condition Group header has no match of its own)."""
        selection = self.tree.selection()
        if len(selection) != 1:
            return None
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[2] is None:
            return None
        group_path, step_idx, cond_idx, subcond_idx = parsed
        if subcond_idx is None and self._is_skill_group_entry(
                self._steps_list_for(group_path)[step_idx].conditions[cond_idx]):
            return None  # a Condition Group header
        return parsed

    def _on_add_image_condition_clicked(self):
        self._add_new_condition("image")

    def _on_add_pixel_condition_clicked(self):
        self._add_new_condition("pixel")

    def _resolve_condition_add_target(self):
        """A function appending a new Condition where the selection points:
        into a Condition Group if its header or a child is selected, else onto
        the owning step. Adding never replaces anything. None (after a popup)
        if nothing valid is in scope."""
        selection = self.tree.selection()
        if len(selection) == 1:
            parsed = self._parse_tree_iid(selection[0])
            if parsed is not None and parsed[2] is not None:
                group_path, step_idx, cond_idx, subcond_idx = parsed
                if subcond_idx is not None or self._is_skill_group_entry(
                        self._steps_list_for(group_path)[step_idx].conditions[cond_idx]):
                    return lambda new_condition: self._add_condition_to_skill_group(
                        group_path, step_idx, cond_idx, new_condition)
        location = self._selected_owning_step_location()
        if location is None:
            return None
        group_path, step_idx = location
        return lambda new_condition: self._add_condition(group_path, step_idx, new_condition)

    def _capture_condition(self, match_type: str, on_condition, default_confidence=0.9,
                           current_search_region=None):
        """Runs the image/pixel capture flow and passes the new Condition to
        on_condition. Used for adding and recapturing, conditions and gates."""
        if match_type == "pixel":
            self._start_pixel_capture(
                on_use=lambda point, color, confidence: on_condition(
                    Condition(match_type="pixel", pixel_pos=point, pixel_color=color, confidence=confidence,
                              **self._calib_size_kwargs())),
                default_confidence=default_confidence)
        else:
            self._start_image_capture(
                on_use=lambda filename, region, confidence, search_mode, search_region: on_condition(
                    Condition(match_type="image", template=filename, region=region, confidence=confidence,
                              search_mode=search_mode, search_region=search_region, **self._calib_size_kwargs())),
                default_confidence=default_confidence, current_search_region=current_search_region)

    @staticmethod
    def _current_search_region(condition):
        """The search area a recapture of `condition` can offer to keep, or None."""
        if condition.match_type == "image" and condition.search_mode == "area":
            return condition.search_region
        return None

    def _add_new_condition(self, match_type: str):
        apply = self._resolve_condition_add_target()
        if apply is not None:
            self._capture_condition(match_type, apply)

    def _on_add_timer_condition_clicked(self):
        apply = self._resolve_condition_add_target()
        if apply is None:
            return
        answer = messagebox.asktimer("Add Timer Condition", parent=self)
        if answer is None:
            return
        seconds, jitter = answer
        apply(Condition(match_type="timer", timer_seconds=seconds, timer_jitter_seconds=jitter))

    # ---- editing the selected condition's match (detail editor buttons) -------

    def _selected_match_target(self):
        """(condition, replace, refresh) for the selected Condition or Section
        Gate: replace(new) swaps in a recaptured match keeping its settings;
        refresh() is called after editing `condition` in place. None (with a
        popup) when neither is selected."""
        location = self._selected_condition_location()
        if location is not None:
            condition = self._condition_at(*location)
            return condition, self._replacing_condition_applier(*location, condition), \
                lambda: self._after_in_place_condition_edit(location, condition)
        group_path = self._selected_group_location()
        if group_path is not None:
            group = self._group_at(group_path)
            return group.condition, self._replacing_group_condition_applier(group_path), \
                lambda: self._after_in_place_group_edit(group_path)
        messagebox.showinfo("No condition selected",
                            "Select a condition (or section gate) in the list first.")
        return None

    def _on_recapture_condition_clicked(self, match_type: str):
        """Replaces the selected condition's match with a new `match_type`
        capture. An image condition with a search area offers to keep it."""
        target = self._selected_match_target()
        if target is None:
            return
        condition, replace, _refresh = target
        self._capture_condition(match_type, replace, default_confidence=condition.confidence,
                                current_search_region=self._current_search_region(condition))

    def _on_edit_timer_clicked(self):
        location = self._selected_condition_location()
        if location is None:
            return
        condition = self._condition_at(*location)
        answer = messagebox.asktimer("Edit Timer Condition", condition.timer_seconds or 5.0,
                                     condition.timer_jitter_seconds, parent=self)
        if answer is None:
            return
        seconds, jitter = answer
        self._replacing_condition_applier(*location, condition)(
            Condition(match_type="timer", timer_seconds=seconds, timer_jitter_seconds=jitter))

    def _on_set_search_area_clicked(self):
        """Redraws only the selected image condition's search area, keeping its icon."""
        target = self._selected_match_target()
        if target is None:
            return
        condition, _replace, refresh = target
        if condition.match_type != "image" or not condition.template:
            messagebox.showinfo("Not an image condition", "Only an image condition has a search area.")
            return

        def on_done(search_region):
            condition.search_mode = "area"
            condition.search_region = search_region
            refresh()
        self._start_search_area_edit(condition, on_done)

    def _on_clear_search_area_clicked(self):
        """Makes the selected image condition match its exact captured spot again."""
        target = self._selected_match_target()
        if target is None:
            return
        condition, _replace, refresh = target
        condition.search_mode = "exact"
        condition.search_region = None
        refresh()

    def _after_in_place_condition_edit(self, location, condition):
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(*location))
        self._populate_gate_editor("condition", condition, nested_in_skill_group=(location[3] is not None))
        self._autosave()

    def _after_in_place_group_edit(self, group_path):
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path, None))
        group = self._group_at(group_path)
        self._populate_gate_editor(group_editor_kind(group), group)
        self._autosave()

    def _replacing_condition_applier(self, group_path, step_idx: int, cond_idx: int, subcond_idx,
                                      old_condition: Condition):
        """Returns a function that copies old_condition's Name/Action/Negate/
        Timeout/Hold/Delay onto a new Condition, puts it at that location,
        reselects the row (the full tree rebuild drops the selection) and
        autosaves."""
        def apply(new_condition: Condition):
            new_condition.name = old_condition.name
            new_condition.negate = old_condition.negate
            new_condition.action = old_condition.action
            new_condition.timeout_ms = old_condition.timeout_ms
            new_condition.hold_ms = old_condition.hold_ms
            new_condition.delay_ms = old_condition.delay_ms
            owner = (self._skill_group_children_for(group_path, step_idx, cond_idx) if subcond_idx is not None
                     else self._steps_list_for(group_path)[step_idx].conditions)
            owner[subcond_idx if subcond_idx is not None else cond_idx] = new_condition
            self._refresh_steps_tree()
            self.tree.selection_set(self._location_iid(group_path, step_idx, cond_idx, subcond_idx))
            self._populate_gate_editor("condition", new_condition, nested_in_skill_group=(subcond_idx is not None))
            self._autosave()
        return apply

    def _add_condition(self, group_path, step_idx: int, condition: Condition):
        """Appends `condition` to the step and selects it, so its Action/Timeout/
        Hold/Delay can be set next in the detail editor."""
        conditions = self._steps_list_for(group_path)[step_idx].conditions
        conditions.append(condition)
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path, step_idx, len(conditions) - 1))
        self._autosave()

    def _add_condition_to_skill_group(self, group_path, step_idx: int, cond_idx: int, condition: Condition):
        """Appends `condition` to the Condition Group at that location and selects it."""
        children = self._skill_group_children_for(group_path, step_idx, cond_idx)
        children.append(condition)
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path, step_idx, cond_idx, len(children) - 1))
        self._autosave()

    def _on_tree_double_click(self, event):
        """Double-clicking a condition row recaptures its match in place,
        keeping its other settings; a Section Gate row recaptures the gate's
        match. Step and Condition Group rows have no match, so nothing happens
        (Tk still toggles their expand/collapse)."""
        # The row under the pointer, not the selection (which may be a different row).
        if self.tree.identify_region(event.x, event.y) not in ("tree", "cell"):
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        parsed = self._parse_tree_iid(iid)
        if parsed is None:
            return
        group_path, step_idx, cond_idx, subcond_idx = parsed
        if step_idx is None:
            self._on_group_row_double_click(group_path)
            return
        if cond_idx is None:
            return
        if subcond_idx is None and self._is_skill_group_entry(
                self._steps_list_for(group_path)[step_idx].conditions[cond_idx]):
            return
        condition = self._condition_at(group_path, step_idx, cond_idx, subcond_idx)
        replace = self._replacing_condition_applier(group_path, step_idx, cond_idx, subcond_idx, condition)

        if condition.match_type == "timer":
            answer = messagebox.asktimer("Edit Timer Condition", condition.timer_seconds or 5.0,
                                         condition.timer_jitter_seconds, parent=self)
            if answer is not None:
                seconds, jitter = answer
                replace(Condition(match_type="timer", timer_seconds=seconds, timer_jitter_seconds=jitter))
        else:
            self._capture_condition(condition.match_type, replace, default_confidence=condition.confidence,
                                    current_search_region=self._current_search_region(condition))

    # ---- copy/paste conditions between steps ---------------------------------

    def _on_copy_conditions_clicked(self):
        """Copies the selected condition rows (a Condition Group header copies
        the whole group), in tree order, to a clipboard on the App so it can be
        pasted into another rotation. With only step rows selected, copies all
        their conditions."""
        if not self._apply_pending_gate_edits():
            return
        parsed_rows = [p for p in (self._parse_tree_iid(iid) for iid in self.tree.selection())
                       if p is not None and p[1] is not None]
        condition_rows = sorted({p for p in parsed_rows if p[2] is not None},
                                key=lambda p: (self._step_order_key(p[0], p[1]), p[2],
                                               -1 if p[3] is None else p[3]))
        copied = []
        if condition_rows:
            whole_groups = {(g, s, c) for g, s, c, sc in condition_rows if sc is None}
            for group_path, step_idx, cond_idx, subcond_idx in condition_rows:
                if subcond_idx is not None and (group_path, step_idx, cond_idx) in whole_groups:
                    continue  # already copied as part of its whole group
                entry = (self._condition_at(group_path, step_idx, cond_idx, subcond_idx)
                         if subcond_idx is not None
                         else self._steps_list_for(group_path)[step_idx].conditions[cond_idx])
                copied.append(entry)
        else:
            step_rows = sorted({(p[0], p[1]) for p in parsed_rows}, key=lambda loc: self._step_order_key(*loc))
            for group_path, step_idx in step_rows:
                copied.extend(self._steps_list_for(group_path)[step_idx].conditions)
        if not copied:
            messagebox.showinfo("No conditions to copy",
                                "Select one or more condition rows to copy (Ctrl/Shift-click to select several).")
            return
        self._condition_clipboard = copy.deepcopy(copied)
        self.status_var.set(f"Copied {len(copied)} condition{'' if len(copied) == 1 else 's'}.")

    def _step_order_key(self, group_path, step_idx):
        """Sort key placing a step location in top-to-bottom tree order."""
        try:
            return self._all_step_locations_in_order().index((group_path, step_idx))
        except ValueError:
            return len(self.editing_steps) * 1000

    def _on_paste_conditions_clicked(self):
        """Appends an independent deep copy of the clipboard's conditions to
        every selected step, keeping their existing conditions."""
        if not self._condition_clipboard:
            messagebox.showinfo("Clipboard is empty", "Copy conditions from a step first.")
            return
        selection = self.tree.selection()
        step_locations = {(p[0], p[1]) for p in (self._parse_tree_iid(iid) for iid in selection)
                           if p is not None and p[1] is not None}
        if not step_locations:
            messagebox.showinfo("No step selected", "Select at least one step to paste conditions onto.")
            return
        for group_path, step_idx in step_locations:
            self._steps_list_for(group_path)[step_idx].conditions.extend(copy.deepcopy(self._condition_clipboard))
        self._refresh_steps_tree()
        self._autosave()
        count = len(self._condition_clipboard)
        self.status_var.set(f"Pasted {count} condition{'' if count == 1 else 's'} onto "
                            f"{len(step_locations)} step{'' if len(step_locations) == 1 else 's'}.")

    # ---- template lifecycle ---------------------------------------------------

    def _referenced_templates(self) -> set:
        keep = set()
        for rotation in self.rotations.values():
            keep.update(c.template for c in iter_conditions(rotation.steps) if c.template)
        keep.update(c.template for c in iter_conditions(self.editing_steps) if c.template)
        # Trashed rotations ("Restore Last Deleted") still count, or a sweep
        # before restoring one would delete its templates.
        keep.update(storage.trashed_rotation_templates())
        return keep

    def _sweep_templates(self, known_unparseable: bool = None):
        # A rotation file that fails to load contributes nothing to
        # _referenced_templates(), so its templates would look orphaned; skip
        # the whole sweep rather than delete them.
        # `known_unparseable` lets a caller that just parsed every file
        # (App._load_rotations_from_disk) skip a second disk check.
        has_unparseable = storage.has_unparseable_rotations() if known_unparseable is None else known_unparseable
        if has_unparseable:
            log.warning("Skipping template cleanup: at least one rotation file failed to load "
                        "(its templates might still be in use) -- fix or remove it, and cleanup "
                        "will resume normally.")
            return
        templates.sweep_unreferenced(self._referenced_templates())
