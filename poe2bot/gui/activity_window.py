import sys
import time
import tkinter as tk
from tkinter import ttk

from poe2bot.gui import geometry, theme
from poe2bot.gui.constants import STATUS_COLORS, STATUS_LABELS
from poe2bot.log_setup import get_logger

log = get_logger()

MAX_LINES_PER_PANE = 3000
PANE_MIN_WIDTH = 200
_DEFAULT_WIDTH = 380
_DEFAULT_HEIGHT = 220
_MIN_WIDTH = 200
_MIN_HEIGHT = 90
_SCREEN_MARGIN = 24
_LOG_FONT = ("Consolas", 9)

_IS_WINDOWS = sys.platform == "win32"
# Win32 extended window styles (winuser.h).
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_LWA_ALPHA = 0x00000002
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_APPWINDOW = 0x00040000
_SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED


class ActivityWindow(tk.Toplevel):
    """Always-on-top, semi-transparent, borderless overlay with one log pane
    per running rotation. Dragged by its header, resized from the corner
    grip; geometry changes are reported via on_geometry_changed. Only works
    over a borderless/windowed game, not exclusive fullscreen.

    Updated only on the Tk thread (from App._poll_status_queue). Panes are
    never removed, so a stopped rotation's history stays visible. Uses
    tk.PanedWindow because ttk's has no per-pane minsize.
    """

    def __init__(self, master, saved_geometry=None, opacity=0.85, click_through=False,
                 on_geometry_changed=None):
        super().__init__(master)
        self._on_geometry_changed = on_geometry_changed
        self._click_through = click_through
        self.title(f"{theme.APP_TITLE} — Rotation Activity")
        self._title_bar_styled = True  # borderless -- theme's dark-title-bar hook has nothing to style
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.set_opacity(opacity)
        bg, fg, _select_bg, _select_fg = theme.colors()
        border = theme.PALETTE["list_border"]
        self.configure(bg=border, padx=1, pady=1)  # 1px border, since there's no window frame

        self._drag_origin = None
        self._resize_origin = None

        header = tk.Frame(self, bg=bg)
        header.pack(fill="x")
        title = tk.Label(header, text="Rotation Activity", bg=bg, fg=fg, font=("Segoe UI", 9, "bold"),
                         padx=6, pady=2, cursor="fleur")
        title.pack(side="left")
        close = tk.Label(header, text="✕", bg=bg, fg=fg, padx=8, pady=2, cursor="hand2")
        close.pack(side="right")
        close.bind("<ButtonRelease-1>", lambda _e: self.withdraw())
        for widget in (header, title):
            widget.configure(cursor="fleur")
            widget.bind("<ButtonPress-1>", self._on_drag_start)
            widget.bind("<B1-Motion>", self._on_drag_motion)
            widget.bind("<ButtonRelease-1>", self._on_move_or_resize_done)

        body = tk.Frame(self, bg=bg)
        body.pack(fill="both", expand=True)
        self._paned = tk.PanedWindow(body, orient=tk.HORIZONTAL, sashwidth=4, bg=border,
                                     bd=0, sashrelief="flat")
        self._paned.pack(fill="both", expand=True)
        self._panes = {}  # rotation name -> (LabelFrame, Text, dot Label, name Label)

        grip = ttk.Sizegrip(body)
        grip.place(relx=1.0, rely=1.0, anchor="se")
        # ttk.Sizegrip resizes through the window manager, which a borderless
        # (overrideredirect) window has opted out of -- resize by hand instead.
        grip.bind("<ButtonPress-1>", self._on_resize_start)
        grip.bind("<B1-Motion>", self._on_resize_motion)
        grip.bind("<ButtonRelease-1>", self._on_move_or_resize_done)
        self._grip = grip

        if not (saved_geometry and self._geometry_is_on_screen(saved_geometry)):
            saved_geometry = None
        if saved_geometry:
            self.geometry(saved_geometry)
        else:
            self._place_default()
        self._user_sized = False  # True once resized by hand this session -- then never auto-widened
        if _IS_WINDOWS:
            self.after_idle(self._apply_window_styles)
            # Again once actually mapped: created while another app is in front,
            # the wrapper window may not exist yet at idle time.
            self.bind("<Map>", lambda e: self._apply_window_styles() if e.widget is self else None, add="+")

    # ---- placement / moving / resizing ---------------------------------------

    def _place_default(self):
        """Top-right corner of the primary screen, away from the game's HUD."""
        x = self.winfo_screenwidth() - _DEFAULT_WIDTH - _SCREEN_MARGIN
        self.geometry(f"{_DEFAULT_WIDTH}x{_DEFAULT_HEIGHT}+{max(0, x)}+{_SCREEN_MARGIN}")

    def place_default(self):
        """Settings' Reset Position: back to the default size and corner."""
        self._user_sized = False
        self._place_default()
        self._on_move_or_resize_done(None)

    def _geometry_is_on_screen(self, geometry_text) -> bool:
        """Whether a saved "WxH+X+Y" is still on a connected monitor, so an
        unplugged monitor can't strand the overlay off screen."""
        try:
            size, x, y = geometry_text.replace("+-", "+ -").replace("+", " ").split()
            width, height = (int(v) for v in size.split("x"))
            x, y = int(x), int(y)
        except ValueError:
            return False
        bounds = geometry.virtual_screen_bounds() or (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())
        left, top, bw, bh = bounds
        # The header's middle (where it's dragged from) must be on screen.
        cx, cy = x + width // 2, y + 10
        return left <= cx < left + bw and top <= cy < top + bh

    def _on_move_or_resize_done(self, _event):
        self._drag_origin = None
        if self._resize_origin is not None:
            self._user_sized = True
        self._resize_origin = None
        if self._on_geometry_changed is not None:
            try:
                self.update_idletasks()
                self._on_geometry_changed(self.geometry())
            except Exception as e:
                log.warning(f"activity overlay: could not save its position: {e}")

    def set_opacity(self, opacity: float):
        self._opacity = opacity
        try:
            self.attributes("-alpha", opacity)
            if _IS_WINDOWS:
                # Tk drops WS_EX_LAYERED at alpha 1.0; restore click-through if on.
                self._apply_window_styles()
        except tk.TclError:
            pass  # no compositor (some Linux setups) -- just stays opaque

    def set_click_through(self, enabled: bool):
        """Windows only: clicks pass through to the game, so the overlay
        can't be dragged or closed until this is turned off in Settings."""
        self._click_through = enabled
        if _IS_WINDOWS:
            self._apply_window_styles()

    def _on_drag_start(self, event):
        self._drag_origin = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _on_drag_motion(self, event):
        if self._drag_origin is None:
            return
        dx, dy = self._drag_origin
        self.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _on_resize_start(self, event):
        self._resize_origin = (event.x_root, event.y_root, self.winfo_width(), self.winfo_height())
        return "break"

    def _on_resize_motion(self, event):
        if self._resize_origin is None:
            return "break"
        x0, y0, w0, h0 = self._resize_origin
        width = max(_MIN_WIDTH, w0 + event.x_root - x0)
        height = max(_MIN_HEIGHT, h0 + event.y_root - y0)
        self.geometry(f"{width}x{height}")
        return "break"

    def _apply_window_styles(self):
        """Windows only, best effort. WS_EX_NOACTIVATE: clicking never steals
        focus from the game (which would pause rotations that require game
        focus). WS_EX_TOOLWINDOW: hidden from Alt-Tab and the taskbar.
        WS_EX_TRANSPARENT (needs WS_EX_LAYERED): click-through.

        Styles go on Tk's wrapper (outer) window, from wm_frame(). Never the
        inner child window: a layered child is never drawn, which showed up
        as an empty dark box. LAYERED is only added for click-through, and
        then always with an alpha set, since a layered window without one is
        invisible."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            frame = self.wm_frame()
            hwnd = int(frame, 16) if frame else 0
            if not hwnd or hwnd == self.winfo_id():
                return  # wrapper not created yet -- the <Map> binding retries
            style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            style = (style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW) & ~_WS_EX_APPWINDOW
            if self._click_through:
                style |= _WS_EX_TRANSPARENT | _WS_EX_LAYERED
            else:
                style &= ~_WS_EX_TRANSPARENT
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, style)
            if style & _WS_EX_LAYERED:
                alpha = max(0, min(255, round(getattr(self, "_opacity", 1.0) * 255)))
                user32.SetLayeredWindowAttributes(hwnd, 0, alpha, _LWA_ALPHA)
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, _SWP_FLAGS)
        except Exception as e:
            log.warning(f"activity overlay: could not set window styles: {e}")

    def show(self):
        """Shows and raises the overlay without taking focus from the game."""
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)

    # ---- panes -------------------------------------------------------------

    def ensure_pane(self, name: str):
        if name in self._panes:
            return
        bg, fg, select_bg, select_fg = theme.colors()
        frame = ttk.LabelFrame(self._paned, padding=2)
        header = ttk.Frame(frame)
        dot_label = ttk.Label(header, text="", width=1)
        dot_label.pack(side="left")
        name_label = ttk.Label(header, text=name)
        name_label.pack(side="left", padx=(2, 0))
        frame.configure(labelwidget=header)
        text = tk.Text(frame, width=30, height=6, wrap="word", state="disabled", font=_LOG_FONT)
        scrollbar = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        self._paned.add(frame, minsize=PANE_MIN_WIDTH)
        self._panes[name] = (frame, text, dot_label, name_label)
        text.configure(bg=theme.PALETTE["list"], fg=fg, insertbackground=fg,
                       selectbackground=select_bg, selectforeground=select_fg,
                       relief="flat", bd=0, highlightthickness=0, padx=4, pady=2)
        self._grip.lift()
        # Widen to fit the new pane, unless the user has sized it by hand.
        needed = len(self._panes) * (PANE_MIN_WIDTH + 8)
        self.update_idletasks()
        if not self._user_sized and self.winfo_width() < needed:
            x = max(0, min(self.winfo_x(), self.winfo_screenwidth() - needed - _SCREEN_MARGIN))
            self.geometry(f"{needed}x{self.winfo_height()}+{x}+{self.winfo_y()}")

    def set_pane_state(self, name: str, status: str):
        self.ensure_pane(name)
        _frame, _text, dot_label, name_label = self._panes[name]
        color = STATUS_COLORS.get(status)
        dot_label.configure(text="●" if color else "", foreground=color or "")
        name_label.configure(text=f"{name}{STATUS_LABELS.get(status, '')}")

    def append(self, name: str, message: str, ts: float):
        self.ensure_pane(name)
        _frame, text, _dot, _name_label = self._panes[name]
        text.configure(state="normal")
        text.insert("end", f"{time.strftime('%H:%M:%S', time.localtime(ts))}  {message}\n")
        overflow = int(text.index("end-1c").split(".")[0]) - MAX_LINES_PER_PANE
        if overflow > 0:
            text.delete("1.0", f"{overflow}.0")
        text.see("end")
        text.configure(state="disabled")
