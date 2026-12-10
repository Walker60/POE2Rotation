"""Monitor-aware window sizing, shared by every top-level window in the app
(previously private to App -- see git history) so a new Toplevel doesn't
have to hardcode a pixel geometry or re-derive multi-monitor handling."""
import ctypes
import sys
from ctypes import wintypes


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def monitor_work_area(hwnd):
    """(width, height) of monitor_work_rect(hwnd), or None -- see there."""
    rect = monitor_work_rect(hwnd)
    if rect is None:
        return None
    left, top, right, bottom = rect
    return right - left, bottom - top


def monitor_work_rect(hwnd):
    """The usable desktop area, in pixels, of whichever monitor `hwnd` is
    currently on -- excludes the taskbar, unlike winfo_screenwidth()/
    winfo_screenheight(), which report that monitor's full native
    resolution. On a smaller display the taskbar strip is a much bigger
    fraction of the screen, so a window sized right up to the raw
    resolution can end up with its bottom edge rendered behind the taskbar.
    Also correctly follows whichever monitor the window is actually on in a
    multi-monitor setup, rather than always assuming the primary display.
    Returns None on non-Windows, or if anything about the Win32 call fails,
    so callers can fall back to winfo_screenwidth()/winfo_screenheight()."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)]
        monitor_default_to_nearest = 2
        monitor = user32.MonitorFromWindow(wintypes.HWND(hwnd), monitor_default_to_nearest)
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        work = info.rcWork
        return work.left, work.top, work.right, work.bottom
    except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError):
        return None


def virtual_screen_bounds():
    """(left, top, width, height) of the FULL virtual desktop -- the union
    of every connected monitor's bounds, not just the primary one's own
    resolution the way winfo_screenwidth()/winfo_screenheight() report.
    `left`/`top` can be negative (a monitor positioned above/left of the
    primary one) -- verified empirically that Tk's geometry() on Windows
    honors a negative offset as a literal virtual-screen coordinate, not
    X11's traditional "distance from the opposite edge" meaning. Used by
    poe2bot/gui/overlays.py's capture overlays so calibration isn't limited
    to the primary monitor. Returns None on non-Windows, or if anything
    about the Win32 call fails, so callers can fall back to a primary-
    monitor-only geometry (winfo_screenwidth()/winfo_screenheight() at
    +0+0)."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        sm_xvirtualscreen, sm_yvirtualscreen = 76, 77
        sm_cxvirtualscreen, sm_cyvirtualscreen = 78, 79
        left = user32.GetSystemMetrics(sm_xvirtualscreen)
        top = user32.GetSystemMetrics(sm_yvirtualscreen)
        width = user32.GetSystemMetrics(sm_cxvirtualscreen)
        height = user32.GetSystemMetrics(sm_cyvirtualscreen)
        if width <= 0 or height <= 0:
            return None
        return left, top, width, height
    except (OSError, AttributeError, ValueError, TypeError, ctypes.ArgumentError):
        return None


_FALLBACK_FRAME_TOP = 40     # title bar + top border, before the window is first mapped
_FALLBACK_FRAME_BORDER = 8   # left/right/bottom border, likewise


def size_window_to_contents(window, *, min_width: int = 0, min_height: int = 0) -> None:
    """Open `window` large enough to show its current contents without the
    user having to resize on every launch, clamped to its monitor's usable
    work area so it never opens larger than what's actually visible.
    `min_width`/`min_height` set a floor (e.g. a window that starts with
    little/no content yet, like the Activity window before any pane
    exists) -- 0 means no floor beyond the natural requested size.

    Deliberately not paired with minsize()/maxsize(), so the window stays
    freely click-and-drag resizable (larger or smaller) afterward."""
    window.update_idletasks()
    work_rect = monitor_work_rect(window.winfo_id())
    work_left, work_top, work_right, work_bottom = work_rect or (
        0, 0, window.winfo_screenwidth(), window.winfo_screenheight())
    # wm geometry sizes the client area only; leave room for the title bar/borders.
    mapped = window.winfo_ismapped()
    if mapped:
        border = max(0, window.winfo_rootx() - window.winfo_x())
        frame_top = max(0, window.winfo_rooty() - window.winfo_y())
    else:
        border, frame_top = _FALLBACK_FRAME_BORDER, _FALLBACK_FRAME_TOP
    max_width = max(1, work_right - work_left - 2 * border)
    max_height = max(1, work_bottom - work_top - frame_top - border)
    width = min(max(window.winfo_reqwidth(), min_width), max_width)
    height = min(max(window.winfo_reqheight(), min_height), max_height)
    outer_width, outer_height = width + 2 * border, height + frame_top + border
    if mapped:
        x, y = window.winfo_x(), window.winfo_y()
    elif width == max_width or height == max_height:
        x, y = work_left + (work_right - work_left - outer_width) // 2, work_top
    else:
        window.geometry(f"{width}x{height}")
        return
    # Keep the whole frame inside the work area (geometry's +x+y is the frame's corner).
    x = max(work_left, min(x, work_right - outer_width))
    y = max(work_top, min(y, work_bottom - outer_height))
    window.geometry(f"{width}x{height}+{x}+{y}")
