from poe2bot.models import Condition, ConditionGroup


class ConditionGroupsMixin:
    """Rotation-level ConditionGroups ("Section Gate" in the UI): adding one
    (always appended at the top level; nesting is done only by drag-and-drop,
    see drag_drop.py) and recapturing its match. Its Name/Action/Negate
    fields are edited in GateEditorMixin's detail editor. Mixed into App."""

    def _selected_group_location(self):
        """group_path of the single selected Section Gate header row, else None."""
        selection = self.tree.selection()
        if len(selection) != 1:
            return None
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[1] is not None:
            return None
        return parsed[0]

    def _on_add_image_condition_group_clicked(self):
        """Adds a new top-level Section Gate (never recaptures an existing one)."""
        self._capture_condition("image", self._append_condition_group)

    def _on_add_pixel_condition_group_clicked(self):
        self._capture_condition("pixel", self._append_condition_group)

    def _append_condition_group(self, condition: Condition):
        """Appends a new ConditionGroup at the top level, regardless of the
        selection, and selects it so the detail editor shows it."""
        group_path = (len(self.editing_steps),)
        self.editing_steps.append(ConditionGroup(condition=condition))
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path, None))
        self._autosave()

    # ---- recapturing a group's match ------------------------------------------

    def _on_group_row_double_click(self, group_path):
        """Recaptures the group's match with its current match_type
        (dispatched from ConditionsMixin._on_tree_double_click)."""
        condition = self._group_at(group_path).condition
        self._capture_condition(condition.match_type, self._replacing_group_condition_applier(group_path),
                                default_confidence=condition.confidence,
                                current_search_region=self._current_search_region(condition))

    def _replacing_group_condition_applier(self, group_path):
        """Returns a function that installs a recaptured Condition as the
        group's condition, keeping Name/Action/Negate: recapturing changes
        what is matched, not what happens on a match."""
        group = self._group_at(group_path)
        condition = group.condition

        def replace(new_condition: Condition):
            new_condition.name = condition.name
            new_condition.negate = condition.negate
            new_condition.action = condition.action
            group.condition = new_condition
            self._refresh_steps_tree()
            self.tree.selection_set(self._location_iid(group_path, None))
            self._populate_gate_editor("rotation_group", group)
            self._autosave()
        return replace
