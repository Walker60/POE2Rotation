"""Monitor-aware window sizing and screen bounds for the app's windows."""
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
    """(width, height) of monitor_work_rect(hwnd), or None."""
    rect = monitor_work_rect(hwnd)
    if rect is None:
        return None
    left, top, right, bottom = rect
    return right - left, bottom - top


def monitor_work_rect(hwnd):
    """(left, top, right, bottom) work area of the monitor `hwnd` is on:
    excludes the taskbar, unlike winfo_screenwidth()/height(), and follows
    the window's actual monitor. None on non-Windows or on failure."""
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
    """(left, top, width, height) of the whole virtual desktop (all
    monitors). left/top can be negative; Tk's geometry() on Windows treats a
    negative offset as a literal virtual-screen coordinate. None on
    non-Windows or on failure (fall back to the primary monitor at +0+0)."""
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
    """Sizes `window` to fit its contents (at least min_width x min_height),
    clamped to its monitor's work area. Sets no minsize/maxsize, so the user
    can still resize it freely."""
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
