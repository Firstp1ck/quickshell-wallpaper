"""Focused regression tests for Slice 1 Round 2 review findings."""

from __future__ import annotations

import os
import struct
import time

import pytest

from backend import hyprpaper
from backend.helper import ApplySession
from backend.image_header import ImageHeaderError, read_image_header
from backend.prefs import PrefsStore
from backend.raster import validate_raster_image
from conftest import monitor


def test_vp8x_declared_length_zero_rejected_before_pillow(tmp_path):
    # Craft a RIFF WEBP VP8X header whose declared chunk length is 0 but with 10 trailing bytes.
    bad = tmp_path / "bad_vp8x.webp"
    payload = b"RIFF" + struct.pack("<I", 22) + b"WEBP" + b"VP8X" + struct.pack("<I", 0) + b"\x00" * 10
    bad.write_bytes(payload)

    with open(bad, "rb") as stream:
        with pytest.raises(ImageHeaderError):
            read_image_header(stream)
    with pytest.raises(hyprpaper.WallpaperValidationError):
        validate_raster_image(str(bad))


def test_shared_writable_runtime_dir_rejected(tmp_path, monkeypatch):
    shared = tmp_path / "shared_runtime"
    shared.mkdir()
    os.chmod(shared, 0o777)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(shared))

    with pytest.raises(hyprpaper.WallpaperError, match="writable by other users"):
        with hyprpaper.apply_lock(time.monotonic() + 1.0):
            pass


def test_undo_clears_stale_entry_when_no_monitors_and_listactive_fails(fake, make_image):
    img_a = make_image("a.png", (64, 64), (10, 20, 30))
    img_b = make_image("b.png", (64, 64), (40, 50, 60))
    fake.set(active={"DP-1": img_a})

    session = ApplySession()
    outcome = session.apply("DP-1", img_b, "cover")
    assert outcome.ok
    assert session.undo_depth == 1

    # All monitors disconnect AND listactive now fails.
    fake.set(monitors=[])
    fake.behave(listactive={"mode": "error", "message": "hyprpaper stopped"})

    undo_outcome = session.undo()
    assert session.undo_depth == 0
    assert any(r.monitor == "DP-1" and r.status == "skipped" for r in undo_outcome.results)


def test_shuffle_reserves_time_for_every_monitor_call(fake, make_image, monkeypatch):
    imgs = [make_image(f"img{i}.png", (32, 32), (i * 40, 10, 20)) for i in range(4)]
    fake.set(
        monitors=[
            monitor("DP-1", focused=True, width=1920, height=1080, transform=0),
            monitor("DP-2", width=1920, height=1080, transform=0),
            monitor("DP-3", width=1920, height=1080, transform=0),
        ],
        active={"DP-1": "", "DP-2": "", "DP-3": ""},
    )

    # Simulate tight budget where only 1 image can be validated before reserving 3 * call_timeout.
    calls = {"count": 0}
    real_validate = hyprpaper.RasterDecoder.validate

    def slow_second_validate(self, canonical_path, timeout):
        calls["count"] += 1
        if calls["count"] == 1:
            return real_validate(self, canonical_path, timeout)
        # Ensure caller reserved time for all 3 monitor writes (~4.5s) instead of just 1 call (1.5s).
        assert timeout <= 1.1
        raise hyprpaper.ApplyDeadlineError("simulated tight search")

    monkeypatch.setattr(hyprpaper.RasterDecoder, "validate", slow_second_validate)

    budget = hyprpaper.Budget(call_timeout=1.5)
    # 3 monitors -> helper_deadline = 1.5*3 + 2.5 = 7.0s -> before_final_query = 5.5s -> minus 3*1.5 = 1.0s!
    budget.scale_to(3)
    outcome = hyprpaper.apply_plan(hyprpaper.shuffle_planner(imgs, "cover"), budget)
    assert outcome.ok
    assert len(outcome.results) == 3


def test_second_damaged_prefs_preserves_first_backup(tmp_path):
    prefs_file = tmp_path / "prefs.json"
    prefs_file.write_text("{first damaged", encoding="utf-8")
    store1 = PrefsStore(str(prefs_file))
    store1.update({"columns": 5})

    first_backup = tmp_path / "prefs.json.damaged"
    assert first_backup.read_text(encoding="utf-8") == "{first damaged"

    # Corrupt prefs.json a second time and save again.
    prefs_file.write_text("{second damaged", encoding="utf-8")
    store2 = PrefsStore(str(prefs_file))
    store2.update({"columns": 3})

    assert first_backup.read_text(encoding="utf-8") == "{first damaged"
    second_backup = tmp_path / "prefs.json.damaged.1"
    assert second_backup.read_text(encoding="utf-8") == "{second damaged"
