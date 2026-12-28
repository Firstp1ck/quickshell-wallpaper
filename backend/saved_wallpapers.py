"""The last confirmed wallpaper of each monitor, for `quickshell-wallpaper restore`.

Separate from the browsing preferences and from Undo. Callers hold the apply lock.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from backend.hyprpaper import Assignment, validate_fit_mode
from backend.media import STILL, media_kind
from backend.motion_protocol import FIT_OPTIONS, check_connector
from backend.prefs import is_path, move_damaged_aside, write_json
from backend.raster import WallpaperError, open_regular

VERSION = 1
MAX_BYTES = 1024 * 1024
# Virtual outputs can get a new name each time, so the ones not used for longest are dropped.
MAX_OUTPUTS = 64


class DamagedStateError(WallpaperError):
    """The file was read, but it does not hold saved wallpapers."""


@dataclass(frozen=True)
class SavedWallpaper:
    """The still, and the animation above it."""

    still: Assignment | None = None
    animation: Assignment | None = None


Saved = dict[str, SavedWallpaper]


def state_path() -> str:
    base = os.environ.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):
        base = os.path.expanduser("~/.local/state")
    # Saving replaces the file, so resolve a symlink to keep it.
    return os.path.realpath(os.path.join(base, "quickshell-wallpaper", "wallpapers.json"))


def load() -> Saved:
    """Return the saved wallpapers, {} if there are none yet. Whether the files exist is not checked."""
    path = state_path()
    try:
        with open_regular(path) as stream:
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise WallpaperError(f"Cannot read saved wallpapers {path}: {error.strerror}") from error
    try:
        if len(raw) > MAX_BYTES:
            raise ValueError("the file is too large")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("version") != VERSION:
            raise ValueError("unknown format")
        if not isinstance(data.get("outputs"), dict):
            raise ValueError("no outputs")
        return {check_connector(name): _parse(row) for name, row in data["outputs"].items()}
    except (ValueError, RecursionError, WallpaperError) as error:
        raise DamagedStateError(f"Saved wallpapers {path} are damaged: {error}") from error


def _parse(row: object) -> SavedWallpaper:
    if not isinstance(row, dict):
        raise ValueError("an output is not an object")
    return SavedWallpaper(
        _parse_layer(row.get("still"), motion=False), _parse_layer(row.get("animation"), motion=True)
    )


def _parse_layer(item: object, *, motion: bool) -> Assignment | None:
    if item is None:
        return None
    path = item.get("path") if isinstance(item, dict) else None
    if not is_path(path) or not os.path.isabs(path):
        raise ValueError("a wallpaper has no absolute path")
    if (media_kind(path) != STILL) != motion:
        raise ValueError(f"wrong layer for {path!r}")
    fit_mode = validate_fit_mode(item.get("fit_mode"))
    if motion and fit_mode not in FIT_OPTIONS:
        raise ValueError(f"GIFs and videos do not support the fit mode {fit_mode!r}")
    return Assignment(path, fit_mode)


def save(before: Saved, changes: Mapping[str, SavedWallpaper]) -> None:
    """Write ``before`` with these outputs replaced, or removed where nothing is left."""
    if all(before.get(name, SavedWallpaper()) == row for name, row in changes.items()):
        return
    kept = {name: row for name, row in before.items() if name not in changes}
    kept.update((name, row) for name, row in changes.items() if row != SavedWallpaper())
    kept = dict(list(kept.items())[-MAX_OUTPUTS:])
    data = {"version": VERSION, "outputs": {name: asdict(row) for name, row in kept.items()}}
    try:
        write_json(state_path(), data, durable=True)
    except OSError as error:
        raise WallpaperError(f"Cannot write {state_path()}: {error.strerror}") from error


def load_for_update() -> Saved:
    """Like load(), but a damaged file is kept aside, so that saving works again."""
    try:
        return load()
    except DamagedStateError:
        try:
            move_damaged_aside(state_path())
        except OSError as error:
            raise WallpaperError(f"Cannot replace {state_path()}: {error.strerror}") from error
        return {}
