"""Picker UI preferences.

Holds browsing choices only. The wallpapers to restore are in backend/saved_wallpapers.py.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import tempfile
import threading
from collections.abc import Callable

from backend.hyprpaper import ALLOWED_FIT_MODES

MAX_RECENT_FOLDERS = 8

DEFAULTS: dict = {
    "folder": None,
    "recent_folders": [],
    "subfolders": False,
    "sort": "name",
    "sort_dir": "asc",
    "fit_mode": "cover",
    "columns": 4,
    "favorites": [],
}


def _one_of(*allowed: object) -> Callable[[object], bool]:
    # The type check keeps True from passing as 1 and 4.0 from passing as 4.
    return lambda value: any(type(value) is type(item) and value == item for item in allowed)


def is_path(value: object) -> bool:
    if not isinstance(value, str) or value == "" or "\0" in value:
        return False
    try:
        # Accepts the surrogates that stand for undecodable file name bytes, but no others.
        os.fsencode(value)
    except UnicodeEncodeError:
        return False
    return True


def _is_path_list(value: object) -> bool:
    return isinstance(value, list) and all(is_path(item) for item in value)


VALIDATORS: dict[str, Callable[[object], bool]] = {
    "folder": lambda value: value is None or is_path(value),
    "recent_folders": _is_path_list,
    "subfolders": lambda value: isinstance(value, bool),
    "sort": _one_of("name", "mtime", "resolution", "aspect"),
    "sort_dir": _one_of("asc", "desc"),
    "fit_mode": _one_of(*ALLOWED_FIT_MODES),
    "columns": _one_of(3, 4, 5),
    "favorites": _is_path_list,
}


def move_damaged_aside(path: str) -> None:
    """Keep every damaged file, without clobbering earlier backups."""
    backup = path + ".damaged"
    suffix = 1
    while os.path.exists(backup):
        backup = f"{path}.damaged.{suffix}"
        suffix += 1
    with contextlib.suppress(FileNotFoundError):
        os.replace(path, backup)


def write_json(path: str, data: object, *, durable: bool = False) -> None:
    """Replace the file atomically. ``durable`` waits until a power loss cannot empty it."""
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            if durable:
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def default_prefs_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "quickshell-wallpaper", "prefs.json")


class PrefsStore:
    """Thread-safe preferences that keep working in memory if saving fails.

    ``warning`` describes the current persistence problem, or is None.
    """

    def __init__(self, path: str | None = None):
        # Saving replaces the file, so resolve a symlinked prefs.json to keep the link.
        self.path = os.path.realpath(path or default_prefs_path())
        self.warning: str | None = None
        self._lock = threading.Lock()
        self._keep_unreadable_file = False
        self._data = self._load()

    @property
    def data(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, patch: object) -> dict:
        """Apply a patch completely or, on any invalid entry, not at all."""
        if not isinstance(patch, dict):
            raise ValueError("Preferences patch must be an object")
        for key, value in patch.items():
            if key not in VALIDATORS:
                raise ValueError(f"Unknown preference '{key}'")
            if not VALIDATORS[key](value):
                raise ValueError(f"Invalid value for preference '{key}': {value!r}")
        with self._lock:
            candidate = copy.deepcopy({**self._data, **patch})
            folder = patch.get("folder")
            if folder is not None:
                folder = os.path.abspath(os.path.expanduser(folder))
                candidate["folder"] = folder
                recent = [item for item in candidate["recent_folders"] if item != folder]
                candidate["recent_folders"] = [folder, *recent]
            _normalize(candidate)
            self._data = candidate
            self._save()
            return copy.deepcopy(self._data)

    def toggle_favorite(self, path: object) -> dict:
        if not is_path(path):
            raise ValueError("No wallpaper path was given")
        canonical = os.path.realpath(path)
        with self._lock:
            favorites = self._data["favorites"]
            if canonical in favorites:
                favorites.remove(canonical)
            else:
                favorites.append(canonical)
            self._save()
            return copy.deepcopy(self._data)

    def _load(self) -> dict:
        data = copy.deepcopy(DEFAULTS)
        try:
            with open(self.path, encoding="utf-8") as stream:
                stored = json.load(stream)
            if not isinstance(stored, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            return data
        except OSError as error:
            self.warning = f"Cannot read preferences, using defaults: {error.strerror}"
            return data
        except (ValueError, RecursionError):
            self.warning = "Preferences file is damaged, using defaults"
            self._keep_unreadable_file = True
            return data
        damaged = []
        for key, valid in VALIDATORS.items():
            if key not in stored:
                continue
            if valid(stored[key]):
                data[key] = stored[key]
            else:
                damaged.append(key)
        try:
            _normalize(data)
        except (OSError, ValueError):
            data = copy.deepcopy(DEFAULTS)
            damaged = list(VALIDATORS)
        if damaged:
            self.warning = f"Some preferences were damaged and reset: {', '.join(damaged)}"
            self._keep_unreadable_file = True
        return data

    def _save(self) -> None:
        try:
            if self._keep_unreadable_file:
                move_damaged_aside(self.path)
                self._keep_unreadable_file = False
            write_json(self.path, self._data)
            self.warning = None
        except OSError as error:
            self.warning = f"Preferences are not saved: {error.strerror}"


def _normalize(data: dict) -> None:
    data["recent_folders"] = list(dict.fromkeys(data["recent_folders"]))[:MAX_RECENT_FOLDERS]
    data["favorites"] = list(dict.fromkeys(os.path.realpath(path) for path in data["favorites"]))
