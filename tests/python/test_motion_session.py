"""The picker's session and the CLI with the real supervisor, a fake renderer and compositor."""

import subprocess
import sys

import pytest
from conftest import ROOT, monitor
from PIL import Image
from test_motion_supervisor import desk  # noqa: F401  (a fixture)

from backend import motion
from backend.motion import MotionStatus
from backend.undo import ApplySession


@pytest.fixture
def wallpapers(desk, fake, make_image, walls):  # noqa: F811
    paths = {name[0]: make_image(name) for name in ("a.png", "b.png")}
    for name in ("g.gif", "h.gif"):
        frames = [Image.new("P", (64, 36), color) for color in (1, 2)]
        frames[0].save(walls / name, save_all=True, append_images=frames[1:], duration=100)
        paths[name[0]] = str(walls / name)
    names = desk.compositor.monitors
    fake.set(
        monitors=[monitor(name, focused=name == "DP-1") for name in names],
        active=dict.fromkeys(names, paths["a"]),
    )
    return paths


def test_two_monitors_through_apply_stop_and_undo(desk, fake, wallpapers):  # noqa: F811
    a, b, g, h = (wallpapers[name] for name in "abgh")
    session = ApplySession()
    outcome = session.apply("all", g, "contain")
    assert outcome.ok and outcome.after == {"DP-1": g, "eDP-1": g}, outcome.error_text()
    assert session.apply("eDP-1", h, "cover").ok
    outcome = session.apply("DP-1", b, "cover")
    assert outcome.ok and outcome.after == {"DP-1": b, "eDP-1": h}, outcome.error_text()
    assert desk.names() == {"eDP-1": "h.gif"} and fake.active == {"DP-1": b, "eDP-1": a}
    outcome = session.stop_animation("all")
    assert outcome.ok and outcome.after == {"DP-1": b, "eDP-1": a} and desk.names() == {}

    expected = ({"DP-1": b, "eDP-1": h}, {"DP-1": g, "eDP-1": h}, {"DP-1": g, "eDP-1": g})
    for shown in (*expected, {"DP-1": a, "eDP-1": a}):
        outcome = session.undo()
        assert outcome.ok and outcome.after == shown, outcome.error_text()
    assert session.undo_depth == 0 and desk.names() == {}


def test_cli_commands_share_one_supervisor(desk, wallpapers, walls, monkeypatch):  # noqa: F811
    monkeypatch.setenv("QUICKSHELL_WALLPAPER_DIR", str(walls))

    def cli(*args):
        done = subprocess.run(
            [sys.executable, "-B", "-m", "backend.cli", *args],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    assert cli("apply", "DP-1", wallpapers["g"]) == "Assigned g.gif to DP-1 (Cover)\n"
    # Random avoids only what its target shows, so the other GIF is certain from the second time on.
    cli("random", "--media", "gif", "DP-1")
    assert desk.names() == {"DP-1": "h.gif"}
    cli("random", "--media", "gif", "eDP-1")
    assert desk.names().keys() == {"DP-1", "eDP-1"}
    # A plain random picks stills only, and they end the animation above them.
    assert ".png to DP-1" in cli("random", "DP-1")
    assert desk.names().keys() == {"eDP-1"}
    assert cli("stop-animation") == "Stopped the animation on eDP-1 (now shows a.png)\n"
    assert desk.names() == {}


@pytest.mark.parametrize("connected", [["DP-1"], []])
def test_stop_all_finds_disconnected_monitors_after_a_failed_look(
    desk, fake, wallpapers, monkeypatch, connected  # noqa: F811
):
    session = ApplySession()
    assert session.apply("eDP-1", wallpapers["g"], "cover").ok
    fake.set(monitors=[monitor(name) for name in connected])
    answers = [MotionStatus(None, "no answer")]
    look = motion.motion_status
    monkeypatch.setattr(
        motion, "motion_status", lambda limit: answers.pop() if answers else look(limit)
    )
    outcome = session.stop_animation("all")
    assert outcome.ok and desk.names() == {}, outcome.error_text()
    assert "Stopped the animation on eDP-1 (not connected)" in outcome.summary()
