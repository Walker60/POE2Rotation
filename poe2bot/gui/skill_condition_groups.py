from poe2bot.models import SkillConditionGroup


class SkillConditionGroupsMixin:
    """SkillConditionGroups ("Condition Group" in the UI): several of one
    step's Conditions combined by an All/Any rule, stored inline in that
    step's .conditions. Conditions inside one are added/recaptured by
    ConditionsMixin; the group's own fields are edited in GateEditorMixin's
    detail editor. Mixed into App."""

    def _selected_skill_group_location(self):
        """(group_path, step_idx, cond_idx) if exactly one Condition Group
        header row is selected, else None."""
        selection = self.tree.selection()
        if len(selection) != 1:
            return None
        parsed = self._parse_tree_iid(selection[0])
        if parsed is None or parsed[1] is None or parsed[2] is None or parsed[3] is not None:
            return None
        group_path, step_idx, cond_idx, _subcond_idx = parsed
        entry = self._steps_list_for(group_path)[step_idx].conditions[cond_idx]
        return (group_path, step_idx, cond_idx) if self._is_skill_group_entry(entry) else None

    def _on_add_skill_condition_group_clicked(self):
        """Appends an empty Condition Group to the step in scope and selects
        it. An empty group has no effect until conditions are added to it."""
        location = self._selected_owning_step_location()
        if location is None:
            return
        group_path, step_idx = location
        conditions = self._steps_list_for(group_path)[step_idx].conditions
        conditions.append(SkillConditionGroup())
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path, step_idx, len(conditions) - 1))
        self._autosave()
