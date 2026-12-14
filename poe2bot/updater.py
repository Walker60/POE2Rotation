"""Self-update for frozen (PyInstaller) builds on Windows and Linux; a
source run has nothing to replace, so IS_SUPPORTED is False there.

A vMAJOR.MINOR.PATCH tag runs .github/workflows/release.yml, which publishes
one release with both platforms' bundles and a .sha256 for each. The running
version comes from the VERSION file next to the executable.

Sequence: download and verify, extract to a sibling poe2bot.new (with user
data copied in), then swap it in place of the install dir, leaving
poe2bot.old to delete. The swap waits for a restart or exit, because a running
build can't safely keep using a folder that has been swapped.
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

# The bundled OpenSSL looks for CA certs at the build machine's paths, which
# may not exist on the user's machine; use certifi's bundle instead.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

_REPO = "Walker60/POE2Rotation"
_ASSET_NAME = "poe2bot-windows-x86_64.zip" if _PLATFORM == "win32" else "poe2bot-steamdeck-linux-x86_64.tar.gz"
_ASSET_SUFFIX = ".zip" if _PLATFORM == "win32" else ".tar.gz"
# "latest" excludes drafts and pre-releases.
_API_URL = f"https://api.github.com/repos/{_REPO}/releases/latest"
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_REQUEST_HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "poe2bot-updater"}
_CHECK_TIMEOUT_S = 15
_DOWNLOAD_TIMEOUT_S = 120
_DOWNLOAD_CHUNK_SIZE = 65536
# A sanity check on what the API returns, not a defense against a compromised repo.
_ALLOWED_DOWNLOAD_HOSTS = ("github.com", "objects.githubusercontent.com")

# User data stored next to the executable, carried into each new build. The
# build specs never bundle these names, so they don't collide with an extract.
_USER_DATA_ENTRIES = ("rotations", "templates", "trash", "logs", "app_state.json")


class UpdateCheckFailed(Exception):
    """A network, parsing, or content failure, with a human-readable reason.
    Distinct from "no update available"."""


class UpdateInfo:
    def __init__(self, version: str, download_url: str, published_at: str, checksum_url: str,
                 notes: str = ""):
        self.version = version
        self.download_url = download_url
        self.published_at = published_at
        self.checksum_url = checksum_url
        self.notes = notes


def parse_version(text: str) -> "tuple[int, int, int] | None":
    """(major, minor, patch) from "1.2.3" or "v1.2.3"; None otherwise (e.g.
    "dev" or an old commit-SHA VERSION)."""
    match = _VERSION_RE.match((text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def current_version() -> str:
    """The running build's VERSION file contents, or "dev" if not frozen or
    unreadable. Never raises."""
    if not getattr(sys, "frozen", False):
        return "dev"
    version_path = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "VERSION")
    try:
        with open(version_path, "r", encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except OSError:
        return "dev"


def check_for_update() -> "UpdateInfo | None":
    """UpdateInfo for the latest release if newer than current_version(),
    else None. Raises UpdateCheckFailed, which callers must show rather than
    treat as "no update"."""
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
    # An unparseable local version counts as older than any release.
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
    """Copy _USER_DATA_ENTRIES from old_dir into new_dir. A copy, not a move,
    so a crash before the swap completes never loses the only copy."""
    for name in _USER_DATA_ENTRIES:
        src = os.path.join(old_dir, name)
        dst = os.path.join(new_dir, name)
        # Replace, never merge: this runs again at swap time, and merging
        # would resurrect anything deleted since the first copy.
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        elif os.path.isfile(dst):
            os.remove(dst)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        elif os.path.isfile(src):
            shutil.copy2(src, dst)


# True once poe2bot.new was fully staged in this process, so a half-written
# leftover from a crashed attempt is never swapped in.
_staged_this_session = False
_linux_exit_swap_registered = False


def download_and_install(update_info: "UpdateInfo", progress_callback=None) -> None:
    """Download, verify, and extract the bundle to poe2bot.new with user data
    copied in. The running install is never touched; the swap happens later
    in restart_into_new_version() or apply_staged_update_on_exit().

    progress_callback(str, float | None) is called on the calling thread; the
    float is a 0..1 download fraction when Content-Length is known, else None.
    Raises UpdateCheckFailed or OSError.

    Linux defers the swap because a process still running after it would load
    later imports from the new bundle's archive at the old offsets. Windows
    can't rename a folder whose DLLs are loaded, so a detached helper does the
    swap after this process exits."""
    global _staged_this_session
    _staged_this_session = False
    install_dir = os.path.dirname(os.path.abspath(sys.executable))  # .../poe2bot/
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
        # shutil.move: the temp dir may be on another filesystem.
        shutil.move(extracted_app_dir, new_dir)
        _copy_user_data(install_dir, new_dir)
        if _PLATFORM != "win32":
            # Marks staging complete, so the next startup can apply it if the
            # exit swap never runs (terminal closed, killed).
            with open(os.path.join(new_dir, _STAGED_MARKER), "w") as f:
                f.write("ok\n")

    _staged_this_session = True


_STAGED_MARKER = ".staged-complete"


def cleanup_stale_update() -> None:
    """Call once at startup. On Linux, applies a completely staged
    poe2bot.new whose exit swap never ran (and restarts into it), or removes
    an incomplete one. Then deletes any leftover poe2bot.old: the old build
    kept for rollback until exec succeeds, or one a cleanup failed to remove
    (e.g. antivirus on Windows). Best-effort; never fails startup."""
    if not getattr(sys, "frozen", False):
        return
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    new_dir = os.path.join(os.path.dirname(install_dir), "poe2bot.new")
    old_dir = os.path.join(os.path.dirname(install_dir), "poe2bot.old")
    if _PLATFORM != "win32" and os.path.isdir(new_dir):
        if os.path.isfile(os.path.join(new_dir, _STAGED_MARKER)):
            # Restart into it before anything else loads from this build.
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
    """tarfile.extractall with a path-traversal guard."""
    dest_dir = os.path.realpath(dest_dir)
    for member in tar.getmembers():
        member_path = os.path.realpath(os.path.join(dest_dir, member.name))
        if member_path != dest_dir and not member_path.startswith(dest_dir + os.sep):
            raise UpdateCheckFailed(f"Refusing to extract a file outside the target directory: {member.name!r}")
    # The name check can't catch a file written through an escaping symlink;
    # the "data" filter rejects those (and device files, setuid bits).
    try:
        tar.extractall(dest_dir, filter="data")
    except tarfile.FilterError as e:
        raise UpdateCheckFailed(f"Refusing to extract an unsafe archive member: {e}") from e


def _safe_extract_zip(zf: "zipfile.ZipFile", dest_dir: str) -> None:
    """zipfile.extractall with a path-traversal guard."""
    dest_dir = os.path.realpath(dest_dir)
    for name in zf.namelist():
        member_path = os.path.realpath(os.path.join(dest_dir, name))
        if member_path != dest_dir and not member_path.startswith(dest_dir + os.sep):
            raise UpdateCheckFailed(f"Refusing to extract a file outside the target directory: {name!r}")
    zf.extractall(dest_dir)


def restart_into_new_version() -> None:
    """Swap in the staged poe2bot.new and restart into it. Never returns on
    success; on OSError the caller should ask the user to restart manually."""
    global _staged_this_session
    if _PLATFORM == "win32":
        _swap_windows(relaunch=True)
        os._exit(0)
    # Linux: swap immediately before exec, so nothing runs from the swapped
    # folder in between.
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
    """Re-copy user data, then rename install_dir to poe2bot.old and
    poe2bot.new to install_dir. Raises OSError with the old build restored
    on failure."""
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
        # A failed delete is retried by cleanup_stale_update next launch.
        shutil.rmtree(old_dir, ignore_errors=True)


def _swap_linux_at_exit() -> None:
    if not _staged_this_session:
        return
    try:
        _swap_linux()
    except OSError as e:
        log.warning(f"Could not apply the downloaded update on exit: {e}")


def apply_staged_update_on_exit() -> None:
    """If the user declined "Restart now?", apply the staged update when this
    process exits. Windows: the detached helper without relaunch. Linux: an
    atexit swap, after the Tk mainloop has returned, so nothing loads from the
    swapped folder. Call after pending saves are flushed, since user data is
    re-copied at swap time. Failures are logged and keep the old build."""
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
    """Re-copy user data (anything saved since staging would otherwise be
    deleted with the old install), then launch the swap helper. The caller
    must exit."""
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
    """Write and launch a detached .bat helper; returns immediately. It:

    1. Retries renaming install_dir to poe2bot.old, which succeeds only once
       this process has exited and its DLLs are unloaded. Polling the rename
       avoids parsing tasklist, whose output is locale-dependent.
    2. Renames poe2bot.new into place and deletes poe2bot.old.
    3. Relaunches the exe (if `relaunch`), then deletes itself.

    Detached so no console window lingers."""
    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent_dir = os.path.dirname(install_dir)
    script_name = f"poe2bot-update-{os.getpid()}.bat"
    script_path = os.path.join(tempfile.gettempdir(), script_name)
    # Paths go in via env vars, not the script text: expanded values aren't
    # re-expanded (`%`/`!` stay literal) and env vars are Unicode, while cmd
    # reads .bat files in the OEM codepage. cmd still parses & | < > ^ in
    # expanded values, so everything is quoted.
    env = dict(os.environ,
               POE2BOT_UPD_INSTALL_DIR=install_dir,
               POE2BOT_UPD_INSTALL_NAME=os.path.basename(install_dir),
               POE2BOT_UPD_NEW_DIR=os.path.join(parent_dir, "poe2bot.new"),
               POE2BOT_UPD_OLD_DIR=os.path.join(parent_dir, "poe2bot.old"),
               POE2BOT_UPD_EXE=sys.executable,
               POE2BOT_UPD_ARGS=_quote_args_for_cmd(sys.argv[1:]))
    # `ping` is the ~1s delay because `timeout` needs a console. Gotos rather
    # than a parenthesized block re-read %RETRIES% without delayed expansion,
    # which would eat `!` in paths. If retries run out, or the second rename
    # fails (old build renamed back), the old build is relaunched unchanged.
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
        # Not the inherited cwd, which may be install_dir; Windows won't
        # rename a folder that is any process's cwd.
        cwd=tempfile.gettempdir(),
        env=env,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True,
    )
