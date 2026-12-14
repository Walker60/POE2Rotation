"""Follows the game's Client.txt log to learn which area the character is in,
for rotations whose trigger_mode is "zone".

The game writes a line like
    2026/12/14 18:00:00 123456 abcdef [DEBUG Client 1234] Generating level 12 area "G1_4" with seed 987
on every zone change. The quoted id is all we need: towns end in "_town" and
hideouts contain "Hideout", so no screen reading is involved."""
import os
import re
import sys
import threading
from typing import Callable, Optional

import psutil

from poe2bot import focus
from poe2bot.log_setup import get_logger

log = get_logger()

_AREA_RE = re.compile(r'Generating level \d+ area "([^"]+)"')
_POLL_S = 0.25
_REDETECT_S = 3.0              # how often to look for Client.txt again while it isn't found
_INITIAL_SCAN_BYTES = 256 * 1024   # tail read at start-up, to learn the current area
_MAX_READ_BYTES = 1024 * 1024       # cap per poll, so a huge backlog can't stall the thread

# Safe areas that the "_town" / "hideout" rules below don't catch. Compared
# lowercase. Extend this if a town or hideout still starts zone rotations.
# The area id of every zone entered is logged (see ZoneWatcher._emit), so a
# missed one can be copied from the log.
SAFE_AREA_IDS = frozenset()


def is_safe_area(area_id: str) -> bool:
    """True for towns and hideouts, where zone-triggered rotations stop."""
    area = (area_id or "").lower()
    return "hideout" in area or area.endswith("_town") or area in SAFE_AREA_IDS


def parse_area(line: str) -> Optional[str]:
    match = _AREA_RE.search(line)
    return match.group(1) if match else None


def _proton_path_to_local(path: str) -> str:
    """Wine drive "Z:" is the Linux root, so 'Z:\\home\\deck\\...' becomes
    '/home/deck/...'. Other paths are returned with backslashes swapped."""
    if re.match(r"^[zZ]:[\\/]", path):
        path = path[2:]
    return path.replace("\\", "/")


def _candidate_game_dirs():
    """Folders the running game might live in, best guess first."""
    pid = focus._game_pid()
    if pid is not None:
        try:
            proc = psutil.Process(pid)
            try:
                yield os.path.dirname(proc.exe())
            except psutil.Error:
                pass
            if sys.platform != "win32":
                # Under Proton, exe() is the wine loader; the real path is in
                # cmdline[0], and cwd is usually the game folder too.
                try:
                    cmdline = proc.cmdline()
                    if cmdline:
                        yield os.path.dirname(_proton_path_to_local(cmdline[0]))
                except psutil.Error:
                    pass
                try:
                    yield proc.cwd()
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
    if sys.platform == "win32":
        for root in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
            yield os.path.join(root, "steamapps", "common", "Path of Exile 2")
        yield r"C:\Program Files (x86)\Grinding Gear Games\Path of Exile 2"
    else:
        home = os.path.expanduser("~")
        for root in (os.path.join(home, ".local", "share", "Steam"), os.path.join(home, ".steam", "steam")):
            yield os.path.join(root, "steamapps", "common", "Path of Exile 2")


def find_client_log(override: Optional[str] = None) -> Optional[str]:
    """The Client.txt to follow: `override` if set (even if it doesn't exist
    yet), else the first one found beside the running game or in a default
    install folder. None if nothing is found."""
    if override:
        return override
    for game_dir in _candidate_game_dirs():
        if not game_dir:
            continue
        path = os.path.join(game_dir, "logs", "Client.txt")
        if os.path.isfile(path):
            return path
    return None


class ZoneWatcher:
    """Daemon thread that calls on_zone_change(area_id, is_safe) for every
    area change seen in Client.txt. Called on the watcher thread: hand it off
    to Tk before touching widgets."""

    def __init__(self, on_zone_change: Callable[[str, bool], None], override_path: Optional[str] = None):
        self._on_zone_change = on_zone_change
        self._override_path = override_path
        self._path_changed = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self.current_path: Optional[str] = None
        self.current_area: Optional[str] = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="zone-watcher", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def set_path(self, override_path: Optional[str]):
        """Follow another Client.txt (None = auto-detect). Takes effect on the
        next poll."""
        self._override_path = override_path or None
        self._path_changed.set()

    def _emit(self, area: str):
        if area == self.current_area:
            return  # e.g. the same area logged twice on a reconnect
        self.current_area = area
        safe = is_safe_area(area)
        log.info(f"zone change: '{area}' ({'town/hideout' if safe else 'combat zone'})")
        try:
            self._on_zone_change(area, safe)
        except Exception:
            log.exception("zone change handler failed")

    def _run(self):
        while not self._stop.is_set():
            self._path_changed.clear()
            path = find_client_log(self._override_path)
            if path is None or not os.path.isfile(path):
                if path != self.current_path:
                    log.info(f"Client.txt not found{f' at {path}' if path else ''}; zone triggers waiting for it")
                self.current_path = path
                self._stop.wait(_REDETECT_S)
                continue
            if path != self.current_path:
                log.info(f"following game log for zone triggers: {path}")
            self.current_path = path
            try:
                self._follow(path)
            except OSError as e:
                log.warning(f"reading {path} failed, will retry: {e}")
                self._stop.wait(_REDETECT_S)

    def _follow(self, path: str):
        """Read new lines from `path` until stopped, the path setting changes,
        or the file goes away. Binary mode: the log may hold partial UTF-8."""
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            # Learn the current area from the tail, so starting the bot while
            # already in a map works.
            f.seek(max(0, size - _INITIAL_SCAN_BYTES))
            last_area = None
            for raw in f.read().splitlines():
                area = parse_area(raw.decode("utf-8", "replace"))
                if area:
                    last_area = area
            if last_area:
                self._emit(last_area)
            position = f.tell()
            pending = b""
            while not self._stop.is_set() and not self._path_changed.is_set():
                try:
                    size = os.path.getsize(path)
                except OSError:
                    return  # deleted or replaced: re-detect
                if size < position:
                    # Truncated (or replaced by a smaller file): start over from its top.
                    f.seek(0)
                    position = 0
                    pending = b""
                if size > position:
                    chunk = f.read(min(size - position, _MAX_READ_BYTES))
                    position = f.tell()
                    lines = (pending + chunk).split(b"\n")
                    pending = lines.pop()  # an incomplete last line waits for its newline
                    for raw in lines:
                        area = parse_area(raw.decode("utf-8", "replace"))
                        if area:
                            self._emit(area)
                    continue  # more may be waiting: read again without sleeping
                self._stop.wait(_POLL_S)
