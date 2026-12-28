"""What each action saves, and showing it again in a later session."""

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import ROOT, monitor
from motion_fake import FakeMotion
from test_motion_session import wallpapers  # noqa: F401  (a fixture)
from test_motion_supervisor import desk  # noqa: F401  (a fixture)

from backend import cli, coordinator, restore, saved_wallpapers
from backend.hyprpaper import Assignment
from backend.motion import MotionCapability
from backend.saved_wallpapers import SavedWallpaper, state_path
from backend.undo import ApplySession


@pytest.fixture
def moving(monkeypatch):
    return FakeMotion(monkeypatch)


@pytest.fixture
def session():
    return ApplySession()


@pytest.fixture
def files(fake, make_image, walls):
    paths = {name[0]: make_image(name) for name in ("a.png", "b.png", "c.png")}
    for name in ("g.gif", "v.mp4"):
        (walls / name).write_bytes(b"checked by the fake")
        paths[name[0]] = str(walls / name)
    fake.set(active=dict.fromkeys(["DP-1", "DP-2"], paths["a"]))
    return paths


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(restore, "READY_SECONDS", 1.0)
    monkeypatch.setattr(restore, "MONITOR_SECONDS", 0.1)
    monkeypatch.setattr(restore, "POLL_SECONDS", 0.02)


def saved():
    """{monitor: (still, its fit, animation, its fit)} from the file, with base names."""
    with open(state_path()) as stream:
        outputs = json.load(stream)["outputs"]
    rows = {}
    for name, row in outputs.items():
        layers = [row["still"] or {}, row["animation"] or {}]
        rows[name] = tuple(
            value
            for layer in layers
            for value in (os.path.basename(layer.get("path", "")), layer.get("fit_mode", ""))
        )
    return rows


def content():
    with open(state_path(), "rb") as stream:
        return stream.read()


def ok(outcome):
    assert outcome.ok, outcome.error_text()
    return outcome


def relogin(fake, moving, connected=("DP-1", "DP-2")):
    """Lose everything that lives in the session."""
    moving.running.clear()
    fake.set(active={}, behavior={}, monitors=[monitor(name) for name in connected])


# Saving ---------------------------------------------------------------------


def test_each_action_saves_what_it_confirmed(moving, session, files):
    ok(session.apply("DP-1", files["b"], "contain"))
    assert saved() == {"DP-1": ("b.png", "contain", "", "")}
    ok(session.apply("DP-1", files["g"], "cover"))
    assert saved() == {"DP-1": ("b.png", "contain", "g.gif", "cover")}
    ok(session.shuffle([files["c"]], "tile"))
    assert saved() == dict.fromkeys(["DP-1", "DP-2"], ("c.png", "tile", "", ""))
    ok(session.random("DP-2", [files["v"]], "contain"))
    assert saved()["DP-2"] == ("c.png", "tile", "v.mp4", "contain")
    ok(session.stop_animation("DP-2"))
    assert saved()["DP-2"] == ("c.png", "tile", "", "")


def test_the_cli_saves_as_well(fake, files):
    done = subprocess.run(
        [sys.executable, "-B", "-m", "backend.cli", "apply", "DP-2", files["b"], "tile"],
        cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
    )
    assert done.returncode == 0, done.stderr
    assert saved() == {"DP-2": ("b.png", "tile", "", "")}


def test_undo_saves_both_layers_that_it_brings_back(moving, session, files):
    ok(session.apply("DP-1", files["b"], "contain"))
    ok(session.apply("DP-1", files["g"], "contain"))
    ok(session.apply("DP-1", files["c"], "cover"))
    ok(session.undo())
    assert saved() == {"DP-1": ("b.png", "contain", "g.gif", "contain")}
    ok(session.undo())
    assert saved() == {"DP-1": ("b.png", "contain", "", "")}


def test_undo_in_a_new_session_knows_the_saved_fit(fake, session, files):
    ok(ApplySession().apply("DP-1", files["b"], "contain"))
    ok(session.apply("DP-1", files["c"], "cover"))
    ok(session.undo())
    assert fake.wallpaper_requests[-1] == f"DP-1, {files['b']}, contain"
    assert saved() == {"DP-1": ("b.png", "contain", "", "")}


def test_undo_knows_a_newer_fit_from_another_process(fake, session, files):
    ok(session.apply("DP-1", files["b"], "cover"))
    ok(coordinator.apply_wallpapers({"DP-1": files["b"]}, "contain"))
    ok(session.apply("DP-1", files["c"], "cover"))
    ok(session.undo())
    assert fake.wallpaper_requests[-1] == f"DP-1, {files['b']}, contain"
    assert saved() == {"DP-1": ("b.png", "contain", "", "")}


@pytest.mark.parametrize("animated", [False, True])
def test_undo_knows_a_fit_that_could_not_be_saved(fake, moving, session, files, animated):
    ok(session.apply("DP-1", files["c"], "cover"))
    ok(session.apply("DP-1", files["b"], "cover"))
    if animated:
        ok(session.apply("DP-1", files["c"], "cover"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(saved_wallpapers, "write_json", Mock(side_effect=OSError(28, "No space left")))
        assert "Not saved" in ok(session.apply("DP-1", files["b"], "tile")).summary()
    if animated:
        # Saves the still below it too, but cannot know its fit.
        ok(session.apply("DP-1", files["g"], "cover"))
    ok(session.apply("DP-1", files["c"], "cover"))
    ok(session.undo())
    assert fake.wallpaper_requests[-1] == f"DP-1, {files['b']}, tile"


def test_an_undo_that_turns_out_to_be_complete_is_saved(moving, session, files):
    ok(session.apply("DP-1", files["g"], "cover"))
    ok(session.apply("DP-1", files["b"], "cover"))
    # The first look after the change gets no answer, so nothing is confirmed.
    moving.on_change = lambda: setattr(moving, "status_error", "no answer")
    assert not session.undo().ok and saved()["DP-1"][0] == "b.png"
    moving.on_change, moving.status_error = lambda: None, ""
    session.undo()
    assert saved() == {"DP-1": ("a.png", "cover", "g.gif", "cover")}


@pytest.mark.parametrize("problem", ["animation unknown", "visibility unknown", "ended", "still unknown"])
def test_a_complete_undo_is_only_saved_if_the_last_look_confirms_it(fake, moving, session, files, problem):
    ok(session.apply("DP-1", files["g"], "cover"))
    ok(session.apply("DP-1", files["b"], "cover"))
    moving.on_change = lambda: setattr(moving, "status_error", "no answer")
    assert not session.undo().ok
    before = content()
    moving.on_change, moving.status_error = lambda: None, ""
    last_look = len(moving.deadlines) + 2

    def look(number):
        if number != last_look:
            return
        if problem == "animation unknown":
            moving.status_error = "no answer"
        elif problem == "visibility unknown":
            moving.play("DP-1", files["g"], visible=None)
        elif problem == "ended":
            moving.running.clear()
        else:
            fake.behave(listactive={"mode": "error"})

    moving.on_look = look
    outcome = session.undo()
    assert outcome.results[0].error == "it was restored already" and len(moving.deadlines) == last_look
    assert content() == before


def test_failed_and_unconfirmed_changes_keep_what_was_saved(fake, moving, session, files):
    ok(session.apply("all", files["b"], "contain"))
    before = content()
    for mode in ("error", "noop", "apply_then_error"):
        fake.behave(wallpaper={"mode": mode})
        assert not session.apply("all", files["c"], "cover").ok
        assert content() == before
    fake.behave()
    moving.fail_start = {"DP-1": "crashed"}
    assert not session.apply("all", files["g"], "cover").ok
    # Only the monitor that shows it.
    assert saved()["DP-1"][2] == "" and saved()["DP-2"][2] == "g.gif"
    moving.fail_stop = {"DP-2": "stuck"}
    assert not session.stop_animation("all").ok and saved()["DP-2"][2] == "g.gif"


def test_disconnected_monitors_stay_saved(fake, moving, session, files):
    ok(session.apply("all", files["b"], "contain"))
    ok(session.apply("DP-2", files["g"], "cover"))
    before = saved()["DP-2"]
    moving.running.pop("DP-2")
    fake.set(monitors=[monitor("DP-1")])
    ok(session.apply("all", files["c"], "cover"))
    ok(session.stop_animation("all"))
    assert saved() == {"DP-1": ("c.png", "cover", "", ""), "DP-2": before}


def test_a_still_that_is_gone_is_forgotten(fake, moving, session, files):
    ok(session.apply("all", files["b"], "contain"))
    # hyprpaper restarts without a wallpaper.
    fake.set(active={})
    ok(session.apply("DP-1", files["g"], "cover"))
    assert saved() == {"DP-1": ("", "", "g.gif", "cover"), "DP-2": ("b.png", "contain", "", "")}
    ok(session.stop_animation("DP-1"))
    assert saved() == {"DP-2": ("b.png", "contain", "", "")}


@pytest.mark.parametrize("target", ["DP-2", "all"])
@pytest.mark.parametrize("recheck", ["ok", "error"])
def test_a_monitor_unplugged_during_the_stop_keeps_its_still(fake, moving, session, files, target, recheck):
    ok(session.apply("all", files["b"], "contain"))
    ok(session.apply("DP-2", files["g"], "cover"))

    def unplug():
        # An empty still with DP-2 connected again would be cleared, so only the error keeps it.
        names = ["DP-1"] if recheck == "ok" else ["DP-1", "DP-2"]
        behavior = {"monitors": {"mode": "error"}} if recheck == "error" else {}
        fake.set(monitors=[monitor(name) for name in names], active={"DP-1": files["b"]}, behavior=behavior)

    moving.on_change = unplug
    ok(session.stop_animation(target))
    assert saved() == dict.fromkeys(["DP-1", "DP-2"], ("b.png", "contain", "", ""))


def test_only_a_still_that_is_gone_costs_another_look_at_the_monitors(fake, moving, session, files):
    def looks():
        before = fake.calls.count(["-j", "monitors"])
        ok(session.stop_animation("DP-1"))
        return fake.calls.count(["-j", "monitors"]) - before

    ok(session.apply("DP-1", files["b"], "contain"))
    ordinary = looks()
    fake.set(active={})
    assert looks() == ordinary + 1 and saved() == {}
    assert looks() == ordinary


def test_a_still_that_hyprpaper_does_not_report_stays_saved(fake, moving, session, files):
    ok(session.apply("DP-1", files["b"], "contain"))
    ok(session.apply("DP-1", files["g"], "cover"))
    fake.behave(listactive={"mode": "error"})
    ok(session.stop_animation("DP-1"))
    assert saved() == {"DP-1": ("b.png", "contain", "", "")}


def test_stop_all_forgets_an_animation_that_could_not_be_restored(fake, moving, session, files):
    ok(session.apply("all", files["g"], "cover"))
    moving.running.pop("DP-2")
    ok(session.stop_animation("all"))
    assert [row[2] for row in saved().values()] == ["", ""]


def test_a_still_from_another_program_is_saved_when_the_stop_shows_it(fake, moving, session, files):
    ok(session.apply("DP-1", files["g"], "cover"))
    fake.set(active={"DP-1": files["c"]})
    ok(session.stop_animation("DP-1"))
    assert saved() == {"DP-1": ("c.png", "cover", "", "")}


def test_a_problem_with_the_file_does_not_fail_the_change(fake, session, files):
    os.makedirs(state_path())
    outcome = ok(session.apply("DP-1", files["b"], "cover"))
    assert "Not saved for the next login" in outcome.summary()
    assert fake.active["DP-1"] == files["b"]


DAMAGED = [
    b"{", b"[]", b'{"version": 2, "outputs": {}}', b'{"version": 1}', b"[" * 100_000,
    b'{"version": 1, "outputs": {"all": {}}}',
    b'{"version": 1, "outputs": {"DP-1": {"still": {"path": "a.png", "fit_mode": "cover"}}}}',
    b'{"version": 1, "outputs": {"DP-1": {"still": {"path": "/a.gif", "fit_mode": "cover"}}}}',
    b'{"version": 1, "outputs": {"DP-1": {"still": {"path": "/a.png", "fit_mode": "stretch"}}}}',
    b'{"version": 1, "outputs": {"DP-1": {"animation": {"path": "/a.gif", "fit_mode": "tile"}}}}',
    b" " * (saved_wallpapers.MAX_BYTES + 1),
]


@pytest.mark.parametrize("damaged", DAMAGED, ids=range(len(DAMAGED)))
def test_a_damaged_file_is_reported_and_kept_aside(fake, session, files, damaged):
    os.makedirs(os.path.dirname(state_path()))
    with open(state_path(), "wb") as stream:
        stream.write(damaged)
    outcome = restore.restore()
    assert not outcome.ok and "damaged" in outcome.error_text()
    assert content() == damaged and fake.wallpaper_requests == []
    ok(session.apply("DP-1", files["b"], "cover"))
    assert saved() == {"DP-1": ("b.png", "cover", "", "")}
    with open(state_path() + ".damaged", "rb") as stream:
        assert stream.read() == damaged


def test_the_number_of_saved_monitors_is_limited():
    row = SavedWallpaper(Assignment("/a.png", "cover"))
    for number in range(saved_wallpapers.MAX_OUTPUTS + 2):
        saved_wallpapers.save(saved_wallpapers.load(), {f"HEADLESS-{number}": row})
    names = list(saved_wallpapers.load())
    assert len(names) == saved_wallpapers.MAX_OUTPUTS and names[0] == "HEADLESS-2"


# Restoring ------------------------------------------------------------------


def test_restore_in_a_fresh_process_and_session(desk, fake, wallpapers):  # noqa: F811
    a, b, g, h = (wallpapers[name] for name in "abgh")

    def run(*args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "backend.cli", *args],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )

    for args in (("DP-1", b, "contain"), ("DP-1", g, "contain"), ("eDP-1", a, "tile"), ("eDP-1", h, "cover")):
        assert run("apply", *args).returncode == 0
    before = content()
    assert desk.stop().ok
    fake.set(active={})
    done = run("restore")
    assert (done.returncode, done.stderr) == (0, "")
    assert "Restored b.png to DP-1 (Contain)" in done.stdout and "h.gif to eDP-1" in done.stdout
    assert fake.active == {"DP-1": b, "eDP-1": a} and content() == before
    assert set(fake.wallpaper_requests[-2:]) == {f"DP-1, {b}, contain", f"eDP-1, {a}, tile"}
    assert desk.names() == {"DP-1": "g.gif", "eDP-1": "h.gif"}
    fits = {entry["args"][11]: entry["args"][8] for entry in desk.launches[-2:]}
    assert fits == {"DP-1": "no-audio loop panscan=1.0", "eDP-1": "no-audio loop fill"}


@pytest.fixture
def mixed(fake, moving, files):
    """DP-1 shows b.png with g.gif above it, and DP-2 shows c.png."""
    session = ApplySession()
    ok(session.apply("DP-1", files["b"], "contain"))
    ok(session.apply("DP-1", files["g"], "contain"))
    ok(session.apply("DP-2", files["c"], "tile"))
    relogin(fake, moving)
    return session


def check_restored(fake, moving, files):
    assert fake.active == {"DP-1": files["b"], "DP-2": files["c"]}
    assert moving.names == {"DP-1": "g.gif"} and moving.running["DP-1"].fit_mode == "contain"


@pytest.mark.parametrize("problem", ["renderer", "start", "animation file", "still file", "hyprpaper"])
def test_a_failed_restore_shows_the_rest_and_can_be_repeated(fake, moving, files, mixed, problem):
    before = content()
    stills = {"DP-1": files["b"], "DP-2": files["c"]}
    lost = {"animation file": files["g"], "still file": files["b"]}.get(problem)
    capability = moving.capability
    if problem == "renderer":
        moving.capability = MotionCapability(error="no renderer")
    elif problem == "start":
        moving.fail_start = {"DP-1": "crashed"}
    elif problem == "hyprpaper":
        fake.behave(listactive={"mode": "error"})
        stills = {}
    else:
        os.rename(lost, lost + ".away")
        if problem == "still file":
            del stills["DP-1"]
    outcome = restore.restore()
    assert not outcome.ok and outcome.error_text()
    assert fake.active == stills and content() == before
    assert moving.names == ({"DP-1": "g.gif"} if problem in ("still file", "hyprpaper") else {})

    moving.capability, moving.fail_start = capability, {}
    fake.behave()
    if lost:
        os.rename(lost + ".away", lost)
    ok(restore.restore())
    check_restored(fake, moving, files)
    assert content() == before


def test_restore_only_touches_saved_and_connected_monitors(fake, moving, files, mixed):
    # eDP-1 contains the name of a saved monitor.
    relogin(fake, moving, connected=("DP-1", "eDP-1"))
    before = content()
    ok(restore.restore())
    assert fake.active == {"DP-1": files["b"]} and moving.names == {"DP-1": "g.gif"}
    assert content() == before


def patch_sleep(monkeypatch, sleep):
    # Only for this module, because others share time.sleep, such as subprocess.
    monkeypatch.setattr(restore, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleep))


def test_restore_waits_for_hyprpaper_and_late_monitors(fake, moving, files, mixed, monkeypatch):
    monkeypatch.setattr(restore, "MONITOR_SECONDS", 0.8)
    fake.set(monitors=[monitor("DP-1")], behavior={"listactive": {"mode": "error"}})
    waits = []

    def sleep(_seconds):
        waits.append(None)
        if len(waits) == 2:
            fake.behave()
        if len(waits) == 4:
            fake.set(monitors=[monitor("DP-1"), monitor("DP-2")])

    patch_sleep(monkeypatch, sleep)
    ok(restore.restore())
    check_restored(fake, moving, files)


def test_restore_repeats_a_still_that_hyprpaper_refused(fake, moving, files, mixed, monkeypatch):
    fake.behave(**{"wallpaper:DP-2": {"mode": "error", "message": "Invalid monitor"}})
    patch_sleep(monkeypatch, lambda _seconds: fake.behave())
    sent = len(fake.wallpaper_requests)
    ok(restore.restore())
    check_restored(fake, moving, files)
    # The one that worked is not sent again.
    assert [request[:4] for request in fake.wallpaper_requests[sent:]] == ["DP-1", "DP-2", "DP-2"]


def test_a_second_restore_keeps_the_animation_running(fake, moving, files, mixed):
    ok(restore.restore())
    changes = len(moving.calls)
    ok(restore.restore())
    check_restored(fake, moving, files)
    assert len(moving.calls) == changes


def test_restore_follows_a_choice_made_between_its_steps(fake, moving, files, mixed, monkeypatch):
    apply_plan, steps = coordinator.apply_plan, []

    def interrupted(planner, budget, **options):
        steps.append(None)
        if len(steps) == 2:
            monkeypatch.setattr(coordinator, "apply_plan", apply_plan)
            ok(ApplySession().apply("DP-1", files["a"], "cover"))
        return apply_plan(planner, budget, **options)

    monkeypatch.setattr(coordinator, "apply_plan", interrupted)
    ok(restore.restore())
    assert fake.active["DP-1"] == files["a"] and moving.running == {}
    assert saved()["DP-1"] == ("a.png", "cover", "", "")


def test_restore_leaves_undo_alone(fake, moving, files, mixed):
    depth = mixed.undo_depth
    ok(restore.restore())
    assert mixed.undo_depth == depth
    ok(mixed.undo())
    assert fake.active["DP-2"] == files["a"]


def test_nothing_to_restore_is_no_failure(fake, moving, files, capsys):
    assert cli.main(["restore"]) == 0
    assert "No wallpaper was saved yet" in capsys.readouterr().out
    ok(ApplySession().apply("DP-2", files["b"], "cover"))
    relogin(fake, moving, connected=("DP-1",))
    assert cli.main(["restore"]) == 0
    assert "No wallpaper is saved for the connected monitors" in capsys.readouterr().out
    assert fake.active == {}


def test_a_failed_restore_fails_the_command(fake, moving, files, mixed, capsys):
    os.unlink(files["g"])
    assert cli.main(["restore"]) == 1
    errors = capsys.readouterr().err
    assert "Restored b.png to DP-1 (Contain)" in errors and "Cannot read" in errors
