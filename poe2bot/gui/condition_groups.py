from poe2bot.gui import dialogs as messagebox
from poe2bot.gui.gate_editor import group_editor_kind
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

    def _on_add_image_while_clicked(self):
        self._capture_condition("image", lambda c: self._append_condition_group(c, kind="while"))

    def _on_add_pixel_while_clicked(self):
        self._capture_condition("pixel", lambda c: self._append_condition_group(c, kind="while"))

    def _on_add_else_clicked(self):
        """Adds an Else directly after the selected Section Gate (If), at its level."""
        group_path = self._selected_group_location()
        group = self._group_at(group_path) if group_path else None
        if group is None or group.kind != "if":
            messagebox.showinfo("Select an If first",
                                "Select the Section Gate (If) this Else belongs to, then Add > Else. "
                                "The Else runs when that gate's condition did not pass.")
            return
        siblings = self._steps_list_for(group_path[:-1])
        index = group_path[-1] + 1
        if index < len(siblings) and isinstance(siblings[index], ConditionGroup) and siblings[index].kind == "else":
            messagebox.showinfo("Already has an Else", "That gate already has an Else. For more branches, "
                                "put another Section Gate inside the Else.")
            return
        siblings.insert(index, ConditionGroup(kind="else"))
        self._refresh_steps_tree()
        self.tree.selection_set(self._location_iid(group_path[:-1] + (index,), None))
        self._autosave()

    def _append_condition_group(self, condition: Condition, kind: str = "if"):
        """Appends a new ConditionGroup at the top level, regardless of the
        selection, and selects it so the detail editor shows it."""
        group_path = (len(self.editing_steps),)
        self.editing_steps.append(ConditionGroup(condition=condition, kind=kind))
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
            self._populate_gate_editor(group_editor_kind(group), group)
            self._autosave()
        return replace

    # ---- extra checks ("x or y") ----------------------------------------------

    def _refresh_extra_check_list(self, select: int = None):
        """Reloads the "Also check" list from the shown gate's extra_conditions."""
        group = self._gate_editor_obj
        self.gate_extra_list.delete(0, "end")
        for extra in group.extra_conditions:
            self.gate_extra_list.insert(
                "end", self._condition_summary(extra).split("] ", 1)[-1])
        if select is not None and 0 <= select < len(group.extra_conditions):
            self.gate_extra_list.selection_set(select)

    def _on_add_extra_check_clicked(self, match_type: str):
        group = self._gate_editor_obj

        def add(condition: Condition):
            group.extra_conditions.append(condition)
            self._refresh_extra_check_list(select=len(group.extra_conditions) - 1)
            self._autosave()
        self._capture_condition(match_type, add)

    def _selected_extra_check_index(self):
        selection = self.gate_extra_list.curselection()
        return selection[0] if selection else None

    def _on_toggle_extra_check_not_clicked(self):
        index = self._selected_extra_check_index()
        if index is None:
            return
        extra = self._gate_editor_obj.extra_conditions[index]
        extra.negate = not extra.negate
        self._refresh_extra_check_list(select=index)
        self._autosave()

    def _on_remove_extra_check_clicked(self):
        index = self._selected_extra_check_index()
        if index is None:
            return
        del self._gate_editor_obj.extra_conditions[index]
        self._refresh_extra_check_list()
        self._autosave()
