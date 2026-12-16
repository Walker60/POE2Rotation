"""Reads a real gamepad, as a hotkey source for hotkeys.py and as the state
source for controller.py's passthrough mode (snapshot()).

Backends: XInput via ctypes on Windows; evdev on Linux (Steam Deck), which
is event-driven since evdev has no "current state" call. Button and axis
mappings vary by device; see README's Steam Deck section.

controller.py is the writing half (the virtual pad). The reader must never
read that pad back; see register_virtual_devnode/register_virtual_xinput_slot.
"""
import os
import select
import sys
import threading
import time

from poe2bot import config
from poe2bot.log_setup import get_logger
from poe2bot.warn_once import WarnOnce

log = get_logger()

_IS_WINDOWS = sys.platform == "win32"

TRIGGER_THRESHOLD = 30  # of 0-255

# Our own virtual pad must never be read as the real controller: passthrough
# would latch the bot's presses on, and they'd fire controller hotkeys. It can
# be the only gamepad visible (e.g. Steam Input hiding the Deck's controls).
_virtual_devnodes = set()      # Linux: realpath'd /dev/input/eventN of our own uinput pad(s)
_virtual_xinput_slot = None    # Windows: the XInput user index ViGEm assigned our pad


def register_virtual_devnode(path: str):
    """Called by controller.py right after creating its uinput pad (Linux)."""
    _virtual_devnodes.add(os.path.realpath(path))
    reader = _singleton
    if reader is not None and not _IS_WINDOWS:
        with reader._lock:
            reader._device_generation += 1  # force a rescan in case it had just opened that node


def register_virtual_xinput_slot(slot: int):
    """Called by controller.py once it knows its ViGEm pad's XInput slot (Windows)."""
    global _virtual_xinput_slot
    _virtual_xinput_slot = slot
    log.info(f"virtual controller is on XInput slot {slot}; it will not be read as an input device")
POLL_INTERVAL_S = 0.015  # ~66Hz

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _XINPUT_GAMEPAD(ctypes.Structure):
        _fields_ = [
            ("wButtons", wintypes.WORD),
            ("bLeftTrigger", ctypes.c_ubyte),
            ("bRightTrigger", ctypes.c_ubyte),
            ("sThumbLX", ctypes.c_short),
            ("sThumbLY", ctypes.c_short),
            ("sThumbRX", ctypes.c_short),
            ("sThumbRY", ctypes.c_short),
        ]

    class _XINPUT_STATE(ctypes.Structure):
        _fields_ = [
            ("dwPacketNumber", wintypes.DWORD),
            ("Gamepad", _XINPUT_GAMEPAD),
        ]

    # Never let ctypes guess a Win32 signature.
    _xinput_get_state = ctypes.windll.xinput1_4.XInputGetState
    _xinput_get_state.restype = wintypes.DWORD
    _xinput_get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]

    _ERROR_SUCCESS = 0

    def connected_xinput_slots() -> set:
        """Every XInput user index (0-3) that currently has a controller."""
        state = _XINPUT_STATE()
        return {slot for slot in range(4) if _xinput_get_state(slot, ctypes.byref(state)) == _ERROR_SUCCESS}

    _BUTTON_BITS = {
        "dpad_up": 0x0001, "dpad_down": 0x0002, "dpad_left": 0x0004, "dpad_right": 0x0008,
        "start": 0x0010, "back": 0x0020, "ls": 0x0040, "rs": 0x0080,
        "lb": 0x0100, "rb": 0x0200, "a": 0x1000, "b": 0x2000, "x": 0x4000, "y": 0x8000,
    }
    _ALL_BUTTON_NAMES = frozenset(_BUTTON_BITS)
else:
    # evdev is optional: without it the reader warns once and sees no controller.
    try:
        import evdev
        from evdev import ecodes
    except ImportError as e:
        evdev = None
        ecodes = None
        _evdev_import_error = e
    else:
        _evdev_import_error = None

    _RESCAN_INTERVAL_S = 1.0  # how often to retry finding a device when none is connected
    _EVDEV_SELECT_TIMEOUT_S = 0.25  # max delay before an idle loop notices set_index()

    # SOUTH = A, EAST = B. Despite the names, the Steam Deck reports NORTH for
    # X and WEST for Y (verified on hardware).
    _KEY_CODE_TO_BUTTON = {
        ecodes.BTN_SOUTH: "a", ecodes.BTN_EAST: "b",
        ecodes.BTN_NORTH: "x", ecodes.BTN_WEST: "y",
        ecodes.BTN_TL: "lb", ecodes.BTN_TR: "rb",
        ecodes.BTN_SELECT: "back", ecodes.BTN_START: "start",
        ecodes.BTN_THUMBL: "ls", ecodes.BTN_THUMBR: "rs",
        # Some devices report the d-pad as buttons, others via ABS_HAT0X/Y.
        ecodes.BTN_DPAD_UP: "dpad_up", ecodes.BTN_DPAD_DOWN: "dpad_down",
        ecodes.BTN_DPAD_LEFT: "dpad_left", ecodes.BTN_DPAD_RIGHT: "dpad_right",
    } if evdev is not None else {}

    _HAT_AXIS_TO_BUTTONS = {
        ecodes.ABS_HAT0X: {-1: "dpad_left", 1: "dpad_right"},
        ecodes.ABS_HAT0Y: {-1: "dpad_up", 1: "dpad_down"},
    } if evdev is not None else {}

    _TRIGGER_AXES = {ecodes.ABS_Z: "lt", ecodes.ABS_RZ: "rt"} if evdev is not None else {}

    # code -> (side, axis); only used by snapshot().
    _STICK_AXES = {
        ecodes.ABS_X: ("left", "x"), ecodes.ABS_Y: ("left", "y"),
        ecodes.ABS_RX: ("right", "x"), ecodes.ABS_RY: ("right", "y"),
    } if evdev is not None else {}

    _ALL_BUTTON_NAMES = frozenset(_KEY_CODE_TO_BUTTON.values())

    # Reporting any one of these makes a device "gamepad-like".
    _GAMEPAD_INDICATOR_CODES = {
        ecodes.BTN_SOUTH, ecodes.BTN_EAST, ecodes.BTN_NORTH, ecodes.BTN_WEST,
        ecodes.BTN_GAMEPAD, ecodes.BTN_THUMBL, ecodes.BTN_THUMBR, ecodes.BTN_TRIGGER,
    } if evdev is not None else set()


class ControllerSnapshot:
    """A controller's full state at one moment; neutral if disconnected."""
    __slots__ = ("buttons", "lt", "rt", "left_stick", "right_stick")

    def __init__(self, buttons, lt=0, rt=0, left_stick=(0.0, 0.0), right_stick=(0.0, 0.0)):
        self.buttons = buttons          # dict[str, bool]
        self.lt = lt                    # 0-255 analog depth
        self.rt = rt                    # 0-255
        self.left_stick = left_stick    # (x, y), each -1.0..1.0, positive y = up
        self.right_stick = right_stick  # (x, y), each -1.0..1.0, positive y = up


class ControllerReader:
    """Watches one gamepad (XInput slot or evdev device) on a daemon thread
    and fires callbacks once per press/release transition, not per poll.
    Callbacks run on that thread."""

    def __init__(self, index=None):
        self._index = config.CONTROLLER_INDEX if index is None else index
        self._lock = threading.Lock()
        self._down_subscribers = {}   # button_name -> list[callback]
        self._up_subscribers = {}     # button_name -> list[callback]
        self._any_subscribers = []    # list[callback(button_name)], for capture flows
        self._warned_disconnected = WarnOnce()
        # Analog state for snapshot(); always accessed under self._lock.
        self._trigger_raw = {"lt": 0, "rt": 0}
        self._stick_raw = {"left": (0.0, 0.0), "right": (0.0, 0.0)}
        if _IS_WINDOWS:
            self._prev_mask = 0
            self._prev_trigger = {"lt": False, "rt": False}
        else:
            self._held = set()            # button names currently down
            self._hat_state = {}          # ABS_HAT* code -> last nonzero value seen
            self._axis_max = {}           # ABS_Z/ABS_RZ code -> this device's reported max
            self._stick_range = {}        # ABS_X/Y/RX/RY code -> (min, max) this device reports
            self._device_generation = 0   # bumped to force the poll loop to reopen
        # Runs for the process lifetime; there's no stop().
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def set_index(self, new_index: int):
        """Switch controllers live. Only records the target; the poll thread
        releases held buttons itself, since resetting them here would race it."""
        with self._lock:
            self._index = new_index
            if not _IS_WINDOWS:
                self._device_generation += 1

    def on_button_down(self, button_name: str, callback):
        with self._lock:
            self._down_subscribers.setdefault(button_name, []).append(callback)

    def off_button_down(self, button_name: str, callback):
        with self._lock:
            subs = self._down_subscribers.get(button_name)
            if subs and callback in subs:
                subs.remove(callback)

    def on_button_up(self, button_name: str, callback):
        with self._lock:
            self._up_subscribers.setdefault(button_name, []).append(callback)

    def off_button_up(self, button_name: str, callback):
        with self._lock:
            subs = self._up_subscribers.get(button_name)
            if subs and callback in subs:
                subs.remove(callback)

    def on_any_button_down(self, callback):
        with self._lock:
            self._any_subscribers.append(callback)

    def off_any_button_down(self, callback):
        with self._lock:
            if callback in self._any_subscribers:
                self._any_subscribers.remove(callback)

    def snapshot(self) -> ControllerSnapshot:
        """Non-blocking, thread-safe copy of the latest buttons, trigger
        depths, and stick positions, for controller.py's passthrough."""
        with self._lock:
            if _IS_WINDOWS:
                buttons = {name: bool(self._prev_mask & bit) for name, bit in _BUTTON_BITS.items()}
            else:
                buttons = {name: (name in self._held) for name in _ALL_BUTTON_NAMES}
            return ControllerSnapshot(
                buttons=buttons,
                lt=self._trigger_raw["lt"], rt=self._trigger_raw["rt"],
                left_stick=self._stick_raw["left"], right_stick=self._stick_raw["right"])

    def _poll_loop(self):
        if _IS_WINDOWS:
            self._poll_loop_xinput()
        else:
            self._poll_loop_evdev()

    # ---- Windows/XInput backend ---------------------------------------------

    def _effective_xinput_index(self):
        """The slot to read: self._index if a real (non-virtual) pad is on it,
        otherwise the first other connected slot, or None if there isn't one.
        This lets a pad that Steam Input etc. put on another slot work without
        setting POE2BOT_CONTROLLER_INDEX. Rescanned at most once a second (or
        when the target index changes / a read fails), since querying empty
        XInput slots is slow."""
        now = time.perf_counter()
        if self._index != self._scanned_for_index or now - self._fallback_checked_at >= 1.0:
            self._fallback_checked_at = now
            self._scanned_for_index = self._index
            candidates = connected_xinput_slots() - {_virtual_xinput_slot}
            if self._index in candidates:
                chosen = self._index
            else:
                chosen = min(candidates) if candidates else None
            if chosen != self._fallback_slot:
                if chosen is not None and chosen != self._index:
                    log.info(f"no controller on XInput slot {self._index}; reading slot {chosen} instead")
                self._fallback_slot = chosen
        return self._fallback_slot

    def _poll_loop_xinput(self):
        """Reads XInput when a real pad is there; otherwise falls back to
        SDL3 (sdl_gamepad.py) for pads XInput can't see, e.g. a Steam
        Controller without Steam Input emulating an Xbox pad."""
        from poe2bot.sdl_gamepad import SdlGamepadSource  # this thread owns every SDL call

        state = _XINPUT_STATE()
        sdl = SdlGamepadSource()
        self._fallback_checked_at = 0.0
        self._fallback_slot = None
        self._scanned_for_index = None
        last_source = None  # an XInput slot, "sdl", or None
        while True:
            time.sleep(POLL_INTERVAL_S)
            slot = self._effective_xinput_index()
            source = snap = None
            if slot is not None:
                if _xinput_get_state(slot, ctypes.byref(state)) == _ERROR_SUCCESS:
                    gp = state.Gamepad
                    source = slot
                    snap = (gp.wButtons, gp.bLeftTrigger, gp.bRightTrigger,
                            gp.sThumbLX, gp.sThumbLY, gp.sThumbRX, gp.sThumbRY)
                else:
                    self._scanned_for_index = None  # pad dropped: rescan now; it may have moved slots
            if source is None:
                snap = sdl.poll()
                if snap is not None:
                    source = "sdl"
            elif last_source == "sdl":
                sdl.release()
            if source != last_source:
                # Switched devices: release whatever was held on the old one.
                self._release_all_held()
                last_source = source
            if snap is None:
                self._handle_disconnected()
                continue
            self._warned_disconnected.clear()
            self._process_snapshot(*snap)

    def _process_snapshot(self, mask: int, left_trigger: int, right_trigger: int,
                           lx: int = 0, ly: int = 0, rx: int = 0, ry: int = 0):
        """Edge detection, separate from ctypes polling so tests can feed
        synthetic values. Sticks are XInput's -32768..32767, positive y = up."""
        newly_pressed = mask & ~self._prev_mask
        newly_released = self._prev_mask & ~mask
        self._prev_mask = mask
        for name, bit in _BUTTON_BITS.items():
            if newly_pressed & bit:
                self._dispatch(name)
            if newly_released & bit:
                self._dispatch_up(name)
        for name, raw in (("lt", left_trigger), ("rt", right_trigger)):
            pressed = raw >= TRIGGER_THRESHOLD
            if pressed and not self._prev_trigger[name]:
                self._dispatch(name)
            elif not pressed and self._prev_trigger[name]:
                self._dispatch_up(name)
            self._prev_trigger[name] = pressed
        with self._lock:
            self._trigger_raw["lt"] = left_trigger
            self._trigger_raw["rt"] = right_trigger
            self._stick_raw["left"] = (lx / 32768.0, ly / 32768.0)
            self._stick_raw["right"] = (rx / 32768.0, ry / 32768.0)

    # ---- Linux/evdev backend -------------------------------------------------

    def _candidate_gamepad_paths(self):
        """Gamepad-like /dev/input/event* paths, sorted, excluding our own
        virtual pad; CONTROLLER_INDEX picks the Nth. If none, logs a one-time
        dump of all devices -- common on a Steam Deck, where Steam Input hides
        the built-in controls from apps it isn't running."""
        paths = []
        seen = []
        for path in sorted(evdev.list_devices()):
            if os.path.realpath(path) in _virtual_devnodes:
                seen.append((path, "<poe2bot's own virtual pad -- skipped>", False))
                continue
            try:
                dev = evdev.InputDevice(path)
            except (OSError, PermissionError):
                seen.append((path, "<unreadable>", False))
                continue
            try:
                key_caps = dev.capabilities().get(ecodes.EV_KEY, [])
                is_gamepad_like = any(code in key_caps for code in _GAMEPAD_INDICATOR_CODES)
                seen.append((path, dev.name, is_gamepad_like))
                if is_gamepad_like:
                    paths.append(path)
            finally:
                dev.close()
        if not paths:
            self._log_device_dump_once(seen)
        return paths

    def _log_device_dump_once(self, seen):
        if self._warned_disconnected.already_warned:
            return  # don't repeat on every rescan
        if not seen:
            log.info("no /dev/input devices found at all")
            return
        lines = "\n".join(f"  {path}  name={name!r}  gamepad-like={is_gamepad}"
                           for path, name, is_gamepad in seen)
        log.info(
            f"no gamepad-like /dev/input device found; every device currently visible:\n{lines}\n"
            f"On a Steam Deck, the built-in controls are normally owned by Steam Input and only "
            f"exposed to a game Steam is actively running/targeting -- see README's Steam Deck "
            f"section for how to get them recognized here too.")

    def _open_evdev_device(self):
        paths = self._candidate_gamepad_paths()
        if not (0 <= self._index < len(paths)):
            return None
        try:
            device = evdev.InputDevice(paths[self._index])
        except PermissionError:
            log.warning(
                f"found a gamepad at {paths[self._index]} but can't open it -- your user likely "
                f"needs to be in the 'input' group (or an equivalent udev rule) to read it")
            return None
        except OSError:
            return None
        abs_caps = dict(device.capabilities(absinfo=True).get(ecodes.EV_ABS, []))
        self._axis_max = {code: (abs_caps[code].max or 255) for code in _TRIGGER_AXES if code in abs_caps}
        # Stick ranges vary by device. Axes with min == max are skipped and read
        # as centered.
        self._stick_range = {
            code: (abs_caps[code].min, abs_caps[code].max)
            for code in _STICK_AXES if code in abs_caps and abs_caps[code].max != abs_caps[code].min
        }
        return device

    def _poll_loop_evdev(self):
        if evdev is None:
            self._warned_disconnected.warn_once(lambda: log.warning(
                "the `evdev` package is not installed -- real-controller input is disabled. "
                "Install it with `pip install evdev` (see README's Steam Deck section). "
                f"Import error: {_evdev_import_error}"))
            return

        device = None
        my_generation = None
        while True:
            if device is None or my_generation != self._device_generation:
                if device is not None:
                    try:
                        device.close()
                    except OSError:
                        pass
                    device = None
                    # set_index() switched devices: release the old one's held buttons.
                    self._release_all_held()
                my_generation = self._device_generation
                device = self._open_evdev_device()
                if device is None:
                    self._handle_disconnected()
                    time.sleep(_RESCAN_INTERVAL_S)
                    continue
                self._warned_disconnected.clear()
            try:
                # Bounded select() instead of read_loop() so set_index() is
                # noticed even while the device sends no events.
                ready, _, _ = select.select([device.fd], [], [], _EVDEV_SELECT_TIMEOUT_S)
                if ready:
                    for event in device.read():
                        self._handle_evdev_event(event)
            except (OSError, BlockingIOError):
                # Device gone: rescan next iteration, releasing held buttons so
                # held-trigger rotations stop.
                try:
                    device.close()
                except OSError:
                    pass
                device = None
                self._release_all_held()

    def _handle_evdev_event(self, event):
        if event.type == ecodes.EV_KEY:
            button = _KEY_CODE_TO_BUTTON.get(event.code)
            if button is None:
                return
            if event.value == 1:      # key down
                self._note_pressed(button)
            elif event.value == 0:    # key up
                self._note_released(button)
        elif event.type == ecodes.EV_ABS:
            if event.code in _HAT_AXIS_TO_BUTTONS:
                self._handle_hat_axis(event.code, event.value)
            elif event.code in _TRIGGER_AXES:
                self._handle_trigger_axis(event.code, event.value)
            elif event.code in _STICK_AXES:
                self._handle_stick_axis(event.code, event.value)

    def _handle_hat_axis(self, code, value):
        previous = self._hat_state.get(code, 0)
        if value == previous:
            return  # repeated value while held; not a new press
        side_map = _HAT_AXIS_TO_BUTTONS[code]
        if previous != 0:
            self._note_released(side_map.get(previous))
        if value != 0 and value in side_map:
            self._note_pressed(side_map[value])
        self._hat_state[code] = value

    def _handle_trigger_axis(self, code, value):
        name = _TRIGGER_AXES[code]
        axis_max = self._axis_max.get(code, 255)
        with self._lock:
            self._trigger_raw[name] = max(0, min(255, round(value * 255 / axis_max))) if axis_max else 0
        pressed = value >= axis_max * (TRIGGER_THRESHOLD / 255)
        if pressed:
            self._note_pressed(name)
        else:
            self._note_released(name)

    def _handle_stick_axis(self, code, value):
        """Normalize a stick axis to -1.0..1.0 using the device's range. No Y
        flip: the Steam Deck's evdev Y axis is already up-positive, like
        XInput/vgamepad (verified on hardware)."""
        side, axis = _STICK_AXES[code]
        axis_min, axis_max = self._stick_range.get(code, (-32768, 32767))
        span = axis_max - axis_min
        normalized = max(-1.0, min(1.0, 2.0 * (value - axis_min) / span - 1.0)) if span else 0.0
        with self._lock:
            x, y = self._stick_raw[side]
            self._stick_raw[side] = (normalized, y) if axis == "x" else (x, normalized)

    def _note_pressed(self, button_name: str):
        # Locked for snapshot(); _dispatch takes the same (non-reentrant) lock,
        # so call it after releasing.
        with self._lock:
            if button_name in self._held:
                return
            self._held.add(button_name)
        self._dispatch(button_name)

    def _note_released(self, button_name):
        if button_name is None:
            return
        with self._lock:
            if button_name not in self._held:
                return
            self._held.discard(button_name)
        self._dispatch_up(button_name)

    # ---- shared ---------------------------------------------------------------

    def _handle_disconnected(self):
        """Release everything held, so a held-trigger rotation doesn't loop
        forever after the controller drops out; then warn once."""
        self._release_all_held()

        def warn():
            if _IS_WINDOWS:
                log.warning("no controller found on any XInput slot or through SDL -- check that "
                            "it is connected and switched on")
            else:
                log.warning(
                    f"no gamepad found at index {self._index} -- set POE2BOT_CONTROLLER_INDEX if "
                    f"yours enumerates at a different index, or check `ls /dev/input/event*` and "
                    f"that your user can read it (see the 'input' group note above)")
        self._warned_disconnected.warn_once(warn)

    def _release_all_held(self):
        """Dispatch "up" for everything held and reset all state to neutral."""
        if _IS_WINDOWS:
            if self._prev_mask or any(self._prev_trigger.values()):
                for name, bit in _BUTTON_BITS.items():
                    if self._prev_mask & bit:
                        self._dispatch_up(name)
                for name, pressed in self._prev_trigger.items():
                    if pressed:
                        self._dispatch_up(name)
                self._prev_mask = 0
                self._prev_trigger = {"lt": False, "rt": False}
        else:
            for name in list(self._held):
                self._dispatch_up(name)
            with self._lock:
                self._held = set()
            self._hat_state = {}
        with self._lock:
            self._trigger_raw = {"lt": 0, "rt": 0}
            self._stick_raw = {"left": (0.0, 0.0), "right": (0.0, 0.0)}

    def _dispatch(self, button_name: str):
        with self._lock:
            callbacks = list(self._down_subscribers.get(button_name, ()))
            any_callbacks = list(self._any_subscribers)
        for cb in callbacks:
            cb()
        for cb in any_callbacks:
            cb(button_name)

    def _dispatch_up(self, button_name: str):
        with self._lock:
            callbacks = list(self._up_subscribers.get(button_name, ()))
        for cb in callbacks:
            cb()


_singleton = None
_singleton_lock = threading.Lock()


def get_controller_reader() -> ControllerReader:
    """Lazy singleton, so keyboard-only users never start the poll thread."""
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = ControllerReader()
    return _singleton


def peek_controller_reader():
    """The singleton if it exists, else None -- without creating it."""
    return _singleton


def linux_no_gamepad_visible() -> bool:
    """True on Linux with evdev when no gamepad-like device is visible at
    all (typically Steam Input owning the Deck's controls). Cheap enough for
    the Tk thread, so capture can warn instead of waiting forever. Creates the
    reader as a side effect."""
    if _IS_WINDOWS or evdev is None:
        return False
    return not get_controller_reader()._candidate_gamepad_paths()
