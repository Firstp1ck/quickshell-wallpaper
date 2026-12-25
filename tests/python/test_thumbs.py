import hashlib
import os

import pytest
from PIL import Image

from backend import thumbs
from backend.raster import WallpaperValidationError
from backend.thumbs import ThumbnailCache, render_thumbnail


@pytest.fixture
def cache():
    return ThumbnailCache()


def near(pixel, expected, tolerance=6):
    return all(abs(a - b) <= tolerance for a, b in zip(pixel, expected, strict=True))


def test_cache_location_key_and_format(cache, make_image):
    path = make_image("a.png", size=(1000, 1000))
    target = cache.get_or_create(path, 123, 456)
    digest = hashlib.sha256(f"v1|{path}|123|456|480x270".encode()).hexdigest()
    assert target == f"{os.environ['XDG_CACHE_HOME']}/quickshell-wallpaper/thumbs/{digest}.jpg"
    with Image.open(target) as image:
        assert (image.format, image.mode, image.size) == ("JPEG", "RGB", (480, 270))
    assert cache.path_for(path, 124, 456) != target != cache.path_for(path, 123, 457)


def test_hit_is_reused_and_counts_as_recent(cache, make_image, monkeypatch):
    path = make_image("a.png")
    target = cache.get_or_create(path, 1, 1)
    os.utime(target, (1, 1))
    monkeypatch.setattr(thumbs, "render_thumbnail", lambda _: pytest.fail("rendered again"))
    assert cache.get_or_create(path, 1, 1) == target
    assert os.stat(target).st_mtime > 1000


def test_failed_write_leaves_nothing_behind(cache, make_image, monkeypatch):
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        cache.get_or_create(make_image("a.png"), 1, 1)
    assert os.listdir(cache.directory) == []


def test_transparency_is_composited_on_the_dark_background(make_image, walls):
    clear = make_image("clear.png", mode="RGBA", color=(255, 0, 0, 0))
    half = make_image("half.webp", mode="RGBA", color=(255, 255, 255, 128), lossless=True)
    grey = make_image("grey.png", mode="LA", color=(255, 0))
    palette = Image.new("P", (64, 36), 0)
    palette.putpalette([255, 255, 255])
    palette.save(walls / "palette.png", transparency=0)
    for path in (clear, grey, str(walls / "palette.png")):
        assert render_thumbnail(path).getpixel((240, 135)) == (17, 17, 27)
    assert near(render_thumbnail(half).getpixel((240, 135)), (136, 136, 141))


def test_unusual_modes_keep_their_brightness(make_image):
    deep = make_image("deep.png", mode="I;16", color=32768)
    assert near(render_thumbnail(deep).getpixel((0, 0)), (128, 128, 128))
    cmyk = make_image("print.jpg", mode="CMYK", color=(0, 0, 0, 0))
    assert near(render_thumbnail(cmyk).getpixel((0, 0)), (255, 255, 255))


def test_exif_rotation_is_applied(walls):
    # Red on the left, blue on the right; orientation 6 puts the left side on top.
    image = Image.new("RGB", (3000, 1500), "blue")
    image.paste("red", (0, 0, 1500, 1500))
    exif = Image.Exif()
    exif[0x0112] = 6
    image.save(walls / "rotated.jpg", exif=exif, quality=95)
    thumbnail = render_thumbnail(str(walls / "rotated.jpg"))
    assert thumbnail.size == (480, 270)
    assert near(thumbnail.getpixel((240, 10)), (255, 0, 0), 12)
    assert near(thumbnail.getpixel((240, 260)), (0, 0, 255), 12)


def test_oversized_and_truncated_images_fail(cache, huge_png, truncated_jpeg):
    with pytest.raises(WallpaperValidationError, match="too large"):
        cache.get_or_create(huge_png(), 1, 1)
    with pytest.raises(OSError):
        cache.get_or_create(truncated_jpeg, 1, 1)


def test_oversized_webp_is_refused_before_pillow_opens_it(cache, huge_webp, monkeypatch):
    monkeypatch.setattr("PIL.Image.open", lambda *_a, **_k: pytest.fail("opened by Pillow"))
    with pytest.raises(WallpaperValidationError, match="too large"):
        cache.get_or_create(huge_webp(), 1, 1)


def test_prune_removes_oldest_first_and_stale_temporaries(tmp_path):
    cache = ThumbnailCache(str(tmp_path), max_bytes=250)
    assert ThumbnailCache(str(tmp_path / "missing")).prune() == 0
    for age, name in enumerate(("new", "middle", "old", "oldest")):
        (tmp_path / f"{name}.jpg").write_bytes(b"x" * 100)
        os.utime(tmp_path / f"{name}.jpg", (1000 - age, 1000 - age))
    (tmp_path / "stale.tmp").write_bytes(b"x")
    os.utime(tmp_path / "stale.tmp", (1, 1))
    (tmp_path / "writing.tmp").write_bytes(b"x")
    assert cache.prune() == 2
    assert sorted(os.listdir(tmp_path)) == ["middle.jpg", "new.jpg", "writing.tmp"]
