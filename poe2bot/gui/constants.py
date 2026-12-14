STATUS_LABELS = {
    "idle": "",
    "running": " (running)",
    "waiting_focus": " (waiting for game focus)",
    "paused": " (paused)",
    "resetting": " (resetting)",
}

# Per-status accent colors for the Activity window and rotation list; None =
# no tint. Hex copies of theme.PALETTE colors so this module has no imports.
STATUS_COLORS = {
    "idle": None,
    "running": "#6bd48a",         # green
    "waiting_focus": "#e0b04a",   # amber
    "paused": "#7fb4ff",          # blue
    "resetting": "#f2d27a",       # gold
}
