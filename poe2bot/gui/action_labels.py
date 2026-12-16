"""Display labels for the Condition.action codes ("fire"/"block"/"hold"),
plus the per-context label sets the detail editor's Action combobox uses.
"""

ACTION_LABELS = {"fire": "Execute", "block": "Skip", "hold": "Override"}

# Action combobox labels for a Condition. (Tree-row summaries use ACTION_LABELS.)
STEP_CONDITION_ACTION_LABELS = {
    "fire": f"{ACTION_LABELS['fire']} Step",
    "block": f"{ACTION_LABELS['block']} Step",
    "hold": "Override Hold Time",  # not just "<ACTION_LABELS['hold']> Step" -- names what it overrides
}

# Section Gate (ConditionGroup) labels. No "hold": a gate has no single
# step's hold_ms/delay_ms to override (see validate_rotation).
GROUP_CONDITION_ACTION_LABELS = {
    "fire": "Run Section",
    "block": "Skip Section",
}

# While Loop (ConditionGroup, kind "while") labels.
WHILE_CONDITION_ACTION_LABELS = {
    "fire": "Loop While Matching",
    "block": "Loop While Not Matching",
}

# Condition Group (SkillConditionGroup) labels. Supports "hold" because the
# group lives inside one step and can override that step's hold/delay.
SKILL_GROUP_ACTION_LABELS = {
    "fire": f"{ACTION_LABELS['fire']} Group",
    "block": f"{ACTION_LABELS['block']} Group",
    "hold": "Override Hold Time",
}
