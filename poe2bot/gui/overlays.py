import sys
import threading
import tkinter as tk

import keyboard
import mouse
from PIL import Image, ImageTk

from poe2bot.gui import theme
from poe2bot.log_setup import get_logger

log = get_logger()

_IS_WINDOWS = sys.platform == "win32"
_INPUT_POLL_MS = 33  # ~30Hz, see _poll_linux_input


class _FullscreenPickerOverlay(tk.Toplevel):
    """Fullscreen borderless picker shared by RegionCaptureOverlay and
    PointCaptureOverlay: canvas setup, hint banner, magnifier, Escape to
    cancel, and the teardown-then-callback finish.

    Shows a gray-tinted screenshot (`captured_image`) rather than a
    semi-transparent window, because compositors such as KWin skip alpha
    blending for screen-sized windows. Calibration also samples pixels from
    that same image. Covers the whole virtual desktop (`bounds`), so icons on
    any monitor can be picked.
    """

    _HINT_FONT = ("Segoe UI", 12, "bold")
    _HINT_PAD = 8
    _TINT_WEIGHT = 0.25  # gray tint's share of the blended image
    _LOUPE_RADIUS = 8    # the magnifier shows (2r+1) x (2r+1) screen pixels around the cursor...
    _LOUPE_ZOOM = 8      # ...each drawn this many times larger
    _LOUPE_OFFSET = 24   # gap between the cursor and the magnifier

    def __init__(self, master, on_done, bounds, captured_image, hint_text=None):
        super().__init__(master)
        self.on_done = on_done
        self._finished = False
        self._escape_requested = threading.Event()
        self._input_poll_id = None
        self._global_escape_hook = None
        self._raw_mouse_was_pressed = False
        self.bind("<Escape>", self._on_cancel)
        self._source_image = captured_image  # untinted, for the magnifier
        self._loupe_photo = None
        self._loupe_items = ()
        try:
            self._build(bounds, captured_image, hint_text)
        except BaseException:
            # Never leave a half-built fullscreen topmost window (or its hook) behind.
            self._teardown()
            raise

    def _build(self, bounds, captured_image, hint_text):
        left, top, width, height = bounds
        self._overlay_width = width

        tint = Image.new("RGB", (width, height), "gray")
        tinted = Image.blend(captured_image, tint, self._TINT_WEIGHT)
        self._tk_image = ImageTk.PhotoImage(tinted)

        self.overrideredirect(True)
        self.geometry(f"{width}x{height}+{left}+{top}")
        self.attributes("-topmost", True)

        self.canvas = tk.Canvas(self, cursor="cross", highlightthickness=0, width=width, height=height)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, anchor="nw", image=self._tk_image)
        if hint_text:
            self._draw_hint(f"{hint_text}  ·  arrow keys nudge 1px (Shift: 10px)")
        self.canvas.bind("<Motion>", lambda e: self._update_loupe(e.x, e.y), add="+")
        self.canvas.bind("<B1-Motion>", lambda e: self._update_loupe(e.x, e.y), add="+")
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            self.bind(f"<{key}>", lambda _e, dx=dx, dy=dy: self._nudge_pointer(dx, dy))
            self.bind(f"<Shift-{key}>", lambda _e, dx=dx, dy=dy: self._nudge_pointer(dx * 10, dy * 10))

        # Global Escape hook, installed before any grab/focus call so a failure
        # there can't leave the overlay stuck. It reads raw input, so it works
        # even when the game holds the X11 grab, or when Windows' foreground
        # lock refuses focus_force() (e.g. capture started by the Screen Grab
        # Hotkey). Runs on keyboard's thread and only sets a flag;
        # _poll_linux_input acts on it on the Tk thread. On Windows it also
        # swallows Escape so the game's menu doesn't open (keyboard can't
        # suppress on Linux).
        def on_key_event(event):
            if event.name in ("esc", "escape"):
                if event.event_type == keyboard.KEY_DOWN:
                    self._escape_requested.set()
                return False  # swallowed (only takes effect with suppress=True)
            return True
        try:
            if _IS_WINDOWS:
                keyboard.hook(on_key_event, suppress=True)
            else:
                keyboard.hook(on_key_event)
            self._global_escape_hook = on_key_event
        except Exception as e:
            log.warning(f"calibration overlay: global Escape hook failed: {e}")
        self._poll_linux_input()

        # On X11, grab/focus calls silently fail on a window that isn't mapped
        # yet (gray screen, clicks ignored), so wait for it first. Grab and
        # focus failures are logged, not raised, so the Escape hook and the
        # subclass's click bindings still work.
        self.wait_visibility()
        try:
            if _IS_WINDOWS:
                self.grab_set()
            else:
                # X11 refuses this while the game holds its own pointer grab,
                # so it only helps when nothing else is grabbing. The raw
                # mouse polling in _poll_linux_input covers the game case.
                self.grab_set_global()
        except tk.TclError as e:
            log.warning(f"calibration overlay: grab_set{'_global' if not _IS_WINDOWS else ''}() failed: {e}")
        try:
            self.focus_force()
        except tk.TclError as e:
            log.warning(f"calibration overlay: focus_force() failed: {e}")

    def _poll_linux_input(self):
        """Tk-thread poll loop: acts on a pending global Escape (all
        platforms) and, on Linux only, tracks the left button from raw evdev
        state. X11 delivers no canvas events while the game holds a pointer
        grab, so this feeds the same _on_raw_mouse_* handlers in parallel with
        the Tk bindings; a duplicate report of one click is harmless. Mouse
        errors are caught so the loop (and the Escape check) keeps running."""
        if self._escape_requested.is_set():
            self._on_cancel(None)
            return
        if _IS_WINDOWS:
            self._input_poll_id = self.after(_INPUT_POLL_MS, self._poll_linux_input)
            return
        try:
            pressed = mouse.is_pressed("left")
            x, y = mouse.get_position()
            self._update_loupe(x - self.winfo_rootx(), y - self.winfo_rooty())
            was_pressed = self._raw_mouse_was_pressed
            self._raw_mouse_was_pressed = pressed
            if pressed and not was_pressed:
                self._on_raw_mouse_press(x, y)
            elif pressed and was_pressed:
                self._on_raw_mouse_drag(x, y)
            elif not pressed and was_pressed:
                self._on_raw_mouse_release(x, y)
        except Exception as e:
            log.warning(f"calibration overlay: raw mouse poll failed: {e}")
        if self._finished:
            # A raw release above may have finished this overlay; rescheduling
            # would leak the loop and its full-screen image.
            return
        self._input_poll_id = self.after(_INPUT_POLL_MS, self._poll_linux_input)

    # ---- magnifier and pixel nudging -------------------------------------------

    def _nudge_pointer(self, dx, dy):
        """Moves the real pointer by (dx, dy) pixels; works mid-drag."""
        x = self.winfo_pointerx() - self.winfo_rootx() + dx
        y = self.winfo_pointery() - self.winfo_rooty() + dy
        try:
            self.canvas.event_generate("<Motion>", warp=True, x=x, y=y)
        except tk.TclError as e:
            log.warning(f"calibration overlay: pointer nudge failed: {e}")
        self._update_loupe(x, y)

    def _loupe_caption(self, x_root, y_root) -> str:
        """Readout under the magnifier -- RegionCaptureOverlay adds the size."""
        return f"{x_root}, {y_root}"

    def _update_loupe(self, x_local, y_local):
        """Redraws the magnifier near the cursor, outlining the exact pixel."""
        image = self._source_image
        if image is None:
            return
        r, zoom = self._LOUPE_RADIUS, self._LOUPE_ZOOM
        side = (2 * r + 1) * zoom
        try:
            crop = image.crop((x_local - r, y_local - r, x_local + r + 1, y_local + r + 1))
            self._loupe_photo = ImageTk.PhotoImage(crop.resize((side, side), Image.NEAREST))
        except Exception as e:
            log.warning(f"calibration overlay: magnifier failed: {e}")
            return
        for item in self._loupe_items:
            self.canvas.delete(item)
        width, height = image.size
        lx = x_local + self._LOUPE_OFFSET
        ly = y_local + self._LOUPE_OFFSET
        if lx + side > width:
            lx = x_local - self._LOUPE_OFFSET - side
        if ly + side + 24 > height:
            ly = y_local - self._LOUPE_OFFSET - side - 24
        center = lx + r * zoom, ly + r * zoom
        caption = self._loupe_caption(x_local + self.winfo_rootx(), y_local + self.winfo_rooty())
        self._loupe_items = (
            self.canvas.create_image(lx, ly, anchor="nw", image=self._loupe_photo),
            self.canvas.create_rectangle(lx, ly, lx + side, ly + side, outline=theme.ACCENT_COLOR, width=2),
            self.canvas.create_rectangle(center[0], center[1], center[0] + zoom, center[1] + zoom,
                                         outline="white", width=1),
            self.canvas.create_rectangle(lx, ly + side, lx + side, ly + side + 22, fill="black", outline=""),
            self.canvas.create_text(lx + side / 2, ly + side + 11, text=caption, fill="white",
                                    font=("Segoe UI", 10)),
        )

    def _on_raw_mouse_press(self, x, y):
        """Raw (Linux) press hook; no-op unless overridden."""

    def _on_raw_mouse_drag(self, x, y):
        """Raw (Linux) drag hook; no-op unless overridden."""

    def _on_raw_mouse_release(self, x, y):
        """Raw (Linux) release hook; overridden by both subclasses."""

    def _draw_hint(self, hint_text):
        """Draws the hint banner on a dark backing, centered on the overlay's
        own width (the whole virtual desktop, not the primary monitor)."""
        cx = self._overlay_width // 2
        text_id = self.canvas.create_text(cx, 24, text=hint_text, fill=theme.ACCENT_COLOR, font=self._HINT_FONT)
        bbox = self.canvas.bbox(text_id)
        if bbox:
            pad = self._HINT_PAD
            self.canvas.create_rectangle(
                bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad,
                fill="black", outline="", stipple="gray50")
            self.canvas.tag_raise(text_id)

    def _on_cancel(self, _event):
        self._finish(None)

    def _finish(self, value):
        # A click or Escape can arrive by both the Tk binding and the poll
        # loop; finish only once so on_done isn't called twice.
        if self._finished:
            return
        callback = self.on_done
        self._teardown()
        callback(value)

    def _teardown(self):
        """Unhook, stop polling and destroy -- idempotent, and safe on a
        partially-constructed overlay (see __init__)."""
        self._finished = True
        hook, self._global_escape_hook = self._global_escape_hook, None
        if hook is not None:
            try:
                keyboard.unhook(hook)
            except (KeyError, ValueError) as e:
                log.warning(f"calibration overlay: keyboard.unhook() failed: {e}")
        poll_id, self._input_poll_id = self._input_poll_id, None
        try:
            if poll_id is not None:
                self.after_cancel(poll_id)
            self.destroy()
        except tk.TclError:
            pass


class RegionCaptureOverlay(_FullscreenPickerOverlay):
    """Click-drag rectangle picker. Calls on_done((left, top, width, height))
    in screen pixels, or on_done(None) on Escape or a drag under 4px.
    """

    def __init__(self, master, on_done, bounds, captured_image, hint_text=None):
        super().__init__(master, on_done, bounds, captured_image, hint_text)
        self._start = None
        self._rect_id = None
        self.canvas.bind("<ButtonPress-1>", lambda e: self._on_press(e.x_root, e.y_root))
        self.canvas.bind("<B1-Motion>", lambda e: self._on_drag(e.x_root, e.y_root), add="+")
        self.canvas.bind("<ButtonRelease-1>", lambda e: self._on_release(e.x_root, e.y_root))

    def _loupe_caption(self, x_root, y_root) -> str:
        start = getattr(self, "_start", None)  # may run before __init__ has set it
        if start is None:
            return super()._loupe_caption(x_root, y_root)
        width, height = abs(x_root - start[0]), abs(y_root - start[1])
        return f"{width} x {height} px"

    # Raw (Linux) and Tk input both route to _on_press/_on_drag/_on_release.
    def _on_raw_mouse_press(self, x, y):
        self._on_press(x, y)

    def _on_raw_mouse_drag(self, x, y):
        self._on_drag(x, y)

    def _on_raw_mouse_release(self, x, y):
        self._on_release(x, y)

    def _on_press(self, x_root, y_root):
        if self._start is not None:
            return  # the other input path already reported this press
        self._start = (x_root, y_root)
        x_local, y_local = x_root - self.winfo_rootx(), y_root - self.winfo_rooty()
        self._rect_id = self.canvas.create_rectangle(
            x_local, y_local, x_local, y_local, outline=theme.ACCENT_COLOR, width=2)

    def _on_drag(self, x_root, y_root):
        if self._start is None:
            return
        x0, y0 = self._start
        # Cosmetic only; the result is computed from root coordinates.
        self.canvas.coords(
            self._rect_id,
            x0 - self.winfo_rootx(), y0 - self.winfo_rooty(),
            x_root - self.winfo_rootx(), y_root - self.winfo_rooty())

    def _on_release(self, x_root, y_root):
        if self._start is None:
            self._finish(None)
            return
        x0, y0 = self._start
        left, top = min(x0, x_root), min(y0, y_root)
        width, height = abs(x_root - x0), abs(y_root - y0)
        if width < 4 or height < 4:
            self._finish(None)
            return
        self._finish((left, top, width, height))


class PointCaptureOverlay(_FullscreenPickerOverlay):
    """Single-click point picker. Calls on_done((x, y)) in screen pixels, or
    on_done(None) on Escape.
    """

    def __init__(self, master, on_done, bounds, captured_image, hint_text=None):
        super().__init__(master, on_done, bounds, captured_image, hint_text)
        self.canvas.bind("<ButtonRelease-1>", lambda e: self._on_click(e.x_root, e.y_root))

    def _on_raw_mouse_release(self, x, y):
        self._on_click(x, y)

    def _on_click(self, x_root, y_root):
        self._finish((x_root, y_root))
