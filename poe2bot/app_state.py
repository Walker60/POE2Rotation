"""App-wide preferences persisted in app_state.json: active folder and device,
controller type (cosmetic button labels), theme, Settings overrides for
config.py's env-var settings, global hotkeys, and the Activity overlay's
placement. Rotation data lives separately in storage.py."""
import json
import os
import re

from poe2bot import config

STATE_PATH = os.path.join(config.BASE_DIR, "app_state.json")

_VALID_DEVICES = ("keyboard", "controller")
_VALID_CONTROLLER_TYPES = ("xbox", "steam_deck")
_VALID_THEMES = ("dark", "light")
_DEFAULT_STATE = {
    "active_folder": None,
    "active_device": "keyboard",
    "controller_type": "xbox",
    "theme": "dark",
    # None = no override; use config.py's env-var-or-builtin default.
    "game_process_name": None,
    "panic_key": None,
    "controller_min_tap_ms": None,
    "controller_index": None,
    "require_game_focus": None,
    # None = no Screen Grab Hotkey (a normal state; there is no fallback).
    "screen_grab_hotkey": None,
    # None = no Start/Stop Hotkey.
    "bot_toggle_hotkey": None,
    # None = find Client.txt beside the running game (see zone_watcher.py).
    "client_log_path": None,
    # Activity overlay: geometry "WxH+X+Y" (None = default top-right), opacity,
    # and click-through (Windows only).
    "overlay_geometry": None,
    "overlay_opacity": 0.85,
    "overlay_click_through": False,
}

OVERLAY_MIN_OPACITY = 0.3
_GEOMETRY_RE = re.compile(r"^\d+x\d+[+-]-?\d+[+-]-?\d+$")


def load_state() -> dict:
    """Return a dict with every key present and valid. Never raises: a missing
    or corrupt file falls back to defaults so it can't block startup."""
    if not os.path.isfile(STATE_PATH):
        return dict(_DEFAULT_STATE)
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, AttributeError, TypeError):
        return dict(_DEFAULT_STATE)
    if not isinstance(data, dict):
        return dict(_DEFAULT_STATE)  # valid JSON but not an object (e.g. a list or null)
    active_folder = data.get("active_folder")
    if not isinstance(active_folder, str):
        active_folder = None
    active_device = data.get("active_device")
    if active_device not in _VALID_DEVICES:
        active_device = "keyboard"
    controller_type = data.get("controller_type")
    if controller_type not in _VALID_CONTROLLER_TYPES:
        controller_type = "xbox"
    theme = data.get("theme")
    if theme not in _VALID_THEMES:
        theme = "dark"
    game_process_name = data.get("game_process_name")
    if not isinstance(game_process_name, str) or not game_process_name.strip():
        game_process_name = None
    panic_key = data.get("panic_key")
    if not isinstance(panic_key, str) or not panic_key.strip():
        panic_key = None
    controller_min_tap_ms = data.get("controller_min_tap_ms")
    if not isinstance(controller_min_tap_ms, int) or isinstance(controller_min_tap_ms, bool):
        controller_min_tap_ms = None
    controller_index = data.get("controller_index")
    if not isinstance(controller_index, int) or isinstance(controller_index, bool):
        controller_index = None
    require_game_focus = data.get("require_game_focus")
    if not isinstance(require_game_focus, bool):
        require_game_focus = None
    screen_grab_hotkey = data.get("screen_grab_hotkey")
    if not isinstance(screen_grab_hotkey, str) or not screen_grab_hotkey.strip():
        screen_grab_hotkey = None
    bot_toggle_hotkey = data.get("bot_toggle_hotkey")
    if not isinstance(bot_toggle_hotkey, str) or not bot_toggle_hotkey.strip():
        bot_toggle_hotkey = None
    client_log_path = data.get("client_log_path")
    if not isinstance(client_log_path, str) or not client_log_path.strip():
        client_log_path = None
    overlay_geometry = data.get("overlay_geometry")
    if not isinstance(overlay_geometry, str) or not _GEOMETRY_RE.match(overlay_geometry):
        overlay_geometry = None
    overlay_opacity = data.get("overlay_opacity")
    if not isinstance(overlay_opacity, (int, float)) or isinstance(overlay_opacity, bool) \
            or not OVERLAY_MIN_OPACITY <= overlay_opacity <= 1:
        overlay_opacity = _DEFAULT_STATE["overlay_opacity"]
    overlay_click_through = data.get("overlay_click_through")
    if not isinstance(overlay_click_through, bool):
        overlay_click_through = False
    return {
        "overlay_geometry": overlay_geometry, "overlay_opacity": float(overlay_opacity),
        "overlay_click_through": overlay_click_through,
        "active_folder": active_folder, "active_device": active_device,
        "controller_type": controller_type, "theme": theme,
        "game_process_name": game_process_name, "panic_key": panic_key,
        "controller_min_tap_ms": controller_min_tap_ms, "controller_index": controller_index,
        "require_game_focus": require_game_focus, "screen_grab_hotkey": screen_grab_hotkey,
        "bot_toggle_hotkey": bot_toggle_hotkey, "client_log_path": client_log_path,
    }


def save_state(active_folder, active_device: str, controller_type: str, theme: str, game_process_name=None,
                panic_key=None, controller_min_tap_ms=None, controller_index=None,
                require_game_focus=None, screen_grab_hotkey=None, bot_toggle_hotkey=None,
                overlay_geometry=None, overlay_opacity=0.85, overlay_click_through=False,
                client_log_path=None) -> None:
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({
            "active_folder": active_folder, "active_device": active_device,
            "controller_type": controller_type, "theme": theme,
            "game_process_name": game_process_name, "panic_key": panic_key,
            "controller_min_tap_ms": controller_min_tap_ms, "controller_index": controller_index,
            "require_game_focus": require_game_focus, "screen_grab_hotkey": screen_grab_hotkey,
            "bot_toggle_hotkey": bot_toggle_hotkey,
            "overlay_geometry": overlay_geometry, "overlay_opacity": overlay_opacity,
            "overlay_click_through": overlay_click_through,
            "client_log_path": client_log_path,
        }, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, STATE_PATH)
