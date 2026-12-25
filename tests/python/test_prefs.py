import json
import os
from pathlib import Path

import pytest

from backend.prefs import DEFAULTS, PrefsStore


def prefs_file():
    return Path(os.environ["XDG_CONFIG_HOME"]) / "quickshell-wallpaper" / "prefs.json"


def test_defaults_do_not_touch_the_disk():
    store = PrefsStore()
    assert store.data == DEFAULTS and store.warning is None
    assert not prefs_file().exists()


def test_update_persists_only_picker_preferences(tmp_path):
    store = PrefsStore()
    store.update({"columns": 5, "sort": "mtime", "folder": str(tmp_path)})
    stored = json.loads(prefs_file().read_text())
    assert stored.keys() == DEFAULTS.keys()
    assert stored["recent_folders"] == [str(tmp_path)]
    assert PrefsStore().data == store.data == stored
    assert os.listdir(prefs_file().parent) == ["prefs.json"]


@pytest.mark.parametrize(
    "patch",
    [
        {"columns": 6}, {"columns": True}, {"columns": 4.0}, {"subfolders": 1}, {"sort": "size"},
        {"sort_dir": "up"}, {"fit_mode": "stretch"}, {"folder": ""}, {"favorites": [1]},
        {"active": {"DP-1": "/x.png"}}, {"wallpaper": "/x.png"}, "columns",
    ],
)
def test_invalid_patches_change_nothing(patch):
    store = PrefsStore()
    if isinstance(patch, dict):
        patch = {"sort_dir": "desc", **patch}
    with pytest.raises(ValueError):
        store.update(patch)
    assert store.data == DEFAULTS and not prefs_file().exists()


def test_recent_folders_are_unique_and_limited():
    store = PrefsStore()
    for index in [*range(10), 5]:
        store.update({"folder": f"/f{index}"})
    assert store.data["recent_folders"] == [f"/f{i}" for i in (5, 9, 8, 7, 6, 4, 3, 2)]


def test_favorites_use_canonical_paths(make_image, walls):
    path = make_image("a.png")
    (walls / "link.png").symlink_to(path)
    store = PrefsStore()
    assert store.toggle_favorite(str(walls / "link.png"))["favorites"] == [path]
    assert PrefsStore().data["favorites"] == [path]
    assert store.toggle_favorite(path)["favorites"] == []


def test_unwritable_directory_falls_back_to_memory():
    config = Path(os.environ["XDG_CONFIG_HOME"])
    store = PrefsStore()
    config.chmod(0o500)
    try:
        assert store.update({"columns": 3})["columns"] == 3
        assert "not saved" in store.warning and store.data["columns"] == 3
    finally:
        config.chmod(0o700)
    store.update({"columns": 5})
    assert store.warning is None and PrefsStore().data["columns"] == 5


@pytest.mark.parametrize("content", ["{broken", "[]", b"\xff\xfe"])
def test_damaged_file_warns_and_is_kept_aside(content):
    raw = content if isinstance(content, bytes) else content.encode()
    prefs_file().parent.mkdir()
    prefs_file().write_bytes(raw)
    store = PrefsStore()
    assert store.data == DEFAULTS and "damaged" in store.warning
    store.update({"columns": 3})
    assert store.warning is None and PrefsStore().data["columns"] == 3
    assert prefs_file().with_name("prefs.json.damaged").read_bytes() == raw


def test_invalid_stored_values_fall_back_individually():
    prefs_file().parent.mkdir()
    prefs_file().write_text(json.dumps({"columns": 9, "sort": "aspect", "active": {"DP-1": "/x"}}))
    data = PrefsStore().data
    assert data["columns"] == 4 and data["sort"] == "aspect" and "active" not in data


def test_symlinked_preferences_file_stays_a_link(tmp_path):
    prefs_file().parent.mkdir()
    prefs_file().symlink_to(tmp_path / "dotfiles.json")
    PrefsStore().update({"columns": 3})
    assert prefs_file().is_symlink()
    assert json.loads((tmp_path / "dotfiles.json").read_text())["columns"] == 3


def test_unencodable_path_rejects_the_whole_patch(tmp_path):
    store = PrefsStore()
    store.update({"columns": 3})
    before, stored = store.data, prefs_file().read_bytes()
    for bad in ({"favorites": ["/\ud800.png"]}, {"folder": "/\udbff"}, {"recent_folders": ["/\udc00"]}):
        with pytest.raises(ValueError):
            store.update({"columns": 5, **bad})
        assert store.data == before and prefs_file().read_bytes() == stored
    undecodable = os.fsdecode(b"/x\xff.png")
    assert store.update({"favorites": [undecodable]})["favorites"] == [undecodable]
    assert PrefsStore().data["favorites"] == [undecodable]


def test_failed_normalization_changes_nothing(monkeypatch):
    store = PrefsStore()
    monkeypatch.setattr(os.path, "abspath", lambda _: (_ for _ in ()).throw(OSError("no cwd")))
    with pytest.raises(OSError):
        store.update({"columns": 5, "folder": "relative"})
    assert store.data == DEFAULTS


def test_unencodable_stored_path_does_not_prevent_startup():
    prefs_file().parent.mkdir()
    raw = json.dumps({"columns": 5, "favorites": ["/ok.png", "/\ud800.png"]})
    prefs_file().write_text(raw)
    store = PrefsStore()
    assert store.data == {**DEFAULTS, "columns": 5}
    assert "favorites" in store.warning
    store.update({"columns": 3})
    assert store.warning is None
    assert prefs_file().with_name("prefs.json.damaged").read_text() == raw


def test_stored_values_that_cannot_be_normalized_fall_back(monkeypatch):
    PrefsStore().update({"columns": 5, "favorites": ["/ok.png"]})
    real = os.path.realpath
    monkeypatch.setattr(
        os.path, "realpath",
        lambda path: (_ for _ in ()).throw(OSError("bad")) if path == "/ok.png" else real(path),
    )
    store = PrefsStore()
    assert store.data == DEFAULTS and "damaged" in store.warning
