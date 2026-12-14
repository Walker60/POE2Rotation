import contextlib
import sys
import threading

import keyboard
import mouse

from poe2bot import config
from poe2bot.controller import controller_button_of, encode_controller_key, is_controller_key
from poe2bot.controller_input import get_controller_reader
from poe2bot.log_setup import get_logger

log = get_logger()


def _patch_linux_input_libs_root_check():
    """`keyboard` and `mouse` refuse to run on Linux unless euid is 0, but
    they only need read/write access to /dev/input/* and /dev/uinput, which
    group permissions grant (see README's Steam Deck section). Replace
    ensure_root() with a no-op in every _nix* submodule, since each imports
    it by name."""
    import keyboard._nixcommon
    import keyboard._nixkeyboard
    import keyboard._nixmouse
    import mouse._nixcommon
    import mouse._nixmouse
    noop = lambda: None
    keyboard._nixcommon.ensure_root = noop
    keyboard._nixkeyboard.ensure_root = noop
    keyboard._nixmouse.ensure_root = noop
    mouse._nixcommon.ensure_root = noop
    mouse._nixmouse.ensure_root = noop


if sys.platform.startswith("linux"):
    _patch_linux_input_libs_root_check()

MOUSE_PREFIX = "mouse:"
MOUSE_DISPLAY_NAMES = {
    "left": "Left Click",
    "right": "Right Click",
    "middle": "Middle Click",
    "x": "Mouse Button 4",
    "x2": "Mouse Button 5",
}


def is_mouse_hotkey(hotkey) -> bool:
    return bool(hotkey) and hotkey.startswith(MOUSE_PREFIX)


def mouse_button_of(hotkey: str) -> str:
    return hotkey[len(MOUSE_PREFIX):]


def encode_mouse_hotkey(button: str) -> str:
    return f"{MOUSE_PREFIX}{button}"


CONTROLLER_DISPLAY_NAMES = {
    "a": "A", "b": "B", "x": "X", "y": "Y",
    "lb": "Left Bumper", "rb": "Right Bumper", "lt": "Left Trigger", "rt": "Right Trigger",
    "back": "Back", "start": "Start", "ls": "Left Stick", "rs": "Right Stick",
    "dpad_up": "D-Pad Up", "dpad_down": "D-Pad Down", "dpad_left": "D-Pad Left", "dpad_right": "D-Pad Right",
}


def _keyboard_event_matcher(key: str):
    """Predicate: is a keyboard event for `key`? Matches by name or scan code,
    because on Windows the name is shifted while Shift is held ('1' -> '!'),
    which would otherwise miss presses and, worse, releases. Keypad events skip
    the scan-code match since numpad keys share scan codes with the arrows."""
    try:
        scan_codes = frozenset(keyboard.key_to_scan_codes(key))
    except (ValueError, KeyError):
        scan_codes = frozenset()

    def matches(event) -> bool:
        if event.name == key:
            return True
        return (event.scan_code in scan_codes
                and not getattr(event, "is_keypad", False))
    return matches


def classify(hotkey) -> str:
    """Which device `hotkey` refers to: "mouse", "controller", or "keyboard"
    (the fallback)."""
    if is_mouse_hotkey(hotkey):
        return "mouse"
    if is_controller_key(hotkey):
        return "controller"
    return "keyboard"


def display_name(hotkey) -> str:
    """Human-friendly label for a keyboard, 'mouse:<button>', or
    'controller:<button>' hotkey."""
    if not hotkey:
        return "(unbound)"
    kind = classify(hotkey)
    if kind == "mouse":
        button = mouse_button_of(hotkey)
        return MOUSE_DISPLAY_NAMES.get(button, f"Mouse {button}")
    if kind == "controller":
        button = controller_button_of(hotkey)
        return f"Controller: {CONTROLLER_DISPLAY_NAMES.get(button, button)}"
    return hotkey


class HotkeyManager:
    """Maps global hotkeys (keyboard keys, "mouse:<button>", or
    "controller:<button>") to rotations and dispatches into a RotationManager.

    Several rotations may share a key, so rotation-scoped keys use
    keyboard.hook()/mouse.on_button() directly (see _register_action_key);
    keyboard.add_hotkey() tracks one remover per key string and would leak
    registrations. Only the panic key uses add_hotkey().
    """

    def __init__(self, rotation_manager, panic_key: str = config.PANIC_KEY, screen_grab_hotkey: str = None,
                 bot_toggle_hotkey: str = None, on_bot_toggle=None):
        self._rotation_manager = rotation_manager
        self._panic_key = panic_key
        # *_keys: rotation name -> key (config, survives enable/disable).
        # *_handlers: rotation name -> (kind, down, up) live handles, only while enabled.
        self._trigger_keys = {}
        self._trigger_handlers = {}
        self._cancel_keys = {}
        self._cancel_handlers = {}
        self._reset_keys = {}
        self._reset_handlers = {}
        self._pause_keys = {}
        self._pause_handlers = {}
        self._screen_grab_hotkey = screen_grab_hotkey
        self._screen_grab_handlers = {}  # only while armed
        self._bot_toggle_hotkey = bot_toggle_hotkey
        self._bot_toggle_handlers = {}  # independent of _enabled
        self._on_bot_toggle = on_bot_toggle
        self._capture_lock = threading.Lock()  # see _capture()
        self._enabled = False
        self._register_panic_key()
        self._enabled = True
        self._register_bot_toggle_key()

    @property
    def panic_key(self) -> str:
        return self._panic_key

    def set_panic_key(self, new_panic_key: str):
        """Change the panic/stop-all key, re-registering it if enabled.
        unhook_all_hotkeys() only drops the panic key, the sole add_hotkey()
        registration."""
        # Validate first so a bad name can't leave us with no panic key.
        keyboard.parse_hotkey(new_panic_key)  # raises ValueError for an unknown key name
        if self._enabled:
            keyboard.unhook_all_hotkeys()
        self._panic_key = new_panic_key
        if self._enabled:
            self._register_panic_key()

    @property
    def screen_grab_hotkey(self):
        return self._screen_grab_hotkey

    def set_screen_grab_hotkey(self, new_hotkey):
        """Set (or clear, if falsy) the screen grab hotkey. It is only live
        while armed, so there's nothing to re-register."""
        self.disarm_screen_grab()
        self._screen_grab_hotkey = new_hotkey

    def arm_screen_grab(self, on_press) -> bool:
        """Register `on_press` on the screen grab hotkey, regardless of focus.
        It is called on the input library's thread, not Tk's. Returns False if
        no hotkey is configured. Callers must always disarm_screen_grab()
        afterward."""
        self.disarm_screen_grab()  # in case a previous wait was left armed
        if not self._screen_grab_hotkey:
            return False
        self._register_action_key(self._screen_grab_handlers, "grab", self._screen_grab_hotkey, on_press)
        return True

    def disarm_screen_grab(self):
        self._unregister_action_key(self._screen_grab_handlers, "grab")

    @property
    def bot_toggle_hotkey(self):
        return self._bot_toggle_hotkey

    def set_bot_toggle_hotkey(self, new_hotkey):
        """Set (or clear, if falsy) the Start/Stop hotkey. It stays live
        regardless of _enabled -- it must work while the bot is stopped -- so
        it is kept out of the registries disable_all() clears."""
        self._unregister_action_key(self._bot_toggle_handlers, "toggle")
        self._bot_toggle_hotkey = new_hotkey
        self._register_bot_toggle_key()

    def _register_bot_toggle_key(self):
        if self._bot_toggle_hotkey and self._on_bot_toggle:
            self._register_action_key(
                self._bot_toggle_handlers, "toggle", self._bot_toggle_hotkey, self._on_bot_toggle)

    def bound_to(self, hotkey: str) -> list:
        """Names of every rotation bound to `hotkey` as a trigger."""
        return [name for name, key in self._trigger_keys.items() if key == hotkey]

    def cancel_key_for(self, rotation_name: str):
        return self._cancel_keys.get(rotation_name)

    def set_cancel_key(self, rotation_name: str, cancel_key):
        """Set (or clear) the key that stops `rotation_name` if running, e.g.
        the game's dodge key. May be shared by several rotations."""
        self._set_action_key(self._cancel_keys, self._cancel_handlers,
                              self._rotation_manager.cancel, rotation_name, cancel_key)

    def reset_key_for(self, rotation_name: str):
        return self._reset_keys.get(rotation_name)

    def set_reset_key(self, rotation_name: str, reset_key):
        """Set (or clear) the key that restarts `rotation_name` from its first
        step if running. May be shared."""
        self._set_action_key(self._reset_keys, self._reset_handlers,
                              self._rotation_manager.reset, rotation_name, reset_key)

    def pause_key_for(self, rotation_name: str):
        return self._pause_keys.get(rotation_name)

    def set_pause_key(self, rotation_name: str, pause_key):
        """Set (or clear) the key that pauses `rotation_name` if running. May
        be shared."""
        self._set_action_key(self._pause_keys, self._pause_handlers,
                              self._rotation_manager.pause, rotation_name, pause_key)

    def _set_action_key(self, keys: dict, handlers: dict, action_fn, rotation_name: str, action_key):
        """Replace this rotation's key in `keys`, registering it against
        `action_fn(rotation_name)` if set and enabled."""
        self._unregister_action_key(handlers, rotation_name)
        keys[rotation_name] = action_key
        if action_key and self._enabled:
            self._register_action_key(
                handlers, rotation_name, action_key,
                lambda n=rotation_name: action_fn(n))

    def _register_action_key(self, handlers: dict, rotation_name: str, action_key: str, on_down, on_up=None):
        """Register `on_down` (and optional `on_up`, used for trigger keys) for
        a keyboard, mouse, or controller key, storing the handles in
        `handlers[rotation_name]`. Keyboard registrations ignore auto-repeat
        and match via _keyboard_event_matcher."""
        if is_mouse_hotkey(action_key):
            button = mouse_button_of(action_key)
            down_handler = mouse.on_button(on_down, buttons=(button,), types=(mouse.DOWN,))
            up_handler = mouse.on_button(on_up, buttons=(button,), types=(mouse.UP,)) if on_up else None
            handlers[rotation_name] = ("mouse", down_handler, up_handler)
        elif is_controller_key(action_key):
            button = controller_button_of(action_key)
            reader = get_controller_reader()

            def on_controller_down(cb=on_down):
                cb()
            reader.on_button_down(button, on_controller_down)
            up_handler = None
            if on_up:
                def on_controller_up(cb=on_up):
                    cb()
                reader.on_button_up(button, on_controller_up)
                up_handler = (button, on_controller_up)
            handlers[rotation_name] = ("controller", (button, on_controller_down), up_handler)
        else:
            matches = _keyboard_event_matcher(action_key)
            held = [False]

            # `held` swallows auto-repeat KEY_DOWNs, which would otherwise
            # toggle a Loop rotation or a toggle-mode pause off and on again.
            def on_key_event(event, cb_down=on_down, cb_up=on_up):
                if not matches(event):
                    return
                if event.event_type == keyboard.KEY_DOWN:
                    if held[0]:
                        return
                    held[0] = True
                    cb_down()
                elif event.event_type == keyboard.KEY_UP:
                    was_held, held[0] = held[0], False
                    if was_held and cb_up:
                        cb_up()
            keyboard.hook(on_key_event)
            handlers[rotation_name] = ("keyboard", on_key_event, None)

    def _unregister_action_key(self, handlers: dict, rotation_name: str):
        entry = handlers.pop(rotation_name, None)
        if entry is None:
            return
        kind, down_handler, up_handler = entry
        if kind == "mouse":
            mouse.unhook(down_handler)
            if up_handler is not None:
                mouse.unhook(up_handler)
        elif kind == "controller":
            button, callback = down_handler
            get_controller_reader().off_button_down(button, callback)
            if up_handler is not None:
                up_button, up_callback = up_handler
                get_controller_reader().off_button_up(up_button, up_callback)
        else:
            keyboard.unhook(down_handler)
            if up_handler is not None:
                keyboard.unhook(up_handler)

    def _register_panic_key(self):
        # Keyboard-only by design.
        try:
            keyboard.add_hotkey(self._panic_key, self._rotation_manager.stop_all)
        except ValueError:
            # Never leave the app without a panic key; fall back to f12.
            log.error(f"panic key '{self._panic_key}' is not a recognized key name; using 'f12' instead")
            self._panic_key = "f12"
            keyboard.add_hotkey(self._panic_key, self._rotation_manager.stop_all)

    def bind(self, hotkey: str, rotation_name: str):
        """Bind `rotation_name` to `hotkey`. Several rotations may share a
        hotkey; pressing it fires all of them."""
        if hotkey == self._panic_key:
            raise ValueError(f"'{display_name(hotkey)}' is reserved as the panic/stop-all key")
        if self._trigger_keys.get(rotation_name) == hotkey:
            return  # already bound to this hotkey, nothing to do
        self._unregister_action_key(self._trigger_handlers, rotation_name)
        self._trigger_keys[rotation_name] = hotkey
        if self._enabled:
            self._register_action_key(
                self._trigger_handlers, rotation_name, hotkey,
                lambda n=rotation_name: self._rotation_manager.trigger(n),
                lambda n=rotation_name: self._rotation_manager.trigger_released(n))
        log.info(f"bound '{hotkey}' -> '{rotation_name}'")

    def unbind(self, rotation_name: str):
        if rotation_name not in self._trigger_keys:
            return
        hotkey = self._trigger_keys.pop(rotation_name)
        self._unregister_action_key(self._trigger_handlers, rotation_name)
        log.info(f"unbound '{hotkey}' (was '{rotation_name}')")

    def rebind(self, new_hotkey, rotation_name: str):
        self.unbind(rotation_name)
        if new_hotkey:
            self.bind(new_hotkey, rotation_name)

    def _action_key_specs(self):
        """(keys, handlers, action_fn, release_fn) for trigger, cancel, reset
        and pause. release_fn is None except for triggers."""
        return (
            (self._trigger_keys, self._trigger_handlers,
             self._rotation_manager.trigger, self._rotation_manager.trigger_released),
            (self._cancel_keys, self._cancel_handlers, self._rotation_manager.cancel, None),
            (self._reset_keys, self._reset_handlers, self._rotation_manager.reset, None),
            (self._pause_keys, self._pause_handlers, self._rotation_manager.pause, None),
        )

    def enable_all(self):
        if self._enabled:
            return
        self._register_panic_key()
        for keys, handlers, action_fn, release_fn in self._action_key_specs():
            for rotation_name, key in keys.items():
                if key:
                    self._register_action_key(
                        handlers, rotation_name, key,
                        lambda n=rotation_name, fn=action_fn: fn(n),
                        (lambda n=rotation_name, fn=release_fn: fn(n)) if release_fn else None)
        self._enabled = True

    def disable_all(self):
        if not self._enabled:
            return
        # Releases the panic key (the only add_hotkey() registration).
        keyboard.unhook_all_hotkeys()
        for handlers in (self._trigger_handlers, self._cancel_handlers,
                          self._reset_handlers, self._pause_handlers):
            for rotation_name in list(handlers.keys()):
                self._unregister_action_key(handlers, rotation_name)
        self._enabled = False

    @contextlib.contextmanager
    def _suspend_all_action_keys(self):
        """Unregister every rotation action key (and the Start/Stop hotkey) so
        input pressed during capture doesn't fire them; restore on exit.
        Callers must hold self._capture_lock."""
        if self._enabled:
            for keys, handlers, _, _ in self._action_key_specs():
                for rotation_name in list(keys.keys()):
                    self._unregister_action_key(handlers, rotation_name)
        # Start/Stop is live regardless of _enabled, so suspend it too.
        self._unregister_action_key(self._bot_toggle_handlers, "toggle")
        try:
            yield
        finally:
            if "toggle" not in self._bot_toggle_handlers:  # set_bot_toggle_hotkey may have re-registered it meanwhile
                self._register_bot_toggle_key()
            if self._enabled:
                for keys, handlers, action_fn, release_fn in self._action_key_specs():
                    for rotation_name, key in keys.items():
                        if key:
                            self._register_action_key(
                                handlers, rotation_name, key,
                                lambda n=rotation_name, fn=action_fn: fn(n),
                                (lambda n=rotation_name, fn=release_fn: fn(n)) if release_fn else None)

    def _attach_keyboard_capture(self, on_value):
        """Report key-down names to `on_value`; return a detach callable."""
        def on_key_event(event):
            if event.event_type == keyboard.KEY_DOWN:
                on_value(event.name)
        keyboard.hook(on_key_event)
        return lambda: keyboard.unhook(on_key_event)

    def _attach_mouse_capture(self, on_value):
        """Report "mouse:<button>" presses to `on_value`; return a detach callable."""
        def on_mouse_event(event):
            if isinstance(event, mouse.ButtonEvent) and event.event_type == mouse.DOWN:
                on_value(encode_mouse_hotkey(event.button))
        mouse.hook(on_mouse_event)
        return lambda: mouse.unhook(on_mouse_event)

    def _attach_controller_capture(self, on_value):
        """Report "controller:<button>" presses to `on_value`; return a detach
        callable."""
        reader = get_controller_reader()
        def on_controller_event(button_name):
            on_value(encode_controller_key(button_name))
        reader.on_any_button_down(on_controller_event)
        return lambda: reader.off_any_button_down(on_controller_event)

    def _capture(self, attach_fns) -> str:
        """BLOCKING -- never call from the Tk main thread. With action keys
        suspended, return the first value any of `attach_fns` reports.

        The lock stops overlapping captures (e.g. two "Bind" clicks) from both
        restoring the registries, which would leave orphaned duplicate hooks.
        """
        with self._capture_lock, self._suspend_all_action_keys():
            result = {}
            done = threading.Event()

            def on_value(value):
                if "value" not in result:
                    result["value"] = value
                    done.set()

            detachers = [attach(on_value) for attach in attach_fns]
            try:
                done.wait()
                return result["value"]
            finally:
                for detach in detachers:
                    detach()

    def capture_next_key(self) -> str:
        """BLOCKING -- return the next keyboard, mouse, or controller press as
        a hotkey string. See _capture()."""
        return self._capture((self._attach_keyboard_capture, self._attach_mouse_capture,
                               self._attach_controller_capture))

    def capture_next_mouse_button(self) -> str:
        """BLOCKING -- like capture_next_key() but mouse only, so a stray key
        can't land in a mouse-button field."""
        return self._capture((self._attach_mouse_capture,))
