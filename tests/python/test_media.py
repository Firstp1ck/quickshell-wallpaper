"""GIFs and videos: discovery, probing, posters, cancellation and validation."""

import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest
from PIL import Image

from backend import media, raster
from backend.helper import GenerationGate, ScanJob, ScanWorker, ThumbnailPool, VideoPool
from backend.media import (
    CancelledJobError,
    MediaCache,
    MediaInfo,
    MediaUnavailableError,
    ToolTimeoutError,
    probe_video,
    render_video_poster,
    run_tool,
    validate_motion,
)
from backend.raster import ApplyDeadlineError, WallpaperError, WallpaperValidationError
from backend.scanner import scan_folder
from backend.thumbs import THUMB_SIZE, ThumbnailCache, render_gif_poster

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg and ffprobe"
)
RED_BLUE = "color=red:s=32x36:r=10:d=0.5[l];color=blue:s=32x36:r=10:d=0.5[r];[l][r]hstack"


def ffmpeg(*arguments):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, arguments)], check=True, timeout=30
    )


@pytest.fixture
def make_video(walls):
    """Encode half a second that is red on the left and blue on the right."""

    def make(name="a.mp4", *output, codec="mpeg4", source=RED_BLUE):
        path = walls / name
        ffmpeg("-filter_complex", source, "-c:v", codec, "-q:v", 2, *output, path)
        return str(path)

    return make


@pytest.fixture
def make_gif(walls):
    def make(name="a.gif", colors=("red", "blue"), size=(64, 36), **save):
        frames = [Image.new("RGB", size, color) for color in colors]
        frames[0].save(walls / name, save_all=True, append_images=frames[1:], duration=100, **save)
        return str(walls / name)

    return make


@pytest.fixture
def fake_tool(tmp_path, monkeypatch):
    """Replace a host tool by a Python script, or hide the tools completely."""
    directory = tmp_path / "tools"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))

    def install(name, script):
        (directory / name).write_text(f"#!{sys.executable}\n{script}\n")
        (directory / name).chmod(0o755)

    return install


def wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert condition()


def is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def scan(folder, **options):
    items = []
    summary = scan_folder(str(folder), True, items.extend, include_motion=True, **options)
    return {item.display_name: item for item in items}, summary


def colors(jpeg):
    """Name the colour near the left and the right edge."""
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    assert image.size == THUMB_SIZE
    names = {(True, False): "red", (False, True): "blue"}
    pixels = [image.getpixel((x, 135)) for x in (40, 440)]
    return [names.get((red > 180, blue > 180), "other") for red, _, blue in pixels]


class Session:
    """The scan worker and the thumbnail pool as the helper wires them."""

    def __init__(self, folder, cache=None):
        self.folder = str(folder)
        self.events = []
        self.gate = GenerationGate(self.events.append)
        self.pool = ThumbnailPool(cache or ThumbnailCache(), self.gate, workers=1)
        self.scans = ScanWorker(self.pool, self.gate)
        self.scans.start()
        self.generation = 0

    def scan(self):
        self.generation += 1
        self.events.clear()
        self.gate.switch_to(self.generation)
        self.pool.reset(self.generation)
        self.scans.submit(ScanJob(self.generation, self.folder, True, True))

    def close(self):
        self.gate.switch_to(None)
        self.scans.stop()
        self.pool.shutdown()

    def of(self, kind):
        return [event for event in list(self.events) if event["event"] == kind]

    def expect(self, kind, count=1):
        wait_for(lambda: len(self.of(kind)) >= count)
        return self.of(kind)


@pytest.fixture
def session(walls):
    running = Session(walls)
    yield running
    running.close()


# Discovery


def test_motion_is_only_listed_on_request(walls, make_image, make_gif):
    make_image("a.png")
    make_gif("b.GIF")
    for name in ("c.mp4", "d.WebM", "e.mkv", "f.mov", "g.avi"):
        (walls / name).write_bytes(b"x")
    stills = []
    scan_folder(str(walls), True, stills.extend)
    assert [item.display_name for item in stills] == ["a.png"]
    items, summary = scan(walls)
    assert {name: item.media_kind for name, item in items.items()} == {
        "a.png": "still", "b.GIF": "gif", "c.mp4": "video", "d.WebM": "video",
        "e.mkv": "video", "f.mov": "video",
    }
    assert summary.total == 6 and summary.corrupt == 0


def test_scan_starts_no_tool_and_no_decoder(walls, make_gif, monkeypatch):
    make_gif()
    (walls / "v.mp4").write_bytes(b"x")
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("started a process"))
    monkeypatch.setattr("PIL.Image.open", lambda *_a, **_k: pytest.fail("opened by Pillow"))
    items, _ = scan(walls)
    video, gif = items["v.mp4"], items["a.gif"]
    assert (video.metadata_state, video.width, video.orientation) == ("pending", 0, "unknown")
    assert not video.corrupt
    assert (gif.metadata_state, gif.width, gif.height) == ("ready", 64, 36)


def test_gif_headers(walls, make_gif):
    path = make_gif("wide.gif")
    data = bytearray(open(path, "rb").read())
    data[12] = 113  # (113 + 15) / 64
    (walls / "wide.gif").write_bytes(data)
    (walls / "bad.gif").write_bytes(b"GIF89a")
    items, summary = scan(walls)
    assert (items["wide.gif"].sample_aspect, items["wide.gif"].width) == ("2:1", 64)
    assert items["bad.gif"].corrupt and "damaged" in items["bad.gif"].media_error
    assert summary.corrupt == 1


def test_a_gif_named_like_a_still_stays_unreadable(walls, make_gif):
    os.rename(make_gif(), walls / "fake.png")
    items, _ = scan(walls)
    assert items["fake.png"].corrupt and items["fake.png"].metadata_state == "corrupt"


def test_media_cache_keeps_only_facts_and_stays_bounded():
    cache = MediaCache(limit=2)
    keys = [(str(n), 0, 0, 0, 0, 0) for n in range(3)]
    for state in ("pending", "unavailable"):
        cache.put(keys[0], MediaInfo(state))
        assert cache.get(keys[0]) is None
    for key in keys:
        cache.put(key, MediaInfo("ready", 1, 1))
    assert [cache.get(key) is None for key in keys] == [True, False, False]


# Probing


@needs_ffmpeg
@pytest.mark.parametrize(
    "name, codec", [("a.mp4", "mpeg4"), ("a.mov", "mjpeg"), ("a.mkv", "ffv1"), ("a.webm", "libvpx-vp9")]
)
def test_containers(make_video, name, codec):
    encoders = subprocess.run(["ffmpeg", "-v", "error", "-encoders"], capture_output=True, text=True)
    if f" {codec} " not in encoders.stdout:
        pytest.skip(f"ffmpeg has no {codec} encoder")
    path = make_video(name, codec=codec)
    info = probe_video(path)
    assert info.playable, info.error
    assert (info.width, info.height, info.rotation, info.sample_aspect) == (64, 36, 0, "1:1")
    assert 400 <= info.duration_ms <= 700
    assert colors(render_video_poster(path, info, THUMB_SIZE)) == ["red", "blue"]


@needs_ffmpeg
def test_rotation_and_mirroring_are_reported_and_shown(make_video, walls):
    source = make_video()
    # ffmpeg counts counter-clockwise, so this is a quarter turn clockwise.
    ffmpeg("-display_rotation", -90, "-i", source, "-c", "copy", walls / "turned.mp4")
    ffmpeg("-display_hflip", "-i", source, "-c", "copy", walls / "mirrored.mp4")
    ffmpeg("-display_vflip", "-i", source, "-c", "copy", walls / "flipped.mp4")
    turned = probe_video(str(walls / "turned.mp4"))
    assert (turned.rotation, turned.mirrored, turned.width, turned.height) == (90, False, 36, 64)
    jpeg = render_video_poster(str(walls / "turned.mp4"), turned, THUMB_SIZE)
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    top, bottom = image.getpixel((240, 20)), image.getpixel((240, 250))
    assert top[0] > 180 > top[2] and bottom[2] > 180 > bottom[0]
    mirrored = probe_video(str(walls / "mirrored.mp4"))
    assert mirrored.mirrored and probe_video(str(walls / "flipped.mp4")).mirrored
    jpeg = render_video_poster(str(walls / "mirrored.mp4"), mirrored, THUMB_SIZE)
    assert colors(jpeg) == ["blue", "red"]


@needs_ffmpeg
@pytest.mark.parametrize("ratio, size", [("2:1", (128, 36)), ("1:2", (32, 36)), ("10:1", (640, 36))])
def test_pixel_aspect_gives_the_displayed_size(make_video, ratio, size):
    path = make_video("a.mkv", "-aspect", f"{size[0]}:{size[1]}", codec="ffv1")
    info = probe_video(path)
    assert (info.width, info.height, info.sample_aspect) == (*size, ratio)
    assert Image.open(io.BytesIO(render_video_poster(path, info, THUMB_SIZE))).size == THUMB_SIZE


@needs_ffmpeg
def test_rotation_applies_after_the_pixel_aspect(make_video, walls):
    source = make_video("a.mov", "-aspect", "128:36")
    ffmpeg("-display_rotation", -90, "-i", source, "-c", "copy", walls / "turned.mov")
    info = probe_video(str(walls / "turned.mov"))
    assert (info.width, info.height, info.rotation, info.sample_aspect) == (36, 128, 90, "2:1")


@needs_ffmpeg
def test_cover_art_is_not_a_video(walls, make_image, make_video):
    sound = walls / "sound.mp4"
    ffmpeg("-f", "lavfi", "-i", "sine=d=0.3", "-c:a", "aac", sound)
    cover = make_image("cover.png")
    art = ("-c", "copy", "-disposition:v:0", "attached_pic")
    ffmpeg("-i", sound, "-i", cover, "-map", 0, "-map", 1, *art, walls / "art.mp4")
    for name in ("sound.mp4", "art.mp4"):
        info = probe_video(str(walls / name))
        assert (info.state, info.error) == ("corrupt", "The file has no video stream")

    # The picture comes first, so taking the first stream would show it.
    ffmpeg("-i", make_video(), "-i", cover, "-map", 1, "-map", 0, *art, walls / "both.mp4")
    info = probe_video(str(walls / "both.mp4"))
    assert info.playable, info.error
    jpeg = render_video_poster(str(walls / "both.mp4"), info, THUMB_SIZE)
    assert colors(jpeg) == ["red", "blue"]


@needs_ffmpeg
def test_damaged_and_disguised_files_are_corrupt(walls, make_video):
    good = open(make_video("a.mkv"), "rb").read()
    (walls / "empty.mp4").write_bytes(b"")
    (walls / "cut.mkv").write_bytes(good[:300])
    ffmpeg("-i", walls / "a.mkv", "-c", "copy", "-f", "avi", walls / "avi.mp4")
    # A playlist must not make ffprobe open the files it names.
    (walls / "list.mp4").write_text("#EXTM3U\n#EXTINF:1,\na.mkv\n#EXT-X-ENDLIST\n")
    (walls / "concat.mp4").write_text("ffconcat version 1.0\nfile a.mkv\n")
    for name in ("empty.mp4", "cut.mkv", "avi.mp4", "list.mp4", "concat.mp4"):
        info = probe_video(str(walls / name))
        assert info.state == "corrupt" and info.error.startswith("Cannot read the video"), name
        assert str(walls) not in info.error


@needs_ffmpeg
def test_too_many_pixels(make_video, monkeypatch):
    path = make_video()
    monkeypatch.setattr(media, "MAX_VIDEO_PIXELS", 64 * 36 - 1)
    info = probe_video(path)
    assert (info.state, info.width, info.height) == ("ready", 64, 36)
    assert "too large" in info.error and not info.playable
    with pytest.raises(WallpaperValidationError, match="too large"):
        validate_motion(path, 10)


@needs_ffmpeg
def test_unusual_paths(make_video, walls):
    source = make_video()
    for name in (b"-i %20 #1,\xff.mp4", "ü'\n:x\\.mp4".encode()):
        path = os.fsdecode(os.path.join(os.fsencode(walls), name))
        shutil.copy(source, path)
        info = probe_video(path)
        assert info.playable, info.error
        assert render_video_poster(path, info, THUMB_SIZE)


def test_missing_tool_and_unreadable_file_say_nothing_about_the_file(walls, fake_tool):
    (walls / "a.mp4").write_bytes(b"x")
    info = probe_video(str(walls / "a.mp4"))
    assert info.state == "unavailable" and "Install ffmpeg" in info.error
    with pytest.raises(MediaUnavailableError, match="ffprobe was not found"):
        validate_motion(str(walls / "a.mp4"), 5)
    assert "Cannot open" in probe_video(str(walls / "gone.mp4")).error


def test_unknown_codec_and_crash_are_unavailable(walls, fake_tool):
    (walls / "a.mp4").write_bytes(b"x")
    report = json.dumps({"streams": [{"index": 0, "width": 8, "height": 8}], "frames": []})
    message = "Unsupported codec with id 99 for input stream 0"
    fake_tool("ffprobe", f"import sys\nprint({report!r}); print({message!r}, file=sys.stderr)")
    assert probe_video(str(walls / "a.mp4")).state == "unavailable"
    fake_tool("ffprobe", "import os\nos.kill(os.getpid(), 9)")
    assert probe_video(str(walls / "a.mp4")).state == "unavailable"


# Bounds


def test_tool_limits():
    python = sys.executable
    started = time.monotonic()
    with pytest.raises(ToolTimeoutError):
        run_tool((python, "-c", "import time; time.sleep(60)"), 0.3, 100)
    # Closing both pipes must not end the supervision.
    close = "import os, time; os.close(1); os.close(2); time.sleep(60)"
    with pytest.raises(ToolTimeoutError):
        run_tool((python, "-c", close), 0.3, 100)
    with pytest.raises(WallpaperError, match="too much"):
        run_tool((python, "-c", "while True: print('x' * 1000)"), 20, 5000)
    noisy = "import sys; sys.stderr.write('x' * 500000 + 'end')"
    result = run_tool((python, "-c", noisy), 20, 100)
    assert result.returncode == 0 and result.stderr.endswith(b"end")
    assert len(result.stderr) == media.MAX_STDERR
    assert time.monotonic() - started < 15


def test_cancelling_reaps_the_tool(tmp_path):
    pid_file = tmp_path / "pid"
    script = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    cancelled = threading.Event()
    threading.Thread(
        target=lambda: (wait_for(lambda: pid_file.exists() and pid_file.read_text()), cancelled.set())
    ).start()
    with pytest.raises(CancelledJobError):
        run_tool((sys.executable, "-c", script), 30, 100, cancelled.is_set)
    # A zombie would still answer here.
    assert not is_running(int(pid_file.read_text()))


# Validation before playback


def test_gif_validation(walls, make_gif, monkeypatch):
    check = validate_motion(make_gif(), 10)
    assert (check.kind, check.animated, check.info.width) == ("gif", True, 64)
    assert validate_motion(make_gif("one.gif", colors=("red",)), 10).animated is False
    data = open(make_gif("cut.gif", size=(300, 300)), "rb").read()
    (walls / "cut.gif").write_bytes(data[:60])
    (walls / "bad.gif").write_bytes(b"no")
    huge = bytearray(data)
    huge[6:10] = b"\xff\xff\xff\xff"
    (walls / "huge.gif").write_bytes(huge)
    for name, message in (("cut.gif", "Cannot"), ("bad.gif", "damaged"), ("huge.gif", "too large")):
        with pytest.raises(WallpaperValidationError, match=message):
            validate_motion(str(walls / name), 10)
    monkeypatch.setattr(raster, "MAX_PIXELS", 10)
    with pytest.raises(WallpaperValidationError, match="too large"):
        raster.validate_gif(make_gif())


@needs_ffmpeg
def test_video_validation(walls, make_video, make_image):
    check = validate_motion(make_video(), 10)
    assert check.kind == "video" and check.animated is None and check.info.playable
    (walls / "bad.mp4").write_bytes(b"no")
    with pytest.raises(WallpaperValidationError, match="Cannot play bad.mp4") as caught:
        validate_motion(str(walls / "bad.mp4"), 10)
    assert not isinstance(caught.value, MediaUnavailableError)
    with pytest.raises(WallpaperValidationError, match="not a GIF"):
        validate_motion(make_image("a.png"), 10)


def test_validation_deadline(walls, fake_tool, make_gif):
    (walls / "a.mp4").write_bytes(b"x")
    fake_tool("ffprobe", "import time\ntime.sleep(60)")
    started = time.monotonic()
    for path, timeout in ((str(walls / "a.mp4"), 0.6), (make_gif(), 0.001), (make_gif(), 0)):
        with pytest.raises(ApplyDeadlineError):
            validate_motion(path, timeout)
    assert time.monotonic() - started < 5


# Posters and events


def test_gif_poster_is_the_first_frame(make_gif, make_image):
    path = make_gif(colors=("red", "blue"))
    red, _, blue = render_gif_poster(path).getpixel((240, 135))
    assert red > 200 > blue
    clear = make_image("clear.gif", mode="P", color=0, transparency=0)
    assert render_gif_poster(clear).getpixel((240, 135)) == (17, 17, 27)


def test_poster_keys_are_separate_from_still_keys():
    cache = ThumbnailCache()
    names = {cache.filename_for("/a", 1, 2, kind) for kind in ("still", "gif", "video")}
    assert len(names) == 3 and cache.filename_for("/a", 1, 2) in names


@needs_ffmpeg
def test_metadata_and_posters_follow_the_rows(session, walls, make_video, make_gif):
    make_video("v.mp4")
    make_gif("g.gif")
    (walls / "x.mp4").write_bytes(b"no")
    session.scan()
    assert len(session.expect("media_ready", 2)) == 2 and len(session.expect("thumb_ready", 2)) == 2
    order = [(e["event"], os.path.basename(e.get("path", ""))) for e in session.events]
    chunk = order.index(("scan_chunk", ""))
    assert chunk < order.index(("media_ready", "v.mp4")) < order.index(("thumb_ready", "v.mp4"))
    states = {os.path.basename(e["path"]): e["metadata_state"] for e in session.of("media_ready")}
    assert states == {"v.mp4": "ready", "x.mp4": "corrupt"}
    assert all(e["error"] is None for e in session.of("thumb_ready"))

    # The second scan knows everything already.
    session.scan()
    session.expect("scan_done")
    session.expect("thumb_ready", 2)
    (chunk,) = session.of("scan_chunk")
    assert {i["display_name"]: i["metadata_state"] for i in chunk["items"]} == {
        "g.gif": "ready", "v.mp4": "ready", "x.mp4": "corrupt",
    }
    assert not session.of("media_ready") and session.of("scan_done")[0]["corrupt"] == 1


@needs_ffmpeg
def test_new_helper_probes_again_but_keeps_the_poster(walls, make_video, monkeypatch):
    path = make_video()
    first = Session(walls)
    try:
        first.scan()
        (poster,) = first.expect("thumb_ready")
    finally:
        first.close()
    monkeypatch.setattr("backend.helper.render_video_poster", lambda *_a, **_k: pytest.fail("rendered"))
    second = Session(walls)
    try:
        second.scan()
        (metadata,) = second.expect("media_ready")
        assert metadata["path"] == path and metadata["width"] == 64
        assert [e["thumb_url"] for e in second.expect("thumb_ready")] == [poster["thumb_url"]]
    finally:
        second.close()
    assert len(second.of("thumb_ready")) == 1


@needs_ffmpeg
def test_changed_video_is_probed_again_and_evicted_poster_rendered(session, walls, make_video):
    path = make_video()
    session.scan()
    session.expect("thumb_ready")
    (name,) = os.listdir(session.pool._cache.directory)
    poster = os.path.join(session.pool._cache.directory, name)
    wait_for(lambda: path in session.pool._videos._rendered)
    os.unlink(poster)
    session.pool.prioritize(session.generation, [path])
    session.expect("thumb_ready", 2)
    assert os.path.exists(poster) and len(session.of("media_ready")) == 1

    make_video(source="color=red:s=48x48:r=10:d=0.5")
    session.scan()
    assert session.expect("media_ready")[0]["width"] == 48


def test_missing_ffmpeg_blocks_only_the_poster(session, walls, fake_tool):
    (walls / "a.mp4").write_bytes(b"x")
    report = json.dumps({"streams": [{"index": 0, "width": 8, "height": 8}], "frames": [{"width": 8}]})
    fake_tool("ffprobe", f"print({report!r})")
    session.scan()
    (metadata,) = session.expect("media_ready")
    assert metadata["metadata_state"] == "ready" and metadata["media_error"] == ""
    (thumb,) = session.expect("thumb_ready")
    assert thumb["thumb_url"] == "" and "ffmpeg was not found" in thumb["error"]


def test_rows_do_not_wait_and_a_new_scan_reaps_running_probes(session, walls, tmp_path, fake_tool):
    for index in range(120):
        (walls / f"{index:03}.mp4").write_bytes(b"x")
    pids = tmp_path / "pids"
    fake_tool(
        "ffprobe",
        f"import os, time\nopen({str(pids)!r}, 'a').write(f'{{os.getpid()}}\\n')\ntime.sleep(60)",
    )

    def started():
        return [int(pid) for pid in pids.read_text().split()] if pids.exists() else []

    session.scan()
    session.expect("scan_done")
    assert [len(e["items"]) for e in session.of("scan_chunk")] == [50, 50, 20]
    wait_for(lambda: len(started()) == 2)
    time.sleep(0.2)
    old = started()
    assert len(old) == 2 and not session.of("media_ready")

    session.scan()
    wait_for(lambda: len(started()) >= 4)
    assert not any(is_running(pid) for pid in old)
    before = time.monotonic()
    session.gate.switch_to(None)
    session.pool.reset(None)
    wait_for(lambda: not any(is_running(pid) for pid in started()), 3)
    assert time.monotonic() - before < 3


def test_stuck_gif_worker_is_cancelled(session, make_gif, monkeypatch):
    from backend import helper

    make_gif()
    workers = []

    def start_stuck(self):
        self._proc = subprocess.Popen(
            (sys.executable, "-c", "import time; time.sleep(60)"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
        )
        workers.append(self._proc)
        return self._proc

    monkeypatch.setattr(helper._ThumbWorkerProcess, "_ensure_started", start_stuck)
    monkeypatch.setattr(helper, "GIF_POSTER_TIMEOUT", 0.2)
    session.scan()
    (thumb,) = session.expect("thumb_ready")
    assert "too long" in thumb["error"] and workers[0].poll() is not None
    monkeypatch.setattr(helper, "GIF_POSTER_TIMEOUT", 60)
    session.scan()
    wait_for(lambda: len(workers) == 2)
    session.pool.reset(None)
    wait_for(lambda: workers[1].poll() is not None, 5)


def test_visible_videos_come_first(walls, monkeypatch):
    for index in range(5):
        (walls / f"{index}.mp4").write_bytes(b"x")
    started, release, order = threading.Event(), threading.Event(), []

    def probe(path, is_cancelled):
        order.append(os.path.basename(path))
        started.set()
        assert release.wait(5)
        return MediaInfo("unavailable", error="x")

    monkeypatch.setattr("backend.helper.probe_video", probe)
    gate = GenerationGate(lambda _event: None)
    pool = VideoPool(ThumbnailCache(), MediaCache(), gate, workers=1)
    pool.reset(1)
    scan_folder(str(walls), False, lambda items: pool.enqueue(1, items), include_motion=True)
    assert started.wait(5)
    pool.prioritize(1, [str(walls / name) for name in ("3.mp4", "unknown", "2.mp4")])
    pool.prioritize(0, [str(walls / "4.mp4")])
    release.set()
    wait_for(lambda: len(order) == 5)
    pool.shutdown()
    assert order == [f"{n}.mp4" for n in (0, 3, 2, 1, 4)]
