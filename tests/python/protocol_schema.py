"""Strict checks for docs/protocol.md, used on fixtures and on real helper output."""

import re

NoneType = type(None)
ID = (str, int, NoneType)
TEXT = (str, NoneType)

# Known at once for stills and GIFs; a pending video gets them from media_ready.
METADATA = {
    "width": int,
    "height": int,
    "aspect": float,
    "orientation": {"landscape", "portrait", "ultrawide", "unknown"},
    "corrupt": bool,
    "metadata_state": {"pending", "ready", "unavailable", "corrupt"},
    "media_error": str,
    "duration_ms": int,
    "rotation": int,
    "mirrored": bool,
    "sample_aspect": str,
}
ITEM = {
    **METADATA,
    "path": str,
    "display_name": str,
    "rel_path": str,
    "size_bytes": int,
    "mtime_ns": int,
    "thumb_url": {""},
    "media_kind": {"still", "gif", "video"},
}
MONITOR = {
    "name": str,
    "focused": bool,
    "width": int,
    "height": int,
    "scale": float,
    "transform": int,
    "eff_width": int,
    "eff_height": int,
    "aspect": float,
}
PREFS = {
    "folder": TEXT,
    "recent_folders": [str],
    "subfolders": bool,
    "sort": {"name", "mtime", "resolution", "aspect"},
    "sort_dir": {"asc", "desc"},
    "fit_mode": {"cover", "contain", "tile"},
    "columns": {3, 4, 5},
    "favorites": [str],
}
RESULT = {
    "monitor": str,
    "ok": bool,
    "status": {"confirmed", "unconfirmed", "failed", "skipped"},
    "requested_path": TEXT,
    "observed_path": TEXT,
    "fit_mode": {"cover", "contain", "tile", None},
    "changed": bool,
    "error": TEXT,
}
THEME = {"scheme": {"dark", "light"}, "source": {"portal", "fallback"}}

EVENTS = {
    "ready": {"protocol_version": {1}},
    "state": {
        "id": ID,
        "monitors": [MONITOR],
        "active": (dict, NoneType),
        "animations": (dict, NoneType),
        "motion": {"available": bool, "error": str, "video_error": str},
        "motion_timeout_ms": int,
        "prefs": PREFS,
        "folder": str,
        "undo_depth": int,
        "theme": THEME,
        "warning": TEXT,
        "error": TEXT,
    },
    "scan_start": {"generation": int, "folder": str, "display_dir": str, "subfolders": bool},
    "scan_chunk": {"generation": int, "items": [ITEM]},
    "scan_done": {
        "generation": int,
        "folder": str,
        "total": int,
        "corrupt": int,
        "duplicates": int,
        "unreadable_dirs": int,
    },
    "scan_error": {"generation": int, "folder": str, "error": str},
    "media_ready": {"generation": int, "path": str, **METADATA},
    "thumb_ready": {"generation": int, "path": str, "thumb_url": str, "error": TEXT},
    "apply_result": {
        "request_id": (str, int),
        "ok": bool,
        "action": {"apply", "random", "shuffle", "stop_animation", "undo"},
        "summary": str,
        "per_monitor": [RESULT],
        "active": (dict, NoneType),
        "animations": (dict, NoneType),
        "undo_depth": int,
        "error": TEXT,
        "chosen_path": TEXT,
    },
    "prefs_updated": {"id": ID, "prefs": PREFS, "warning": TEXT},
    "theme": THEME,
    "error": {
        "code": {"bad_request", "unknown_command", "internal"},
        "message": str,
        "cmd": TEXT,
        "id": ID,
        "generation": (int, NoneType),
        "request_id": ID,
    },
}


def check(value, schema, where):
    if isinstance(schema, dict):
        assert isinstance(value, dict), f"{where}: not an object"
        assert value.keys() == schema.keys(), f"{where}: fields {sorted(value)}"
        for key, part in schema.items():
            check(value[key], part, f"{where}.{key}")
    elif isinstance(schema, list):
        assert isinstance(value, list), f"{where}: not an array"
        for index, item in enumerate(value):
            check(item, schema[0], f"{where}[{index}]")
    elif isinstance(schema, set):
        assert value in schema, f"{where}: {value!r}"
    else:
        kinds = schema if isinstance(schema, tuple) else (schema,)
        assert type(value) in kinds, f"{where}: {value!r}"


def check_metadata(fields):
    state = fields["metadata_state"]
    assert fields["corrupt"] == (state == "corrupt")
    assert re.fullmatch(r"[1-9]\d*:[1-9]\d*", fields["sample_aspect"])
    assert 0 <= fields["rotation"] < 360 and fields["duration_ms"] >= 0
    if state == "ready":
        assert fields["width"] > 0 and fields["height"] > 0
    else:
        assert (fields["width"], fields["height"], fields["aspect"]) == (0, 0, 0.0)
        assert fields["orientation"] == "unknown"
    if state == "pending":
        assert not fields["media_error"]
    if state == "unavailable":
        assert fields["media_error"]


def check_shown(event):
    active, animations = event["active"], event["animations"]
    assert all(type(path) is str for path in (active or {}).values())
    for monitor, path in (animations or {}).items():
        assert path is None or type(path) is str
        assert path is not None or monitor not in (active or {}), f"{monitor} is unknown"
    if animations is None:
        assert active is None, "without the animations nobody knows what is visible"
    if motion := event.get("motion"):
        assert motion["available"] == (not motion["error"])
        assert event["motion_timeout_ms"] > 0


def check_event(event):
    name = event.get("event")
    assert name in EVENTS, f"unknown event {name!r}"
    check({k: v for k, v in event.items() if k != "event"}, EVENTS[name], name)
    if name == "scan_chunk":
        assert 1 <= len(event["items"]) <= 50
        for item in event["items"]:
            check_metadata(item)
            assert item["media_kind"] == "video" or item["metadata_state"] != "pending"
    if name == "media_ready":
        check_metadata(event)
        assert event["metadata_state"] != "pending"
    if name == "apply_result":
        assert event["ok"] == (event["error"] is None)
        for result in event["per_monitor"]:
            assert result["ok"] == (result["status"] == "confirmed")
    if name in ("state", "apply_result"):
        check_shown(event)
    if name == "thumb_ready":
        assert bool(event["thumb_url"]) == (event["error"] is None)
