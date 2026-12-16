from poe2bot.gui import dialogs as messagebox
from poe2bot.gui.action_labels import (
    GROUP_CONDITION_ACTION_LABELS, SKILL_GROUP_ACTION_LABELS, STEP_CONDITION_ACTION_LABELS,
    WHILE_CONDITION_ACTION_LABELS,
)
from poe2bot.models import ConditionGroup

# Action labels (and label -> action lookup) for each editor `kind`.
_LABELS_BY_KIND = {
    "condition": STEP_CONDITION_ACTION_LABELS,
    "skill_group": SKILL_GROUP_ACTION_LABELS,
    "rotation_group": GROUP_CONDITION_ACTION_LABELS,
    "while_group": WHILE_CONDITION_ACTION_LABELS,
    "else_group": GROUP_CONDITION_ACTION_LABELS,   # unused: an Else has no condition to edit
}
_ACTION_BY_LABEL_BY_KIND = {
    kind: {label: action for action, label in labels.items()} for kind, labels in _LABELS_BY_KIND.items()
}

_KIND_CAPTIONS = {
    None: "Nothing selected -- select a condition, condition group or section gate in the list above, "
          "or use Add.",
    "condition": "Selected: Condition",
    "skill_group": "Selected: Condition Group",
    "rotation_group": "Selected: Section Gate",
    "while_group": "Selected: While Loop",
    "else_group": "Selected: Else -- runs its steps when the If just above it did not pass. "
                  "Nothing to configure.",
}

_GROUP_EDITOR_KINDS = {"if": "rotation_group", "while": "while_group", "else": "else_group"}


def group_editor_kind(group) -> str:
    """The detail-editor `kind` for a ConditionGroup of any control-flow kind."""
    return _GROUP_EDITOR_KINDS.get(group.kind, "rotation_group")


class GateEditorMixin:
    """The Conditions section's shared detail editor (Name/Action/Negate or
    Match Logic/Timeout or Hold+Delay/Confidence/Match line) for whichever
    single item is selected. `kind` says what it is showing: None (nothing
    editable), "condition" (a Condition, possibly inside a Condition Group),
    "skill_group" (a SkillConditionGroup, "Condition Group" in the UI) or
    "rotation_group" (a ConditionGroup, "Section Gate" in the UI). The Add ▾
    menu's handlers live in ConditionsMixin, SkillConditionGroupsMixin and
    ConditionGroupsMixin. Mixed into App."""

    def _set_step_panels_visible(self, visible: bool):
        """Shows the Selected Step form, or hides it while a Section Gate row
        is selected (a gate has no Key/Delay/Hold/Repeat). The Conditions
        section itself always stays visible."""
        if visible:
            self.step_fields_group.pack(fill="x", pady=(0, 6))
        else:
            self.step_fields_group.pack_forget()

    # ---- Test Match (dispatches to whichever kind is currently selected) ----

    def _on_gate_test_match_clicked(self):
        """Tests whether the selected condition or gate matches right now. A
        Timer condition (needs a running rotation) or a Condition Group (no
        single match) gets an explanatory message instead."""
        location = self._selected_condition_location()
        if location is not None:
            condition = self._condition_at(*location)
            if condition.match_type == "timer":
                self._show_gate_info(
                    "Can't test a Timer condition",
                    "A Timer condition matches based on seconds since this step's own last fire -- "
                    "there's no rotation running right now to measure that against. Use Test Run "
                    "and watch the Activity window instead.")
                return
            self._show_test_match_result(condition, on_set_confidence=self._set_gate_confidence)
            return
        group_path = self._selected_group_location()
        if group_path is not None:
            self._show_test_match_result(self._group_at(group_path).condition,
                                         on_set_confidence=self._set_gate_confidence)
            return
        if self._selected_skill_group_location() is not None:
            self._show_gate_info(
                "Can't test a Condition Group",
                "A Condition Group combines several of its own child conditions -- select one "
                "of them to test individually, or use Test Run and watch the Activity window.")
            return
        self._show_gate_info(
            "No condition selected", "Select a condition or section gate in the list first.")

    def _set_gate_confidence(self, value: float):
        """Test Match's "Set Confidence": goes through the Confidence field so
        it's applied and saved like a typed edit."""
        self.gate_confidence_var.set(f"{value:.2f}")
        self._flush_pending_autosave()

    @staticmethod
    def _show_gate_info(title: str, message: str):
        messagebox.showinfo(title, message)

    # ---- populate (selection -> form) ------------------------------------------

    def _populate_gate_editor(self, kind, obj, *, nested_in_skill_group: bool = False):
        """Fills the detail editor from `obj` of `kind`, or blanks it when
        kind is None. `nested_in_skill_group` shows a hint that the condition's
        Action/Timeout/Hold/Delay are ignored in favour of its group's.
        Autosave is suppressed so populating can't save onto the previously
        shown object."""
        with self._autosave_suppressed():
            self._gate_editor_kind = kind
            self._gate_editor_obj = obj
            self._gate_editor_nested = nested_in_skill_group
            self.gate_kind_var.set(_KIND_CAPTIONS[kind])
            labels = _LABELS_BY_KIND.get(kind, STEP_CONDITION_ACTION_LABELS)
            self.gate_action_combo.config(values=list(labels.values()))

            if kind in ("rotation_group", "while_group"):
                condition = obj.condition
                self.gate_name_var.set(condition.name)
                self.gate_action_var.set(labels.get(condition.action, labels["fire"]))
                self.gate_negate_var.set(condition.negate)
                self.gate_match_logic_var.set("Any" if obj.match_logic == "any" else "All")
                self.gate_confidence_var.set(f"{condition.confidence:.2f}")
                self.gate_match_summary_var.set(self._condition_summary(condition))
            elif kind == "skill_group":
                self.gate_name_var.set(obj.name)
                self.gate_action_var.set(labels.get(obj.action, labels["fire"]))
                self.gate_match_logic_var.set("All" if obj.match_logic == "all" else "Any")
                self.gate_timeout_var.set(str(obj.timeout_ms))
                self.gate_hold_var.set("" if obj.hold_ms is None else str(obj.hold_ms))
                self.gate_delay_var.set("" if obj.delay_ms is None else str(obj.delay_ms))
            elif kind == "condition":
                self.gate_name_var.set(obj.name)
                self.gate_action_var.set(labels.get(obj.action, labels["fire"]))
                self.gate_negate_var.set(obj.negate)
                self.gate_timeout_var.set(str(obj.timeout_ms))
                self.gate_hold_var.set("" if obj.hold_ms is None else str(obj.hold_ms))
                self.gate_delay_var.set("" if obj.delay_ms is None else str(obj.delay_ms))
                self.gate_confidence_var.set(f"{obj.confidence:.2f}")
                self.gate_match_summary_var.set(self._condition_summary(obj))
            else:
                self.gate_name_var.set("")
                self.gate_action_var.set(labels["fire"])
                self.gate_negate_var.set(False)
                self.gate_match_logic_var.set("All")
                self.gate_timeout_var.set("0")
                self.gate_hold_var.set("")
                self.gate_delay_var.set("")
                self.gate_match_summary_var.set("(nothing selected)")
            self._clear_gate_form_error()
            self._refresh_gate_extra_visibility()

    def _refresh_gate_extra_visibility(self):
        """Shows only the fields that apply to the current `kind` and Action.
        A Condition Group has no Negate (each child has its own), and a
        Section Gate never uses Wait Timeout or Hold/Delay."""
        kind = self._gate_editor_kind
        action = _ACTION_BY_LABEL_BY_KIND.get(kind, {}).get(self.gate_action_var.get(), "fire")

        self.gate_negate_check.pack_forget()
        self.gate_match_logic_frame.pack_forget()
        self.gate_timeout_frame.pack_forget()
        self.gate_hold_frame.pack_forget()
        self.gate_summary_row.pack_forget()
        self.gate_nested_hint_label.pack_forget()
        self.gate_extra_frame.pack_forget()

        if kind in ("condition", "rotation_group", "while_group"):
            self.gate_negate_check.pack(side="left")
        if kind in ("skill_group", "rotation_group", "while_group"):
            self.gate_match_logic_frame.pack(side="left")
        if kind in ("condition", "skill_group"):
            if action == "fire":
                self.gate_timeout_frame.pack(side="left")
            elif action == "hold":
                self.gate_hold_frame.pack(side="left")
        if kind in ("condition", "rotation_group", "while_group"):
            self.gate_summary_row.pack(fill="x", pady=(6, 0))
            self._refresh_gate_match_buttons()
            if kind in ("rotation_group", "while_group"):
                self.gate_extra_frame.pack(fill="x", pady=(8, 0), after=self.gate_summary_row.winfo_children()[-1])
                self._refresh_extra_check_list()
        if kind == "condition" and self._gate_editor_nested:
            self.gate_nested_hint_label.pack(anchor="w", pady=(4, 0))

    def _refresh_gate_match_buttons(self):
        """Shows only the Match-row buttons that apply to the selected
        condition: Recapture Image/Pixel always (also how a condition
        switches type), Edit Timer for a step's timer condition, and Set
        Search Area/Use Exact Spot for an image condition (Use Exact Spot
        only when it currently searches an area)."""
        kind, obj = self._gate_editor_kind, self._gate_editor_obj
        condition = obj.condition if kind in ("rotation_group", "while_group") else obj
        for btn in self.gate_match_buttons:
            btn.pack_forget()
        self.gate_confidence_frame.pack_forget()
        if condition is None:
            return
        if condition.match_type in ("image", "pixel"):
            self.gate_confidence_frame.pack(side="left", padx=(16, 0))
        shown = [self.gate_recapture_image_btn, self.gate_recapture_pixel_btn]
        if kind == "condition" and condition.match_type == "timer":
            shown.insert(0, self.gate_edit_timer_btn)
        if condition.match_type == "image" and condition.template:
            shown.append(self.gate_set_search_area_btn)
            if condition.search_mode == "area":
                shown.append(self.gate_clear_search_area_btn)
        for btn in shown:
            btn.pack(side="left", padx=(0, 4))

    def _on_gate_action_changed(self, _event=None):
        self._refresh_gate_extra_visibility()

    # ---- apply (form -> selection) ----------------------------------------------

    def _apply_pending_gate_edits(self) -> bool:
        """Applies the editor's fields to the object it is SHOWING (found by
        identity), not whatever the tree selection points at now:
        <<TreeviewSelect>> is asynchronous, so the selection may already be on
        another row. True if applied or nothing to apply; False on invalid
        input, shown inline (not a popup) since this runs on every keystroke."""
        found = self._find_gate_editor_location()
        if found is None:
            return True
        kind, location = found
        if kind == "condition":
            return self._apply_pending_condition_fields(location)
        if kind == "skill_group":
            return self._apply_pending_skill_group_fields(location[:3])
        if kind == "else_group":
            return True
        return self._apply_pending_rotation_group_fields(location)

    def _find_gate_editor_location(self):
        """(kind, location) of _gate_editor_obj, found by identity: a 4-tuple
        for "condition"/"skill_group" (the group uses the first three items),
        a group_path for "rotation_group". None if nothing is shown or it was
        removed."""
        obj = getattr(self, "_gate_editor_obj", None)
        if obj is None or self._gate_editor_kind is None:
            return None

        def search(entries, path):
            for i, entry in enumerate(entries):
                if isinstance(entry, ConditionGroup):
                    if entry is obj:
                        return group_editor_kind(entry), path + (i,)
                    found = search(entry.entries, path + (i,))
                    if found is not None:
                        return found
                    continue
                for c, cond_entry in enumerate(entry.conditions):
                    if cond_entry is obj:
                        kind = "skill_group" if self._is_skill_group_entry(cond_entry) else "condition"
                        return kind, (path, i, c, None)
                    if self._is_skill_group_entry(cond_entry):
                        for k, child in enumerate(cond_entry.conditions):
                            if child is obj:
                                return "condition", (path, i, c, k)
            return None
        found = search(self.editing_steps, ())
        if found is None or found[0] != self._gate_editor_kind:
            return None
        return found

    def _apply_gate_numeric_fields(self):
        """(timeout_ms, hold_ms, delay_ms) from the Wait Timeout/Hold/Delay
        fields, or None after showing an inline error."""
        try:
            timeout_ms = int(self.gate_timeout_var.get() or 0)
            hold_text = self.gate_hold_var.get().strip()
            delay_text = self.gate_delay_var.get().strip()
            hold_ms = int(hold_text) if hold_text else None
            delay_ms = int(delay_text) if delay_text else None
        except ValueError:
            self._show_gate_form_error(
                "Wait timeout, Hold override, and Delay override must be whole numbers "
                "(Hold/Delay may be left blank).")
            return None
        if timeout_ms < 0 or (hold_ms is not None and hold_ms < 0) or (delay_ms is not None and delay_ms < 0):
            self._show_gate_form_error("Wait timeout, Hold override, and Delay override cannot be negative.")
            return None
        self._clear_gate_form_error()
        return timeout_ms, hold_ms, delay_ms

    def _parse_gate_confidence(self, condition):
        """The Confidence field for an image/pixel `condition` (a timer keeps
        its value), or None (inline error shown) unless 0 < value <= 1."""
        if condition.match_type not in ("image", "pixel"):
            return condition.confidence
        try:
            confidence = float(self.gate_confidence_var.get())
        except ValueError:
            confidence = None
        if confidence is None or not 0 < confidence <= 1:
            self._show_gate_form_error("Confidence must be a number above 0 and at most 1 (e.g. 0.9).")
            return None
        return confidence

    def _apply_pending_condition_fields(self, location) -> bool:
        parsed = self._apply_gate_numeric_fields()
        if parsed is None:
            return False
        timeout_ms, hold_ms, delay_ms = parsed
        condition = self._condition_at(*location)
        confidence = self._parse_gate_confidence(condition)
        if confidence is None:
            return False
        condition.confidence = confidence
        condition.name = self.gate_name_var.get().strip()
        condition.negate = self.gate_negate_var.get()
        condition.action = _ACTION_BY_LABEL_BY_KIND["condition"].get(self.gate_action_var.get(), "fire")
        condition.timeout_ms = timeout_ms
        condition.hold_ms = hold_ms
        condition.delay_ms = delay_ms
        self._update_condition_row(*location)
        return True

    def _apply_pending_skill_group_fields(self, location) -> bool:
        parsed = self._apply_gate_numeric_fields()
        if parsed is None:
            return False
        timeout_ms, hold_ms, delay_ms = parsed
        group_path, step_idx, cond_idx = location
        group = self._skill_group_at(group_path, step_idx, cond_idx)
        group.name = self.gate_name_var.get().strip()
        group.action = _ACTION_BY_LABEL_BY_KIND["skill_group"].get(self.gate_action_var.get(), "fire")
        group.match_logic = "all" if self.gate_match_logic_var.get() == "All" else "any"
        group.timeout_ms = timeout_ms
        group.hold_ms = hold_ms
        group.delay_ms = delay_ms
        self._update_skill_group_row(group_path, step_idx, cond_idx)
        return True

    def _apply_pending_rotation_group_fields(self, group_path) -> bool:
        """Only Confidence can be invalid here (Name/Action/Negate can't be)."""
        condition = self._group_at(group_path).condition
        confidence = self._parse_gate_confidence(condition)
        if confidence is None:
            return False
        self._clear_gate_form_error()
        condition.confidence = confidence
        condition.name = self.gate_name_var.get().strip()
        self._group_at(group_path).match_logic = "any" if self.gate_match_logic_var.get() == "Any" else "all"
        condition.negate = self.gate_negate_var.get()
        condition.action = _ACTION_BY_LABEL_BY_KIND[self._gate_editor_kind].get(self.gate_action_var.get(), "fire")
        self._update_group_row(group_path)
        return True

    def _show_gate_form_error(self, message: str):
        self.gate_form_error_var.set(message)
        self.gate_form_error_label.pack(anchor="w", pady=(4, 0))

    def _clear_gate_form_error(self):
        self.gate_form_error_var.set("")
        self.gate_form_error_label.pack_forget()
