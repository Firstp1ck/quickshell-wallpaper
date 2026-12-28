"""Stills and animations together: every action, its results and what is visible afterwards."""

import json
import os
import random
import subprocess
import sys
import time

import pytest
from conftest import ROOT, monitor
from motion_fake import FakeMotion

from backend import cli, coordinator, hyprpaper, layers, motion
from backend.coordinator import apply_plan, apply_wallpapers, stop_animation
from backend.hyprpaper import Budget
from backend.media import MediaUnavailableError
from backend.motion import MotionBatch, MotionCapability, MotionStatus
from backend.raster import WallpaperValidationError
from backend.undo import ApplySession

DOWN = {"mode": "error"}


@pytest.fixture
def moving(monkeypatch):
    return FakeMotion(monkeypatch)


@pytest.fixture
def files(make_image, walls):
    paths = {name[0]: make_image(name) for name in ("a.png", "b.png")}
    for name in ("g.gif", "v.mp4", "w.webm"):
        (walls / name).write_bytes(b"checked by the fake")
        paths[name[0]] = str(walls / name)
    return paths


def statuses(outcome):
    return {result.monitor: result.status for result in outcome.results}


def shuffled(paths, fit_mode="cover", seed=0):
    return apply_plan(coordinator.shuffle_planner(paths, fit_mode, random.Random(seed)))


def picked(paths, target="all", fit_mode="cover"):
    return apply_plan(coordinator.random_planner(paths, target, fit_mode))


# Apply ----------------------------------------------------------------------


def test_animation_covers_the_still_and_leaves_it(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["a"]})
    outcome = apply_wallpapers({"DP-1": files["g"]}, "contain")
    assert outcome.ok and outcome.summary() == "Assigned g.gif to DP-1 (Contain)"
    assert outcome.after == {"DP-1": files["g"], "DP-2": files["a"]}
    assert outcome.animations == {"DP-1": files["g"]}
    assert fake.wallpaper_requests == [] and outcome.results[0].changed


def test_still_is_set_before_the_animation_ends(fake, moving, files):
    fake.set(active={"DP-1": files["a"]})
    moving.play("DP-1", files["g"])
    moving.on_change = lambda: order.append(fake.active["DP-1"])
    order = []
    outcome = apply_wallpapers({"DP-1": files["b"]}, "cover")
    assert outcome.ok and outcome.results[0].changed and order == [files["b"]]
    assert outcome.after == {"DP-1": files["b"]} and outcome.animations == {}


def test_failed_still_keeps_the_animation(fake, moving, files):
    fake.set(active={"DP-1": files["a"]})
    fake.behave(wallpaper={"mode": "error"})
    moving.play("DP-1", files["g"])
    outcome = apply_wallpapers({"DP-1": files["b"]}, "cover")
    assert statuses(outcome) == {"DP-1": "failed"} and not outcome.results[0].changed
    assert moving.calls == [] and outcome.after == {"DP-1": files["g"]}


def test_still_below_an_animation_that_does_not_end_is_not_assigned(fake, moving, files):
    fake.set(active={"DP-1": files["a"]})
    moving.play("DP-1", files["g"])
    moving.fail_stop = {"DP-1": "still there"}
    outcome = apply_wallpapers({"DP-1": files["b"]}, "cover")
    (result,) = outcome.results
    assert result.status == "failed" and result.observed_path == files["g"]
    assert "still there" in result.error and "Assigned" not in outcome.summary()


def test_plain_stills_do_not_touch_the_animation_process(fake, moving, files):
    moving.play("DP-2", files["g"])
    outcome = apply_wallpapers({"DP-1": files["a"]}, "tile")
    assert outcome.ok and moving.calls == []
    assert fake.calls.count(["hyprpaper", "listactive"]) == 2
    assert outcome.after == {"DP-1": files["a"], "DP-2": files["g"]}


def test_animation_works_without_hyprpaper(fake, moving, files):
    fake.behave(listactive=DOWN)
    outcome = apply_wallpapers({"DP-1": files["v"]}, "cover")
    assert outcome.ok and outcome.after == {"DP-1": files["v"]}
    assert "is it running" in apply_wallpapers({"DP-1": files["a"]}, "cover").error_text()
    assert moving.names == {"DP-1": "v.mp4"}


def test_partial_start(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["a"]})
    moving.fail_start = {"DP-2": "it crashed"}
    outcome = apply_wallpapers({"all": files["v"]}, "cover")
    assert statuses(outcome) == {"DP-1": "confirmed", "DP-2": "failed"} and not outcome.ok
    assert outcome.after == {"DP-1": files["v"], "DP-2": files["a"]}
    assert outcome.summary() == "Assigned v.mp4 to DP-1 (Cover); DP-2 failed: it crashed"


def test_animation_must_still_be_there_at_the_end(fake, moving, files):
    moving.on_change = moving.running.clear
    outcome = apply_wallpapers({"DP-1": files["v"]}, "cover")
    assert statuses(outcome) == {"DP-1": "failed"} and "ended" in outcome.error_text()


def test_unknown_and_invisible_animations_are_never_confirmed(fake, moving, files):
    def hide(visible):
        moving.play("DP-1", files["v"], visible=visible)

    for visible, status, reason in (
        (None, "unconfirmed", "compositor did not answer"),
        (False, "failed", "not shown on DP-1"),
    ):
        moving.on_change = lambda visible=visible: hide(visible)
        outcome = apply_wallpapers({"DP-1": files["v"]}, "cover")
        assert statuses(outcome) == {"DP-1": status}
        assert reason in outcome.error_text() and "ended" not in outcome.error_text()

    moving.on_change = lambda: setattr(moving, "status_error", "no answer")
    outcome = apply_wallpapers({"DP-1": files["v"]}, "cover")
    assert statuses(outcome) == {"DP-1": "unconfirmed"} and "no answer" in outcome.error_text()
    assert outcome.after is None and outcome.animations is None


def test_unsettled_monitor_is_unknown(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["a"]})
    moving.on_change = lambda: moving.unsettled.update({"DP-1": "a renderer does not end"})
    outcome = apply_wallpapers({"all": files["v"]}, "cover")
    assert statuses(outcome) == {"DP-1": "unconfirmed", "DP-2": "confirmed"}
    assert outcome.after == {"DP-2": files["v"]}
    assert outcome.animations == {"DP-1": None, "DP-2": files["v"]}
    assert "does not end" in outcome.results[0].error

    outcome = apply_wallpapers({"all": files["b"]}, "cover")
    assert statuses(outcome) == {"DP-1": "failed", "DP-2": "confirmed"}
    assert outcome.after == {"DP-2": files["b"]}

    moving.on_change = lambda: None
    outcome = stop_animation("all")
    assert moving.calls[-1] == ("stop", "DP-1")
    assert statuses(outcome) == {"DP-1": "failed"} and "does not end" in outcome.error_text()
    assert "DP-1" not in moving.running and outcome.animations == {"DP-1": None}

    moving.unsettled.clear()
    assert apply_wallpapers({"DP-1": files["a"]}, "cover").ok


def test_still_with_unknown_animations_tries_to_end_them(fake, moving, files):
    moving.status_error = "no answer"
    outcome = apply_wallpapers({"DP-1": files["a"]}, "cover")
    assert moving.calls == [("stop", "DP-1")] and fake.active == {"DP-1": files["a"]}
    assert statuses(outcome) == {"DP-1": "failed"} and "no answer" in outcome.error_text()
    assert outcome.after is None


def test_motion_errors_before_anything_is_sent(fake, moving, files):
    assert "tile" in apply_wallpapers({"DP-1": files["g"]}, "tile").error
    moving.capability = MotionCapability(error="no renderer")
    outcome = apply_wallpapers({"DP-1": files["g"], "DP-2": files["a"]}, "cover")
    assert outcome.error == "no renderer" and outcome.results == []
    assert fake.wallpaper_requests == [] and moving.calls == []


# Stop -----------------------------------------------------------------------


def test_stop_reveals_the_still(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["b"]})
    moving.play("DP-1", files["g"])
    outcome = stop_animation("all")
    assert outcome.ok and statuses(outcome) == {"DP-1": "confirmed"}
    assert outcome.summary() == "Stopped the animation on DP-1 (now shows a.png)"
    assert outcome.after == fake.active and fake.wallpaper_requests == []

    outcome = stop_animation("DP-1")
    assert outcome.ok and outcome.summary() == "No animation was playing on DP-1"
    assert moving.calls == [("stop", "DP-1")]


def test_stop_without_hyprpaper_and_failures(fake, moving, files):
    fake.behave(listactive=DOWN)
    moving.play("DP-1", files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    outcome = stop_animation("DP-1")
    assert statuses(outcome) == {"DP-1": "failed"} and outcome.error_text() == "DP-1: stuck"
    moving.fail_stop = {}
    outcome = stop_animation("DP-1")
    assert outcome.ok and "is unknown" in outcome.summary()
    assert "not connected" in stop_animation("DP-9").error


# Random and Shuffle ---------------------------------------------------------


def test_mixed_shuffle_with_one_failure(fake, moving, files):
    fake.set(monitors=[monitor("DP-1", focused=True), monitor("DP-2"), monitor("DP-3")])
    fake.set(active={"DP-1": files["b"], "DP-2": files["b"], "DP-3": files["b"]})
    moving.fail_start = {"DP-1": "crashed", "DP-2": "crashed", "DP-3": "crashed"}
    outcome = shuffled([files["a"], files["g"], files["v"]])
    assert sorted(statuses(outcome).values()) == ["confirmed", "failed", "failed"]
    moving.fail_start = {}
    outcome = shuffled([files["a"], files["g"], files["v"]])
    assert outcome.ok and sorted(outcome.after.values()) == sorted([files["a"], files["g"], files["v"]])
    assert [r.monitor for r in outcome.results] == ["DP-1", "DP-2", "DP-3"]
    assert outcome.chosen_path == outcome.after["DP-1"]


def test_random_avoids_the_visible_animation(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["a"]})
    moving.play("DP-1", files["g"])
    moving.play("DP-2", files["g"])
    assert picked([files["g"], files["a"]]).after == {"DP-1": files["a"], "DP-2": files["a"]}


@pytest.mark.parametrize("reason", ["tile", "renderer", "ffprobe", "hyprpaper"])
def test_kinds_that_cannot_be_shown_are_left_out(fake, moving, files, reason):
    pool, expected = [files["a"], files["v"]], files["a"]
    if reason == "renderer":
        moving.capability = MotionCapability(error="no renderer")
    elif reason == "ffprobe":
        moving.capability = MotionCapability("/usr/bin/gslapper-qsw", video_error="no ffprobe")
        pool = [files["v"], files["g"]]
        expected = files["g"]
    elif reason == "hyprpaper":
        fake.behave(listactive=DOWN)
        expected = files["v"]
    fit = "tile" if reason == "tile" else "cover"
    for _ in range(4):
        moving.running.clear()
        fake.set(active={})
        outcome = picked(pool, "DP-1", fit)
        assert outcome.ok and outcome.chosen_path == expected, outcome.error_text()


def test_random_says_why_no_kind_can_be_shown(fake, moving, files):
    assert "tile" in picked([files["g"]], fit_mode="tile").error
    moving.capability = MotionCapability(error="no renderer")
    assert picked([files["g"], files["v"]]).error == "no renderer"


def test_random_skips_unusable_animations(fake, moving, files):
    moving.invalid = {
        files["v"]: WallpaperValidationError("damaged"),
        files["w"]: MediaUnavailableError("took too long"),
    }
    for _ in range(4):
        moving.running.clear()
        assert picked([files["v"], files["w"], files["g"]]).chosen_path == files["g"]
    assert "No decodable" in picked([files["v"], files["w"]]).error


# Time limits and the session ------------------------------------------------


def test_limits_cover_every_step():
    for count in (1, 2, 6):
        whole = layers.motion_seconds(count, hyprpaper.CALL_TIMEOUT)
        changes = layers.change_seconds(count, hyprpaper.CALL_TIMEOUT)
        assert changes >= motion.start_seconds(count) + motion.stop_seconds()
        budget = Budget(started=0)
        layers.allow_motion(budget)
        budget.scale_to(count)
        assert budget.deadline == whole
        assert 0 < layers.lock_deadline(budget) < layers.check_deadline(budget) == whole - changes
        assert layers.motion_timeout_ms(count) >= whole * 1000
    plain = Budget(started=0)
    plain.scale_to(2)
    assert plain.deadline == hyprpaper.helper_deadline(2)


def test_motion_deadlines_leave_time_for_the_last_look(fake, moving, files, monkeypatch):
    seen = []
    start = moving.start
    monkeypatch.setattr(motion, "start_motion", lambda f, r, limit: seen.append(limit) or start(f, r, limit))
    begin = time.monotonic()
    assert apply_wallpapers({"all": files["g"]}, "cover").ok
    assert begin + motion.start_seconds(2) <= seen[0] < begin + layers.motion_seconds(2, 1.5) - 3


def test_a_caller_without_a_session_has_no_animations(fake, files, monkeypatch):
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    assert layers.observe_motion().running == {}
    monkeypatch.setattr(layers, "_is_any_supervised", lambda: True)
    assert not layers.observe_motion().known


# Helper and CLI -------------------------------------------------------------


def test_cli_media_choice_and_stop(fake, files, monkeypatch, walls):
    monkeypatch.setenv("QUICKSHELL_WALLPAPER_DIR", str(walls))

    def cli(*args):
        done = subprocess.run(
            [sys.executable, "-B", "-m", "backend.cli", *args],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
        )
        return done.returncode, done.stdout + done.stderr

    for _ in range(3):
        assert cli("random")[0] == 0
        assert set(fake.active.values()) <= {files["a"], files["b"]}
    status, output = cli("random", "--media", "gif", "--", "DP-1")
    assert status == 1 and "need a running Hyprland session" in output
    for name in ("v", "w"):
        os.unlink(files[name])
    assert "No videos found" in cli("random", "--media", "video")[1]
    assert cli("random", "--media", "audio")[0] == 2
    status, output = cli("stop-animation")
    assert status == 0 and "No animation was playing on DP-1" in output
    assert "not connected" in cli("stop-animation", "--", "-weird")[1]


def test_helper_reports_animations(fake, moving, files, monkeypatch):
    from protocol_schema import check_event

    from backend import helper as helper_module

    monkeypatch.setattr(helper_module, "motion_capability", lambda: moving.capability)
    helper = helper_module.Helper(None, None)
    events = []

    def emit(event):
        # As it goes over the wire.
        events.append(json.loads(json.dumps(event)))
        check_event(events[-1])

    helper._emit = emit

    def request(**fields):
        handler = helper._emit_state if fields["cmd"] == "refresh" else helper._queue_apply
        handler(fields)
        while not helper._apply_queue.empty():
            helper._apply_queue.get()()
        return events[-1]

    fake.set(active={"DP-1": files["a"], "DP-2": files["b"]})
    applied = request(cmd="apply", request_id=1, target="DP-1", path=files["v"], fit_mode="cover")
    assert applied["ok"] and applied["animations"] == {"DP-1": files["v"]}
    state = request(cmd="refresh")
    assert state["active"] == {"DP-1": files["v"], "DP-2": files["b"]} and state["error"] is None
    assert state["motion"] == {"available": True, "error": "", "video_error": ""}
    assert state["motion_timeout_ms"] == layers.motion_timeout_ms(2)
    moving.unsettled = {"DP-1": "does not end"}
    state = request(cmd="refresh")
    assert state["active"] == {"DP-2": files["b"]} and state["animations"] == {"DP-1": None}
    assert state["error"] == "Animations: DP-1: does not end"
    moving.unsettled = {}
    moving.status_error = "no answer"
    state = request(cmd="refresh")
    assert state["active"] is state["animations"] is None
    assert state["error"] == "Animations: no answer"
    moving.status_error = ""
    stopped = request(cmd="stop_animation", request_id=2, target="all")
    assert stopped["ok"] and stopped["active"] == fake.active and stopped["undo_depth"] == 2
    undone = request(cmd="undo", request_id=3)
    assert undone["ok"] and undone["animations"] == {"DP-1": files["v"]}
    assert undone["summary"] == "Restored v.mp4 to DP-1 (Cover)"
    assert "'target'" in request(cmd="stop_animation", request_id=4)["error"]


# A look that disagrees or failed ---------------------------------------------


@pytest.mark.parametrize("known", [True, False])
def test_shuffled_still_is_not_confirmed_under_a_stray_animation(fake, moving, files, known):
    def stray():
        still, moved = ("DP-1", "DP-2") if "DP-2" in moving.running else ("DP-2", "DP-1")
        if known:
            moving.play(still, moving.running[moved].path)
        else:
            moving.unsettled[still] = "a renderer drew here"
        strays.append(still)

    strays = []
    moving.on_change = stray
    outcome = shuffled([files["a"], files["g"]])
    by_name = {result.monitor: result for result in outcome.results}
    result = by_name[strays[0]]
    assert result.requested_path == files["a"] and fake.active == {strays[0]: files["a"]}
    assert result.status == ("failed" if known else "unconfirmed")
    assert "a.png to" not in outcome.summary() and not outcome.ok


def test_stop_after_a_failed_look_reports_what_it_ended(fake, moving, files):
    fake.set(active={"DP-1": files["a"], "DP-2": files["b"]})
    moving.play("DP-1", files["g"])
    moving.status_error = "no answer"
    moving.on_change = lambda: setattr(moving, "status_error", "")
    outcome = stop_animation("all")
    assert outcome.ok and outcome.results[0].changed
    assert outcome.summary() == (
        "Stopped the animation on DP-1 (now shows a.png); No animation is playing on DP-2 now"
    )


def test_stop_gets_its_whole_limit_before_the_lock(fake, moving, monkeypatch):
    waits = []
    lock = coordinator.apply_lock
    monkeypatch.setattr(coordinator, "apply_lock", lambda limit: waits.append(limit) or lock(limit))
    begin = time.monotonic()
    assert stop_animation("DP-1").ok
    assert waits[0] - begin >= layers.MOTION_LOCK_SECONDS


def test_unknown_layer_reports_why(fake, moving, files, monkeypatch):
    def look(deadline=None):
        return MotionStatus(dict(moving.running), "the layer list failed")

    monkeypatch.setattr(motion, "motion_status", look)
    moving.on_change = lambda: moving.play("DP-1", files["v"], visible=None)
    outcome = apply_wallpapers({"DP-1": files["v"]}, "cover")
    assert statuses(outcome) == {"DP-1": "unconfirmed"}
    assert "the layer list failed" in outcome.error_text()


# Time limits before the lock and with an animation process that hangs --------


@pytest.fixture
def lock_waits(monkeypatch):
    waits = []
    lock = coordinator.apply_lock

    def timed(limit):
        waits.append(limit - time.monotonic())
        return lock(limit)

    monkeypatch.setattr(coordinator, "apply_lock", timed)
    return waits


@pytest.mark.parametrize("action", ["random", "shuffle", "cli"])
@pytest.mark.parametrize("name", ["a", "g"])
def test_picks_wait_longer_for_the_lock_only_with_animations(
    fake, moving, files, walls, monkeypatch, lock_waits, action, name
):
    if action == "random":
        assert ApplySession().random("DP-1", [files[name]], "cover").ok
    elif action == "shuffle":
        assert ApplySession().shuffle([files[name]], "cover").ok
    else:
        monkeypatch.setenv("QUICKSHELL_WALLPAPER_DIR", str(walls))
        assert cli.main(["random", "--media", "gif" if name == "g" else "still", "DP-1"]) == 0
    plain = hyprpaper.helper_deadline(2) - hyprpaper.CALL_TIMEOUT
    if name == "g":
        assert lock_waits[0] > max(plain, layers.MOTION_LOCK_SECONDS)
    else:
        assert lock_waits[0] <= plain


def test_looks_at_animations_leave_time_for_hyprpaper(fake, moving, files, monkeypatch):
    budget = Budget()
    planner = coordinator.random_planner([files["a"]], "DP-1", "cover")
    assert apply_plan(planner, budget).ok
    calls = hyprpaper.CALL_TIMEOUT
    first, last = moving.deadlines
    assert first <= budget.deadline - 2 * calls and last <= budget.deadline - calls

    # With most of the time gone, a process that hangs gets only what is left before that.
    late = Budget(started=time.monotonic() - hyprpaper.MIN_DEADLINE + calls + 0.5)
    layers.observe_all(late)
    assert moving.deadlines[-1] == pytest.approx(late.deadline - calls)


# Disconnected monitors -------------------------------------------------------


@pytest.mark.parametrize("connected", [["DP-1"], []])
def test_stop_all_includes_what_is_left_on_disconnected_monitors(fake, moving, files, connected):
    fake.set(monitors=[monitor(name) for name in connected], active={"DP-1": files["a"]})
    moving.play("DP-8", files["g"])
    moving.unsettled = {"DP-9": "still being removed"}
    outcome = stop_animation("all")
    assert moving.calls == [("stop", "DP-8", "DP-9")] and moving.running == {}
    assert statuses(outcome) == {"DP-8": "confirmed", "DP-9": "failed"}
    assert "Stopped the animation on DP-8 (not connected)" in outcome.summary()
    assert "still being removed" in outcome.error_text()

    moving.unsettled = {}
    outcome = stop_animation("all")
    assert outcome.ok if connected else outcome.error == "No connected monitors were found"
    assert not stop_animation("DP-8").ok


def test_apply_to_all_leaves_disconnected_monitors_alone(fake, moving, files):
    moving.play("DP-9", files["g"])
    outcome = apply_wallpapers({"all": files["v"]}, "cover")
    assert set(statuses(outcome)) == {"DP-1", "DP-2"} and moving.names["DP-9"] == "g.gif"


@pytest.mark.parametrize("connected", [["DP-1"], []])
def test_stop_all_after_a_failed_look_includes_disconnected_monitors(
    fake, moving, files, connected
):
    fake.set(monitors=[monitor(name) for name in connected], active={"DP-1": files["a"]})
    moving.play("DP-8", files["g"])
    moving.status_error = "no answer"
    moving.on_change = lambda: setattr(moving, "status_error", "")
    outcome = stop_animation("all")
    assert moving.running == {} and outcome.ok, outcome.error_text()
    assert statuses(outcome) == dict.fromkeys([*connected, "DP-8"], "confirmed")
    assert "Stopped the animation on DP-8 (not connected)" in outcome.summary()


@pytest.mark.parametrize("connected", [["DP-1"], []])
@pytest.mark.parametrize("seen", [True, False])
def test_stop_all_never_hides_what_it_could_not_end(
    fake, moving, files, monkeypatch, connected, seen
):
    fake.set(monitors=[monitor(name) for name in connected], active={"DP-1": files["a"]})
    moving.play("DP-8", files["g"])
    moving.status_error = "no answer"

    def lost(monitors, deadline):
        if seen:
            moving.status_error = ""
        return MotionBatch({}, "the stop got no answer")

    monkeypatch.setattr(motion, "stop_motion", lost)
    outcome = stop_animation("all")
    assert not outcome.ok and "the stop got no answer" in outcome.error_text()
    assert "Stopped" not in outcome.summary()
    if seen:
        assert statuses(outcome)["DP-8"] == "failed"


def test_stop_all_without_monitors_and_animations_after_a_failed_look(fake, moving):
    fake.set(monitors=[])
    moving.status_error = "no answer"
    moving.on_change = lambda: setattr(moving, "status_error", "")
    assert stop_animation("all").error == "No connected monitors were found"
