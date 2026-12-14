"""Button labels and layout per controller type for ControllerMapWindow.

Both layouts use the same sixteen button names
(poe2bot.controller.VALID_BUTTON_NAMES); only the labels differ (e.g. the
Deck's L1/R1/L2/R2 and View/Menu vs. Xbox LB/RB/LT/RT and Back/Start).
"""

CONTROLLER_TYPE_LABELS = {
    "xbox": "Xbox Controller",
    "steam_deck": "Steam Deck",
}


def controller_type_from_label(label: str) -> str:
    for key, value in CONTROLLER_TYPE_LABELS.items():
        if value == label:
            return key
    return "xbox"


# Each group is (title, ((button_name, label, grid_row, grid_col), ...)); the
# grid positions mirror the physical shape (D-Pad cross, face-button diamond).
_DPAD = ("D-Pad", (
    ("dpad_up", "↑", 0, 1),
    ("dpad_left", "←", 1, 0),
    ("dpad_right", "→", 1, 2),
    ("dpad_down", "↓", 2, 1),
))

_FACE_BUTTONS = ("Face Buttons", (
    ("y", "Y", 0, 1),
    ("x", "X", 1, 0),
    ("b", "B", 1, 2),
    ("a", "A", 2, 1),
))

_STICKS = ("Sticks", (
    ("ls", "Left Stick", 0, 0),
    ("rs", "Right Stick", 0, 1),
))

CONTROLLER_LAYOUTS = {
    "xbox": (
        _DPAD,
        _FACE_BUTTONS,
        ("Bumpers & Triggers", (
            ("lb", "LB", 0, 0),
            ("rb", "RB", 0, 1),
            ("lt", "LT", 1, 0),
            ("rt", "RT", 1, 1),
        )),
        _STICKS,
        ("Menu", (
            ("back", "Back", 0, 0),
            ("start", "Start", 0, 1),
        )),
    ),
    "steam_deck": (
        _DPAD,
        _FACE_BUTTONS,
        ("Bumpers & Triggers", (
            ("lb", "L1", 0, 0),
            ("rb", "R1", 0, 1),
            ("lt", "L2", 1, 0),
            ("rt", "R2", 1, 1),
        )),
        _STICKS,
        ("Menu", (
            ("back", "View", 0, 0),
            ("start", "Menu", 0, 1),
        )),
    ),
}
