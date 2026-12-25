"""Regression tests for Stage 8 performance optimizations and cache invalidation."""

from __future__ import annotations

import os
import struct
import time

from PIL import Image

from backend.helper import GenerationGate, ThumbnailPool
from backend.image_header import parse_exif_orientation
from backend.scanner import WallpaperItem, scan_folder
from backend.thumbs import ThumbnailCache


def _make_exif(byte_order: bytes, orientation: int, *, with_header: bool = True) -> bytes:
    fmt = "<" if byte_order == b"II" else ">"
    tiff = (
        byte_order
        + struct.pack(fmt + "HI", 42, 8)
        + struct.pack(fmt + "H", 1)
        + struct.pack(fmt + "HHI", 0x0112, 3, 1)
        + struct.pack(fmt + "H", orientation)
        + b"\x00\x00"
    )
    return (b"Exif\x00\x00" + tiff) if with_header else tiff


def test_parse_exif_orientation_little_and_big_endian():
    for order in (b"II", b"MM"):
        for orient in range(1, 9):
            assert parse_exif_orientation(_make_exif(order, orient, with_header=True)) == orient
            assert parse_exif_orientation(_make_exif(order, orient, with_header=False)) == orient
    assert parse_exif_orientation(b"") == 1
    assert parse_exif_orientation(b"garbage") == 1
    assert parse_exif_orientation(_make_exif(b"II", 99)) == 1


def test_metadata_cache_invalidates_when_file_changes(walls):
    img = walls / "dynamic.bmp"
    Image.new("RGB", (24, 12), "red").save(img)
    orig_stat = os.stat(img)
    cache: dict[tuple[str, int, int, int, int, int], tuple[int, int, bool]] = {}

    first: list[WallpaperItem] = []
    scan_folder(str(walls), False, first.extend, metadata_cache=cache)
    assert (first[0].width, first[0].height, first[0].orientation) == (24, 12, "landscape")

    # Atomically replace with a 12x24 BMP having the exact same byte size and mtime.
    replacement = walls / "dynamic.tmp.bmp"
    Image.new("RGB", (12, 24), "blue").save(replacement)
    os.utime(replacement, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    assert os.stat(replacement).st_size == orig_stat.st_size
    os.replace(replacement, img)

    second: list[WallpaperItem] = []
    scan_folder(str(walls), False, second.extend, metadata_cache=cache)
    assert (second[0].width, second[0].height, second[0].orientation) == (12, 24, "portrait")


def test_evicted_file_between_snapshot_and_enqueue_is_rendered_not_reported_missing(
    tmp_path, make_image
):
    img = make_image("evict.png", size=(640, 360), color=(30, 90, 120))
    info = os.stat(img)
    item = WallpaperItem(img, "evict.png", "evict.png", 640, 360, info.st_size, info.st_mtime_ns, 1.7778, "landscape", False)

    cache = ThumbnailCache(str(tmp_path / "thumbs"))
    target = cache.get_or_create(img, info.st_mtime_ns, info.st_size)
    events: list[dict] = []
    gate = GenerationGate(events.append)
    pool = ThumbnailPool(cache, gate, workers=1)
    try:
        gate.switch_to(1)
        pool.reset(1)
        # Evict after snapshot and before enqueue.
        os.unlink(target)
        pool.enqueue(1, [item])
        deadline = time.monotonic() + 5
        while len(events) < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(events) == 1 and events[0]["error"] is None
        assert os.path.exists(target)
    finally:
        pool.shutdown()


def test_all_hit_refresh_still_reaps_idle_workers(tmp_path, make_image, monkeypatch):
    import backend.helper as helper_mod

    monkeypatch.setattr(helper_mod, "THUMB_IDLE_REAP_SECONDS", 0.15)
    img = make_image("reap.png", size=(320, 180), color=(50, 70, 90))
    info = os.stat(img)
    item = WallpaperItem(img, "reap.png", "reap.png", 320, 180, info.st_size, info.st_mtime_ns, 1.7778, "landscape", False)

    cache = ThumbnailCache(str(tmp_path / "thumbs"))
    events: list[dict] = []
    gate = GenerationGate(events.append)
    pool = ThumbnailPool(cache, gate, workers=1)
    try:
        # Cold render spawns a worker.
        gate.switch_to(1)
        pool.reset(1)
        pool.enqueue(1, [item])
        deadline = time.monotonic() + 5
        while len(events) < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(w._proc is not None for w in pool._subprocesses)

        # Warm refresh (100% cache hit) must still schedule idle reaping.
        events.clear()
        gate.switch_to(2)
        pool.reset(2)
        pool.enqueue(2, [item])
        assert len(events) == 1
        deadline = time.monotonic() + 2
        while any(w._proc is not None for w in pool._subprocesses) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert all(w._proc is None for w in pool._subprocesses)
    finally:
        pool.shutdown()


def test_thumbnail_pool_reaps_subprocesses_on_close_and_reuses_warm_hits(tmp_path, make_image):
    img = make_image("a.png", size=(640, 360), color=(20, 80, 140))
    info = os.stat(img)
    item = WallpaperItem(img, "a.png", "a.png", 640, 360, info.st_size, info.st_mtime_ns, 1.7778, "landscape", False)

    cache = ThumbnailCache(str(tmp_path / "thumbs"))
    events: list[dict] = []
    gate = GenerationGate(events.append)
    pool = ThumbnailPool(cache, gate, workers=2)
    try:
        gate.switch_to(1)
        pool.reset(1)
        pool.enqueue(1, [item])
        deadline = time.monotonic() + 5
        while len(events) < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(events) == 1 and events[0]["thumb_url"] and events[0]["error"] is None
        assert any(w._proc is not None for w in pool._subprocesses)

        # Closing reaps idle worker subprocesses cleanly so Pillow memory returns to OS.
        gate.switch_to(None)
        pool.reset(None)
        assert all(w._proc is None for w in pool._subprocesses)

        # Warm open resolves inline from existing snapshot without respawning worker processes.
        events.clear()
        gate.switch_to(2)
        pool.reset(2)
        pool.enqueue(2, [item])
        assert len(events) == 1 and events[0]["thumb_url"] and events[0]["error"] is None
        assert all(w._proc is None for w in pool._subprocesses)
    finally:
        pool.shutdown()
