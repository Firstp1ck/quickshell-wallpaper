import os
import subprocess
import sys

import pytest
from conftest import ROOT


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "backend.cli", *args],
        cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
    )


def test_apply(fake, make_image):
    path = make_image("a.png")
    done = cli("apply", "DP-1", path, "contain")
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == "Assigned a.png to DP-1 (Contain)\n"
    assert fake.wallpaper_requests == [f"DP-1, {path}, contain"]
    assert cli("apply", "all", path).returncode == 0
    assert fake.active == {"DP-1": path, "DP-2": path}


@pytest.mark.parametrize(
    "monitor, name, mode, message",
    [
        ("DP-9", "a.png", "cover", "not connected"),
        ("", "a.png", "cover", "No target monitor"),
        ("all", "a.png", "stretch", "0.8.5"),
        ("DP-1", "a.png", "", "Unknown fit mode"),
        ("all", "missing.png", "cover", "Cannot read"),
        ("all", "truncated.jpg", "cover", "Cannot decode"),
    ],
)
def test_apply_errors(fake, make_image, walls, truncated_jpeg, monitor, name, mode, message):
    make_image("a.png")
    done = cli("apply", monitor, str(walls / name), mode)
    assert done.returncode == 1 and message in done.stderr and done.stdout == ""
    assert fake.wallpaper_requests == []


def test_unconfirmed_apply_fails(fake, make_image):
    fake.behave(wallpaper={"mode": "noop"})
    done = cli("apply", "all", make_image("a.png"))
    assert done.returncode == 1 and "did not change" in done.stderr


def test_random_uses_the_default_folder_and_avoids_the_current(fake, make_image, walls):
    pictures = os.path.join(os.environ["HOME"], "Pictures")
    os.symlink(walls, pictures)
    a, b = make_image("a.png"), make_image("b.png")
    fake.set(active={"DP-1": a, "DP-2": a})
    assert cli("random").returncode == 0
    assert fake.active == {"DP-1": b, "DP-2": b}
    assert cli("random", "DP-2").returncode == 0
    assert fake.active == {"DP-1": b, "DP-2": a}


def test_random_errors(fake, make_image, walls, monkeypatch):
    assert "Cannot open folder" in cli("random").stderr
    monkeypatch.setenv("QUICKSHELL_WALLPAPER_DIR", str(walls))
    done = cli("random")
    assert done.returncode == 1 and "No wallpapers found" in done.stderr
    make_image("a.png")
    done = cli("random", "DP-9")
    assert done.returncode == 1 and "not connected" in done.stderr
    fake.behave(listactive={"mode": "error"})
    done = cli("random")
    assert done.returncode == 1 and "is it running" in done.stderr
    assert fake.wallpaper_requests == []


def test_missing_arguments_are_a_usage_error():
    assert cli().returncode == 2 and cli("apply", "all").returncode == 2
