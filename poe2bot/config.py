import os
import sys

# When frozen by PyInstaller, keep user data (rotations/logs/templates) next to
# the executable rather than inside the bundle, so it survives replacing the build.
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ROTATIONS_DIR = os.path.join(BASE_DIR, "rotations")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
TRASH_DIR = os.path.join(BASE_DIR, "trash")   # single-slot "undo last delete" -- see storage.trash_rotation

# The exe name varies by storefront/build (check Task Manager > Details). The env
# var also lets you point the focus guard at e.g. Notepad for testing.
GAME_PROCESS_NAME = os.environ.get("POE2BOT_TARGET_PROCESS", "PathOfExileSteam.exe")

# Reserved global hotkey that stops every running rotation. Cannot be bound to a rotation.
PANIC_KEY = os.environ.get("POE2BOT_PANIC_KEY", "f12")

# Wait for the game window to have OS focus before firing, so casts never go to
# another window. Turn off only for testing, or if the focus check is unreliable.
REQUIRE_GAME_FOCUS = os.environ.get("POE2BOT_REQUIRE_GAME_FOCUS", "1") != "0"

# Minimum tap duration for controller steps: a virtual pad has no input queue, so a
# zero-length press may fall between the game's input polls and never be seen.
CONTROLLER_MIN_TAP_MS = int(os.environ.get("POE2BOT_CONTROLLER_MIN_TAP_MS", "40"))

# Which physical controller to read for hotkeys/capture: an XInput slot (0-3) on
# Windows, or an index into the sorted gamepad /dev/input/event* list on Linux.
# The virtual output pad is indistinguishable from a real one, so this assumes the
# real controller was enumerated first.
CONTROLLER_INDEX = int(os.environ.get("POE2BOT_CONTROLLER_INDEX", "0"))
