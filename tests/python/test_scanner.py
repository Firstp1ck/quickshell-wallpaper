import io
import os
import struct

import pytest
from PIL import Image

from backend import scanner
from backend.image_header import read_image_header
from backend.scanner import ScanError, check_folder, file_url, resolve_folder, scan_folder


def scan(folder, subfolders=True, **kwargs):
    chunks = []
    summary = scan_folder(str(folder), subfolders, chunks.append, **kwargs)
    return [item for chunk in chunks for item in chunk], summary, chunks


def test_extensions_order_and_subfolders(make_image, walls):
    for name in ("b.PNG", "A.jpg", "c.jpeg", "d.webp", "e.Bmp", "sub/z.png"):
        make_image(name)
    (walls / "notes.txt").write_text("x")
    (walls / "vector.svg").write_text("<svg/>")
    flat, _, _ = scan(walls, subfolders=False)
    assert [i.rel_path for i in flat] == ["A.jpg", "b.PNG", "c.jpeg", "d.webp", "e.Bmp"]
    deep, summary, _ = scan(walls)
    assert deep[-1].rel_path == "sub/z.png" and deep[-1].display_name == "z.png"
    assert summary.total == 6 and summary.corrupt == 0


def test_symlinked_folder_loop_and_file_duplicates(make_image, walls, tmp_path):
    outside = tmp_path / "outside"
    first = make_image("x.png", folder=outside)
    (walls / "linked").symlink_to(outside)
    (walls / "again").symlink_to(outside)
    (outside / "loop").symlink_to(walls)
    (walls / "alias.png").symlink_to(first)
    (walls / "dangling.png").symlink_to(walls / "missing.png")
    items, summary, _ = scan(walls)
    assert [(i.path, i.display_name) for i in items] == [(os.path.realpath(first), "alias.png")]
    assert summary.duplicates == 1


def test_corrupt_files_are_isolated_and_oversized_ones_keep_their_size(make_image, walls, huge_png):
    make_image("good.png")
    (walls / "bad.jpg").write_bytes(b"garbage")
    (walls / "empty.png").write_bytes(b"")
    huge_png(size=(20000, 20000))
    items, summary, _ = scan(walls)
    by_name = {i.display_name: i for i in items}
    assert not by_name["good.png"].corrupt
    assert (by_name["huge.png"].corrupt, by_name["huge.png"].width) == (False, 20000)
    for name in ("bad.jpg", "empty.png"):
        item = by_name[name]
        assert item.corrupt and item.orientation == "unknown" and item.width == 0
    assert summary.corrupt == 2


def test_oversized_images_are_listed_without_pillow(walls, huge_png, huge_webp, monkeypatch):
    huge_png(size=(20000, 20000))
    for kind in ("VP8X", "VP8L", "VP8 "):
        huge_webp(kind)
    monkeypatch.setattr("PIL.Image.open", lambda *_a, **_k: pytest.fail("opened by Pillow"))
    items, summary, _ = scan(walls)
    sizes = {i.display_name: (i.width, i.height) for i in items}
    assert sizes.pop("huge.png") == (20000, 20000)
    assert set(sizes.values()) == {(12000, 11000)} and len(sizes) == 3
    assert summary.corrupt == 0


@pytest.mark.parametrize(
    "name, mode, save",
    [
        ("a.png", "RGB", {}), ("a.bmp", "RGB", {}), ("a.jpg", "RGB", {}),
        ("a.jpg", "RGB", {"progressive": True, "exif": b"Exif\0\0" + bytes(60000)}),
        ("a.webp", "RGB", {}), ("a.webp", "RGB", {"lossless": True}),
        ("a.webp", "RGBA", {"quality": 50}), ("a.webp", "RGB", {"exif": b"Exif\0\0MM"}),
    ],
)
def test_header_reader_agrees_with_pillow(make_image, name, mode, save):
    path = make_image(name, size=(301, 47), mode=mode, color=128 if mode == "L" else "red", **save)
    with open(path, "rb") as stream:
        header = read_image_header(stream)
        assert stream.tell() == 0
    assert (header.width, header.height) == (301, 47)


def test_top_down_and_os2_bitmaps(walls):
    long = b"BM" + bytes(12) + struct.pack("<IIi", 40, 30, -20) + bytes(28)
    core = b"BM" + bytes(12) + struct.pack("<IHH", 12, 30, 20) + bytes(28)
    for data in (long, core):
        header = read_image_header(io.BytesIO(data))
        assert (header.width, header.height) == (30, 20)


def test_unusual_headers_are_left_to_pillow():
    for data in (b"", b"GIF89a" + bytes(20), b"\xff\xd8\xff\xe0\x00", b"\x89PNG\r\n\x1a\n" + bytes(25)):
        assert read_image_header(io.BytesIO(data)) is None


@pytest.mark.parametrize("orientation, expected", [(1, (60, 40)), (3, (60, 40)), (6, (40, 60)), (8, (40, 60))])
@pytest.mark.parametrize("extension", ["jpg", "png", "webp"])
def test_exif_rotation_swaps_reported_size(make_image, walls, orientation, expected, extension):
    exif = Image.Exif()
    exif[0x0112] = orientation
    make_image(f"photo.{extension}", size=(60, 40), exif=exif)
    (item,), _, _ = scan(walls)
    assert (item.width, item.height) == expected


@pytest.mark.parametrize(
    "size, orientation",
    [((210, 100), "ultrawide"), ((209, 100), "landscape"), ((50, 50), "landscape"), ((49, 50), "portrait")],
)
def test_orientation(make_image, walls, size, orientation):
    make_image("a.png", size=size)
    (item,), _, _ = scan(walls)
    assert item.orientation == orientation and item.aspect == round(size[0] / size[1], 4)


def test_png_scan_does_not_decode_pixels(make_image, walls, monkeypatch):
    make_image("a.png")
    monkeypatch.setattr("PIL.PngImagePlugin.PngImageFile.load", lambda self: pytest.fail("decoded"))
    (item,), _, _ = scan(walls)
    assert not item.corrupt


def test_chunks_and_cancellation(make_image, walls):
    source = make_image("000.png")
    for index in range(1, 120):
        os.link(source, walls / f"{index:03}.png")
    _, summary, chunks = scan(walls)
    assert [len(chunk) for chunk in chunks] == [50, 50, 20] and summary.total == 120

    received = []
    result = scan_folder(str(walls), True, received.append, is_cancelled=lambda: bool(received))
    assert result is None and [len(chunk) for chunk in received] == [50]


def test_unreadable_folders(make_image, walls):
    make_image("a.png")
    make_image("locked/b.png")
    os.chmod(walls / "locked", 0)
    try:
        items, summary, _ = scan(walls)
    finally:
        os.chmod(walls / "locked", 0o700)
    assert len(items) == 1 and summary.unreadable_dirs == 1
    for folder in (walls / "missing", walls / "a.png"):
        with pytest.raises(ScanError):
            check_folder(str(folder))
    with pytest.raises(ScanError):
        check_folder("a\0b")


def test_default_folder_chain(tmp_path):
    home = os.environ["HOME"]
    assert resolve_folder(None, {}) == f"{home}/Bilder/02_Bilder/WallPaper"
    for folder in ("Pictures", "Pictures/Wallpapers", "Bilder/02_Bilder/WallPaper"):
        os.makedirs(f"{home}/{folder}", exist_ok=True)
        assert resolve_folder(None, {}) == f"{home}/{folder}"
    prefs, env = tmp_path / "prefs", tmp_path / "env"
    prefs.mkdir()
    assert resolve_folder(str(prefs), {}) == str(prefs)
    assert resolve_folder(str(prefs), {scanner.FOLDER_ENV: str(env)}) == str(prefs)
    env.mkdir()
    assert resolve_folder(str(prefs), {scanner.FOLDER_ENV: str(env)}) == str(env)


def test_file_url_encodes_each_segment():
    assert file_url("/a b/ü#?%.png") == "file:///a%20b/%C3%BC%23%3F%25.png"
    assert file_url(os.fsdecode(b"/x\xff.png")) == "file:///x%FF.png"
