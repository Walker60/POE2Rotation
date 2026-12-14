from tkinter import ttk

from poe2bot.gui import theme

from poe2bot.models import MAX_GROUP_NESTING_DEPTH, ConditionGroup


class DragDropMixin:
    """Drag-and-drop reordering and reparenting in the step Treeview. Mixed
    into App; rows are addressed by StepEditorMixin's (group_path, step_idx,
    cond_idx, subcond_idx) tuples.

    A drag set is one uniform kind (see _is_valid_drag_set): Section Gates
    sharing a parent list, steps sharing a parent list, Condition Group
    headers sharing an owning step (reorder only, within that step), or plain
    conditions sharing one immediate list. Steps and gates can move between
    lists; conditions can move into/out of Condition Groups within the same
    step.

    When dropping a step, gate or condition, a hovered group header (Section
    Gate or Condition Group) has three zones (_hover_zone): the middle nests the dragged rows inside as its first
    children; the top/bottom quarters place them as siblings before/after it.
    The edge zones are what let a row be dragged back out to a shallower
    level even when the only row to hover is a group. Gate nesting refuses
    cycles and anything past MAX_GROUP_NESTING_DEPTH.

    ttk.Treeview's class binding collapses a multi-selection on Button-1
    before any motion, so the press handler (which runs first) captures the
    drag set and returns "break" when the pressed row is already selected;
    release redoes the plain-click selection if no drag happened. Presses on
    the expand/collapse arrow are left alone.

    The tree is only rebuilt at release, since a rebuild mid-drag would
    invalidate the iids captured at press.
    """

    def _drop_target_color(self) -> str:
        return theme.PALETTE["drop_target"]

    def _sorted_locations(self, iids):
        """Parses iids into locations, sorted with None before any int (a raw
        selection may mix depths before _is_valid_drag_set rejects it)."""
        locations = [p for p in (self._parse_tree_iid(iid) for iid in iids) if p is not None]
        return sorted(locations, key=lambda p: (
            p[0], -1 if p[1] is None else p[1], -1 if p[2] is None else p[2], -1 if p[3] is None else p[3]))

    def _sibling_iid(self, container_path, local_index: int) -> str:
        """The iid of the entry (step or group) at `local_index` in
        _steps_list_for(container_path)."""
        entry = self._steps_list_for(container_path)[local_index]
        return (self._location_iid(container_path + (local_index,), None) if isinstance(entry, ConditionGroup)
                else self._location_iid(container_path, local_index))

    def _is_valid_drag_set(self, candidate) -> bool:
        if not candidate:
            return False
        group_entries = [c for c in candidate if c[1] is None]
        cond_entries = [c for c in candidate if c[2] is not None]
        step_entries = [c for c in candidate if c[1] is not None and c[2] is None]
        if sum(bool(kind) for kind in (group_entries, cond_entries, step_entries)) > 1:
            return False  # mixed groups + steps + conditions
        if group_entries:
            return len({gp[:-1] for gp, _s, _c, _sc in group_entries}) == 1  # all groups sharing the same current parent
        if step_entries:
            return len({gp for gp, _s, _c, _sc in candidate}) == 1  # all steps sharing the same current parent
        # Condition Group headers and plain conditions can't be dragged together.
        skill_group_rows = [c for c in cond_entries if c[3] is None
                             and self._is_skill_group_entry(self._condition_entry_at(c[0], c[1], c[2]))]
        leaf_rows = [c for c in cond_entries if c not in skill_group_rows]
        if skill_group_rows and leaf_rows:
            return False
        if skill_group_rows:
            return len({(gp, s) for gp, s, _c, _sc in skill_group_rows}) == 1  # same owning step

        def container_key(gp, s, c, sc):
            return (gp, s, None) if sc is None else (gp, s, c)
        return len({container_key(*loc) for loc in leaf_rows}) == 1  # same immediate list

    @staticmethod
    def _path_within(path, ancestor_candidates) -> bool:
        """True if `path` equals or is inside any of `ancestor_candidates`
        (used to stop a group being dropped into its own subtree)."""
        return any(len(a) <= len(path) and path[:len(a)] == a for a in ancestor_candidates)

    @classmethod
    def _group_subtree_depth(cls, group) -> int:
        """Depth of ConditionGroups in `group`'s subtree, counting itself as 1,
        so the nesting cap also covers groups nested inside a dragged one."""
        nested = [e for e in group.entries if isinstance(e, ConditionGroup)]
        return 1 + max((cls._group_subtree_depth(e) for e in nested), default=0)

    @staticmethod
    def _fits_nesting_cap(container_path, max_dragged_depth: int) -> bool:
        """True if dropping the dragged group(s) into `container_path` keeps
        their whole subtree within MAX_GROUP_NESTING_DEPTH."""
        return len(container_path) + max_dragged_depth <= MAX_GROUP_NESTING_DEPTH

    def _row_is_after(self, row_iid: str, event_y: int) -> bool:
        """True if `event_y` is in the bottom half of `row_iid` (drop after it).
        False if the row has no bbox (scrolled out of view)."""
        bbox = self.tree.bbox(row_iid)
        return bool(bbox) and event_y >= bbox[1] + bbox[3] / 2

    def _blank_space_edge_target(self, event_y: int, count: int, iid_at):
        """(edge_iid, local_index, after) for a blank-space drop above the first
        or below the last of `count` rows (iid_at(i) gives each row's iid).
        None if count is 0 or the pointer is not clearly past either end."""
        if not count:
            return None
        first_iid, last_iid = iid_at(0), iid_at(count - 1)
        first_bbox, last_bbox = self.tree.bbox(first_iid), self.tree.bbox(last_iid)
        if first_bbox and event_y < first_bbox[1]:
            return first_iid, 0, False
        if last_bbox and event_y >= last_bbox[1] + last_bbox[3]:
            return last_iid, count - 1, True
        return None

    def _hover_zone(self, row_iid: str, event_y: int) -> str:
        """Returns "before"/"after" for the top/bottom quarter of a group header row
        (sibling drop), "into" for the middle half or when there's no bbox
        (nest inside). See the class docstring."""
        bbox = self.tree.bbox(row_iid)
        if not bbox:
            return "into"
        _left, top, _width, height = bbox
        offset = event_y - top
        if offset < height * 0.25:
            return "before"
        if offset > height * 0.75:
            return "after"
        return "into"

    def _on_tree_press(self, event):
        if self.tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            # The expand/collapse arrow: not a drag, and no "break", which
            # would swallow Tk's native toggle on an already-selected row.
            self._drag_candidate = None
            return
        if event.state & 0x0005:  # Shift (0x1) or Control (0x4) held -- leave extend/toggle select alone
            self._drag_candidate = None
            return
        self._drag_start_xy = (event.x, event.y)
        self._drag_active = False
        self._drop_target_iid = None
        row = self.tree.identify_row(event.y)
        if not row:
            self._drag_candidate = None
            return
        current_selection = self.tree.selection()
        if row in current_selection:
            candidate = self._sorted_locations(current_selection)
            if self._is_valid_drag_set(candidate):
                self._drag_candidate = candidate
                self.tree.focus_set()
                self.tree.focus(row)
                return "break"
            self._drag_candidate = None
            return
        parsed = self._parse_tree_iid(row)
        self._drag_candidate = [parsed] if parsed is not None else None

    def _set_drop_target_tag(self, iid, present: bool):
        """Adds/removes only the "drop_target" tag, keeping other tags such as
        "step_disabled"."""
        tags = set(self.tree.item(iid, "tags"))
        if present:
            tags.add("drop_target")
        else:
            tags.discard("drop_target")
        self.tree.item(iid, tags=tuple(tags))

    def _on_tree_motion(self, event):
        if not self._drag_candidate:
            return
        if not self._drag_active:
            if abs(event.x - self._drag_start_xy[0]) < 4 and abs(event.y - self._drag_start_xy[1]) < 4:
                return
            self._drag_active = True
        target = self._resolve_drop_target(event, self._drag_candidate)
        new_target_iid = target[0] if target is not None else None
        if new_target_iid != self._drop_target_iid:
            if self._drop_target_iid is not None:
                self._set_drop_target_tag(self._drop_target_iid, False)
            if new_target_iid is not None:
                self._set_drop_target_tag(new_target_iid, True)
            self._drop_target_iid = new_target_iid

    def _on_tree_release(self, event):
        if self._drop_target_iid is not None:
            self._set_drop_target_tag(self._drop_target_iid, False)
            self._drop_target_iid = None
        candidate = self._drag_candidate
        self._drag_candidate = None
        if not candidate:
            return
        if not self._drag_active:
            # A plain click: redo the click-to-select the press handler suppressed.
            row = self.tree.identify_row(event.y)
            if row:
                self.tree.selection_set(row)
                self.tree.focus(row)
            return
        self._drag_active = False
        # When the dragged rows are the current selection, apply the pending form
        # edit first so it isn't lost. Otherwise the form may belong to another
        # row, so leave it alone.
        expected_iids = {self._location_iid(g, s, c, sc) for g, s, c, sc in candidate}
        if expected_iids == set(self.tree.selection()) and not self._apply_pending_step_edits():
            return
        target = self._resolve_drop_target(event, candidate)
        if target is None:
            return
        dragging_cond_slot = candidate[0][2] is not None
        dragging_groups = candidate[0][1] is None
        if dragging_cond_slot:
            is_skill_group_drag = candidate[0][3] is None and self._is_skill_group_entry(
                self._condition_entry_at(candidate[0][0], candidate[0][1], candidate[0][2]))
            if is_skill_group_drag:
                self._apply_skill_group_reorder(candidate, target)
            else:
                self._apply_condition_move(candidate, target)
        elif dragging_groups:
            _highlight_iid, dest_container_path, target_index, after = target
            parent_path = candidate[0][0][:-1]
            source_list = self._steps_list_for(parent_path)
            dest_list = self._steps_list_for(dest_container_path)
            dragged_indices = sorted(gp[-1] for gp, _s, _c, _sc in candidate)
            start = self._move_items(source_list, dragged_indices, dest_list, target_index, after)
            dest_container_path = _path_after_removal(dest_container_path, parent_path, dragged_indices)
            self._refresh_steps_tree()
            self.tree.selection_set(*(self._location_iid(dest_container_path + (start + k,), None)
                                       for k in range(len(dragged_indices))))
        else:
            _highlight_iid, dest_container_path, target_index, after = target
            source_group = candidate[0][0]
            source_list = self._steps_list_for(source_group)
            dest_list = self._steps_list_for(dest_container_path)
            dragged_indices = sorted(s for _g, s, _c, _sc in candidate)
            start = self._move_items(source_list, dragged_indices, dest_list, target_index, after)
            dest_container_path = _path_after_removal(dest_container_path, source_group, dragged_indices)
            self._refresh_steps_tree()
            self.tree.selection_set(*(self._location_iid(dest_container_path, start + k)
                                       for k in range(len(dragged_indices))))
        self._autosave()

    def _apply_skill_group_reorder(self, candidate, target):
        """Reorders Condition Group header rows within their step's .conditions."""
        _highlight_iid, _dest, target_index, after = target
        group_path, step_idx = candidate[0][0], candidate[0][1]
        conditions = self._steps_list_for(group_path)[step_idx].conditions
        dragged_indices = sorted(c for _g, _s, c, _sc in candidate)
        start = self._move_items(conditions, dragged_indices, conditions, target_index, after)
        self._refresh_steps_tree()
        self.tree.selection_set(*(self._location_iid(group_path, step_idx, start + k)
                                   for k in range(len(dragged_indices))))

    def _apply_condition_move(self, candidate, target):
        """Moves plain Conditions within the same step: a reorder, or into/out
        of a Condition Group. The target's second slot is dest_cond_idx (None
        = the step's top level, int = inside the group at that cond_idx)."""
        _highlight_iid, dest_cond_idx, target_index, after = target
        group_path, step_idx = candidate[0][0], candidate[0][1]
        src_cond_idx, src_subcond_idx = candidate[0][2], candidate[0][3]
        source_list = (self._skill_group_children_for(group_path, step_idx, src_cond_idx)
                       if src_subcond_idx is not None
                       else self._steps_list_for(group_path)[step_idx].conditions)
        dest_list = (self._skill_group_children_for(group_path, step_idx, dest_cond_idx)
                     if dest_cond_idx is not None
                     else self._steps_list_for(group_path)[step_idx].conditions)
        dragged_indices = sorted((sc if src_subcond_idx is not None else c) for _g, _s, c, sc in candidate)
        start = self._move_items(source_list, dragged_indices, dest_list, target_index, after)
        if dest_cond_idx is not None and src_subcond_idx is None:
            # Top-level conditions were removed from the same .conditions list
            # dest_cond_idx indexes into -- see _path_after_removal.
            dest_cond_idx -= sum(1 for i in dragged_indices if i < dest_cond_idx)
        self._refresh_steps_tree()
        if dest_cond_idx is not None:
            locs = [self._location_iid(group_path, step_idx, dest_cond_idx, start + k)
                    for k in range(len(dragged_indices))]
        else:
            locs = [self._location_iid(group_path, step_idx, start + k) for k in range(len(dragged_indices))]
        self.tree.selection_set(*locs)

    def _resolve_drop_target(self, event, candidate):
        """(highlight_iid, dest, target_index, after) for dropping `candidate`
        here, or None. target_index indexes the destination list *before* the
        dragged items are removed. `dest` is the destination group_path for a
        step/gate drag, dest_cond_idx for a condition drag (see
        _apply_condition_move), and unused for a Condition Group drag."""
        dragging_cond_slot = candidate[0][2] is not None
        dragging_groups = candidate[0][1] is None
        target_row = self.tree.identify_row(event.y)
        parsed = self._parse_tree_iid(target_row) if target_row else None

        if dragging_cond_slot:
            is_skill_group_drag = candidate[0][3] is None and self._is_skill_group_entry(
                self._condition_entry_at(candidate[0][0], candidate[0][1], candidate[0][2]))
            if is_skill_group_drag:
                return self._resolve_skill_group_drop_target(event, candidate, parsed, target_row)
            return self._resolve_condition_drop_target(event, candidate, parsed, target_row)

        if dragging_groups:
            return self._resolve_group_drop_target(event, candidate, parsed, target_row)

        # Dragging steps.
        if parsed is not None and parsed[1] is None:
            dest_group_path = parsed[0]
            zone = self._hover_zone(target_row, event.y)
            if zone == "into":
                # Nest at the front of the group. Highlight its first child
                # (_sibling_iid, since that child may itself be a group), or the
                # group's own row if it is empty.
                highlight_iid = (self._sibling_iid(dest_group_path, 0)
                                  if self._steps_list_for(dest_group_path) else target_row)
                return highlight_iid, dest_group_path, 0, False
            # Edge zone: a sibling of the hovered group, in its parent list.
            return target_row, dest_group_path[:-1], dest_group_path[-1], zone == "after"
        if parsed is not None and parsed[2] is not None:
            # A row under a step counts as hovering that step.
            target_row, parsed = self._location_iid(parsed[0], parsed[1]), (parsed[0], parsed[1], None, None)
        if parsed is not None:
            dest_group_path = parsed[0]
            if (dest_group_path, parsed[1]) in {(g, s) for g, s, _c, _sc in candidate}:
                return None  # dropped on one of the dragged steps itself
            return target_row, dest_group_path, parsed[1], self._row_is_after(target_row, event.y)
        source_group = candidate[0][0]
        exclude = {s for _g, s, _c, _sc in candidate}
        result = self._resolve_sibling_target(event, None, exclude, source_group)
        return (result[0], source_group, result[1], result[2]) if result is not None else None

    def _resolve_group_drop_target(self, event, candidate, parsed, target_row):
        """Drop target while dragging Section Gates (all sharing one parent).
        A gate header nests (middle) or places as a sibling (edges); a step
        places them as siblings in that step's list; blank space stays in
        their current parent. Refused for a drop into their own subtree or
        past MAX_GROUP_NESTING_DEPTH."""
        dragged_paths = {gp for gp, _s, _c, _sc in candidate}
        parent_path = next(iter(dragged_paths))[:-1]
        max_dragged_depth = max(self._group_subtree_depth(self._group_at(gp)) for gp in dragged_paths)

        if parsed is not None and parsed[2] is not None:
            # Hovered a condition row -- treat it as hovering its owning step's own row.
            parsed = (parsed[0], parsed[1], None, None)

        if parsed is not None and parsed[1] is None:
            target_path = parsed[0]
            if target_path in dragged_paths or self._path_within(target_path, dragged_paths):
                return None  # dropped on one of the dragged groups itself, or one of their own descendants
            zone = self._hover_zone(target_row, event.y)
            if zone == "into":
                # Hovering their own parent just moves them to its front.
                if not self._fits_nesting_cap(target_path, max_dragged_depth):
                    return None  # would exceed the nesting cap
                dest_entries = self._steps_list_for(target_path)
                highlight_iid = self._sibling_iid(target_path, 0) if dest_entries else target_row
                return highlight_iid, target_path, 0, False
            # Edge zone: a sibling of the hovered group, so the cap is checked
            # against that group's parent path.
            sibling_container = target_path[:-1]
            if self._path_within(sibling_container, dragged_paths):
                return None  # would nest a dragged group inside its own current subtree
            if not self._fits_nesting_cap(sibling_container, max_dragged_depth):
                return None
            return target_row, sibling_container, target_path[-1], zone == "after"

        # A step: insert into its list. Blank space: the gates' own parent.
        container_path = parsed[0] if parsed is not None else parent_path
        if self._path_within(container_path, dragged_paths):
            return None  # would require nesting a dragged group inside its own current subtree
        if not self._fits_nesting_cap(container_path, max_dragged_depth):
            return None
        exclude = {gp[-1] for gp in dragged_paths} if container_path == parent_path else set()
        result = self._resolve_sibling_target(event, parsed, exclude, container_path)
        return (result[0], container_path, result[1], result[2]) if result is not None else None

    def _resolve_skill_group_drop_target(self, event, candidate, parsed, target_row):
        """Drop target while dragging Condition Group headers: only a reorder
        within the owning step's .conditions, so there's no "into" zone and
        the dest slot is always None."""
        group_path, step_idx = candidate[0][0], candidate[0][1]
        conditions = self._steps_list_for(group_path)[step_idx].conditions
        dragged_indices = {c for _g, _s, c, _sc in candidate}

        if parsed is not None and parsed[0] == group_path and parsed[1] == step_idx and parsed[2] is not None:
            hovered_idx = parsed[2]
            if hovered_idx in dragged_indices:
                return None
            # A nested condition row counts as hovering its group's header.
            row = target_row if parsed[3] is None else self._location_iid(group_path, step_idx, hovered_idx)
            return row, None, hovered_idx, self._row_is_after(row, event.y)

        if parsed is not None and parsed[0] == group_path and parsed[1] == step_idx and parsed[2] is None:
            # Hovering the step's own row -- it sits above its conditions.
            return self._location_iid(group_path, step_idx, 0), None, 0, False

        result = self._blank_space_edge_target(
            event.y, len(conditions), lambda i: self._location_iid(group_path, step_idx, i))
        return (result[0], None, result[1], result[2]) if result is not None else None

    def _resolve_condition_drop_target(self, event, candidate, parsed, target_row):
        """Drop target while dragging plain Conditions, always within the same
        step. A Condition Group header nests (middle) or places as a sibling at
        the step's top level (edges); a condition inside any group places as
        its sibling in that group. The dest slot is dest_cond_idx (None = the
        step's top level, int = inside the group at that cond_idx)."""
        owning_group, owning_step = candidate[0][0], candidate[0][1]
        src_cond_idx, src_subcond_idx = candidate[0][2], candidate[0][3]
        top_level = self._steps_list_for(owning_group)[owning_step].conditions
        if not top_level:
            return None
        dragged_source_container = None if src_subcond_idx is None else src_cond_idx
        dragged_positions = {(sc if src_subcond_idx is not None else c) for _g, _s, c, sc in candidate}

        def is_dragged(dest_cond_idx, local_index) -> bool:
            return dest_cond_idx == dragged_source_container and local_index in dragged_positions

        if parsed is not None and parsed[0] == owning_group and parsed[1] == owning_step and parsed[2] is not None:
            hovered_cond_idx, hovered_subcond_idx = parsed[2], parsed[3]
            if hovered_subcond_idx is not None:
                # A condition inside a group: become its sibling in that group.
                if is_dragged(hovered_cond_idx, hovered_subcond_idx):
                    return None
                return target_row, hovered_cond_idx, hovered_subcond_idx, self._row_is_after(target_row, event.y)
            hovered_entry = top_level[hovered_cond_idx]
            if self._is_skill_group_entry(hovered_entry):
                zone = self._hover_zone(target_row, event.y)
                if zone == "into":
                    children = hovered_entry.conditions
                    highlight_iid = (self._location_iid(owning_group, owning_step, hovered_cond_idx, 0)
                                      if children else target_row)
                    return highlight_iid, hovered_cond_idx, 0, False
                # Edge zone: a sibling at the step's top level.
                return target_row, None, hovered_cond_idx, zone == "after"
            if is_dragged(None, hovered_cond_idx):
                return None  # dropped on one of the dragged rows itself
            return target_row, None, hovered_cond_idx, self._row_is_after(target_row, event.y)
        if parsed is not None and parsed[0] == owning_group and parsed[1] == owning_step and parsed[2] is None:
            # Hovering the step's own row -- it sits above its conditions.
            return self._location_iid(owning_group, owning_step, 0), None, 0, False
        # Elsewhere: only valid clearly above/below this step's conditions, and
        # always lands at its top level.
        result = self._blank_space_edge_target(
            event.y, len(top_level), lambda i: self._location_iid(owning_group, owning_step, i))
        return (result[0], None, result[1], result[2]) if result is not None else None

    def _resolve_sibling_target(self, event, parsed, exclude_indices, container_path):
        """(highlight_iid, target_index, after) for a drop among the entries of
        _steps_list_for(container_path). `parsed` is the hovered row (None for
        blank space); a row not directly in that list gives None, so callers
        map nested rows to their owner first. `exclude_indices` are the
        dragged rows' own indices."""
        if parsed is not None:
            group_path, step_idx, _cond_idx, _subcond_idx = parsed
            if step_idx is None and len(group_path) == len(container_path) + 1 and group_path[:-1] == container_path:
                local_index = group_path[-1]      # a group among these siblings
            elif step_idx is not None and group_path == container_path:
                local_index = step_idx             # a step among these siblings
            else:
                local_index = None                 # belongs to a different list entirely
            if local_index is None or local_index in exclude_indices:
                return None
            row = self._sibling_iid(container_path, local_index)
            return row, local_index, self._row_is_after(row, event.y)
        entries = self._steps_list_for(container_path)
        return self._blank_space_edge_target(event.y, len(entries), lambda i: self._sibling_iid(container_path, i))

    @staticmethod
    def _move_items(source_list: list, dragged_indices, dest_list: list, target_index: int, after: bool) -> int:
        """Moves source_list[dragged_indices] (ascending) to before/after
        dest_list[target_index] (indexed before removal), keeping their order.
        Returns the first moved item's new index in dest_list."""
        moved = [source_list[i] for i in dragged_indices]
        for i in sorted(dragged_indices, reverse=True):
            del source_list[i]
        drop_pos = target_index + (1 if after else 0)
        if dest_list is source_list:
            removed_before_drop = sum(1 for i in dragged_indices if i < drop_pos)
            drop_pos -= removed_before_drop
        for offset, item in enumerate(moved):
            dest_list.insert(drop_pos + offset, item)
        return drop_pos


def _path_after_removal(path, removed_from_path, removed_indices):
    """`path` (computed before a move) adjusted for the items removed from
    the list at `removed_from_path`. Without it, dropping into a group below
    the dragged rows reselects the wrong row, and the next autosave can write
    the form onto a different object."""
    n = len(removed_from_path)
    if len(path) <= n or tuple(path[:n]) != tuple(removed_from_path):
        return path
    k = path[n]
    shift = sum(1 for i in removed_indices if i < k)
    return tuple(path[:n]) + (k - shift,) + tuple(path[n + 1:])
