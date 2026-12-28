"""The picker's session and the CLI with the real supervisor, a fake renderer and compositor."""

import shutil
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


def lose_status(monkeypatch, count):
    """Lose the next answers to status requests, as if the supervisor was too slow."""
    exchange = motion._exchange
    left = [None] * count

    def lossy(session, message, deadline):
        if message["op"] == "status" and left:
            left.pop()
            raise motion.MotionError("no answer")
        return exchange(session, message, deadline)

    monkeypatch.setattr(motion, "_exchange", lossy)
    return left


@pytest.mark.parametrize("action", ["stop", "stop all", "still", "animation"])
def test_a_change_can_be_undone_if_no_look_before_it_was_answered(
    desk, wallpapers, monkeypatch, action  # noqa: F811
):
    session = ApplySession()
    assert ApplySession().apply("DP-1", wallpapers["g"], "contain").ok
    left = lose_status(monkeypatch, 2)
    if action.startswith("stop"):
        outcome = session.stop_animation("all" if action == "stop all" else "DP-1")
        assert "Stopped the animation on DP-1 (now shows a.png)" in outcome.summary()
    else:
        outcome = session.apply("DP-1", wallpapers["b" if action == "still" else "h"], "cover")
    assert outcome.ok and not left and session.undo_depth == 1, outcome.error_text()
    outcome = session.undo()
    assert outcome.ok and outcome.after["DP-1"] == wallpapers["g"], outcome.error_text()
    assert motion.motion_status().running["DP-1"].fit_mode == "contain"


def test_stop_all_without_a_look_remembers_a_disconnected_monitor(
    desk, fake, wallpapers, monkeypatch  # noqa: F811
):
    session = ApplySession()
    assert ApplySession().apply("eDP-1", wallpapers["g"], "cover").ok
    monitors = fake.read()["monitors"]
    fake.set(monitors=[each for each in monitors if each["name"] == "DP-1"])
    lose_status(monkeypatch, 2)
    outcome = session.stop_animation("all")
    assert outcome.ok and session.undo_depth == 1, outcome.error_text()
    assert "Stopped the animation on eDP-1 (not connected)" in outcome.summary()
    fake.set(monitors=monitors)
    assert session.undo().ok and desk.names() == {"eDP-1": "g.gif"}


def release_during(operation, desk, monkeypatch, answered=True):  # noqa: F811
    """Let layers that outlived their process go once this is asked for. Can lose the reply."""
    converse = motion._converse

    def releasing(connection, message, deadline):
        if message["op"] != operation:
            return converse(connection, message, deadline)
        desk.compositor.released.set()
        reply = converse(connection, message, deadline)
        if not answered:
            raise motion.MotionError("no answer")
        return reply

    monkeypatch.setattr(motion, "_converse", releasing)


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("accepted", [False, True])
def test_a_candidate_that_was_never_accepted_does_not_return_on_undo(
    desk, wallpapers, monkeypatch, accepted, answered  # noqa: F811
):
    session = ApplySession()
    if accepted:
        assert ApplySession().apply("DP-1", wallpapers["g"], "contain").ok
    desk.compositor.released.clear()
    assert not desk.start(DP_1="everywhere.gif").ok
    assert desk.names() == {"DP-1": "g.gif" if accepted else "everywhere.gif"}
    assert "DP-1" in motion.motion_status().unsettled
    release_during("stop", desk, monkeypatch, answered)
    outcome = session.stop_animation("all")
    assert outcome.ok and desk.names() == {}, outcome.error_text()
    assert session.undo_depth == accepted
    if accepted:
        outcome = session.undo()
        assert outcome.ok and desk.names() == {"DP-1": "g.gif"}, outcome.error_text()


@pytest.mark.parametrize("answered", [True, False])
def test_an_animation_started_over_a_failed_candidate_does_not_bring_it_back(
    desk, wallpapers, monkeypatch, answered  # noqa: F811
):
    session = ApplySession()
    desk.compositor.released.clear()
    assert not desk.start(DP_1="everywhere.gif").ok
    release_during("start", desk, monkeypatch, answered)
    outcome = session.apply("DP-1", wallpapers["g"], "cover")
    assert outcome.ok and session.undo_depth == 1, outcome.error_text()
    outcome = session.undo()
    assert outcome.ok and outcome.after["DP-1"] == wallpapers["a"], outcome.error_text()
    assert desk.names() == {}


def test_an_animation_that_fails_is_no_change_to_undo(desk, wallpapers, walls):  # noqa: F811
    session = ApplySession()
    path = shutil.copy(wallpapers["g"], walls / "everywhere.gif")
    desk.compositor.released.clear()
    outcome = session.apply("DP-1", str(path), "cover")
    assert "also appeared on eDP-1" in outcome.error_text()
    # Its layer remains and is reported, but it was never accepted.
    assert desk.names() == {"DP-1": "everywhere.gif"} and session.undo_depth == 0


@pytest.mark.parametrize("answered", [True, False])
def test_a_stop_that_succeeds_only_when_repeated_can_be_undone(
    desk, wallpapers, monkeypatch, answered  # noqa: F811
):
    session = ApplySession()
    assert ApplySession().apply("DP-1", wallpapers["g"], "contain").ok
    desk.compositor.released.clear()
    assert not session.stop_animation("DP-1").ok and session.undo_depth == 0
    release_during("stop", desk, monkeypatch, answered)
    outcome = session.stop_animation("DP-1")
    assert outcome.ok and session.undo_depth == 1, outcome.error_text()
    outcome = session.undo()
    assert outcome.ok and desk.names() == {"DP-1": "g.gif"}, outcome.error_text()


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("foreign", [True, False])
def test_undo_of_a_still_over_a_failed_candidate_keeps_a_later_still(
    desk, fake, wallpapers, make_image, monkeypatch, foreign, answered  # noqa: F811
):
    session = ApplySession()
    external = make_image("external.png")
    desk.compositor.released.clear()
    assert not desk.start(DP_1="everywhere.gif").ok
    release_during("stop", desk, monkeypatch, answered)
    outcome = session.apply("DP-1", wallpapers["b"], "cover")
    assert outcome.ok and session.undo_depth == 1, outcome.error_text()
    if foreign:
        fake.set(active={**fake.active, "DP-1": external})
    outcome = session.undo()
    assert outcome.ok != foreign and session.undo_depth == 0, outcome.summary()
    assert fake.active["DP-1"] == (external if foreign else wallpapers["a"])
    assert desk.names() == {}
