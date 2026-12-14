from typing import NamedTuple, Optional, Tuple


class Location(NamedTuple):
    """A Skill Steps tree row's (group_path, step_idx, cond_idx, subcond_idx)
    address; see StepEditorMixin's docstring for what each slot means. Still
    unpacks and indexes like a plain 4-tuple."""
    group_path: Tuple[int, ...]
    step_idx: Optional[int] = None
    cond_idx: Optional[int] = None
    subcond_idx: Optional[int] = None

    @property
    def is_group_header(self) -> bool:
        """True for a ConditionGroup's header row (the group at group_path)."""
        return self.step_idx is None

    @property
    def is_step(self) -> bool:
        """True for a Step's own row (not one of its conditions)."""
        return self.step_idx is not None and self.cond_idx is None

    @property
    def is_condition_entry(self) -> bool:
        """True for an entry in a step's .conditions: a plain Condition or a
        SkillConditionGroup header (the shape can't tell which; see
        _is_skill_group_entry)."""
        return self.cond_idx is not None and self.subcond_idx is None

    @property
    def is_nested_condition(self) -> bool:
        """True for a plain Condition nested inside a SkillConditionGroup."""
        return self.subcond_idx is not None
