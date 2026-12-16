"""Windows fallback controller source for controller_input.py, via SDL3.

XInput only sees Xbox-style pads. A Steam Controller (2026) without Steam
Input emulating a pad is invisible to it, but SDL3 (3.4.10+) reads it
directly over HID through its Steam HIDAPI driver; SDL also covers
DirectInput/RawInput pads. controller_input.py uses this only when no real
XInput pad is connected.

Uses a vendored SDL3.dll (poe2bot/vendor/sdl3/, see the README there) through
ctypes, not a Python SDL package: the one on PyPI downloads binaries at
runtime. Every call must happen on one thread (the reader's poll thread).
"""
import ctypes
import sys
import time
from pathlib import Path

from poe2bot.log_setup import get_logger

log = get_logger()

_DLL_PATH = Path(__file__).resolve().parent / "vendor" / "sdl3" / "SDL3.dll"

_SDL_INIT_GAMEPAD = 0x00002000

# SDL_GamepadButton values -> XInput wButtons bits (controller_input._BUTTON_BITS).
_SDL_BUTTON_TO_XINPUT_BIT = {
    0: 0x1000,   # SOUTH -> A
    1: 0x2000,   # EAST -> B
    2: 0x4000,   # WEST -> X
    3: 0x8000,   # NORTH -> Y
    4: 0x0020,   # BACK
    6: 0x0010,   # START
    7: 0x0040,   # LEFT_STICK
    8: 0x0080,   # RIGHT_STICK
    9: 0x0100,   # LEFT_SHOULDER
    10: 0x0200,  # RIGHT_SHOULDER
    11: 0x0001,  # DPAD_UP
    12: 0x0002,  # DPAD_DOWN
    13: 0x0004,  # DPAD_LEFT
    14: 0x0008,  # DPAD_RIGHT
}
_AXIS_LEFTX, _AXIS_LEFTY, _AXIS_RIGHTX, _AXIS_RIGHTY, _AXIS_LT, _AXIS_RT = range(6)

# Never open these: XInput already covers Xbox-identity pads, and that
# identity is also what poe2bot's own ViGEm virtual pad reports, which must
# never be read back. 28DE:11FF is Steam Input's virtual gamepad.
_IGNORED_VID_PID = {(0x045E, 0x028E), (0x28DE, 0x11FF)}
_IGNORED_VIDS = {0x045E}  # Microsoft: all Xbox pads are XInput devices
_VALVE_VID = 0x28DE

_RESCAN_INTERVAL_S = 1.0


class SdlGamepadSource:
    """Opens the first suitable SDL gamepad (Valve devices first) and
    reports its state in XInput's format. Lazily loads SDL on first use; if
    that fails it logs once and stays inert."""

    def __init__(self):
        self._sdl = None
        self._failed = False
        self._pad = None
        self._pad_desc = None
        self._last_scan = 0.0

    def _load(self) -> bool:
        if self._sdl is not None:
            return True
        if self._failed or sys.platform != "win32":
            return False
        try:
            sdl = ctypes.CDLL(str(_DLL_PATH))
            self._declare(sdl)
            # Before SDL_Init. HIDAPI_STEAM enables the Steam Controller
            # driver (off by default). Background events: we have no SDL
            # window, and the game has focus while hotkeys are pressed.
            # XInput is ours to handle, so SDL leaves it alone.
            for name, value in ((b"SDL_JOYSTICK_HIDAPI_STEAM", b"1"),
                                (b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1"),
                                (b"SDL_XINPUT_ENABLED", b"0")):
                sdl.SDL_SetHint(name, value)
            if not sdl.SDL_Init(_SDL_INIT_GAMEPAD):
                raise OSError(f"SDL_Init failed: {sdl.SDL_GetError().decode(errors='replace')}")
            # No event loop here; state is polled via SDL_UpdateGamepads.
            sdl.SDL_SetJoystickEventsEnabled(False)
            sdl.SDL_SetGamepadEventsEnabled(False)
        except (OSError, AttributeError) as e:
            self._failed = True
            log.warning(f"SDL3 controller support unavailable ({_DLL_PATH}): {e}. "
                        f"Only XInput (Xbox-style) controllers will be read.")
            return False
        version = sdl.SDL_GetVersion()
        log.info(f"SDL {version // 1000000}.{version // 1000 % 1000}.{version % 1000} loaded "
                 f"as a fallback controller source")
        self._sdl = sdl
        return True

    @staticmethod
    def _declare(sdl):
        u32, u16, i16, b, p, cp = (ctypes.c_uint32, ctypes.c_uint16, ctypes.c_int16,
                                   ctypes.c_bool, ctypes.c_void_p, ctypes.c_char_p)
        sigs = {
            "SDL_SetHint": (b, [cp, cp]),
            "SDL_Init": (b, [u32]),
            "SDL_GetError": (cp, []),
            "SDL_GetVersion": (ctypes.c_int, []),
            "SDL_SetJoystickEventsEnabled": (None, [b]),
            "SDL_SetGamepadEventsEnabled": (None, [b]),
            "SDL_UpdateGamepads": (None, []),
            "SDL_GetGamepads": (ctypes.POINTER(u32), [ctypes.POINTER(ctypes.c_int)]),
            "SDL_free": (None, [p]),
            "SDL_GetGamepadNameForID": (cp, [u32]),
            "SDL_GetGamepadVendorForID": (u16, [u32]),
            "SDL_GetGamepadProductForID": (u16, [u32]),
            "SDL_OpenGamepad": (p, [u32]),
            "SDL_CloseGamepad": (None, [p]),
            "SDL_GamepadConnected": (b, [p]),
            "SDL_GetGamepadButton": (b, [p, ctypes.c_int]),
            "SDL_GetGamepadAxis": (i16, [p, ctypes.c_int]),
        }
        for name, (restype, argtypes) in sigs.items():
            fn = getattr(sdl, name)
            fn.restype = restype
            fn.argtypes = argtypes

    def _candidates(self):
        """(id, vid, pid, name) of every gamepad worth opening, Valve first."""
        sdl = self._sdl
        count = ctypes.c_int(0)
        ids = sdl.SDL_GetGamepads(ctypes.byref(count))
        if not ids:
            return []
        try:
            found = []
            for i in range(count.value):
                jid = ids[i]
                vid = sdl.SDL_GetGamepadVendorForID(jid)
                pid = sdl.SDL_GetGamepadProductForID(jid)
                if vid in _IGNORED_VIDS or (vid, pid) in _IGNORED_VID_PID:
                    continue
                name = (sdl.SDL_GetGamepadNameForID(jid) or b"?").decode(errors="replace")
                found.append((jid, vid, pid, name))
        finally:
            sdl.SDL_free(ids)
        found.sort(key=lambda c: c[1] != _VALVE_VID)
        return found

    def _close(self):
        if self._pad is not None:
            self._sdl.SDL_CloseGamepad(self._pad)
            log.info(f"SDL controller disconnected: {self._pad_desc}")
            self._pad = None
            self._pad_desc = None

    def poll(self):
        """Current state as (wButtons, lt, rt, lx, ly, rx, ry) in XInput's
        ranges and directions, or None if no suitable gamepad is open."""
        if not self._load():
            return None
        sdl = self._sdl
        sdl.SDL_UpdateGamepads()
        if self._pad is not None and not sdl.SDL_GamepadConnected(self._pad):
            self._close()
        if self._pad is None:
            now = time.perf_counter()
            if now - self._last_scan < _RESCAN_INTERVAL_S:
                return None
            self._last_scan = now
            for jid, vid, pid, name in self._candidates():
                pad = sdl.SDL_OpenGamepad(jid)
                if pad:
                    self._pad = pad
                    self._pad_desc = f"{name} ({vid:04X}:{pid:04X})"
                    log.info(f"SDL controller connected: {self._pad_desc}")
                    break
            if self._pad is None:
                return None
        pad = self._pad
        mask = 0
        for button, bit in _SDL_BUTTON_TO_XINPUT_BIT.items():
            if sdl.SDL_GetGamepadButton(pad, button):
                mask |= bit

        def axis(a):
            return sdl.SDL_GetGamepadAxis(pad, a)

        def flip(v):  # SDL's Y is down-positive; XInput's is up-positive
            return max(-32768, min(32767, -v))

        # SDL triggers are 0..32767; XInput's are 0..255.
        lt = max(0, axis(_AXIS_LT)) * 255 // 32767
        rt = max(0, axis(_AXIS_RT)) * 255 // 32767
        return (mask, lt, rt, axis(_AXIS_LEFTX), flip(axis(_AXIS_LEFTY)),
                axis(_AXIS_RIGHTX), flip(axis(_AXIS_RIGHTY)))

    def release(self):
        """Close the open gamepad, if any (XInput took over)."""
        if self._sdl is not None:
            self._close()
