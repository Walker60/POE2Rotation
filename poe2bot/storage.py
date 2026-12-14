import json
import os
import re
import zipfile
from typing import Optional

from poe2bot import config, templates
from poe2bot.log_setup import get_logger
from poe2bot.models import Rotation, iter_conditions

log = get_logger()

_ILLEGAL_FOLDER_CHARS = re.compile(r'[<>:"|?*\\\x00-\x1f]')


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return slug or "rotation"


def _folder_parts(folder: str) -> list:
    """Split a '/'-separated folder path into sanitized directory names.
    Drops empty/'.'/'..' segments so a value can't escape ROTATIONS_DIR.
    Unlike rotation names, folder names are kept close to as-typed."""
    parts = []
    for raw in (folder or "").split("/"):
        part = _ILLEGAL_FOLDER_CHARS.sub("_", raw.strip())
        if not part or part in (".", ".."):
            continue
        parts.append(part)
    return parts


def folder_dir_for(folder: str) -> str:
    """On-disk directory for a '/'-separated folder path. Folders are just directories."""
    return os.path.join(config.ROTATIONS_DIR, *_folder_parts(folder))


def create_folder(folder: str) -> None:
    """Create the folder's directory (and parents) so an empty folder shows in the tree."""
    os.makedirs(folder_dir_for(folder), exist_ok=True)


def list_all_folders() -> set:
    """Every folder path under ROTATIONS_DIR at any depth, including empty ones."""
    os.makedirs(config.ROTATIONS_DIR, exist_ok=True)
    folders = set()
    for dirpath, _dirnames, _filenames in os.walk(config.ROTATIONS_DIR):
        rel_dir = os.path.relpath(dirpath, config.ROTATIONS_DIR)
        if rel_dir != ".":
            folders.add(rel_dir.replace(os.sep, "/"))
    return folders


def path_for(name: str, folder: str = "") -> str:
    """On-disk path for a rotation. The name is slugified, so "Fire Ball" and
    "Fire-Ball" map to the same file; the GUI uses this to detect such collisions."""
    return os.path.join(folder_dir_for(folder), f"{_slugify(name)}.json")


def move_folder_remainder(old_folder: str, new_folder: str) -> None:
    """After a folder's rotations have been moved, recreate its leftover (empty)
    subfolders under new_folder and remove them from the old location.
    Best-effort: an OSError leaves the old directory."""
    old_dir = folder_dir_for(old_folder)
    new_dir = folder_dir_for(new_folder)
    old_norm, new_norm = os.path.normcase(old_dir), os.path.normcase(new_dir)
    if not os.path.isdir(old_dir) or old_norm == new_norm or new_norm.startswith(old_norm + os.sep):
        return  # moving into its own subfolder would make the walk chase its own copies
    try:
        for dirpath, _dirnames, _filenames in os.walk(old_dir):
            rel = os.path.relpath(dirpath, old_dir)
            os.makedirs(os.path.normpath(os.path.join(new_dir, rel)), exist_ok=True)
        # Bottom-up, only empty directories, so a stray file is never deleted.
        for dirpath, _dirnames, _filenames in os.walk(old_dir, topdown=False):
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
    except OSError:
        return
    _prune_empty_dirs(old_folder)


def _iter_rotation_files():
    """Yield (path, folder) for every rotation JSON under ROTATIONS_DIR.
    `folder` is '/'-joined (e.g. "Bosses/HardMode"), or "" at the root."""
    os.makedirs(config.ROTATIONS_DIR, exist_ok=True)
    for dirpath, _dirnames, filenames in os.walk(config.ROTATIONS_DIR):
        rel_dir = os.path.relpath(dirpath, config.ROTATIONS_DIR)
        folder = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        for filename in sorted(filenames):
            if filename.endswith(".json"):
                yield os.path.join(dirpath, filename), folder


def _try_load_rotation(path: str) -> Optional[Rotation]:
    """load_rotation_from_file(path), or None if it fails to parse.
    TypeError covers explicit JSON nulls (int(None)); AttributeError covers
    valid JSON of the wrong shape (e.g. a list instead of a dict)."""
    try:
        return load_rotation_from_file(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _iter_loaded_rotations():
    """Yield (rotation, folder) for every rotation file that parses; skip the rest."""
    for path, folder in _iter_rotation_files():
        rotation = _try_load_rotation(path)
        if rotation is not None:
            yield rotation, folder


def list_rotations() -> list:
    return [rotation.name for rotation, _folder in _iter_loaded_rotations()]


def load_rotation_from_file(path: str) -> Rotation:
    with open(path, "r", encoding="utf-8") as f:
        return Rotation.from_dict(json.load(f))


def load_rotation(name: str, folder: str = "") -> Rotation:
    rotation = load_rotation_from_file(path_for(name, folder))
    rotation.folder = folder
    return rotation


def load_all_rotations() -> dict:
    rotations, _has_failures = load_all_rotations_and_check()
    return rotations


def load_all_rotations_and_check() -> tuple:
    """Return (rotations, has_unparseable) from a single walk+parse pass.

    Two files with the same rotation name also count as a failure: only one is
    kept, and the hidden one's templates must not look unreferenced to the sweep."""
    rotations = {}
    paths = {}
    has_failures = False
    for path, folder in _iter_rotation_files():
        rotation = _try_load_rotation(path)
        if rotation is None:
            has_failures = True
            continue
        if rotation.name in rotations:
            log.warning(f"Duplicate rotation name '{rotation.name}' in {paths[rotation.name]} and {path}; "
                        f"only the latter is loaded")
            has_failures = True
        rotation.folder = folder
        rotations[rotation.name] = rotation
        paths[rotation.name] = path
    return rotations, has_failures


def save_rotation(rotation: Rotation) -> None:
    """Atomic write (tmp file, fsync, replace) so a crash can't leave a half-written file."""
    path = path_for(rotation.name, rotation.folder)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(rotation.to_dict(), f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def delete_rotation(name: str, folder: str = "") -> None:
    path = path_for(name, folder)
    if os.path.exists(path):
        os.remove(path)
    _prune_empty_dirs(folder)


_TRASH_PATH = os.path.join(config.TRASH_DIR, "last_deleted.json")


# Extra key in trash and bundle JSON naming which device's keys are in
# hotkey/key (the rest in alt_*). Rotation.from_dict ignores it. Absent in
# files written before it existed.
KEYS_ORIENTED_KEY = "_keys_oriented"


def trash_rotation(name: str, folder: str, rotation_data: Optional[dict] = None,
                   keys_oriented: Optional[str] = None) -> None:
    """Move a rotation file into the single-slot trash (undo for the last
    delete only; trashing another discards the previous one). The original
    folder is stored under "_trashed_from_folder", which from_dict ignores.
    rotation_data, if given, is written instead of the file's contents;
    keys_oriented is recorded under KEYS_ORIENTED_KEY."""
    src_path = path_for(name, folder)
    if rotation_data is not None:
        data = dict(rotation_data)
    else:
        with open(src_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    data["_trashed_from_folder"] = folder
    if keys_oriented is not None:
        data[KEYS_ORIENTED_KEY] = keys_oriented
    os.makedirs(config.TRASH_DIR, exist_ok=True)
    tmp_path = _TRASH_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, _TRASH_PATH)
    os.remove(src_path)
    _prune_empty_dirs(folder)


def peek_trashed_rotation() -> Optional[Rotation]:
    """The trashed rotation with .folder restored, or None if empty/unparseable."""
    if not os.path.isfile(_TRASH_PATH):
        return None
    try:
        with open(_TRASH_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        rotation = Rotation.from_dict(data)
        rotation.folder = data.get("_trashed_from_folder", "")
        return rotation
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def trashed_rotation_keys_oriented() -> Optional[str]:
    """The trash slot's KEYS_ORIENTED_KEY, or None if absent/unreadable."""
    try:
        with open(_TRASH_PATH, "r", encoding="utf-8") as f:
            value = json.load(f).get(KEYS_ORIENTED_KEY)
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def restore_last_trashed(prepare=None) -> Optional[Rotation]:
    """Save the trashed rotation back to its original folder and clear the slot.
    Returns None if the slot is empty/unparseable; callers should check for name
    collisions via peek_trashed_rotation() first. prepare(rotation), if given,
    runs before saving; if the save raises, the slot is left intact."""
    rotation = peek_trashed_rotation()
    if rotation is None:
        return None
    if prepare is not None:
        prepare(rotation)
    save_rotation(rotation)
    os.remove(_TRASH_PATH)
    return rotation


def trashed_rotation_templates() -> set:
    """Template filenames the trashed rotation references, so the sweep keeps them."""
    rotation = peek_trashed_rotation()
    if rotation is None:
        return set()
    return {c.template for c in iter_conditions(rotation.steps) if c.template}


def move_rotation(rotation: Rotation, old_name: str, old_folder: str) -> None:
    """Rename/move a rotation to its current name/folder. Writes the new file
    before deleting the old one, so a crash leaves a duplicate, never a loss."""
    old_path = os.path.normcase(os.path.normpath(path_for(old_name, old_folder)))
    new_path = os.path.normcase(os.path.normpath(path_for(rotation.name, rotation.folder)))
    save_rotation(rotation)
    if old_path != new_path:
        delete_rotation(old_name, old_folder)


def export_rotation_bundle(rotation: Rotation, dest_path: str, keys_oriented: Optional[str] = None) -> None:
    """Zip the rotation's JSON plus every template image it references, for sharing."""
    template_filenames = {c.template for c in iter_conditions(rotation.steps) if c.template}
    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED) as zf:
        data = rotation.to_dict()
        if keys_oriented is not None:
            data[KEYS_ORIENTED_KEY] = keys_oriented
        zf.writestr("rotation.json", json.dumps(data, indent=2))
        for filename in template_filenames:
            path = templates.template_path(filename)
            if os.path.isfile(path):
                zf.write(path, arcname=f"templates/{filename}")


def import_rotation_bundle(src_path: str) -> "tuple[Rotation, Optional[str]]":
    """Read an export_rotation_bundle() zip. Templates are saved under fresh
    filenames and the rotation's references rewritten to match. Hotkeys and
    folder are left for the caller to handle.

    Raises (BadZipFile, KeyError, ValueError, ...) on a bad file; catch broadly.
    Returns (rotation, the bundle's KEYS_ORIENTED_KEY or None)."""
    with zipfile.ZipFile(src_path, "r") as zf:
        data = json.loads(zf.read("rotation.json").decode("utf-8"))
        rotation = Rotation.from_dict(data)
        keys_oriented = data.get(KEYS_ORIENTED_KEY) if isinstance(data, dict) else None
        rename_map = {}
        for name in zf.namelist():
            if name.startswith("templates/") and not name.endswith("/"):
                old_filename = name[len("templates/"):]
                rename_map[old_filename] = templates.import_template_bytes(zf.read(name))
    for condition in iter_conditions(rotation.steps):
        if condition.template in rename_map:
            condition.template = rename_map[condition.template]
    return rotation, (keys_oriented if isinstance(keys_oriented, str) else None)


def has_unparseable_rotations() -> bool:
    """True if any rotation file fails to load (or names collide). The template
    sweep then abstains, since a broken file's templates can't be seen as referenced."""
    return load_all_rotations_and_check()[1]


def _prune_empty_dirs(folder: str) -> None:
    """Remove `folder` and its ancestors below ROTATIONS_DIR while they are empty."""
    parts = _folder_parts(folder)
    while parts:
        dir_path = os.path.join(config.ROTATIONS_DIR, *parts)
        try:
            if os.path.isdir(dir_path) and not os.listdir(dir_path):
                os.rmdir(dir_path)
            else:
                break
        except OSError:
            break
        parts.pop()
