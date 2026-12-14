"""Finds the game process and window: whether it has OS focus, and its
client-area rect in absolute screen pixels.

Backends are chosen at import time: Win32 via ctypes on Windows, and
python-xlib + EWMH on Linux (X11 sessions only; unverified against a real
Proton game window -- see README's Steam Deck section).
"""
import re
import sys
import threading
import time

import psutil

from poe2bot import config
from poe2bot.log_setup import get_logger
from poe2bot.warn_once import WarnOnce

log = get_logger()

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    # Explicit restype/argtypes are required: ctypes defaults to a 32-bit int, which
    # truncates 64-bit HWNDs and makes is_game_focused() intermittently return False.
    _get_foreground_window = ctypes.windll.user32.GetForegroundWindow
    _get_foreground_window.restype = wintypes.HWND
    _get_foreground_window.argtypes = []

    _get_window_thread_process_id = ctypes.windll.user32.GetWindowThreadProcessId
    _get_window_thread_process_id.restype = wintypes.DWORD
    _get_window_thread_process_id.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    _is_window_visible = ctypes.windll.user32.IsWindowVisible
    _is_window_visible.restype = wintypes.BOOL
    _is_window_visible.argtypes = [wintypes.HWND]

    _is_iconic = ctypes.windll.user32.IsIconic
    _is_iconic.restype = wintypes.BOOL
    _is_iconic.argtypes = [wintypes.HWND]

    _get_client_rect = ctypes.windll.user32.GetClientRect
    _get_client_rect.restype = wintypes.BOOL
    _get_client_rect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]

    # GetClientRect is relative to (0, 0); ClientToScreen gives the absolute origin,
    # which calibrated positions need on secondary monitors or in windowed mode.
    _client_to_screen = ctypes.windll.user32.ClientToScreen
    _client_to_screen.restype = wintypes.BOOL
    _client_to_screen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _enum_windows = ctypes.windll.user32.EnumWindows
    _enum_windows.restype = wintypes.BOOL
    _enum_windows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
else:
    # python-xlib is optional: if missing, callers get "not focused"/None plus a
    # one-time warning instead of a crash at startup.
    try:
        from Xlib import X, display
        from Xlib.error import XError
    except ImportError as e:
        X = None
        display = None
        XError = Exception
        _xlib_import_error = e
    else:
        _xlib_import_error = None

    # One Xlib Display per thread: connections aren't thread-safe, and this is
    # polled from the Tk thread and every RotationRunner thread.
    _thread_local = threading.local()

_cached_pid = None
# When the game isn't running, a full process scan (with cmdline reads on
# Linux) would repeat on every focus check; rescan at most this often.
_RESCAN_INTERVAL_S = 1.0
_last_failed_scan = None  # time.monotonic() of the last scan that found nothing
_no_process_warning = WarnOnce()
_no_window_warning = WarnOnce()
_no_xlib_warning = WarnOnce()


def reset_process_cache():
    """Drop the cached pid so the next lookup rescans by name. Call after
    changing config.GAME_PROCESS_NAME at runtime."""
    global _cached_pid, _last_failed_scan
    _cached_pid = None
    _last_failed_scan = None


def _matches_game_process(info) -> bool:
    """Also matches Linux's 15-char-truncated process names, and (for
    Proton, whose name is often a wrapper) cmdline[0]'s basename, which may
    be a Windows-style backslash path."""
    target = config.GAME_PROCESS_NAME.lower()
    name = (info.get("name") or "").lower()
    if name and (name == target or (len(name) == 15 and name == target[:15])):
        return True
    cmdline = info.get("cmdline") or []
    if cmdline:
        base = re.split(r"[\\/]", cmdline[0])[-1].lower()
        return base == target
    return False


def _game_pid():
    global _cached_pid, _last_failed_scan
    if _cached_pid is None or not psutil.pid_exists(_cached_pid):
        _cached_pid = None
        now = time.monotonic()
        if _last_failed_scan is not None and now - _last_failed_scan < _RESCAN_INTERVAL_S:
            return None
        try:
            # cmdline only off Windows: reading it there is slow and only Proton needs it.
            attrs = ["pid", "name"] if _IS_WINDOWS else ["pid", "name", "cmdline"]
            for proc in psutil.process_iter(attrs):
                if _matches_game_process(proc.info):
                    _cached_pid = proc.info["pid"]
                    log.debug(f"found game process '{config.GAME_PROCESS_NAME}' at pid={_cached_pid}")
                    break
        except psutil.Error as e:
            log.debug(f"process scan failed, will retry: {e}")
        _last_failed_scan = None if _cached_pid is not None else now
    return _cached_pid


def is_game_focused() -> bool:
    """True if the configured game process currently has OS foreground focus."""
    pid = _game_pid()
    if not pid:
        _no_process_warning.warn_once(lambda: log.warning(
            f"game process '{config.GAME_PROCESS_NAME}' not found -- check Task Manager > "
            f"Details for the real executable name and set POE2BOT_TARGET_PROCESS if it "
            f"differs (this is a common mismatch across storefronts/versions)"))
        return False
    _no_process_warning.clear()

    return _is_game_focused_win32(pid) if _IS_WINDOWS else _is_game_focused_x11(pid)


def _is_game_focused_win32(pid) -> bool:
    hwnd = _get_foreground_window()
    fg_pid = wintypes.DWORD(0)
    _get_window_thread_process_id(hwnd, ctypes.byref(fg_pid))
    focused = fg_pid.value == pid
    if not focused:
        log.debug(f"foreground window belongs to pid={fg_pid.value}, game pid={pid} -- not focused")
    return focused


def _is_game_focused_x11(pid) -> bool:
    if not _x11_available():
        return False
    try:
        d = _x_display()
        active = _x11_active_window(d)
        if active is None:
            return False
        focused_pid = _x11_window_pid(d, active)
        if focused_pid != pid:
            log.debug(f"foreground window belongs to pid={focused_pid}, game pid={pid} -- not focused")
            return False
        return True
    except Exception as e:
        log.debug(f"X11 focus check failed ({type(e).__name__}: {e}); will reconnect on next check")
        _thread_local.display = None
        return False


def _client_rect_if_valid(hwnd, pid):
    """Absolute (left, top, width, height) of hwnd's client area if it is a
    visible, non-minimized, nonzero-sized window owned by `pid`, else None.
    Minimized is checked separately because IsWindowVisible stays true for it."""
    if not hwnd or not _is_window_visible(hwnd) or _is_iconic(hwnd):
        return None
    owner_pid = wintypes.DWORD(0)
    _get_window_thread_process_id(hwnd, ctypes.byref(owner_pid))
    if owner_pid.value != pid:
        return None
    rect = wintypes.RECT()
    if not _get_client_rect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    origin = wintypes.POINT(0, 0)
    if not _client_to_screen(hwnd, ctypes.byref(origin)):
        return None
    return origin.x, origin.y, width, height


def game_window_client_rect():
    """Absolute (left, top, width, height) of the game's client area -- the
    frame scaling.py rescales against -- or None if not found (e.g. loading).

    Doesn't require focus, since calibration may not leave the game focused.
    Prefers the focused window if it is the game's (so a same-process launcher
    isn't mistaken for it), else the game's largest visible window."""
    pid = _game_pid()
    if not pid:
        return None

    rect = _game_window_client_rect_win32(pid) if _IS_WINDOWS else _game_window_client_rect_x11(pid)

    if rect is None:
        _no_window_warning.warn_once(lambda: log.warning(
            f"game process '{config.GAME_PROCESS_NAME}' found (pid={pid}) but no suitably-sized "
            f"visible window -- calibrated conditions won't be rescaled for this screen until "
            f"one is found (expected while the game is still loading, otherwise check it isn't "
            f"minimized)"))
    else:
        _no_window_warning.clear()
    return rect


def _game_window_client_rect_win32(pid):
    focused = _client_rect_if_valid(_get_foreground_window(), pid)
    if focused is not None:
        return focused

    best = None

    def callback(hwnd, _lparam):
        nonlocal best
        rect = _client_rect_if_valid(hwnd, pid)
        if rect is not None and (best is None or rect[2] * rect[3] > best[2] * best[3]):
            best = rect
        return True

    _enum_windows(_WNDENUMPROC(callback), 0)
    return best


# ---- Linux/X11 backend -----------------------------------------------------
# EWMH equivalents of the Win32 calls above. Needs an EWMH window manager (e.g.
# KDE Plasma) and an X11 session; Wayland restricts global window queries.

def _x11_available() -> bool:
    if display is None:
        _no_xlib_warning.warn_once(lambda: log.warning(
            "python-xlib is not installed -- game window detection is disabled. "
            "Install it with `pip install python-xlib` (see README's Steam Deck section). "
            f"Import error: {_xlib_import_error}"))
        return False
    return True


def _x_display():
    d = getattr(_thread_local, "display", None)
    if d is None:
        d = display.Display()
        _thread_local.display = d
    return d


def _x11_get_property(d, window, atom_name):
    try:
        prop = window.get_full_property(d.intern_atom(atom_name), X.AnyPropertyType)
    except XError:
        return None
    return prop.value if prop else None


def _x11_window_pid(d, window):
    value = _x11_get_property(d, window, "_NET_WM_PID")
    return value[0] if value else None


def _x11_window_is_hidden(d, window) -> bool:
    """True if _NET_WM_STATE_HIDDEN is set (minimized). Most WMs set this
    rather than unmapping, so map_state alone misses it."""
    value = _x11_get_property(d, window, "_NET_WM_STATE")
    if not value:
        return False
    return d.intern_atom("_NET_WM_STATE_HIDDEN") in value


def _x11_window_is_viewable(window) -> bool:
    try:
        return window.get_attributes().map_state == X.IsViewable
    except XError:
        return False


def _x11_active_window(d):
    root = d.screen().root
    value = _x11_get_property(d, root, "_NET_ACTIVE_WINDOW")
    if not value or not value[0]:
        return None
    return d.create_resource_object("window", value[0])


def _x11_client_list(d):
    root = d.screen().root
    value = _x11_get_property(d, root, "_NET_CLIENT_LIST")
    if not value:
        return []
    return [d.create_resource_object("window", xid) for xid in value]


def _client_rect_if_valid_x11(d, window, pid):
    """X11 counterpart to _client_rect_if_valid, with the same contract."""
    if window is None:
        return None
    if not _x11_window_is_viewable(window) or _x11_window_is_hidden(d, window):
        return None
    if _x11_window_pid(d, window) != pid:
        return None
    try:
        geom = window.get_geometry()
    except XError:
        return None
    width, height = geom.width, geom.height
    if width <= 0 or height <= 0:
        return None
    try:
        # Window's absolute origin (the X11 analogue of ClientToScreen).
        coords = d.screen().root.translate_coords(window, 0, 0)
    except XError:
        return None
    return coords.x, coords.y, width, height


def _game_window_client_rect_x11(pid):
    if not _x11_available():
        return None
    try:
        d = _x_display()
        focused = _client_rect_if_valid_x11(d, _x11_active_window(d), pid)
        if focused is not None:
            return focused

        best = None
        for window in _x11_client_list(d):
            rect = _client_rect_if_valid_x11(d, window, pid)
            if rect is not None and (best is None or rect[2] * rect[3] > best[2] * best[3]):
                best = rect
        return best
    except Exception as e:
        log.debug(f"X11 window-rect lookup failed ({type(e).__name__}: {e}); will reconnect on next check")
        _thread_local.display = None
        return None
