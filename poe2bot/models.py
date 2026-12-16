import os
from dataclasses import dataclass, field, asdict, fields
from typing import List, Optional, Tuple, TypeVar, Union

import keyboard

from poe2bot import controller, hotkeys, templates

VALID_MODES = ("once", "loop")
VALID_PAUSE_MODES = ("duration", "toggle")
VALID_TRIGGER_MODES = ("hotkey", "zone")  # see Rotation.trigger_mode
VALID_CONDITION_MATCH_TYPES = ("image", "pixel", "timer")  # a Condition can also be a pure time gate
VALID_CONDITION_ACTIONS = ("fire", "block", "hold")   # see Condition.action
VALID_SEARCH_MODES = ("exact", "area")
VALID_MATCH_LOGIC = ("all", "any")  # how a SkillConditionGroup's children combine
MAX_REPEAT_COUNT = 50
MAX_GROUP_NESTING_DEPTH = 5  # sanity cap on Section Gate nesting
VALID_GROUP_KINDS = ("if", "while", "else")  # see ConditionGroup.kind


_T = TypeVar("_T")


def _int_or(data: dict, key: str, default: _T) -> Union[int, _T]:
    """int(data[key]), or `default` if the key is missing or an explicit JSON null.
    `default` may be None where "not set" is meaningful (e.g. hold_ms)."""
    value = data.get(key)
    return default if value is None else int(value)


def _float_or(data: dict, key: str, default: _T) -> Union[float, _T]:
    """_int_or for floats."""
    value = data.get(key)
    return default if value is None else float(value)


def _int_tuple(values) -> Optional[tuple]:
    """Region/point/color as a tuple of ints (or None). Bad data fails here at
    load time, where storage.py skips the file, rather than later at match time."""
    if values is None:
        return None
    return tuple(int(v) for v in values)


@dataclass
class Condition:
    """A rule on a Step; `action` decides what a match (after `negate`) does.
    A step fires only if every "fire" condition matches and no "block" one does
    (checked once, unless timeout_ms says to wait). "hold" conditions don't gate
    firing; the first matching one overrides hold_ms/delay_ms."""
    match_type: str = "image"                                    # "image", "pixel", or "timer"
    name: str = ""   # optional display label; GUI auto-describes if blank
    action: str = "fire"    # "fire" (required to fire), "block" (vetoes firing), or "hold"
                             # (overrides hold_ms/delay_ms while matching)
    template: Optional[str] = None                              # filename only, resolved via templates.template_path()
    region: Optional[Tuple[int, int, int, int]] = None          # (left, top, width, height), absolute screen px -- image mode
    search_mode: str = "exact"                                   # "exact" (compare `region`) or "area" (search `search_region`)
    search_region: Optional[Tuple[int, int, int, int]] = None   # area mode only; must be >= `region` in both dimensions
    pixel_pos: Optional[Tuple[int, int]] = None                  # (x, y) absolute screen px -- pixel mode
    pixel_color: Optional[Tuple[int, int, int]] = None           # expected (r, g, b) -- pixel mode
    confidence: float = 0.9                                      # image/pixel mode only
    timer_seconds: Optional[float] = None                        # timer mode: min seconds since the step last fired
    timer_jitter_seconds: float = 0.0   # timer mode: random +/- on timer_seconds, redrawn each time the step fires
    negate: bool = False                                         # invert the match (e.g. act when an icon is ABSENT);
                                                                  # doesn't affect has_check()
    timeout_ms: int = 0     # "fire" only: 0 = one instant check; >0 = poll up to this long before
                             # skipping the step this pass. "block"/"hold" are always instant.
    hold_ms: Optional[int] = None    # "hold" only: replaces the step's hold_ms while matching; None = no override
    delay_ms: Optional[int] = None   # "hold" only: replaces the step's delay_ms while matching; None = no override
    calib_width: Optional[int] = None   # game client size at capture time; None = not recorded, so no
    calib_height: Optional[int] = None  # rescaling. See poe2bot/scaling.py.
    calib_left: Optional[int] = None    # game client origin (absolute px) at capture time, used to make
    calib_top: Optional[int] = None     # positions window-relative for rescaling. None = assume the
                                         # current origin (rescale without translating).

    def has_check(self) -> bool:
        if self.match_type == "timer":
            return self.timer_seconds is not None and self.timer_seconds > 0
        if self.match_type == "pixel":
            return self.pixel_color is not None
        return bool(self.template)

    @staticmethod
    def from_dict(data: dict) -> "Condition":
        return Condition(
            match_type=data.get("match_type", "image"),
            name=data.get("name", ""),
            action=data.get("action", "fire"),
            template=data.get("template"),
            region=_int_tuple(data.get("region")),
            search_mode=data.get("search_mode", "exact"),
            search_region=_int_tuple(data.get("search_region")),
            pixel_pos=_int_tuple(data.get("pixel_pos")),
            pixel_color=_int_tuple(data.get("pixel_color")),
            confidence=_float_or(data, "confidence", 0.9),
            timer_seconds=_float_or(data, "timer_seconds", None),
            timer_jitter_seconds=_float_or(data, "timer_jitter_seconds", 0.0),
            negate=bool(data.get("negate", False)),
            timeout_ms=_int_or(data, "timeout_ms", 0),
            hold_ms=_int_or(data, "hold_ms", None),
            delay_ms=_int_or(data, "delay_ms", None),
            calib_width=_int_or(data, "calib_width", None),
            calib_height=_int_or(data, "calib_height", None),
            calib_left=_int_or(data, "calib_left", None),
            calib_top=_int_or(data, "calib_top", None),
        )


@dataclass
class SkillConditionGroup:
    """A "Condition Group" in the UI: several of one Step's Conditions combined
    by `match_logic` ("all"/"any"). Not the rotation-level ConditionGroup
    (Section Gate) below.

    action/timeout_ms/hold_ms/delay_ms mean the same as on Condition but apply
    to the group's combined result; children's copies of those fields are
    unused, while their match settings (including negate) still apply. Groups
    never nest. Empty-group behavior: see matching._group_matches."""
    name: str = ""              # optional display label
    action: str = "fire"        # as Condition.action, for the combined result
    match_logic: str = "all"    # "all" or "any"
    conditions: List[Condition] = field(default_factory=list)   # plain Conditions only
    timeout_ms: int = 0         # "fire" only, as Condition.timeout_ms
    hold_ms: Optional[int] = None    # "hold" only, as Condition.hold_ms
    delay_ms: Optional[int] = None   # "hold" only, as Condition.delay_ms

    @staticmethod
    def from_dict(data: dict) -> "SkillConditionGroup":
        return SkillConditionGroup(
            name=data.get("name", ""),
            action=data.get("action", "fire"),
            match_logic=data.get("match_logic", "all"),
            conditions=[Condition.from_dict(c) for c in data.get("conditions", [])],
            timeout_ms=_int_or(data, "timeout_ms", 0),
            hold_ms=_int_or(data, "hold_ms", None),
            delay_ms=_int_or(data, "delay_ms", None),
        )


@dataclass
class Step:
    key: Optional[str] = None   # None = unassigned (skipped, no delay); "" = sleep step (waits
                                 # delay_ms, presses nothing); else the key to press
    name: str = ""   # optional display label; GUI shows `key` if blank
    delay_ms: int = 100
    jitter_ms: int = 0
    hold_ms: int = 0
    hold_jitter_ms: int = 0   # random +/- jitter on hold_ms (only when hold_ms > 0)
    conditions: List[Union[Condition, SkillConditionGroup]] = field(default_factory=list)   # Conditions and
                                                                  # Condition Groups, see Condition.action
    repeat_count: int = 1                    # times to fire per pass
    repeat_combine_hold: bool = False        # with hold > 0: one hold of hold_ms * repeat_count and one delay,
                                              # instead of repeat_count hold+delay cycles
    alt_key: Optional[str] = None            # the inactive device's key (same semantics as `key`); swapped by
                                              # the Active Device toggle
    enabled: bool = True    # False = skipped entirely (no fire, no delay, no condition checks).
                             # Toggled by the Disable/Enable Step button.

    @staticmethod
    def from_dict(data: dict) -> "Step":
        # Strip so a whitespace-only key becomes "" (a sleep step) rather than a
        # truthy key that slips past the sleep-step and validation checks.
        raw_key = data.get("key")
        key = raw_key.strip() if isinstance(raw_key, str) else raw_key
        raw_alt_key = data.get("alt_key")
        alt_key = raw_alt_key.strip() if isinstance(raw_alt_key, str) else raw_alt_key
        return Step(
            key=key,
            name=data.get("name", ""),
            delay_ms=_int_or(data, "delay_ms", 100),
            jitter_ms=_int_or(data, "jitter_ms", 0),
            hold_ms=_int_or(data, "hold_ms", 0),
            hold_jitter_ms=_int_or(data, "hold_jitter_ms", 0),
            conditions=[_condition_entry_from_dict(c) for c in data.get("conditions", [])],
            repeat_count=_int_or(data, "repeat_count", 1),
            repeat_combine_hold=bool(data.get("repeat_combine_hold", False)),
            alt_key=alt_key,
            enabled=bool(data.get("enabled", True)),
        )

    def to_dict(self) -> dict:
        """asdict(self), with each `conditions` entry type-tagged so groups and
        plain Conditions can be told apart on reload."""
        data = asdict(self)
        data["conditions"] = [_condition_entry_to_dict(c) for c in self.conditions]
        return data


@dataclass
class ConditionGroup:
    """A "Section Gate" in the UI: one image/pixel `condition` with action
    "fire" or "block" decides once per pass whether `entries` run. Entries may
    include nested gates (up to MAX_GROUP_NESTING_DEPTH); a nested gate's
    entries run only if every enclosing gate passes.

    `kind` makes it a control-flow block: "if" (the default, the gate above)
    runs `entries` once when the condition passes; "while" re-runs them for as
    long as it passes, rechecking before each iteration; "else" has no
    condition of its own and runs only if the "if" block immediately before it
    (a sibling) did not pass.

    `extra_conditions` are more image/pixel checks combined with `condition`
    by `match_logic` ("all" = and, "any" = or); the gate's action (fire/block,
    taken from `condition`) applies to the combined result, and each check's
    own `negate` still applies."""
    condition: Condition = field(default_factory=Condition)
    entries: List[Union[Step, "ConditionGroup"]] = field(default_factory=list)
    kind: str = "if"
    extra_conditions: List[Condition] = field(default_factory=list)
    match_logic: str = "all"

    @staticmethod
    def from_dict(data: dict) -> "ConditionGroup":
        # Older files store a flat "steps" list instead of "entries".
        raw_entries = data.get("entries")
        if raw_entries is None:
            raw_entries = data.get("steps", [])
        return ConditionGroup(
            condition=Condition.from_dict(data.get("condition") or {}),
            entries=[_step_entry_from_dict(e) for e in raw_entries],
            kind=data.get("kind", "if"),
            extra_conditions=[Condition.from_dict(c) for c in data.get("extra_conditions", [])],
            match_logic=data.get("match_logic", "all"))


def _step_entry_to_dict(entry) -> dict:
    """Serialize a Step or ConditionGroup with a "type" tag, recursing into
    nested groups. Untagged entries load as Steps."""
    if isinstance(entry, ConditionGroup):
        return {"type": "group", "kind": entry.kind, "match_logic": entry.match_logic,
                "condition": asdict(entry.condition),
                "extra_conditions": [asdict(c) for c in entry.extra_conditions],
                "entries": [_step_entry_to_dict(e) for e in entry.entries]}
    return {"type": "step", **entry.to_dict()}


def _step_entry_from_dict(data: dict):
    return ConditionGroup.from_dict(data) if data.get("type") == "group" else Step.from_dict(data)


def _condition_entry_to_dict(entry) -> dict:
    """Serialize a Condition or SkillConditionGroup with a "type" tag. Untagged
    entries load as Conditions. "condition_group" is deliberately distinct from
    the step-level "group" tag."""
    if isinstance(entry, SkillConditionGroup):
        return {"type": "condition_group", **asdict(entry)}
    return {"type": "condition", **asdict(entry)}


def _condition_entry_from_dict(data: dict):
    return SkillConditionGroup.from_dict(data) if data.get("type") == "condition_group" else Condition.from_dict(data)


def iter_steps(entries):
    """Every Step in `entries`, including those inside nested ConditionGroups."""
    for entry in entries:
        if isinstance(entry, ConditionGroup):
            yield from iter_steps(entry.entries)
        else:
            yield entry


def iter_conditions(entries):
    """Every Condition in `entries`: step conditions, Condition Group children,
    and Section Gate conditions at any depth. The template sweep relies on this
    to find every referenced template."""
    for entry in entries:
        if isinstance(entry, ConditionGroup):
            yield entry.condition
            yield from entry.extra_conditions
            yield from iter_conditions(entry.entries)
        else:
            for item in entry.conditions:
                if isinstance(item, SkillConditionGroup):
                    yield from item.conditions
                else:
                    yield item


def replace_step_fields(target: Step, source: Step) -> None:
    """Copy every field of `source` onto `target` in place, keeping target's
    identity, since the GUI tracks steps by id() (e.g. tree collapse state)."""
    for f in fields(Step):
        setattr(target, f.name, getattr(source, f.name))


@dataclass
class Rotation:
    name: str
    mode: str = "once"
    enabled: bool = True   # False = none of this rotation's hotkeys are bound, freeing them for others
    trigger_mode: str = "hotkey"   # "hotkey" = start on `hotkey`; "zone" = start on entering a zone and
                                    # stop on entering a town/hideout (hotkey unbound). See zone_watcher.py.
    hotkey: Optional[str] = None
    alt_hotkey: Optional[str] = None       # the inactive device's hotkey; swapped by the Active Device toggle
    cancel_key: Optional[str] = None   # e.g. the dodge key; stops this rotation
    alt_cancel_key: Optional[str] = None
    reset_key: Optional[str] = None    # restarts this rotation from its first step
    alt_reset_key: Optional[str] = None
    reset_delay_ms: int = 0            # wait after a reset before firing step 1
    pause_key: Optional[str] = None    # freezes this rotation in place (see pause_mode)
    alt_pause_key: Optional[str] = None
    pause_mode: str = "duration"        # "duration" = auto-resume after pause_duration_ms; "toggle" = press again to resume
    pause_duration_ms: int = 1000       # only used when pause_mode == "duration"
    folder: str = ""   # "/"-separated path, "" = ungrouped. Not saved in the JSON; derived from
                        # the file's location on load.
    steps: List[Union[Step, ConditionGroup]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "mode": self.mode,
            "enabled": self.enabled,
            "trigger_mode": self.trigger_mode,
            "hotkey": self.hotkey,
            "alt_hotkey": self.alt_hotkey,
            "cancel_key": self.cancel_key,
            "alt_cancel_key": self.alt_cancel_key,
            "reset_key": self.reset_key,
            "alt_reset_key": self.alt_reset_key,
            "reset_delay_ms": self.reset_delay_ms,
            "pause_key": self.pause_key,
            "alt_pause_key": self.alt_pause_key,
            "pause_mode": self.pause_mode,
            "pause_duration_ms": self.pause_duration_ms,
            "steps": [_step_entry_to_dict(entry) for entry in self.steps],
        }

    @staticmethod
    def from_dict(data: dict) -> "Rotation":
        return Rotation(
            name=data["name"],
            mode=data.get("mode", "once"),
            enabled=bool(data.get("enabled", True)),
            trigger_mode=data.get("trigger_mode", "hotkey"),
            hotkey=data.get("hotkey"),
            alt_hotkey=data.get("alt_hotkey"),
            cancel_key=data.get("cancel_key"),
            alt_cancel_key=data.get("alt_cancel_key"),
            reset_key=data.get("reset_key"),
            alt_reset_key=data.get("alt_reset_key"),
            reset_delay_ms=_int_or(data, "reset_delay_ms", 0),
            pause_key=data.get("pause_key"),
            alt_pause_key=data.get("alt_pause_key"),
            pause_mode=data.get("pause_mode", "duration"),
            pause_duration_ms=_int_or(data, "pause_duration_ms", 1000),
            steps=[_step_entry_from_dict(entry) for entry in data.get("steps", [])],
        )


def folder_path_problem(folder: str) -> Optional[str]:
    """None if `folder` is a valid '/'-separated path, else the reason it isn't.

    Backslashes are rejected so a pasted "..\\.." path can't hide a traversal
    in one segment; storage._folder_parts only sanitizes, as a backstop."""
    if not folder:
        return None
    if "\\" in folder:
        return "Folder path cannot contain backslashes -- use '/' to separate subfolders."
    for part in folder.split("/"):
        part = part.strip()
        if not part:
            return "Folder path cannot have empty segments (leading/trailing/double slash)."
        if part in (".", ".."):
            return "Folder path cannot contain '.' or '..' segments."
    return None


def folder_in_scope(folder: str, active_folder: Optional[str]) -> bool:
    """True if `folder` is `active_folder` or under it, or active_folder is None.
    The trailing "/" stops "WarriorX" matching "Warrior"."""
    if active_folder is None:
        return True
    return folder == active_folder or folder.startswith(active_folder + "/")


def _search_area_problems(label: str, subject: str, search_mode: str, search_region, region) -> List[str]:
    """search_mode/search_region checks for an image condition. `subject` is an
    optional phrase inserted after `label`."""
    problems = []
    if search_mode not in VALID_SEARCH_MODES:
        problems.append(f"{label}: {subject}search mode must be one of {VALID_SEARCH_MODES}.")
    elif search_mode == "area":
        region_ok = isinstance(region, tuple) and len(region) == 4
        if not (isinstance(search_region, tuple) and len(search_region) == 4):
            problems.append(f"{label}: {subject}search mode is 'area' but no valid search area is calibrated (recalibrate).")
        elif region_ok and (search_region[2] < region[2] or search_region[3] < region[3]):
            problems.append(
                f"{label}: {subject}search area ({search_region[2]}x{search_region[3]}) must be at least as "
                f"large as the calibrated icon ({region[2]}x{region[3]}).")
    return problems


def validate_rotation(rotation: Rotation) -> List[str]:
    """Return a list of human-readable problems with `rotation`. Empty list == valid."""
    problems = []

    if not rotation.name or not rotation.name.strip():
        problems.append("Name cannot be empty.")

    if rotation.mode not in VALID_MODES:
        problems.append(f"Mode must be one of {VALID_MODES}, got '{rotation.mode}'.")

    if rotation.trigger_mode not in VALID_TRIGGER_MODES:
        problems.append(f"Trigger must be one of {VALID_TRIGGER_MODES}, got '{rotation.trigger_mode}'.")
    # In zone mode the trigger hotkey is never bound, so it can't collide.
    trigger_hotkey = rotation.hotkey if rotation.trigger_mode != "zone" else None

    if rotation.cancel_key and rotation.cancel_key == trigger_hotkey:
        problems.append("Cancel key cannot be the same as this rotation's own trigger hotkey.")

    if rotation.reset_key:
        if rotation.reset_key == trigger_hotkey:
            problems.append("Reset key cannot be the same as this rotation's own trigger hotkey.")
        if rotation.reset_key == rotation.cancel_key:
            problems.append("Reset key cannot be the same as this rotation's own cancel key.")
    if rotation.reset_delay_ms < 0:
        problems.append("Reset delay cannot be negative.")

    if rotation.pause_key:
        if rotation.pause_key == trigger_hotkey:
            problems.append("Pause key cannot be the same as this rotation's own trigger hotkey.")
        if rotation.pause_key == rotation.cancel_key:
            problems.append("Pause key cannot be the same as this rotation's own cancel key.")
        if rotation.pause_key == rotation.reset_key:
            problems.append("Pause key cannot be the same as this rotation's own reset key.")

    if rotation.pause_mode not in VALID_PAUSE_MODES:
        problems.append(f"Pause mode must be one of {VALID_PAUSE_MODES}, got '{rotation.pause_mode}'.")
    if rotation.pause_duration_ms < 0:
        problems.append("Pause duration cannot be negative.")

    folder_problem = folder_path_problem(rotation.folder)
    if folder_problem:
        problems.append(folder_problem)

    if not any(True for _ in iter_steps(rotation.steps)):
        problems.append("Rotation must have at least one step.")
    elif rotation.mode == "loop" and all(
            step.key is None or not step.enabled for step in iter_steps(rotation.steps)):
        # Unassigned and disabled steps are skipped with no delay, so a Loop of
        # only those would spin with no wait and peg a CPU core.
        problems.append(
            "A Loop rotation needs at least one step with a key assigned (or a Sleep step) -- "
            "otherwise it would repeat with no delay between passes.")

    _validate_entries(rotation.steps, "", 0, problems)

    return problems


GROUP_KIND_NAMES = {"if": "Section Gate", "while": "While Loop", "else": "Else"}


def _validate_entries(entries: List[Union[Step, ConditionGroup]], group_path_label: str,
                       depth: int, problems: List[str]) -> None:
    """Validate a Step | ConditionGroup list, recursing into nested groups and
    appending to `problems`. group_path_label is the " > "-joined chain of
    enclosing gates (e.g. "Section Gate 2 > Section Gate 1"), "" at top level."""
    for i, entry in enumerate(entries, start=1):
        if isinstance(entry, ConditionGroup):
            kind_name = GROUP_KIND_NAMES.get(entry.kind, "Section Gate")
            this_group_label = (f"{group_path_label} > {kind_name} {i}"
                                 if group_path_label else f"{kind_name} {i}")
            if entry.kind not in VALID_GROUP_KINDS:
                problems.append(f"{this_group_label}: kind must be one of {VALID_GROUP_KINDS}.")
            if depth >= MAX_GROUP_NESTING_DEPTH:
                problems.append(f"{this_group_label}: section gates cannot nest more than "
                                 f"{MAX_GROUP_NESTING_DEPTH} levels deep.")
                continue  # don't descend further -- avoid a cascade of redundant errors
            if entry.kind == "else":
                previous = entries[i - 2] if i >= 2 else None
                if not (isinstance(previous, ConditionGroup) and previous.kind == "if"):
                    problems.append(f"{this_group_label}: an Else must come directly after an If "
                                     f"(Section Gate) at the same level.")
            else:
                problems.extend(_condition_problems(
                    this_group_label, entry.condition, ("fire", "block"), allow_timer=False))
                if entry.match_logic not in VALID_MATCH_LOGIC:
                    problems.append(f"{this_group_label}: match logic must be one of {VALID_MATCH_LOGIC}.")
                for k, extra in enumerate(entry.extra_conditions, start=1):
                    problems.extend(_condition_match_problems(
                        f"{this_group_label}, check {k + 1}", extra, allow_timer=False))
                if entry.kind == "while" and not entry.condition.has_check():
                    problems.append(f"{this_group_label}: a While Loop needs a calibrated condition, "
                                     f"otherwise it would never end.")
            _validate_entries(entry.entries, this_group_label, depth + 1, problems)
        else:
            label = f"{group_path_label}, Step {i}" if group_path_label else f"Step {i}"
            problems.extend(_step_problems(label, entry))


def _step_problems(label: str, step: Step) -> List[str]:
    """Validation problems for one Step, labelled e.g. "Section Gate 2, Step 1"."""
    problems = []
    # None (unassigned) and "" (sleep step) are both valid and skipped here.
    for key, key_label in ((step.key, label), (step.alt_key, f"{label} (alt key)")):
        if key and key.strip():
            key_kind = hotkeys.classify(key)
            if key_kind == "controller":
                if controller.controller_button_of(key) not in controller.VALID_BUTTON_NAMES:
                    problems.append(f"{key_label}: '{key}' is not a recognized controller button.")
            elif key_kind == "mouse":
                if hotkeys.mouse_button_of(key) not in hotkeys.MOUSE_DISPLAY_NAMES:
                    problems.append(f"{key_label}: '{key}' is not a recognized mouse button.")
            else:
                try:
                    keyboard.key_to_scan_codes(key)
                except ValueError:
                    problems.append(f"{key_label}: '{key}' is not a recognized key name.")

    if step.delay_ms < 0:
        problems.append(f"{label}: delay_ms cannot be negative.")
    if step.jitter_ms < 0:
        problems.append(f"{label}: jitter_ms cannot be negative.")
    if step.hold_ms < 0:
        problems.append(f"{label}: hold_ms cannot be negative.")
    if step.hold_jitter_ms < 0:
        problems.append(f"{label}: hold_jitter_ms cannot be negative.")

    for j, entry in enumerate(step.conditions, start=1):
        entry_label = f"{label}, condition {j}"
        if isinstance(entry, SkillConditionGroup):
            problems.extend(_condition_group_problems(entry_label, entry))
        else:
            problems.extend(_condition_problems(entry_label, entry, VALID_CONDITION_ACTIONS, allow_timer=True))

    if step.repeat_count < 1:
        problems.append(f"{label}: repeat count must be at least 1.")
    elif step.repeat_count > MAX_REPEAT_COUNT:
        problems.append(f"{label}: repeat count of {step.repeat_count} is over the sanity limit of "
                         f"{MAX_REPEAT_COUNT} -- with Combine Hold this would hold a key down for a "
                         f"very long time. Lower it, or split this into a Loop rotation instead.")
    return problems


def _condition_match_problems(label: str, condition: Condition, allow_timer: bool) -> List[str]:
    """Problems with a Condition's match settings only (type, calibration,
    confidence), not its action fields, which depend on where it lives."""
    problems = []
    if not condition.has_check():
        # Uncalibrated = off, not an error.
        return problems
    valid_match_types = VALID_CONDITION_MATCH_TYPES if allow_timer else ("image", "pixel")
    if condition.match_type not in valid_match_types:
        problems.append(f"{label}: match_type must be one of {valid_match_types}.")
    if condition.match_type != "timer" and not (0 < condition.confidence <= 1):
        # Timers have no confidence.
        problems.append(f"{label}: confidence must be greater than 0 and at most 1.")
    if condition.match_type == "timer":
        # has_check() already validated timer_seconds
        if condition.timer_jitter_seconds < 0:
            problems.append(f"{label}: timer jitter cannot be negative.")
    elif condition.match_type == "pixel":
        if not (isinstance(condition.pixel_pos, tuple) and len(condition.pixel_pos) == 2):
            problems.append(f"{label}: has no calibrated point (recalibrate).")
        if not (isinstance(condition.pixel_color, tuple) and len(condition.pixel_color) == 3):
            problems.append(f"{label}: has no calibrated color (recalibrate).")
    else:
        if not (isinstance(condition.region, tuple) and len(condition.region) == 4):
            problems.append(f"{label}: has no calibrated region (recalibrate).")
        if not condition.template or not os.path.isfile(templates.template_path(condition.template)):
            problems.append(f"{label}: calibrated template image is missing on disk (recalibrate).")
        problems.extend(_search_area_problems(
            label, "", condition.search_mode, condition.search_region, condition.region))
    return problems


def _condition_problems(label: str, condition: Condition, allowed_actions, allow_timer: bool) -> List[str]:
    """Problems with a step's standalone Condition or a Section Gate's condition
    (which passes allowed_actions=("fire", "block"), allow_timer=False).
    Condition Group children use _condition_group_problems instead."""
    problems = _condition_match_problems(label, condition, allow_timer)
    if not condition.has_check():
        return problems
    if condition.action not in allowed_actions:
        problems.append(f"{label}: action must be one of {allowed_actions}.")
    if condition.action == "fire":
        if condition.timeout_ms < 0:
            problems.append(f"{label}: wait timeout cannot be negative.")
    elif condition.action == "hold":
        if condition.hold_ms is not None and condition.hold_ms < 0:
            problems.append(f"{label}: hold override cannot be negative.")
        if condition.delay_ms is not None and condition.delay_ms < 0:
            problems.append(f"{label}: delay override cannot be negative.")
        if condition.hold_ms is None and condition.delay_ms is None:
            problems.append(
                f"{label}: action is 'Override Hold Time' but neither Hold nor "
                f"Delay override is set, so it would never have any effect.")
    return problems


def _condition_group_problems(label: str, group: SkillConditionGroup) -> List[str]:
    """Problems with a Condition Group: the group's own action fields (as in
    _condition_problems), plus each child's match settings only."""
    problems = []
    if group.action not in VALID_CONDITION_ACTIONS:
        problems.append(f"{label}: action must be one of {VALID_CONDITION_ACTIONS}.")
    if group.match_logic not in VALID_MATCH_LOGIC:
        problems.append(f"{label}: match logic must be one of {VALID_MATCH_LOGIC}.")
    if group.action == "fire":
        if group.timeout_ms < 0:
            problems.append(f"{label}: wait timeout cannot be negative.")
    elif group.action == "hold":
        if group.hold_ms is not None and group.hold_ms < 0:
            problems.append(f"{label}: hold override cannot be negative.")
        if group.delay_ms is not None and group.delay_ms < 0:
            problems.append(f"{label}: delay override cannot be negative.")
        if group.hold_ms is None and group.delay_ms is None:
            problems.append(
                f"{label}: action is 'Override Hold Time' but neither Hold nor "
                f"Delay override is set, so it would never have any effect.")
    for k, child in enumerate(group.conditions, start=1):
        problems.extend(_condition_match_problems(f"{label}, child {k}", child, allow_timer=True))
    return problems
