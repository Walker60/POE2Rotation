"""Self-update support: check GitHub for a newer build than the one
currently running, download it, and swap it into place. Works the same way
on both the Linux/Steam Deck build and the Windows build -- IS_SUPPORTED
gates the "Updates" section in Settings entirely off for anything that isn't
a frozen (PyInstaller) build, since a plain `python main.py` run has no
build artifact to replace itself with.

What "update" means here: pushing a version tag (vMAJOR.MINOR.PATCH) runs
.github/workflows/release.yml, which publishes one GitHub Release holding
both platforms' bundles plus a .sha256 file for each -- the same model as
PoE MultiTool. Merging to main alone publishes nothing. The running build's
version is the VERSION file the workflow bakes in next to the executable;
check_for_update() compares it with the tag of GitHub's "latest release"
and offers the bundle for this platform (see _PLATFORM below) when the
release is newer. The download is verified against its .sha256 file before
anything is extracted.
"""
import atexit
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import certifi

from poe2bot.log_setup import get_logger

log = get_logger()

IS_SUPPORTED = getattr(sys, "frozen", False)

_PLATFORM = "win32" if sys.platform == "win32" else "linux"

# A PyInstaller onedir bundle carries its own OpenSSL shared libraries,
# built against whatever CA certificate PATHS happened to exist on the CI
# runner that built it -- those paths (or the certs at them) may not exist
# at all on the actual target machine, so ssl.create_default_context()'s
# normal "ask the OS" behavior can fail with "unable to get local issuer
# certificate" even though the connection itself is fine. Pointing
# explicitly at certifi's own bundled CA file sidesteps the target
# system's cert layout entirely -- this is the standard fix for exactly
# this class of "frozen app can't verify HTTPS on a machine it wasn't
# built on" problem.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

_REPO = "Walker60/POE2Rotation"
# Each release carries both platforms' bundles; a Windows build has no
# business being offered to a Linux install or vice versa, so which asset this
# running build asks for is picked once, here.
_ASSET_NAME = "poe2bot-windows-x86_64.zip" if _PLATFORM == "win32" else "poe2bot-steamdeck-linux-x86_64.tar.gz"
_ASSET_SUFFIX = ".zip" if _PLATFORM == "win32" else ".tar.gz"
# "latest" never returns drafts or pre-releases, so the old rolling
# windows-latest/steamdeck-latest pre-releases are never picked up here.
_API_URL = f"https://api.github.com/repos/{_REPO}/releases/latest"
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_REQUEST_HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "poe2bot-updater"}
_CHECK_TIMEOUT_S = 15
_DOWNLOAD_TIMEOUT_S = 120
_DOWNLOAD_CHUNK_SIZE = 65536
# Only ever download from GitHub's own asset hosts -- a basic sanity check
# against the API ever handing back something unexpected, not a defense
# against a compromised repo (which could just as easily change _REPO above).
_ALLOWED_DOWNLOAD_HOSTS = ("github.com", "objects.githubusercontent.com")

# Everything that lives alongside the executable (see poe2bot/config.py's
# BASE_DIR comment for why) that's the USER's own data -- rotations,
# settings, calibration templates, the undo-slot trash, logs -- as opposed
# to the executable and its bundled libraries, which always come from the
# freshly downloaded build and must never be carried over. Neither
# packaging/linux.spec nor packaging/windows.spec ever bundles any of these
# names as `datas` (windows.spec's own datas are vgamepad's DLLs, an
# unrelated library dependency), so a fresh extract never collides with
# what's copied in below.
# Named directly (not imported from config.py) since this always operates
# on the OLD install's own directory, whatever that happens to be, rather
# than on config.BASE_DIR specifically.
_USER_DATA_ENTRIES = ("rotations", "templates", "trash", "logs", "app_state.json")


class UpdateCheckFailed(Exception):
    """Raised by check_for_update()/download_and_install() for any network,
    parsing, or content problem -- always with a human-readable reason,
    since "no update available" and "couldn't check" must never look the
    same to whoever's showing this to a user."""


class UpdateInfo:
    def __init__(self, version: str, download_url: str, published_at: str, checksum_url: str,
                 notes: str = ""):
        self.version = version
        self.download_url = download_url
        self.published_at = published_at
        self.checksum_url = checksum_url
        self.notes = notes


def parse_version(text: str) -> "tuple[int, int, int] | None":
    """(major, minor, patch) from "1.2.3" or "v1.2.3"; None for anything
    else, such as "dev" or the commit SHA builds made before tagged
    releases carried in their VERSION file."""
    match = _VERSION_RE.match((text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def current_version() -> str:
    """The running build's version ("1.2.3"), read from the VERSION file
    the release workflow writes next to the executable. "dev" if not running
    from a frozen (PyInstaller) build, or that file is missing/unreadable
    for any reason -- never an error, since this is also called from
    non-Linux/non-frozen contexts just to display in Settings."""
    if not getattr(sys, "frozen", False):
        return "dev"
    version_path = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "VERSION")
    try:
        with open(version_path, "r", encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except OSError:
        return "dev"


def check_for_update() -> "UpdateInfo | None":
    """Queries the latest release; None if it isn't newer than
    current_version() (nothing to do), else an UpdateInfo describing what's
    available. Raises UpdateCheckFailed on any network/parsing/content
    problem -- callers must show that to the user rather than treating it
    as "no update," which would be actively misleading."""
    try:
        request = urllib.request.Request(_API_URL, headers=_REQUEST_HEADERS)
        with urllib.request.urlopen(request, timeout=_CHECK_TIMEOUT_S, context=_SSL_CONTEXT) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateCheckFailed("No release has been published yet.")
        raise UpdateCheckFailed(f"GitHub returned an error: HTTP {e.code}")
    except urllib.error.URLError as e:
        raise UpdateCheckFailed(f"Could not reach GitHub: {e.reason}")
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        raise UpdateCheckFailed(f"Unexpected response from GitHub: {e}")

    tag = data.get("tag_name") or ""
    remote = parse_version(tag)
    if remote is None:
        raise UpdateCheckFailed(f"Latest release's tag {tag!r} isn't a version number (vMAJOR.MINOR.PATCH).")
    local = parse_version(current_version())
    # A build with no parseable version (one made before tagged releases)
    # is older than any release.
    if local is not None and remote <= local:
        return None

    assets = {a.get("name"): a.get("browser_download_url") for a in data.get("assets") or []}
    download_url = assets.get(_ASSET_NAME)
    checksum_url = assets.get(_ASSET_NAME + ".sha256")
    if not download_url:
        raise UpdateCheckFailed(f"Release {tag} has no {_ASSET_NAME} attached.")
    if not checksum_url:
        raise UpdateCheckFailed(f"Release {tag} has no checksum file for {_ASSET_NAME}.")
    for url in (download_url, checksum_url):
        host = urllib.parse.urlparse(url).netloc
        if not any(host == h or host.endswith("." + h) for h in _ALLOWED_DOWNLOAD_HOSTS):
            raise UpdateCheckFailed(f"Refusing to download from an unexpected host: {host!r}")
    return UpdateInfo(version=".".join(map(str, remote)), download_url=download_url,
                      published_at=data.get("published_at", ""), checksum_url=checksum_url,
                      notes=data.get("body") or "")


def _expected_sha256(checksum_url: str) -> str:
    """The hex digest from a `sha256sum`-format file ("<hex>  <name>")."""
    request = urllib.request.Request(checksum_url, headers=_REQUEST_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=_CHECK_TIMEOUT_S, context=_SSL_CONTEXT) as response:
            text = response.read(4096).decode("ascii", errors="replace")
    except (urllib.error.URLError, OSError) as e:
        raise UpdateCheckFailed(f"Could not download the checksum file: {e}")
    digest = text.split()[0].lower() if text.split() else ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateCheckFailed("The release's checksum file is malformed.")
    return digest


def _copy_user_data(old_dir: str, new_dir: str) -> None:
    """Copies (never moves) every _USER_DATA_ENTRIES path that exists in
    old_dir into new_dir, so the freshly extracted build -- which never
    ships any of them, see _USER_DATA_ENTRIES's comment -- ends up with the
    user's actual rotations/settings/templates instead of starting empty.
    Deliberately a COPY, not a move: old_dir (still the live installation
    at the point this runs, before the rename swap below) is left fully
    intact, so a crash between this and the final cleanup can never lose
    the only copy of the user's data -- it's only ever removed once
    everything else has already succeeded."""
    for name in _USER_DATA_ENTRIES:
        src = os.path.join(old_dir, name)
        dst = os.path.join(new_dir, name)
        # Replace, never merge: this also runs a second time right before the
        # Windows swap (see _swap_windows), by which point new_dir
        # holds the earlier copy -- merging would resurrect anything the user
        # deleted in between.
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        elif os.path.isfile(dst):
            os.remove(dst)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        elif os.path.isfile(src):
            shutil.copy2(src, dst)


# True once download_and_install() has fully staged poe2bot.new during THIS
# process's lifetime. Gates restart_into_new_version()'s Linux swap and
# apply_staged_update_on_exit(), so a half-written leftover poe2bot.new from
# some earlier crashed attempt is never swapped in.
_staged_this_session = False
_linux_exit_swap_registered = False


def download_and_install(update_info: "UpdateInfo", progress_callback=None) -> None:
    """Downloads update_info's bundle and extracts it to a fresh sibling
    directory (poe2bot.new), ready to be swapped in for the currently
    running installation. progress_callback(str, float | None), if given, is
    called from THIS (calling) thread at each stage -- callers running this
    on a background thread are responsible for hopping back to their own UI
    thread themselves. The second argument is a 0..1 download-completion
    fraction while the download itself is in progress and the server
    reported a Content-Length, and None the rest of the time (including for
    the Extracting/Installing stages, and for the download itself if the
    server didn't report a size) -- callers use that to show a progress bar
    only when there's an actual fraction to show. Raises
    UpdateCheckFailed/OSError on any failure, leaving install_dir completely
    untouched either way -- nothing about the running installation itself
    changes here on EITHER platform.

    What happens after staging differs by platform, entirely inside
    restart_into_new_version():

    - On Linux, swapping poe2bot.new in for the running install_dir is a
      plain directory RENAME, so restart_into_new_version() does it itself,
      in-process, then execs straight into the result. It's deferred until
      then (or exit, see apply_staged_update_on_exit) rather than done here:
      a process that keeps running after the swap would read its later
      first-time imports out of the NEW bundle's archive at the old one's
      offsets, and log into a deleted folder.
    - On Windows, a directory a running exe's OWN files live in (not just
      the exe, but every DLL it has loaded out of that same folder --
      python3XX.dll, Tcl/Tk, etc.) routinely can't be renamed or deleted
      out from under the still-running process -- unlike the exe file
      alone, which Windows' loader deliberately allows renaming (the
      well-known "rename the running exe" self-update trick), the
      *directory* rename this needs isn't reliably possible while anything
      in it is still open. So on Windows the actual swap is handed off to a
      short-lived detached helper script that waits for THIS process to
      fully exit first -- see restart_into_new_version()'s win32 branch.

    Either way, the user's own data (rotations/settings/templates/etc. --
    see _USER_DATA_ENTRIES) is copied into the new build here, while
    install_dir is still the live installation, so that whichever swap
    mechanism runs later never has to touch it -- a freshly extracted build
    never contains any of it on its own."""
    global _staged_this_session
    _staged_this_session = False
    install_dir = os.path.dirname(os.path.abspath(sys.executable))  # .../poe2bot/ (the running bundle's own folder)
    parent_dir = os.path.dirname(install_dir)
    new_dir = os.path.join(parent_dir, "poe2bot.new")
    old_dir = os.path.join(parent_dir, "poe2bot.old")
    for stale_dir in (new_dir, old_dir):
        if os.path.isdir(stale_dir):
            shutil.rmtree(stale_dir, ignore_errors=True)
        # A partial leftover would make every later swap's rename fail.
        if os.path.exists(stale_dir):
            raise UpdateCheckFailed(
                f"Could not remove the leftover folder {stale_dir} from an earlier update "
                f"(a file in it may be in use). Delete it yourself, then try again.")

    with tempfile.TemporaryDirectory(prefix="poe2bot-update-") as tmp_dir:
        archive_path = os.path.join(tmp_dir, "update" + _ASSET_SUFFIX)
        if progress_callback:
            progress_callback("Downloading...", None)
        expected_digest = _expected_sha256(update_info.checksum_url)
        hasher = hashlib.sha256()
        request = urllib.request.Request(update_info.download_url, headers=_REQUEST_HEADERS)
        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT_S, context=_SSL_CONTEXT) as response, \
                open(archive_path, "wb") as out_file:
            content_length = response.headers.get("Content-Length")
            total_bytes = int(content_length) if content_length and content_length.isdigit() else None
            downloaded_bytes = 0
            while True:
                chunk = response.read(_DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                out_file.write(chunk)
                hasher.update(chunk)
                downloaded_bytes += len(chunk)
                if progress_callback and total_bytes:
                    progress_callback("Downloading...", downloaded_bytes / total_bytes)

        if hasher.hexdigest() != expected_digest:
            raise UpdateCheckFailed(
                "The download doesn't match the release's checksum (corrupted or incomplete). "
                "Nothing was changed; try again.")

        if progress_callback:
            progress_callback("Extracting...", None)
        extract_dir = os.path.join(tmp_dir, "extracted")
        os.makedirs(extract_dir, exist_ok=True)
        if _ASSET_SUFFIX == ".zip":
            with zipfile.ZipFile(archive_path) as zf:
                _safe_extract_zip(zf, extract_dir)
        else:
            with tarfile.open(archive_path) as tar:
                _safe_extract_tar(tar, extract_dir)

        extracted_app_dir = os.path.join(extract_dir, "poe2bot")
        if not os.path.isdir(extracted_app_dir):
            raise UpdateCheckFailed(
                "Downloaded bundle doesn't look like a poe2bot build (no poe2bot/ folder inside it).")

        if progress_callback:
            progress_callback("Installing...", None)
        # shutil.move (not os.rename): the temp dir and parent_dir may be on
        # different filesystems, which a bare os.rename can't cross --
        # shutil.move falls back to copy+delete in that case.
        shutil.move(extracted_app_dir, new_dir)
        _copy_user_data(install_dir, new_dir)
        if _PLATFORM != "win32":
            # Marks the staged build complete, so the next startup can apply it if
            # this process never reaches the exit swap (terminal closed, killed).
            with open(os.path.join(new_dir, _STAGED_MARKER), "w") as f:
                f.write("ok\n")

    _staged_this_session = True


_STAGED_MARKER = ".staged-complete"


def cleanup_stale_update() -> None:
    """Removes a leftover poe2bot.old directory, if one somehow still exists
    at startup -- meant to be called once, early, every time the app starts.
    Normally a no-op: on Linux, _swap_linux() deletes old_dir itself right
    after swapping; on Windows, restart_into_new_version()'s
    detached helper script deletes it right after ITS swap, once this
    process (the one it was waiting on) has actually exited -- either way,
    old_dir shouldn't still be there by the next launch. This exists purely
    as a backstop for the rare case that cleanup step didn't finish (e.g.
    antivirus scanning the directory at that exact moment on Windows), so a
    failed update doesn't silently leave a full extra copy of the previous
    build's bundle (Python + Tcl/Tk + every dependency) sitting on disk
    forever. ignore_errors=True: this is a best-effort cleanup, not
    something a startup should ever fail over -- worst case it just tries
    again next launch."""
    if not getattr(sys, "frozen", False):
        return
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    new_dir = os.path.join(os.path.dirname(install_dir), "poe2bot.new")
    old_dir = os.path.join(os.path.dirname(install_dir), "poe2bot.old")
    if _PLATFORM != "win32" and os.path.isdir(new_dir):
        if os.path.isfile(os.path.join(new_dir, _STAGED_MARKER)):
            # A complete update whose exit swap never ran: apply it now and
            # restart into it before anything else loads from this build.
            log.info(f"Applying an update staged by a previous session: {new_dir}")
            try:
                _swap_linux(delete_old=False)
            except OSError as e:
                log.warning(f"Could not apply the staged update: {e}")
            else:
                try:
                    os.execv(sys.executable, [sys.executable] + sys.argv[1:])
                except OSError as e:
                    log.warning(f"Could not start the updated build, rolling back: {e}")
                    _unswap_linux()
        else:
            log.info(f"Removing an incomplete staged update: {new_dir}")
            shutil.rmtree(new_dir, ignore_errors=True)
    if os.path.isdir(old_dir):
        log.info(f"Removing leftover update directory from a previous install: {old_dir}")
        shutil.rmtree(old_dir, ignore_errors=True)
        if os.path.isdir(old_dir):
            log.warning(f"Could not fully remove leftover update directory (still in use?): {old_dir}")


def _safe_extract_tar(tar: "tarfile.TarFile", dest_dir: str) -> None:
    """tarfile.extractall, but refusing any member whose path would land
    outside dest_dir (a path-traversal guard, since this extracts a
    downloaded archive rather than a trusted local file)."""
    dest_dir = os.path.realpath(dest_dir)
    for member in tar.getmembers():
        member_path = os.path.realpath(os.path.join(dest_dir, member.name))
        if member_path != dest_dir and not member_path.startswith(dest_dir + os.sep):
            raise UpdateCheckFailed(f"Refusing to extract a file outside the target directory: {member.name!r}")
    # The name check above can't see through links: a symlink member pointing
    # outside dest_dir, followed by a regular file written "through" it, passes
    # every name check yet lands outside. The "data" filter rejects links that
    # escape dest_dir (and absolute paths, device files, setuid bits).
    try:
        tar.extractall(dest_dir, filter="data")
    except tarfile.FilterError as e:
        raise UpdateCheckFailed(f"Refusing to extract an unsafe archive member: {e}") from e


def _safe_extract_zip(zf: "zipfile.ZipFile", dest_dir: str) -> None:
    """zipfile.extractall, but refusing any member whose path would land
    outside dest_dir -- the same path-traversal guard as _safe_extract_tar,
    for the Windows (.zip) build."""
    dest_dir = os.path.realpath(dest_dir)
    for name in zf.namelist():
        member_path = os.path.realpath(os.path.join(dest_dir, name))
        if member_path != dest_dir and not member_path.startswith(dest_dir + os.sep):
            raise UpdateCheckFailed(f"Refusing to extract a file outside the target directory: {name!r}")
    zf.extractall(dest_dir)


def restart_into_new_version() -> None:
    """Finishes installing the update download_and_install() staged at
    poe2bot.new and restarts into it. Never returns on success (see each
    branch below for exactly how); raises OSError if it can't even get that
    far (callers should treat that as "please restart the app yourself,"
    not retry)."""
    global _staged_this_session
    if _PLATFORM == "win32":
        _swap_windows(relaunch=True)
        os._exit(0)
    # Linux: swap in-process right before exec'ing, so nothing runs out of the
    # swapped folder in between -- sys.executable then names a path whose
    # contents are the NEW build, so this is a genuine in-place restart
    # into it, not a separate subprocess/relaunch. os.execv is implemented on
    # Windows too (via the C runtime's own process-overlay support, not
    # emulated by spawning-and-waiting) but isn't used there -- see
    # _swap_windows() for why Windows needs a different approach.
    if not _staged_this_session:
        os.execv(sys.executable, [sys.executable] + sys.argv[1:])
    # Keep poe2bot.old until exec succeeds (the new process's
    # cleanup_stale_update deletes it), so a failed exec can roll back.
    _swap_linux(delete_old=False)
    _staged_this_session = False  # an execv failure must not re-swap on exit
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv[1:])
    except OSError:
        if _unswap_linux():
            _staged_this_session = True
        raise


def _unswap_linux() -> bool:
    """Undoes _swap_linux(delete_old=False): the new build back to poe2bot.new,
    poe2bot.old back to install_dir. Returns whether it succeeded."""
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent_dir = os.path.dirname(install_dir)
    try:
        os.rename(install_dir, os.path.join(parent_dir, "poe2bot.new"))
        os.rename(os.path.join(parent_dir, "poe2bot.old"), install_dir)
        return True
    except OSError as e:
        log.error(f"Could not roll back the update swap: {e}")
        return False


def _swap_linux(delete_old: bool = True) -> None:
    """Renames poe2bot.new into install_dir's place (re-copying user data
    first, as _swap_windows does), rolling back if the second rename fails.
    Raises OSError with install_dir left as the old build on failure."""
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent_dir = os.path.dirname(install_dir)
    new_dir = os.path.join(parent_dir, "poe2bot.new")
    old_dir = os.path.join(parent_dir, "poe2bot.old")
    if not os.path.isdir(new_dir):
        raise OSError(f"staged update folder is missing: {new_dir}")
    _copy_user_data(install_dir, new_dir)
    shutil.rmtree(old_dir, ignore_errors=True)
    os.rename(install_dir, old_dir)
    try:
        os.rename(new_dir, install_dir)
    except OSError:
        os.rename(old_dir, install_dir)
        raise
    try:
        os.remove(os.path.join(install_dir, _STAGED_MARKER))
    except OSError:
        pass
    if delete_old:
        # ignore_errors: a failed delete only means "still there next launch"
        # (cleanup_stale_update retries it), not a failed update.
        shutil.rmtree(old_dir, ignore_errors=True)


def _swap_linux_at_exit() -> None:
    if not _staged_this_session:
        return
    try:
        _swap_linux()
    except OSError as e:
        log.warning(f"Could not apply the downloaded update on exit: {e}")


def apply_staged_update_on_exit() -> None:
    """If an update was downloaded this session but the user declined
    "Restart now?", arrange for it to take effect once this process exits
    normally. Without this, declining left poe2bot.new sitting unused
    forever while the dialog had already said "Updated". Windows: hands the
    swap to the same detached helper restart_into_new_version() uses, minus
    the relaunch. Linux: registers _swap_linux to run via atexit, i.e. after
    the Tk mainloop has returned, so nothing imports or logs out of the
    swapped folder afterward. Call only after pending saves are flushed (user
    data is re-copied at swap time). Best-effort: any failure just leaves the
    old build in place, logged."""
    global _linux_exit_swap_registered
    if not _staged_this_session:
        return
    if _PLATFORM != "win32":
        if not _linux_exit_swap_registered:
            atexit.register(_swap_linux_at_exit)
            _linux_exit_swap_registered = True
        return
    try:
        _swap_windows(relaunch=False)
    except OSError as e:
        log.warning(f"Could not schedule the downloaded update to apply on exit: {e}")


def _swap_windows(relaunch: bool) -> None:
    """Windows counterpart to _swap_linux(). Re-copies the user's
    data into poe2bot.new first -- the copy download_and_install() made is
    from when the download finished, and anything saved since (autosaves,
    settings) would otherwise stay behind in the old install, which the
    helper deletes. Then writes and launches the helper; the CALLER exits
    (restart_into_new_version() via os._exit, apply_staged_update_on_exit()'s
    caller by closing normally)."""
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    new_dir = os.path.join(os.path.dirname(install_dir), "poe2bot.new")
    _copy_user_data(install_dir, new_dir)
    _launch_windows_swap_helper(relaunch)


def _quote_args_for_cmd(args: "list[str]") -> str:
    """Each argument in double quotes, so cmd treats & | < > ^ in it as text.
    Arguments containing a quote can't be passed safely this way and are dropped."""
    quoted = []
    for a in args:
        if '"' in a:
            log.warning(f"Not passing an argument containing a quote to the relaunch: {a!r}")
            continue
        # Double trailing backslashes so the closing quote isn't escaped.
        stripped = a.rstrip("\\")
        quoted.append('"' + stripped + "\\" * (2 * (len(a) - len(stripped))) + '"')
    return " ".join(quoted)


def _launch_windows_swap_helper(relaunch: bool) -> None:
    """Writes and launches the detached swap helper; returns immediately,
    and the caller is responsible for exiting. With relaunch=False the
    helper swaps and cleans up but doesn't start the app again (see
    apply_staged_update_on_exit). The swap
    download_and_install() already performed in-process on Linux can't
    happen here while this process is still running out of install_dir --
    see download_and_install()'s docstring -- so instead this hands the
    swap off to a small, detached helper .bat script; the caller then exits
    (restart_into_new_version() via os._exit(), which skips atexit/cleanup
    the same way os.execv() does on Linux -- UpdaterMixin has already done
    its own graceful shutdown first). The script:

    1. Retries renaming install_dir to old_dir in a loop until it succeeds
       -- which only becomes possible once every DLL this process has
       loaded out of install_dir is actually unloaded, i.e. once this
       process has fully exited. This polls the rename itself rather than
       this process's PID, so it needs no extra tool (tasklist's output is
       locale-dependent; a failed `ren`'s errorlevel isn't).
    2. Renames new_dir into install_dir's place and deletes old_dir --
       trivially safe by this point, since nothing has either open anymore.
    3. Relaunches the exe now sitting at install_dir, then deletes itself
       (the classic self-deleting-batch-file trick: cmd.exe holds its own
       script file open with share-delete while running it, so a script's
       last line can delete the very file being executed).

    Left running completely undetached, this would still work but would
    keep a visible console window open after this process exits (with
    nothing left to own it) -- DETACHED_PROCESS/CREATE_NEW_PROCESS_GROUP
    avoid that."""
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent_dir = os.path.dirname(install_dir)
    script_name = f"poe2bot-update-{os.getpid()}.bat"
    script_path = os.path.join(tempfile.gettempdir(), script_name)
    # Every path reaches the script through an environment variable, never
    # written into it: an expanded %VAR% isn't expanded again (so `%`/`!` in a
    # path stay literal, with delayed expansion off), and env vars are
    # Unicode, unlike a .bat file, which cmd reads in the OEM codepage. That
    # keeps the script itself pure ASCII. cmd does still parse & | < > ^ in an
    # expanded value, so every path is used inside quotes, and every relaunch
    # argument is quoted too (_quote_args_for_cmd).
    env = dict(os.environ,
               POE2BOT_UPD_INSTALL_DIR=install_dir,
               POE2BOT_UPD_INSTALL_NAME=os.path.basename(install_dir),
               POE2BOT_UPD_NEW_DIR=os.path.join(parent_dir, "poe2bot.new"),
               POE2BOT_UPD_OLD_DIR=os.path.join(parent_dir, "poe2bot.old"),
               POE2BOT_UPD_EXE=sys.executable,
               POE2BOT_UPD_ARGS=_quote_args_for_cmd(sys.argv[1:]))
    # %ERRORLEVEL% after `ren` reliably reflects success/failure on every
    # supported Windows version -- `ping -n 2 127.0.0.1 >nul` is the
    # traditional console-independent ~1s delay (NOT `timeout`, which
    # refuses to run at all without a real console, and this script runs
    # fully detached with none). The retry loop uses gotos rather than a
    # parenthesized block, so %RETRIES% is re-read each pass without
    # delayed expansion (which would eat any `!` in the paths).
    #
    # If every retry is exhausted, :relaunch is reached WITHOUT the
    # install_dir/new_dir swap ever having happened -- the exe then still
    # names the untouched OLD build, so `start` below just brings the app
    # back as it was rather than leaving it closed with nothing to show for
    # it; the update itself is simply abandoned for this session (retrying
    # "Check for Updates" later tries the whole thing fresh). Likewise if the
    # second rename fails, the old build is renamed back and relaunched, and
    # it's only deleted once the swap fully succeeded.
    script_lines = [
        "@echo off",
        "setlocal disabledelayedexpansion",
        "set RETRIES=30",
        'if exist "%POE2BOT_UPD_OLD_DIR%" rmdir /s /q "%POE2BOT_UPD_OLD_DIR%" 2>nul',
        ":retry_rename",
        'ren "%POE2BOT_UPD_INSTALL_DIR%" poe2bot.old 2>nul',
        "if not errorlevel 1 goto renamed",
        "set /a RETRIES-=1",
        "if %RETRIES% leq 0 goto relaunch",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry_rename",
        ":renamed",
        'ren "%POE2BOT_UPD_NEW_DIR%" "%POE2BOT_UPD_INSTALL_NAME%" 2>nul',
        "if not errorlevel 1 goto swapped",
        'ren "%POE2BOT_UPD_OLD_DIR%" "%POE2BOT_UPD_INSTALL_NAME%" 2>nul',
        "goto relaunch",
        ":swapped",
        'rmdir /s /q "%POE2BOT_UPD_OLD_DIR%" 2>nul',
        ":relaunch",
        *(['start "" "%POE2BOT_UPD_EXE%" %POE2BOT_UPD_ARGS%'] if relaunch else []),
        'del "%~f0"',
    ]
    with open(script_path, "w", encoding="ascii", newline="\r\n") as f:
        f.write("\n".join(script_lines) + "\n")

    subprocess.Popen(
        # Relative to cwd below (.\ so NoDefaultCurrentDirectoryInExePath
        # can't skip it): keeps the command line ASCII, nothing for cmd to expand.
        ["cmd", "/c", ".\\" + script_name],
        # NOT the inherited working directory: launched from Explorer or a
        # shortcut that is install_dir itself, and Windows refuses to rename a
        # folder any process is using as its cwd -- every `ren` retry would fail.
        cwd=tempfile.gettempdir(),
        env=env,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True,
    )
