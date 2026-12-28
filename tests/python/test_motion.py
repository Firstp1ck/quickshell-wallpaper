"""Checks before playback: the renderer build, files, fit modes, names and paths."""

import os
import shutil
import socket
import subprocess
import time

import pytest
from PIL import Image

from backend import motion
from backend.media import SQUARE_PIXELS, MediaInfo, MediaUnavailableError, MotionCheck
from backend.motion import (
    MotionError,
    motion_capability,
    motion_status,
    start_motion,
    stop_motion,
    validate_motion_file,
)
from backend.motion_protocol import MAX_URI_BYTES, Session, check_connector, query_reply
from backend.raster import WallpaperValidationError
from backend.scanner import file_url


@pytest.fixture(autouse=True)
def session_environment(monkeypatch):
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "abc")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-9")
    # The directory that pytest creates can be too long for a socket.
    directory = subprocess.check_output(["mktemp", "-d", "/tmp/qsw-XXXXXX"], text=True).strip()
    monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
    yield
    shutil.rmtree(directory)


@pytest.fixture
def make_gif(walls):
    def make(name="a.gif"):
        frames = [Image.new("RGB", (64, 36), color) for color in ("red", "blue")]
        frames[0].save(walls / name, save_all=True, append_images=frames[1:], duration=100)
        return str(walls / name)

    return make


def test_accepts_only_the_exact_renderer_marker(monkeypatch):
    found = motion_capability()
    assert found.available and os.path.isabs(found.renderer) and not found.error

    monkeypatch.setenv("FAKE_QSW_CAPABILITY", "qsw-exact-v10")
    refused = motion_capability()
    assert not refused.available
    assert "does not report qsw-exact-v1" in refused.error


def test_an_unmodified_gslapper_is_no_fallback(monkeypatch, tmp_path):
    (tmp_path / "gslapper").write_text("#!/bin/sh\necho qsw-exact-v1\n")
    (tmp_path / "gslapper").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    capability = motion_capability()
    assert not capability.available
    assert "gslapper-qsw" in capability.error


def test_a_missing_ffprobe_limits_videos_only(monkeypatch, tmp_path):
    fake = shutil.which("gslapper-qsw")
    (tmp_path / "gslapper-qsw").symlink_to(fake)
    (tmp_path / "python3").symlink_to(shutil.which("python3"))
    monkeypatch.setenv("PATH", str(tmp_path))
    capability = motion_capability()
    assert capability.available
    assert "ffprobe" in capability.video_error


def test_needs_a_hyprland_session(monkeypatch):
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE")
    assert "Hyprland" in motion_capability().error
    # Unknown, because an animation could play in a session that cannot be named.
    assert motion_status().running is None


def test_without_a_supervisor_nothing_plays_and_nothing_is_created():
    status = motion_status()
    assert status.known and status.running == {}
    assert os.listdir(os.environ["XDG_RUNTIME_DIR"]) == []


def test_validates_a_real_gif_through_a_symlink(make_gif, walls):
    path = make_gif("ä #1%.gif")
    (walls / "link.gif").symlink_to(path)
    file = validate_motion_file(str(walls / "link.gif"), "contain", 10)
    assert (file.path, file.kind, file.fit_mode) == (path, "gif", "contain")


@pytest.mark.parametrize(
    ("properties", "reason"),
    [
        ({"rotation": 90}, "rotated by 90°"),
        ({"mirrored": True}, "mirrored"),
        ({"sample_aspect": "4:3"}, "not square (4:3)"),
    ],
)
def test_rejects_what_the_renderer_shows_incorrectly(monkeypatch, make_gif, properties, reason):
    info = MediaInfo("ready", 64, 36, **{"sample_aspect": SQUARE_PIXELS, **properties})
    monkeypatch.setattr(motion, "validate_motion", lambda *_: MotionCheck("video", info, None))
    with pytest.raises(WallpaperValidationError) as caught:
        validate_motion_file(make_gif(), "cover", 10)
    assert reason in str(caught.value)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_rejects_a_file_with_sound_only(walls):
    path = walls / "sound.mp4"
    source = "sine=duration=0.2"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, path], check=True)
    with pytest.raises(WallpaperValidationError, match="no video stream"):
        validate_motion_file(str(path), "cover", 10)


def test_keeps_an_uncheckable_file_apart_from_a_bad_one(monkeypatch, walls, tmp_path):
    (walls / "a.mp4").write_bytes(b"x")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(MediaUnavailableError):
        validate_motion_file(str(walls / "a.mp4"), "cover", 10)


@pytest.mark.parametrize("fit_mode", ["tile", "stretch", "", None, []])
def test_rejects_other_fit_modes(make_gif, fit_mode):
    with pytest.raises(WallpaperValidationError, match="fit mode"):
        validate_motion_file(make_gif(), fit_mode, 10)


def test_rejects_paths_the_renderer_cannot_return(walls, make_gif):
    with pytest.raises(WallpaperValidationError, match="UTF-8"):
        validate_motion_file(os.fsdecode(os.fsencode(walls) + b"/\xff.gif"), "cover", 10)
    # Three bytes for each of these in the path, and nine in the URI.
    with pytest.raises(WallpaperValidationError, match="too long"):
        validate_motion_file(make_gif("€" * 60 + ".gif"), "cover", 10)


def test_longest_uri_still_fits_the_renderers_answer():
    # snprintf() into 512 bytes keeps 511 of them.
    assert len(query_reply("x" * MAX_URI_BYTES)) == 511
    assert file_url("/a b,#%\n.gif") == "file:///a%20b%2C%23%25%0A.gif"


@pytest.mark.parametrize("name", ["", "*", "DP-*", "all", "ALL", "-l", "DP 1", "DP-1\n", None])
def test_rejects_names_that_mean_something_else_to_the_renderer(name):
    with pytest.raises(MotionError):
        check_connector(name)


def test_each_session_has_its_own_directory(monkeypatch):
    first = Session.from_environment()
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-10")
    second = Session.from_environment()
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "abd")
    assert len({first.directory, second.directory, Session.from_environment().directory}) == 3


def test_refuses_runtime_directories_that_are_unsafe_or_too_long(monkeypatch, tmp_path):
    session = Session.from_environment()
    os.mkdir(session.directory, 0o755)
    os.chmod(session.directory, 0o755)
    with pytest.raises(MotionError, match="private"):
        session.try_lock()
    long = tmp_path / ("x" * 90)
    long.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(long))
    with pytest.raises(MotionError, match="too long"):
        Session.from_environment()


@pytest.fixture
def listen():
    """Accept connections on a control socket without ever answering."""
    with socket.socket(socket.AF_UNIX) as listener:

        def start(directory):
            listener.bind(os.path.join(directory, "control"))
            listener.listen()
            listener.setblocking(False)
            return listener

        yield start


@pytest.mark.parametrize("unsafe", ["readable", "symlink"])
def test_never_connects_in_an_unsafe_directory(listen, unsafe):
    directory = Session.from_environment().directory
    if unsafe == "symlink":
        target = f"{directory}-target"
        os.mkdir(target, 0o700)
        os.symlink(target, directory)
    else:
        os.mkdir(directory)
        os.chmod(directory, 0o750)
    listener = listen(directory)
    status = motion_status()
    assert status.running is None and "Not a private directory" in status.error
    assert stop_motion(["DP-1"], time.monotonic() + 5).results["DP-1"].status == "unknown"
    with pytest.raises(BlockingIOError):
        listener.accept()


def test_an_expired_stop_is_not_sent(listen):
    directory = Session.from_environment().directory
    os.mkdir(directory, 0o700)
    listener = listen(directory)
    batch = stop_motion(["DP-1"], time.monotonic() + 0.3)
    assert batch.results["DP-1"].status == "unknown" and "Not attempted" in batch.error
    received = []
    while True:
        try:
            connection, _ = listener.accept()
        except BlockingIOError:
            break
        with connection:
            received.append(connection.recv(4096))
    assert any(b'"status"' in data for data in received)
    assert not any(b'"stop"' in data for data in received)


def test_an_expired_start_launches_no_supervisor():
    batch = start_motion({}, "/renderer", time.monotonic() + 1)
    assert "Not attempted" in batch.error
    assert os.listdir(os.environ["XDG_RUNTIME_DIR"]) == []


def test_an_unusable_lock_means_unknown():
    session = Session.from_environment()
    os.mkdir(session.directory, 0o700)
    os.symlink("elsewhere", session.lock)
    status = motion_status()
    assert status.running is None and "Cannot check" in status.error


def test_a_lock_without_an_answer_means_unknown():
    session = Session.from_environment()
    lock = session.try_lock()
    started = time.monotonic()
    status = motion_status(started + 0.3)
    assert status.running is None and "does not answer" in status.error
    assert time.monotonic() - started < 1
    os.close(lock)
    assert motion_status().running == {}
