STATUS_LABELS = {
    "idle": "",
    "running": " (running)",
    "waiting_focus": " (waiting for game focus)",
    "paused": " (paused)",
    "resetting": " (resetting)",
}

# Per-status accent colors, shared by the Activity window's pane indicators
# and the rotation list's row tinting -- None means "no tint" (idle). Taken
# from the PoE MultiTool palette (poe2bot/gui/theme.py's PALETTE), kept as
# plain hex here so this stays a tiny, dependency-free module.
STATUS_COLORS = {
    "idle": None,
    "running": "#6bd48a",         # green
    "waiting_focus": "#e0b04a",   # amber
    "paused": "#7fb4ff",          # blue
    "resetting": "#f2d27a",       # gold
}
