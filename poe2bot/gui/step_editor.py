import copy
import threading

import tkinter as tk

from poe2bot.gui import dialogs as messagebox
from poe2bot.gui.gate_editor import group_editor_kind
from poe2bot.gui.action_labels import ACTION_LABELS, SKILL_GROUP_ACTION_LABELS
from poe2bot.gui.controller_map_window import ControllerMapWindow
from poe2bot.gui.tree_location import Location
from poe2bot.models import ConditionGroup, SkillConditionGroup, Step, iter_steps, replace_step_fields

# (StringVar attr, Entry attr, parser, allow_blank, Step field, label) for each
# numeric field on the Selected Step form; drives _read_step_form's validation.
_NUMERIC_FIELDS = (
    ("step_delay_var", "step_delay_entry", int, False, "delay_ms", "Delay"),
    ("step_jitter_var", "step_jitter_entry", int, False, "jitter_ms", "Jitter"),
    ("step_hold_var", "step_hold_entry", int, False, "hold_ms", "Hold"),
    ("step_hold_jitter_var", "step_hold_jitter_entry", int, False, "hold_jitter_ms", "Hold Jitter"),
    ("step_repeat_var", "step_repeat_entry", int, False, "repeat_count", "Repeat"),
)


class StepEditorMixin:
    """The step Treeview and the Selected Step form: reading/writing it,
    bulk-editing several selected steps, Add Step/Add Sleep, Remove, Copy/
    Paste, Move, and binding a controller or mouse button to the Key field.
    Mixed into App.

    The controller map is a click-to-choose picker rather than a physical-
    press capture because that's the only reliable way to bind a Steam Deck's
    built-in controls (Steam Input owns them; see README's Steam Deck section).

    self.editing_steps is a list of Step | ConditionGroup, and a
    ConditionGroup's `entries` is the same kind of list, nesting up to
    models.MAX_GROUP_NESTING_DEPTH. A Step's `conditions` is a list of
    Condition | SkillConditionGroup, which does not nest further. Every tree
    row is addressed by (group_path, step_idx, cond_idx, subcond_idx), where
    group_path is the chain of ConditionGroup indices down to the list that
    step_idx indexes (() = self.editing_steps):
        (path, None, None, None)  -- the ConditionGroup at `path` (its header row)
        (path, s, None, None)     -- Step s in the list `path` names
        (path, s, c, None)        -- that step's conditions[c]: a plain Condition
                                     OR a SkillConditionGroup header. The shape
                                     can't tell which; use _is_skill_group_entry,
                                     or _condition_at for the plain case.
        (path, s, c, k)           -- child k of the SkillConditionGroup at c
    _parse_tree_iid/_location_iid convert between iids and these tuples;
    _steps_list_for(path) gives the list step_idx indexes, _group_at(path) the
    group itself, and _skill_group_at/_skill_group_children_for/_condition_at
    do the same one level down.
    """

    # ---- controller-button map for the Key field ----------------------------

    def _on_map_step_key_clicked(self):
        # A modal picker (grab_set), not a hardware wait, so no worker thread
        # and no need to disable the other bind buttons.
        ControllerMapWindow(self, self.controller_type, self._on_step_key_mapped)

    def _on_step_key_mapped(self, key: str):
        self.step_key_var.set(key)

    # ---- mouse-button capture for the Key field -----------------------------

    def _on_capture_step_mouse_clicked(self):
        self.capture_step_mouse_btn.config(text="Click a mouse button...")
        self._set_bind_buttons_enabled(False)
        threading.Thread(target=self._capture_step_mouse_worker, daemon=True).start()

    def _capture_step_mouse_worker(self):
        key = self.hotkey_manager.capture_next_mouse_button()
        self.status_queue.put(("__step_mouse_capture__", key))

    def _on_step_mouse_captured(self, key: str):
        self.step_key_var.set(key)
        self.capture_step_mouse_btn.config(text="Capture Mouse Button")
        self._set_bind_buttons_enabled(True)

    def _reset_step_core_fields(self):
        """Blanks the step form and clears every "selected" reference, e.g.
        when switching rotations. Autosave is suppressed so the reset can't be
        saved onto whatever was selected before."""
        with self._autosave_suppressed():
            self.step_name_var.set("Skill")
            self.step_key_var.set("")
            self.step_delay_var.set("20")
            self.step_jitter_var.set("10")
            self.step_hold_var.set("30")
            self.step_hold_jitter_var.set("10")
            self.step_repeat_var.set("1")
            self.step_repeat_combine_hold_var.set(False)
            self._populate_gate_editor(None, None)
            self.gate_editor_section.set_collapsed(True)
            self._clear_form_errors()
            self._set_step_panels_visible(True)
            self._set_step_form_target(None)
            self._update_toggle_step_enabled_button()
        # Cleared even when the tree selection isn't touched, or these could
        # point into a rotation that is no longer open.
        self._selected_step_ref = None
        self._selected_group_ref = None
        self._selected_skill_group_ref = None
        self._bulk_step_refs = None
        self._set_step_fields_bulk_mode(False)

    def _clear_form_errors(self):
        """Clears the numeric fields' invalid highlight and the error label, so
        a previous step's error isn't shown on the next one."""
        for _var_attr, entry_attr, _parser, _allow_blank, _key, _label in _NUMERIC_FIELDS:
            getattr(self, entry_attr).state(["!invalid"])
        self.step_form_error_var.set("")
        self.step_form_error_label.pack_forget()

    # ---- addressing: tree iid <-> (group_path, step_idx, cond_idx) ------------

    def _steps_list_for(self, group_path):
        """The list a step_idx indexes: editing_steps for (), else the
        `.entries` of the group at `group_path`."""
        entries = self.editing_steps
        for idx in group_path:
            entries = entries[idx].entries
        return entries

    def _group_at(self, group_path):
        """The ConditionGroup at `group_path` (must be non-empty)."""
        entries = self.editing_steps
        group = None
        for idx in group_path:
            group = entries[idx]
            entries = group.entries
        return group

    @staticmethod
    def _is_skill_group_entry(entry) -> bool:
        return isinstance(entry, SkillConditionGroup)

    def _condition_entry_at(self, group_path, step_idx, cond_idx):
        """That step's conditions[cond_idx]: a Condition or a SkillConditionGroup."""
        return self._steps_list_for(group_path)[step_idx].conditions[cond_idx]

    def _skill_group_at(self, group_path, step_idx, cond_idx):
        """The SkillConditionGroup at that location (caller knows it is one)."""
        return self._condition_entry_at(group_path, step_idx, cond_idx)

    def _skill_group_children_for(self, group_path, step_idx, cond_idx):
        """The list a subcond_idx indexes (that group's .conditions)."""
        return self._skill_group_at(group_path, step_idx, cond_idx).conditions

    def _condition_at(self, group_path, step_idx, cond_idx, subcond_idx=None):
        """The plain Condition at that location, resolving through a Condition
        Group when subcond_idx is given. With subcond_idx None, the caller must
        know conditions[cond_idx] isn't a group."""
        if subcond_idx is None:
            return self._condition_entry_at(group_path, step_idx, cond_idx)
        return self._skill_group_children_for(group_path, step_idx, cond_idx)[subcond_idx]

    @staticmethod
    def _parse_tree_iid(iid: str):
        """Parses an iid like "group-0-group-2-step-1-cond-0-sub-3" into a
        Location, or None if malformed. Any number of "group-N" segments, then
        optional "step-N", "cond-N", "sub-N" in that order; ending after a
        group segment names that group's header row."""
        parts = iid.split("-")
        if len(parts) % 2 != 0:
            return None
        try:
            pairs = [(parts[i], int(parts[i + 1])) for i in range(0, len(parts), 2)]
        except ValueError:
            return None
        group_path = []
        i = 0
        while i < len(pairs) and pairs[i][0] == "group":
            group_path.append(pairs[i][1])
            i += 1
        if i == len(pairs):
            return Location(tuple(group_path))
        if pairs[i][0] != "step":
            return None
        step_idx = pairs[i][1]
        i += 1
        cond_idx = None
        subcond_idx = None
        if i < len(pairs):
            if pairs[i][0] != "cond":
                return None
            cond_idx = pairs[i][1]
            i += 1
            if i < len(pairs):
                if pairs[i][0] != "sub":
                    return None
                subcond_idx = pairs[i][1]
                i += 1
        if i != len(pairs):
            return None
        return Location(tuple(group_path), step_idx, cond_idx, subcond_idx)

    @staticmethod
    def _location_iid(group_path, step_idx, cond_idx=None, subcond_idx=None) -> str:
        """The inverse of _parse_tree_iid."""
        prefix = "".join(f"group-{g}-" for g in group_path)
        if step_idx is None:
            return prefix[:-1]  # the group header row; drop the trailing "-"
        base = f"{prefix}step-{step_idx}"
        if cond_idx is None:
            return base
        base = f"{base}-cond-{cond_idx}"
        return base if subcond_idx is None else f"{base}-sub-{subcond_idx}"

    def _find_step_location(self, step) -> tuple:
        """(group_path, step_idx) of `step`, found by identity at any depth, or
        None if it has been removed."""
        def search(entries, path):
            for i, entry in enumerate(entries):
                if entry is step:
                    return path, i
                if isinstance(entry, ConditionGroup):
                    found = search(entry.entries, path + (i,))
                    if found is not None:
                        return found
            return None
        return search(self.editing_steps, ())

    def _all_step_locations_in_order(self):
        """Every Step's (group_path, step_idx), in top-to-bottom tree order."""
        locations = []

        def walk(entries, path):
            for i, entry in enumerate(entries):
                if isinstance(entry, ConditionGroup):
                    walk(entry.entries, path + (i,))
                else:
                    locations.append((path, i))
        walk(self.editing_steps, ())
        return locations

    def _current_group_scope(self):
        """The group_path a new step goes into: that of the single selected
        row, or () (top level) for no selection or a multi-selection."""
        selection = self.tree.selection()
        if len(selection) != 1:
            return ()
        parsed = self._parse_tree_iid(selection[0])
        return parsed[0] if parsed is not None else ()

    def _selected_owning_step_location(self):
        """(group_path, step_idx) of the single selected step, or the step
        owning the selected condition, for adding a condition to it. None
        (with a popup) otherwise, including for a Section Gate row."""
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("No step selected", "Select a step (or one of its conditions) first.")
            return None
        if len(selection) > 1:
            messagebox.showinfo("Select one step", "Select exactly one step (or one of its conditions) for this action.")
            return None
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[1] is None:
            messagebox.showinfo("Select a step", "Select a step (not a condition group) for this action.")
            return None
        return parsed[0], parsed[1]

    def _current_toggle_target(self):
        """Like _selected_owning_step_location but silent (no popup), since it
        is also polled on every selection change for the Disable/Enable Step
        button."""
        selection = self.tree.selection()
        if len(selection) != 1:
            return None
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[1] is None:
            return None
        try:
            if not 0 <= parsed[1] < len(self._steps_list_for(parsed[0])):
                return None
        except (IndexError, AttributeError):
            return None  # a stale row; the tree hasn't been rebuilt yet
        return parsed[0], parsed[1]

    def _update_toggle_step_enabled_button(self):
        """Labels the Disable/Enable Step button for the step in scope, or
        disables it when there's no single step."""
        location = self._current_toggle_target()
        if location is None:
            self.toggle_step_enabled_btn.config(text="Disable Step", state="disabled")
            return
        group_path, step_idx = location
        step = self._steps_list_for(group_path)[step_idx]
        self.toggle_step_enabled_btn.config(
            text="Enable Step" if not step.enabled else "Disable Step", state="normal")

    def _on_toggle_step_enabled_clicked(self):
        location = self._current_toggle_target()
        if location is None:
            return  # the button is disabled in this state
        group_path, step_idx = location
        step = self._steps_list_for(group_path)[step_idx]
        step.enabled = not step.enabled
        self._update_step_row((group_path, step_idx))
        self._update_toggle_step_enabled_button()
        self._autosave()

    # ---- step editing ----------------------------------------------------

    def _refresh_steps_tree(self):
        # Open/closed state is tracked by object identity, not index, so it
        # follows a row across reorders. The current rows are from the previous
        # render, so read them through the iid -> object map saved at insert.
        previously_open = set()
        previously_closed = set()
        for iid, entry in self._steps_tree_row_objs.items():
            if self.tree.exists(iid) and self.tree.get_children(iid):
                # Childless rows had no arrow, so their flag means nothing; leave
                # them untracked so they get default_open once they have children.
                (previously_open if self.tree.item(iid, "open") else previously_closed).add(id(entry))

        def open_state(entry, default_open: bool) -> bool:
            if id(entry) in previously_closed:
                return False
            if id(entry) in previously_open:
                return True
            return default_open

        self.tree.delete(*self.tree.get_children())
        # Holds the objects themselves, so their id()s stay valid until the next render.
        self._steps_tree_row_objs = {}

        def insert_entries(entries, path):
            parent_iid = self._location_iid(path, None)
            for i, entry in enumerate(entries):
                if isinstance(entry, ConditionGroup):
                    group_path = path + (i,)
                    group_iid = self._location_iid(group_path, None)
                    self.tree.insert(parent_iid, tk.END, iid=group_iid, text=self._gate_row_text(entry),
                                      values=("", "", "", "", "", ""), open=open_state(entry, bool(entry.entries)))
                    self._steps_tree_row_objs[group_iid] = entry
                    insert_entries(entry.entries, group_path)
                else:
                    self._insert_step_row(parent_iid, self._location_iid(path, i), entry, open_state)
        insert_entries(self.editing_steps, ())

    def _insert_step_row(self, parent_iid: str, step_iid: str, step, open_state):
        label, key_col = self._step_row_text_and_key(step)
        self.tree.insert(parent_iid, tk.END, iid=step_iid, text=label,
                          values=(key_col, step.delay_ms, step.jitter_ms, step.hold_ms,
                                  step.hold_jitter_ms, step.repeat_count),
                          open=open_state(step, bool(step.conditions)), tags=self._step_row_tags(step))
        self._steps_tree_row_objs[step_iid] = step
        for j, entry in enumerate(step.conditions):
            cond_iid = f"{step_iid}-cond-{j}"
            if self._is_skill_group_entry(entry):
                self.tree.insert(step_iid, tk.END, iid=cond_iid, text=self._skill_group_summary(entry),
                                  values=("", "", "", "", "", ""),
                                  open=open_state(entry, bool(entry.conditions)))
                self._steps_tree_row_objs[cond_iid] = entry
                for k, child in enumerate(entry.conditions):
                    self.tree.insert(cond_iid, tk.END, iid=f"{cond_iid}-sub-{k}",
                                      text=self._condition_summary(child), values=("", "", "", "", "", ""))
            else:
                self.tree.insert(step_iid, tk.END, iid=cond_iid,
                                  text=self._condition_summary(entry), values=("", "", "", "", "", ""))

    @staticmethod
    def _step_row_tags(step) -> tuple:
        """("step_disabled",) for a disabled step (grays the row), else ()."""
        return () if step.enabled else ("step_disabled",)

    @staticmethod
    def _step_row_text_and_key(step) -> tuple:
        """(display label, Key column text) for a step's tree row."""
        if step.key is None:
            key_col, fallback_label = "(no key)", "No Key"
        elif step.key == "":
            key_col, fallback_label = "(sleep)", "Sleep"
        else:
            key_col, fallback_label = step.key, step.key
        return step.name or fallback_label, key_col

    def _update_step_row(self, location: tuple):
        """Updates one step's row text and values in place. Used after edits
        instead of _refresh_steps_tree, whose full rebuild loses the tree
        selection (e.g. the row the user is navigating to)."""
        group_path, step_idx = location
        step = self._steps_list_for(group_path)[step_idx]
        iid = self._location_iid(group_path, step_idx)
        if not self.tree.exists(iid):
            return
        label, key_col = self._step_row_text_and_key(step)
        # Merge rather than replace the tags, so an in-progress drag's
        # "drop_target" tag survives an autosave.
        tags = (set(self.tree.item(iid, "tags")) - {"step_disabled"}) | set(self._step_row_tags(step))
        self.tree.item(iid, text=label, values=(
            key_col, step.delay_ms, step.jitter_ms, step.hold_ms, step.hold_jitter_ms, step.repeat_count),
            tags=tuple(tags))

    def _update_condition_row(self, group_path, step_idx, cond_idx, subcond_idx=None):
        """Updates one condition row's label in place (see _update_step_row);
        called on every keystroke in the detail editor."""
        iid = self._location_iid(group_path, step_idx, cond_idx, subcond_idx)
        if not self.tree.exists(iid):
            return
        condition = self._condition_at(group_path, step_idx, cond_idx, subcond_idx)
        self.tree.item(iid, text=self._condition_summary(condition))

    def _update_skill_group_row(self, group_path, step_idx, cond_idx):
        """Updates a Condition Group header row's label in place."""
        iid = self._location_iid(group_path, step_idx, cond_idx)
        if not self.tree.exists(iid):
            return
        self.tree.item(iid, text=self._skill_group_summary(self._skill_group_at(group_path, step_idx, cond_idx)))

    def _update_group_row(self, group_path):
        """Updates a Section Gate header row's label in place."""
        iid = self._location_iid(group_path, None)
        if not self.tree.exists(iid):
            return
        self.tree.item(iid, text=self._gate_row_text(self._group_at(group_path)))

    @classmethod
    def _gate_row_text(cls, group) -> str:
        if group.kind == "else":
            return "Else (runs if the If above did not)"
        name = {"while": "While Loop"}.get(group.kind, "Section Gate")
        text = f"{name}: {cls._condition_summary(group.condition)}"
        if group.extra_conditions:
            joiner = "OR" if group.match_logic == "any" else "AND"
            text += f"  {joiner} {len(group.extra_conditions)} more"
        return text

    @classmethod
    def _condition_summary(cls, condition) -> str:
        action_label = ACTION_LABELS.get(condition.action, condition.action)
        not_marker = "NOT " if condition.negate else ""
        if condition.name:
            base = condition.name
        elif condition.match_type == "timer" and condition.timer_seconds:
            jitter = f" \u00b1{condition.timer_jitter_seconds:g}s" if condition.timer_jitter_seconds > 0 else ""
            base = f"{condition.timer_seconds:g}s{jitter} since last use"
        elif condition.match_type == "pixel" and condition.pixel_color:
            r, g, b = condition.pixel_color
            base = f"Pixel RGB({r},{g},{b})"
        elif condition.match_type == "image" and condition.region:
            w, h = condition.region[2], condition.region[3]
            if condition.search_mode == "area" and condition.search_region:
                sw, sh = condition.search_region[2], condition.search_region[3]
                base = f"Image {w}x{h} (searching {sw}x{sh} area)"
            else:
                base = f"Image {w}x{h}"
        else:
            base = "(not calibrated)"
        extra = ""
        if condition.action == "hold":
            parts = []
            if condition.hold_ms is not None:
                parts.append(f"hold {condition.hold_ms}ms")
            if condition.delay_ms is not None:
                parts.append(f"delay {condition.delay_ms}ms")
            if parts:
                extra = f" -> {', '.join(parts)}"
        elif condition.action == "fire" and condition.timeout_ms > 0:
            extra = f" (wait up to {condition.timeout_ms}ms)"
        return f"[{action_label}] {not_marker}{base}{extra}"

    @classmethod
    def _skill_group_summary(cls, group) -> str:
        action_label = SKILL_GROUP_ACTION_LABELS.get(group.action, group.action)
        logic_label = "All" if group.match_logic == "all" else "Any"
        count = len(group.conditions)
        extra = ""
        if group.action == "hold":
            parts = []
            if group.hold_ms is not None:
                parts.append(f"hold {group.hold_ms}ms")
            if group.delay_ms is not None:
                parts.append(f"delay {group.delay_ms}ms")
            if parts:
                extra = f" -> {', '.join(parts)}"
        elif group.action == "fire" and group.timeout_ms > 0:
            extra = f" (wait up to {group.timeout_ms}ms)"
        name = f"{group.name}: " if group.name else ""
        return f"Group: {name}{action_label} ({logic_label}, {count} condition{'' if count == 1 else 's'}){extra}"

    def _on_select_step(self, _event):
        # The editors still show the previous selection; apply their edits to
        # those objects (by identity) before repopulating.
        if not self._apply_pending_gate_edits():
            self.status_var.set("Discarded an unsaved, invalid condition edit.")
        self._commit_previous_step_edits_if_changed()
        if not self._apply_bulk_step_edits():
            self.status_var.set("Discarded an unsaved, invalid edit to the selected steps.")
        self._bulk_step_refs = None
        # Populating isn't a user edit; suppress autosave so it can't save onto
        # the previous selection mid-populate.
        with self._autosave_suppressed():
            selection = self.tree.selection()
            if not selection:
                self._selected_step_ref = None
                self._selected_group_ref = None
                self._selected_skill_group_ref = None
                self._populate_gate_editor(None, None)
                self._set_step_panels_visible(True)
                self._set_step_form_target(None)
                self._update_toggle_step_enabled_button()
                return
            multi_steps = self._selected_step_rows()
            if len(multi_steps) > 1:
                self._populate_bulk_step_form(multi_steps)
                return
            self._set_step_fields_bulk_mode(False)
            parsed = self._parse_tree_iid(selection[0])
            if parsed is None:
                return
            group_path, step_idx, cond_idx, subcond_idx = parsed
            if step_idx is None:
                # A Section Gate header: no step fields, just its condition.
                group = self._group_at(group_path)
                self._selected_step_ref = None
                self._selected_group_ref = group
                self._selected_skill_group_ref = None
                self._set_step_panels_visible(False)
                self._populate_gate_editor(group_editor_kind(group), group)
                self.gate_editor_section.set_collapsed(False)
                self._update_toggle_step_enabled_button()
                return
            self._selected_group_ref = None
            self._set_step_panels_visible(True)
            step = self._steps_list_for(group_path)[step_idx]
            self._set_step_form_target(step)
            self._clear_form_errors()

            selected_condition = None
            selected_skill_group = None
            if cond_idx is not None:
                entry = step.conditions[cond_idx]
                if self._is_skill_group_entry(entry):
                    if subcond_idx is None:
                        selected_skill_group = entry
                    else:
                        selected_condition = entry.conditions[subcond_idx]
                else:
                    selected_condition = entry
            self._selected_skill_group_ref = selected_skill_group
            if selected_condition is not None:
                self._populate_gate_editor("condition", selected_condition, nested_in_skill_group=(subcond_idx is not None))
            elif selected_skill_group is not None:
                self._populate_gate_editor("skill_group", selected_skill_group)
            else:
                self._populate_gate_editor(None, None)
            self.step_name_var.set(step.name)
            self.step_key_var.set(step.key or "")
            self.step_delay_var.set(str(step.delay_ms))
            self.step_jitter_var.set(str(step.jitter_ms))
            self.step_hold_var.set(str(step.hold_ms))
            self.step_hold_jitter_var.set(str(step.hold_jitter_ms))
            self.step_repeat_var.set(str(step.repeat_count))
            self.step_repeat_combine_hold_var.set(step.repeat_combine_hold)
            if cond_idx is not None:
                # A condition row is selected, so always expand the editor.
                self.gate_editor_section.set_collapsed(False)
            else:
                self.gate_editor_section.set_collapsed(
                    self._section_collapse_state(step, "conditions", not step.conditions))
            self._selected_step_ref = step
            self._selected_step_core_snapshot = self._core_step_form_snapshot()
            self._update_toggle_step_enabled_button()

    # ---- editing several selected steps at once -------------------------------

    # (StringVar attr, Step field) for the fields a multi-step edit can change.
    _BULK_FIELDS = (
        ("step_delay_var", "delay_ms"), ("step_jitter_var", "jitter_ms"),
        ("step_hold_var", "hold_ms"), ("step_hold_jitter_var", "hold_jitter_ms"),
        ("step_repeat_var", "repeat_count"),
    )

    def _selected_step_rows(self):
        """The Step objects whose own rows are selected, in tree order."""
        selected = {(p[0], p[1]) for p in (self._parse_tree_iid(iid) for iid in self.tree.selection())
                    if p is not None and p[1] is not None and p[2] is None}
        return [self._steps_list_for(g)[s] for g, s in self._all_step_locations_in_order() if (g, s) in selected]

    def _populate_bulk_step_form(self, steps):
        """Shows the form for several steps: each field shows their shared value
        or is blank where they differ, and only changed fields are applied (see
        _apply_bulk_step_edits). Name and Key are disabled. Called with
        autosave suppressed."""
        self._selected_step_ref = None
        self._selected_group_ref = None
        self._selected_skill_group_ref = None
        self._populate_gate_editor(None, None)
        self._set_step_panels_visible(True)
        self._clear_form_errors()
        self._set_step_form_target(steps[0])
        self.step_fields_group.configure(
            text=f"Editing {len(steps)} Selected Steps (blank = values differ; a changed field applies to all)")
        self._set_step_fields_bulk_mode(True)
        self.step_name_var.set("")
        self.step_key_var.set("")
        for var_attr, field_name in self._BULK_FIELDS:
            values = {getattr(st, field_name) for st in steps}
            getattr(self, var_attr).set(str(values.pop()) if len(values) == 1 else "")
        combine = {st.repeat_combine_hold for st in steps}
        self.step_repeat_combine_hold_var.set(combine == {True})
        self._bulk_step_refs = list(steps)
        self._bulk_step_baseline = self._core_step_form_snapshot()
        self._update_toggle_step_enabled_button()

    def _set_step_fields_bulk_mode(self, bulk: bool):
        state = "disabled" if bulk else "normal"
        for widget_attr in ("step_name_entry", "step_key_entry", "map_step_key_btn", "capture_step_mouse_btn"):
            widget = getattr(self, widget_attr, None)
            if widget is not None:
                widget.configure(state=state)

    def _apply_bulk_step_edits(self) -> bool:
        """Applies fields changed since _populate_bulk_step_form to every bulk
        step (by identity). False, with an inline error and nothing applied,
        if a changed field is invalid."""
        steps = getattr(self, "_bulk_step_refs", None)
        if not steps:
            return True
        current = self._core_step_form_snapshot()
        baseline = self._bulk_step_baseline
        if current == baseline:
            return True
        updates, bad = {}, []
        # _BULK_FIELDS, _NUMERIC_FIELDS and snapshot items 2-6 all list
        # Delay, Jitter, Hold, Hold Jitter, Repeat in the same order.
        for idx, (_var_attr, field_name), numeric in zip(range(2, 7), self._BULK_FIELDS, _NUMERIC_FIELDS):
            entry, label = getattr(self, numeric[1]), numeric[5]
            text = current[idx].strip()
            entry.state(["!invalid"])
            if current[idx] == baseline[idx] or not text:
                continue  # untouched, or cleared -- leave each step's own value
            try:
                value = int(text)
                if value < 0 or (field_name == "repeat_count" and value < 1):
                    raise ValueError
                updates[field_name] = value
            except ValueError:
                entry.state(["invalid"])
                bad.append(label)
        if bad:
            self.step_form_error_var.set(
                f"Invalid: {', '.join(bad)} -- must be whole numbers (0 or more; Repeat 1 or more).")
            self.step_form_error_label.pack(anchor="w", pady=(4, 0))
            return False
        self.step_form_error_var.set("")
        self.step_form_error_label.pack_forget()
        if current[7] != baseline[7]:
            updates["repeat_combine_hold"] = current[7]
        for step in steps:
            for field_name, value in updates.items():
                setattr(step, field_name, value)
            location = self._find_step_location(step)
            if location is not None:
                self._update_step_row(location)
        self._bulk_step_baseline = current
        return True

    def _set_step_form_target(self, step):
        """Titles the form for `step`, or shows a placeholder prompt instead of
        the fields when no step is selected."""
        if step is None:
            self.step_fields_group.configure(text="Selected Step")
            self.step_fields_body.pack_forget()
            self.step_form_placeholder.pack(anchor="w")
            return
        kind = "Sleep" if step.key == "" else "Step"
        self.step_fields_group.configure(text=f"Editing Selected {kind} (changes save automatically)")
        self.step_form_placeholder.pack_forget()
        self.step_fields_body.pack(fill="x")

    def _section_collapse_state(self, step, key: str, default_collapsed: bool) -> bool:
        return self._section_collapse_overrides.get(id(step), {}).get(key, default_collapsed)

    def _on_section_toggled(self, key: str, collapsed: bool):
        """CollapsibleSection on_toggle (user clicks only): remembers the
        selected step's collapse choice, overriding the default."""
        selection = self.tree.selection()
        if not selection:
            return
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[1] is None:
            return
        group_path, step_idx, _cond_idx, _subcond_idx = parsed
        step = self._steps_list_for(group_path)[step_idx]
        self._section_collapse_overrides.setdefault(id(step), {})[key] = collapsed

    def _commit_previous_step_edits_if_changed(self):
        """Writes the form back onto the step it was loaded from (by identity)
        if it changed, before _on_select_step loads another row. An invalid
        edit is discarded with a status message, not a popup, since the user
        has already moved on."""
        step = self._selected_step_ref
        if step is None:
            return
        location = self._find_step_location(step)
        if location is None:
            return
        if self._core_step_form_snapshot() == self._selected_step_core_snapshot:
            return
        parsed = self._read_step_form(conditions=step.conditions, is_new_step=False,
                                       original_key=step.key, alt_key=step.alt_key, enabled=step.enabled)
        if parsed is None:
            self.status_var.set(f"Discarded an unsaved, invalid edit to '{step.name or step.key or 'a step'}'.")
            self._clear_form_errors()  # discarded, so don't leave its error showing
            return
        replace_step_fields(step, parsed)
        self._selected_step_core_snapshot = self._core_step_form_snapshot()
        self._update_step_row(location)

    def _core_step_form_snapshot(self) -> tuple:
        """The form fields' raw values, unparsed so taking a snapshot never
        triggers validation. Used for change detection."""
        return (
            self.step_name_var.get(), self.step_key_var.get(),
            self.step_delay_var.get(), self.step_jitter_var.get(),
            self.step_hold_var.get(), self.step_hold_jitter_var.get(),
            self.step_repeat_var.get(), self.step_repeat_combine_hold_var.get(),
        )

    def _read_step_form(self, conditions=None, is_new_step=True, original_key=None, alt_key=None, enabled=True):
        """Builds a Step from the form, or None if a numeric field is invalid
        (each bad field is highlighted and named in the error label).

        `conditions`, `alt_key` and `enabled` aren't on the form, so callers
        pass the existing step's values through.

        A blank Key is ambiguous (None = unassigned, "" = sleep step): for a
        new step it means None; for an existing step it stays None if it was
        None, otherwise becomes "" (clearing a key turns the step into a
        sleep)."""
        values = {}
        bad_labels = []
        for var_attr, entry_attr, parser, allow_blank, key, label in _NUMERIC_FIELDS:
            entry = getattr(self, entry_attr)
            text = getattr(self, var_attr).get().strip()
            if not text and allow_blank:
                values[key] = None
                entry.state(["!invalid"])
                continue
            try:
                values[key] = parser(text)
                entry.state(["!invalid"])
            except ValueError:
                entry.state(["invalid"])
                bad_labels.append(label)
        if bad_labels:
            self.step_form_error_var.set(f"Invalid: {', '.join(bad_labels)} -- must be whole numbers.")
            self.step_form_error_label.pack(anchor="w", pady=(4, 0))
            return None
        self.step_form_error_var.set("")
        self.step_form_error_label.pack_forget()

        key_text = self.step_key_var.get().strip()
        if key_text:
            key = key_text
        elif is_new_step:
            key = None   # a new step with no Key: not yet assigned
        else:
            key = original_key if original_key is None else ""
        step = Step(
            key=key,
            alt_key=alt_key,
            name=self.step_name_var.get().strip(),
            delay_ms=values["delay_ms"],
            jitter_ms=values["jitter_ms"],
            hold_ms=values["hold_ms"],
            hold_jitter_ms=values["hold_jitter_ms"],
            repeat_count=values["repeat_count"],
            repeat_combine_hold=self.step_repeat_combine_hold_var.get(),
            enabled=enabled,
        )
        if conditions is not None:
            step.conditions = conditions
        return step

    def _add_step(self):
        self._insert_new_step(Step(**self._NEW_STEP_DEFAULTS))

    def _add_sleep_step(self):
        """A sleep step (key "") presses nothing; it just waits delay_ms +/- jitter_ms."""
        self._insert_new_step(Step(**dict(self._NEW_STEP_DEFAULTS, key="", name="Sleep", delay_ms=500)))

    # Same values _reset_step_core_fields shows. key=None = not yet assigned
    # (skipped at runtime).
    _NEW_STEP_DEFAULTS = dict(key=None, name="Skill", delay_ms=20, jitter_ms=10, hold_ms=30,
                              hold_jitter_ms=10, repeat_count=1)

    def _insert_new_step(self, step):
        """Inserts `step` after the selected step (else at the end of the
        Section Gate in scope or the rotation), selects it and focuses its
        Name field. Never reads the form, which only edits the selected step."""
        # Save any debounced edit onto the currently selected step first.
        self._flush_pending_autosave()
        scope = self._current_group_scope()
        target_list = self._steps_list_for(scope)
        insert_at = len(target_list)
        selection = self.tree.selection()
        if len(selection) == 1:
            parsed = self._parse_tree_iid(selection[0])
            if parsed is not None and parsed[0] == scope and parsed[1] is not None:
                insert_at = parsed[1] + 1
        target_list.insert(insert_at, step)
        self._refresh_steps_tree()
        iid = self._location_iid(scope, insert_at)
        self.tree.selection_set(iid)
        self.tree.see(iid)
        self._autosave()

        def focus_name():
            # Deferred past the <<TreeviewSelect>> that shows the form for the new step.
            entry = getattr(self, "step_name_entry", None)
            if entry is not None and entry.winfo_exists():
                entry.focus_set()
                entry.select_range(0, "end")
        self.after(50, focus_name)

    def _on_copy_clicked(self):
        """Copies the selected step rows, in tree order, to a clipboard on the
        App so they can be pasted into another rotation. Gate and condition
        rows are ignored."""
        # Safe to read the selection before _apply_pending_step_edits: it
        # doesn't change editing_steps' structure or the selection.
        selection = self.tree.selection()
        selected_locations = {(g, s) for g, s, c, _sc in (self._parse_tree_iid(iid) for iid in selection)
                               if s is not None and c is None} if selection else set()
        if not selected_locations:
            messagebox.showinfo("No step selected", "Select at least one step to copy.")
            return
        # So a pending form edit is included in the copy.
        if not self._apply_pending_step_edits():
            return
        ordered = [loc for loc in self._all_step_locations_in_order() if loc in selected_locations]
        self._step_clipboard = copy.deepcopy([self._steps_list_for(g)[s] for g, s in ordered])

    def _on_paste_clicked(self):
        if not self._step_clipboard:
            messagebox.showinfo("Clipboard is empty", "Copy a step first.")
            return
        selection = self.tree.selection()
        parsed = self._parse_tree_iid(selection[0]) if selection else None
        if not self._apply_pending_step_edits():
            return
        group_path, step_idx = (parsed[0], parsed[1]) if parsed is not None else ((), None)
        target_list = self._steps_list_for(group_path)
        # No step selected (nothing, or a gate header): append to that list's end.
        insert_at = step_idx + 1 if step_idx is not None else len(target_list)
        pasted = copy.deepcopy(self._step_clipboard)  # fresh objects for each paste
        target_list[insert_at:insert_at] = pasted
        self._refresh_steps_tree()
        self.tree.selection_set(*(self._location_iid(group_path, insert_at + offset) for offset in range(len(pasted))))
        self._autosave()

    def _remove_selected_step(self):
        selection = self.tree.selection()
        if not selection:
            return
        parsed_list = [p for p in (self._parse_tree_iid(iid) for iid in selection) if p is not None]
        group_removals = {gp for gp, s, _c, _sc in parsed_list if s is None}
        if not self._confirm_group_removal(group_removals):
            return

        def under_removed_group(path) -> bool:
            """True if `path` is at or inside a group being removed."""
            return any(len(gp) <= len(path) and path[:len(gp)] == gp for gp in group_removals)

        # Skip groups, steps and conditions whose ancestor is already being removed.
        group_removals = {gp for gp in group_removals if not under_removed_group(gp[:-1])}
        step_removals = {(gp, s) for gp, s, c, _sc in parsed_list
                          if s is not None and c is None and not under_removed_group(gp)}

        # Condition Group headers are split out because removing a non-empty
        # one needs confirmation.
        skill_group_removals = {
            (gp, s, c) for gp, s, c, sc in parsed_list
            if c is not None and sc is None and (gp, s) not in step_removals and not under_removed_group(gp)
            and self._is_skill_group_entry(self._steps_list_for(gp)[s].conditions[c])}
        if not self._confirm_skill_group_removal(skill_group_removals):
            return

        condition_removals = [(gp, s, c) for gp, s, c, sc in parsed_list
                               if c is not None and sc is None and (gp, s) not in step_removals
                               and not under_removed_group(gp) and (gp, s, c) not in skill_group_removals]
        nested_condition_removals = [(gp, s, c, sc) for gp, s, c, sc in parsed_list
                                      if sc is not None and (gp, s) not in step_removals
                                      and not under_removed_group(gp) and (gp, s, c) not in skill_group_removals]

        # Nested removals first: they look up their group by cond_idx, which
        # the top-level deletions below would shift.
        nested_by_owner = {}
        for gp, s, c, sc in nested_condition_removals:
            nested_by_owner.setdefault((gp, s, c), []).append(sc)
        for (gp, s, c), sub_indices in nested_by_owner.items():
            owning_conditions = self._skill_group_children_for(gp, s, c)
            for sc in sorted(sub_indices, reverse=True):
                del owning_conditions[sc]

        conditions_by_owner = {}
        for gp, s, c in condition_removals:
            conditions_by_owner.setdefault((gp, s), []).append(c)
        for gp, s, c in skill_group_removals:      # same list/index space as plain top-level conditions
            conditions_by_owner.setdefault((gp, s), []).append(c)
        for (gp, s), cond_indices in conditions_by_owner.items():
            owning_conditions = self._steps_list_for(gp)[s].conditions
            for c in sorted(cond_indices, reverse=True):
                del owning_conditions[c]

        # Resolve every bucket's path to its list BEFORE deleting anything:
        # deleting from an outer list shifts the index paths of inner ones.
        # Each list's indices are then deleted in descending order.
        removals_by_list = {}
        for gp in group_removals:
            removals_by_list.setdefault(gp[:-1], set()).add(gp[-1])
        for gp, s in step_removals:
            removals_by_list.setdefault(gp, set()).add(s)
        resolved = [(self._steps_list_for(list_path), indices)
                    for list_path, indices in removals_by_list.items()]
        for items, indices in resolved:
            for idx in sorted(indices, reverse=True):
                del items[idx]

        self._refresh_steps_tree()
        self._autosave()

    def _confirm_skill_group_removal(self, skill_group_removals) -> bool:
        """True to proceed removing these Condition Groups: none contain
        conditions, or the user confirmed."""
        if not skill_group_removals:
            return True
        total_nested = sum(len(self._skill_group_at(gp, s, c).conditions) for gp, s, c in skill_group_removals)
        if not total_nested:
            return True
        return messagebox.askyesno(
            "Remove Condition Group",
            f"Remove {len(skill_group_removals)} condition group(s) and the {total_nested} "
            f"condition(s) inside them?", danger=True)

    def _confirm_group_removal(self, group_removals) -> bool:
        """True to proceed removing these Section Gates: none contain steps at
        any depth, or the user confirmed."""
        if not group_removals:
            return True
        total_nested_steps = sum(
            sum(1 for _ in iter_steps(self._group_at(gp).entries)) for gp in group_removals)
        if not total_nested_steps:
            return True
        return messagebox.askyesno(
            "Remove Section Gate",
            f"Remove {len(group_removals)} section gate(s) and the {total_nested_steps} "
            f"step(s) nested inside them (including any nested section gates)?", danger=True)

    def _move_step_up(self):
        self._move_selected(-1)

    def _move_step_down(self):
        self._move_selected(1)

    def _move_selected(self, direction: int):
        """Moves the selected row up (-1) or down (1) within the list that
        contains it (a gate header moves within its parent list)."""
        selection = self.tree.selection()
        if not selection:
            return
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None:
            return
        # Apply pending form edits first so moving doesn't discard them.
        if not self._apply_pending_step_edits():
            return
        group_path, step_idx, cond_idx, subcond_idx = parsed
        if subcond_idx is not None:
            items, idx = self._skill_group_children_for(group_path, step_idx, cond_idx), subcond_idx
        elif cond_idx is not None:
            items, idx = self._steps_list_for(group_path)[step_idx].conditions, cond_idx
        elif step_idx is not None:
            items, idx = self._steps_list_for(group_path), step_idx
        else:
            items, idx = self._steps_list_for(group_path[:-1]), group_path[-1]
        new_idx = idx + direction
        if not (0 <= new_idx < len(items)):
            return
        items[idx], items[new_idx] = items[new_idx], items[idx]
        self._refresh_steps_tree()
        if subcond_idx is not None:
            new_iid = self._location_iid(group_path, step_idx, cond_idx, new_idx)
        elif cond_idx is not None:
            new_iid = self._location_iid(group_path, step_idx, new_idx)
        elif step_idx is not None:
            new_iid = self._location_iid(group_path, new_idx)
        else:
            new_iid = self._location_iid(group_path[:-1] + (new_idx,), None)
        self.tree.selection_set(new_iid)
        self._autosave()
