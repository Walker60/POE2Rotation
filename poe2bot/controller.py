"""Virtual Xbox 360 controller output, via vgamepad/ViGEmBus.

Controller keys are encoded as "controller:<button>", like hotkeys.py's
"mouse:<button>"; the helpers below are the only place that encoding lives.

Never import vgamepad at module scope: importing it connects to ViGEmBus and
raises if the driver is missing, which would break keyboard-only users.
_get_pad() imports it on first use.

A from-source `pip install` installs ViGEmBus via vgamepad's post-install
hook, but the packaged .exe never runs pip, so install_vigembus() lets the
app offer the driver install itself.

Passthrough mode: games usually read only one controller (on the Steam Deck,
PoE2 reads whichever existed first). To let the player keep playing on the
real controller while the bot presses buttons, the virtual pad mirrors the
real controller's full state and ORs in the bot's presses. Sticks are pure
passthrough; rotations never drive them.
"""
import importlib.util
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

from poe2bot import controller_input
from poe2bot.log_setup import get_logger

log = get_logger()

CONTROLLER_PREFIX = "controller:"

# Triggers aren't XUSB_BUTTON bits; they're set via left_trigger/right_trigger
# and treated as buttons: press = 255, release = 0.
_DIGITAL_BUTTONS = {
    "a": "XUSB_GAMEPAD_A",
    "b": "XUSB_GAMEPAD_B",
    "x": "XUSB_GAMEPAD_X",
    "y": "XUSB_GAMEPAD_Y",
    "lb": "XUSB_GAMEPAD_LEFT_SHOULDER",
    "rb": "XUSB_GAMEPAD_RIGHT_SHOULDER",
    "back": "XUSB_GAMEPAD_BACK",
    "start": "XUSB_GAMEPAD_START",
    "ls": "XUSB_GAMEPAD_LEFT_THUMB",
    "rs": "XUSB_GAMEPAD_RIGHT_THUMB",
    "dpad_up": "XUSB_GAMEPAD_DPAD_UP",
    "dpad_down": "XUSB_GAMEPAD_DPAD_DOWN",
    "dpad_left": "XUSB_GAMEPAD_DPAD_LEFT",
    "dpad_right": "XUSB_GAMEPAD_DPAD_RIGHT",
}
_TRIGGERS = ("lt", "rt")
VALID_BUTTON_NAMES = frozenset(_DIGITAL_BUTTONS) | frozenset(_TRIGGERS)


def is_controller_key(key) -> bool:
    return bool(key) and key.startswith(CONTROLLER_PREFIX)


def controller_button_of(key: str) -> str:
    return key[len(CONTROLLER_PREFIX):]


def encode_controller_key(name: str) -> str:
    return f"{CONTROLLER_PREFIX}{name}"


class ControllerUnavailable(RuntimeError):
    """Raised when the virtual controller can't be created -- vgamepad
    isn't installed, or its ViGEmBus driver isn't installed/running."""


_pad_lock = threading.Lock()
_init_lock = threading.Lock()
_pad = None
_vg = None  # the imported vgamepad module

# ---- passthrough mode (see module docstring) --------------------------------
_bot_wants = {}                       # name -> True while a rotation holds it
_passthrough_enabled = False
_passthrough_thread = None
_passthrough_stop = None              # Event for the running thread (fresh per thread)
_PASSTHROUGH_RETRY_S = 3.0            # retry interval while the pad can't be created
_PASSTHROUGH_POLL_S = 0.015           # matches controller_input.POLL_INTERVAL_S


def find_vigembus_installer() -> "Path | None":
    """Path to the ViGEmBus .msi bundled with vgamepad, or None (always None
    off Windows, where vgamepad uses uinput). Never imports vgamepad, since
    that import is what fails without the driver. Frozen builds look under
    sys._MEIPASS/vgamepad (windows.spec's collect_data_files); source runs use
    find_spec, which locates the package without executing it."""
    if sys.platform != "win32":
        return None
    arch = "x64" if platform.architecture()[0] == "64bit" else "x86"
    tail = Path("win") / "vigem" / "install" / arch / f"ViGEmBusSetup_{arch}.msi"

    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "vgamepad" / tail)
    else:
        spec = importlib.util.find_spec("vgamepad")
        if spec and spec.submodule_search_locations:
            candidates.append(Path(list(spec.submodule_search_locations)[0]) / tail)

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def install_vigembus():
    """Run vgamepad's bundled ViGEmBus installer.

    BLOCKING (includes the UAC prompt) -- call from a background thread, never
    Tk's. Safe to re-run. Raises RuntimeError if the installer is missing or
    msiexec fails; exit code 3010 (reboot required) counts as success."""
    installer = find_vigembus_installer()
    if installer is None:
        raise RuntimeError(
            "Could not find vgamepad's bundled ViGEmBus installer. Installing it manually from "
            "https://github.com/ViGEm/ViGEmBus/releases (or reinstalling/redownloading poe2bot) "
            "should fix this.")
    try:
        result = subprocess.run(["msiexec", "/i", str(installer), "/passive", "/norestart"],
                                capture_output=True, text=True)  # /passive, not /qn: fully silent mode can't show the UAC prompt this per-machine driver needs
    except OSError as e:
        raise RuntimeError(f"Could not launch msiexec: {e}") from e
    if result.returncode not in (0, 3010):
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(
            f"msiexec exited with code {result.returncode}" + (f": {detail}" if detail else ""))


_linux_uinput_identity_patched = False


def _patch_linux_vgamepad_identity():
    """vgamepad's Linux backend creates its uinput device with no vendor/
    product ID, and SDL (which most games, Proton included, use) ignores
    controllers it can't match by ID, even though evtest/jstest see them.
    See https://discourse.libsdl.org/t/uinput-controller/27972.

    Patch libevdev.Device.create_uinput_device (vgamepad has no hook) to give
    any ID-less device a real Xbox 360 identity: BUS_USB, VID 0x045E, PID
    0x028E, as xpad reports. Idempotent."""
    global _linux_uinput_identity_patched
    if _linux_uinput_identity_patched:
        return
    import libevdev

    original_create_uinput_device = libevdev.Device.create_uinput_device

    def _create_uinput_device_with_xbox_identity(self, *args, **kwargs):
        current = self.id
        # `.id` is a dict or an object depending on the libevdev release.
        get = current.get if isinstance(current, dict) else (lambda k, d=0: getattr(current, k, d))
        if not (get("vendor") or get("product") or get("bustype")):
            self.id = {"bustype": 0x03, "vendor": 0x045E, "product": 0x028E}
        uinput = original_create_uinput_device(self, *args, **kwargs)
        # With a real Xbox identity, only the devnode distinguishes this pad;
        # record it so ControllerReader never reads it back.
        devnode = getattr(uinput, "devnode", None)
        if devnode:
            controller_input.register_virtual_devnode(devnode)
        else:
            log.warning("could not determine the virtual pad's device node; controller passthrough "
                        "may read the bot's own pad back if it is the only gamepad visible")
        return uinput

    libevdev.Device.create_uinput_device = _create_uinput_device_with_xbox_identity
    _linux_uinput_identity_patched = True


def _get_pad():
    """Lazily create the shared virtual controller. Failures aren't cached,
    so installing ViGEmBus mid-session works without a restart."""
    global _pad, _vg
    if _pad is not None:
        return _pad
    with _init_lock:
        if _pad is None:
            try:
                import vgamepad as vg
            except Exception as e:
                # On Windows this usually means ViGEmBus is missing: importing
                # vgamepad connects to the driver, so that fails here rather
                # than at VX360Gamepad().
                fix = ("Windows > Settings > Controller > Install ViGEmBus Driver... "
                       "should fix this (or run it manually from "
                       "https://github.com/ViGEm/ViGEmBus/releases)." if sys.platform == "win32" else
                       "Make sure it's installed (pip install vgamepad).")
                raise ControllerUnavailable(
                    f"vgamepad could not be imported -- {fix} Details: {e}") from e
            if sys.platform != "win32":
                _patch_linux_vgamepad_identity()
            slots_before = controller_input.connected_xinput_slots() if sys.platform == "win32" else None
            try:
                pad = vg.VX360Gamepad()
            except Exception as e:
                raise ControllerUnavailable(
                    "Could not create a virtual Xbox 360 controller -- ViGEmBus may not be "
                    "installed or running. Reinstalling the vgamepad pip package re-runs its "
                    f"driver installer. Details: {e}") from e
            _vg, _pad = vg, pad
            if slots_before is not None:
                threading.Thread(target=_identify_virtual_xinput_slot, args=(slots_before,),
                                 name="controller-slot-probe", daemon=True).start()
    return _pad


def _identify_virtual_xinput_slot(slots_before: set):
    """Windows: ViGEm assigns the new pad an XInput slot asynchronously, so
    watch (up to ~3s) for exactly one slot to appear that wasn't connected
    before creation, and tell ControllerReader to never read it as the real
    controller. Ambiguous (a real pad plugged in at the same moment) or
    nothing new: leave it alone, logged."""
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline:
        new_slots = controller_input.connected_xinput_slots() - slots_before
        if len(new_slots) == 1:
            controller_input.register_virtual_xinput_slot(next(iter(new_slots)))
            return
        if len(new_slots) > 1:
            break
        time.sleep(0.05)
    log.warning("could not identify which XInput slot the virtual controller is on; if passthrough "
                "mirrors the bot's own presses, set POE2BOT_CONTROLLER_INDEX to your real controller's slot")


def warm_up():
    """Best-effort early creation of the virtual controller. Proton and Steam
    Input (on the Deck and on Windows) may only see controllers present when
    they start, so a pad created on the first press can go unseen. On Windows
    app.py only calls this once Active Device is Controller, so keyboard-only
    users never get a virtual pad."""
    try:
        _get_pad()
    except Exception as e:
        log.info("Controller warm-up skipped, will retry on first real press: %s", e)


def press(name: str):
    """Press and flush a button/trigger by bare name (e.g. "a", "lt"). In
    passthrough mode the press is merged with the real controller's state
    and flushed immediately, not on the loop's next tick."""
    _get_pad()
    passthrough = False
    with _pad_lock:
        _bot_wants[name] = True
        passthrough = _passthrough_enabled
        if not passthrough:
            _write_bot_only_locked(name, True)
    if passthrough:
        _flush_combined_state()


def release(name: str):
    """Release and flush a button/trigger; see press()."""
    _get_pad()
    passthrough = False
    with _pad_lock:
        _bot_wants.pop(name, None)
        passthrough = _passthrough_enabled
        if not passthrough:
            _write_bot_only_locked(name, False)
    if passthrough:
        _flush_combined_state()


def _write_bot_only_locked(name: str, is_press: bool):
    """Write one button directly and flush. Only while passthrough is off;
    when on, _flush_combined_state() is the sole writer. Caller holds
    _pad_lock."""
    pad = _get_pad()
    if name in _TRIGGERS:
        (pad.left_trigger if name == "lt" else pad.right_trigger)(value=255 if is_press else 0)
    else:
        (pad.press_button if is_press else pad.release_button)(
            button=getattr(_vg.XUSB_BUTTON, _DIGITAL_BUTTONS[name]))
    pad.update()


def set_passthrough_enabled(enabled: bool):
    """Start or stop the passthrough mirroring thread. Idempotent."""
    global _passthrough_enabled, _passthrough_thread, _passthrough_stop
    with _pad_lock:
        if enabled == _passthrough_enabled:
            return
        _passthrough_enabled = enabled
        if enabled:
            # A fresh Event per thread: re-clearing a shared one would revive
            # a just-stopped thread that hasn't exited yet.
            _passthrough_stop = threading.Event()
            _passthrough_thread = threading.Thread(
                target=_passthrough_loop, args=(_passthrough_stop,),
                name="controller-passthrough", daemon=True)
            _passthrough_thread.start()
        else:
            _passthrough_stop.set()
            _passthrough_stop = None
            _passthrough_thread = None
            # Drop the last mirrored real-controller state, keeping only what
            # the bot itself is holding.
            if _pad is not None:
                _write_bot_state_locked()


def _passthrough_loop(stop: threading.Event):
    interval = _PASSTHROUGH_POLL_S
    while not stop.wait(timeout=interval):
        interval = _PASSTHROUGH_POLL_S if _flush_combined_state() else _PASSTHROUGH_RETRY_S


def _flush_combined_state():
    """Write the combined real-controller + bot state to the pad. Returns
    False only if the pad can't be created yet (the caller retries)."""
    try:
        pad = _get_pad()
    except ControllerUnavailable:
        return False
    snapshot = controller_input.get_controller_reader().snapshot()
    with _pad_lock:
        if not _passthrough_enabled:
            return True  # disabled before we got the lock
        for name in _DIGITAL_BUTTONS:
            pressed = _bot_wants.get(name, False) or snapshot.buttons.get(name, False)
            (pad.press_button if pressed else pad.release_button)(
                button=getattr(_vg.XUSB_BUTTON, _DIGITAL_BUTTONS[name]))
        for name, real_value in (("lt", snapshot.lt), ("rt", snapshot.rt)):
            bot_value = 255 if _bot_wants.get(name, False) else 0
            (pad.left_trigger if name == "lt" else pad.right_trigger)(value=max(bot_value, real_value))
        lx, ly = snapshot.left_stick
        rx, ry = snapshot.right_stick
        pad.left_joystick_float(x_value_float=lx, y_value_float=ly)
        pad.right_joystick_float(x_value_float=rx, y_value_float=ry)
        pad.update()
    return True


def _write_bot_state_locked():
    """Write only _bot_wants (everything else released, sticks centered) and
    flush. Caller holds _pad_lock and has checked _pad isn't None."""
    for name in _DIGITAL_BUTTONS:
        (_pad.press_button if _bot_wants.get(name, False) else _pad.release_button)(
            button=getattr(_vg.XUSB_BUTTON, _DIGITAL_BUTTONS[name]))
    _pad.left_trigger(value=255 if _bot_wants.get("lt", False) else 0)
    _pad.right_trigger(value=255 if _bot_wants.get("rt", False) else 0)
    _pad.left_joystick_float(x_value_float=0.0, y_value_float=0.0)
    _pad.right_joystick_float(x_value_float=0.0, y_value_float=0.0)
    _pad.update()


def release_all():
    """On shutdown: stop passthrough, clear _bot_wants, and release
    everything. No-op if no pad was created."""
    if _pad is None:
        return
    set_passthrough_enabled(False)
    with _pad_lock:
        _bot_wants.clear()
        _write_bot_state_locked()
