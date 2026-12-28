"""Undo of animations and the stills below them."""

import os

import pytest
from conftest import monitor
from motion_fake import FakeMotion

from backend import coordinator
from backend.media import MediaUnavailableError
from backend.motion import MotionAssignment, MotionCapability
from backend.raster import RasterDecoder
from backend.undo import ApplySession, _join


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
    fake.set(monitors=[monitor("DP-1", focused=True)], active={"DP-1": paths["a"]})
    return paths


def apply(session, path, fit_mode="cover", target="DP-1"):
    outcome = session.apply(target, path, fit_mode)
    assert outcome.ok, outcome.error_text()
    return outcome


def undo(session, depth):
    outcome = session.undo()
    assert outcome.ok, outcome.error_text()
    assert session.undo_depth == depth
    return outcome


def test_animation_then_another_still_twice_back(fake, moving, session, files):
    apply(session, files["g"], "contain")
    apply(session, files["b"])
    outcome = undo(session, 1)
    assert outcome.after == {"DP-1": files["g"]} and moving.running["DP-1"].fit_mode == "contain"
    assert fake.active == {"DP-1": files["a"]}, "the still below is back as well"
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_animation_then_the_same_still_twice_back(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["a"], "cover")
    assert undo(session, 1).after == {"DP-1": files["g"]}
    assert undo(session, 0).after == {"DP-1": files["a"]} == fake.active


def test_animations_in_a_row_and_a_new_fit(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["g"], "contain")
    apply(session, files["v"])
    assert session.undo_depth == 3
    undo(session, 2)
    assert moving.names == {"DP-1": "g.gif"} and moving.running["DP-1"].fit_mode == "contain"
    undo(session, 1)
    assert moving.running["DP-1"].fit_mode == "cover"
    undo(session, 0)
    assert moving.running == {} and fake.wallpaper_requests == []


def test_stop_can_be_undone(moving, session, files):
    apply(session, files["g"])
    assert session.stop_animation("all").ok and session.undo_depth == 2
    assert undo(session, 1).summary("Restored") == "Restored g.gif to DP-1 (Cover)"
    assert session.stop_animation("DP-1").ok
    assert session.stop_animation("DP-1").ok and session.undo_depth == 2, "nothing was playing"


def test_external_still_below_an_animation_is_preserved(fake, moving, session, files):
    apply(session, files["g"])
    fake.set(active={"DP-1": files["c"]})
    assert undo(session, 0).after == {"DP-1": files["c"]}
    assert fake.wallpaper_requests == []


def test_external_still_between_two_undos_is_preserved(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    undo(session, 1)
    fake.set(active={"DP-1": files["c"]})
    assert undo(session, 0).after == {"DP-1": files["c"]}


def test_a_changed_monitor_is_left_alone(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    fake.set(active={"DP-1": files["c"]})
    outcome = session.undo()
    assert "changed since" in outcome.error_text() and session.undo_depth == 1
    assert fake.active == {"DP-1": files["c"]} and moving.running == {}

    outcome = session.undo()
    assert "already ended" in outcome.error_text() and session.undo_depth == 0


def test_another_animation_is_not_replaced_by_undo(fake, moving, session, files):
    apply(session, files["b"])
    moving.play("DP-1", files["g"])
    assert "changed since" in session.undo().error_text()
    assert moving.names == {"DP-1": "g.gif"} and fake.active == {"DP-1": files["b"]}


def test_transient_problems_keep_the_entry(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.invalid = {files["g"]: MediaUnavailableError("took too long")}
    assert "took too long" in session.undo().error_text() and session.undo_depth == 2
    moving.invalid = {}
    capability, moving.capability = moving.capability, MotionCapability(error="no renderer")
    assert "no renderer" in session.undo().error_text() and session.undo_depth == 2
    moving.capability = capability
    for setting, value in (("status_error", "no answer"), ("unsettled", {"DP-1": "no answer"})):
        before = getattr(moving, setting)
        setattr(moving, setting, value)
        assert "no answer" in session.undo().error_text() and session.undo_depth == 2
        setattr(moving, setting, before)
    assert fake.active == {"DP-1": files["b"]}
    undo(session, 1)


def test_missing_renderer_does_not_prevent_going_back_to_a_still(moving, session, files):
    apply(session, files["g"])
    moving.capability = MotionCapability(error="no renderer")
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_deleted_animation_is_dropped_and_the_older_still_stays_reachable(
    fake, moving, session, files
):
    apply(session, files["g"])
    apply(session, files["b"])
    os.unlink(files["g"])
    outcome = session.undo()
    assert outcome.results[0].status == "skipped" and session.undo_depth == 1
    assert fake.active == {"DP-1": files["b"]}
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_failed_start_keeps_both_layers_for_a_retry(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.fail_start = {"DP-1": "crashed"}
    outcome = session.undo()
    assert not outcome.ok and outcome.after == {"DP-1": files["b"]} == fake.active
    moving.fail_start = {}
    undo(session, 1)
    assert moving.names == {"DP-1": "g.gif"} and fake.active == {"DP-1": files["a"]}


def test_retry_restores_only_the_layer_that_is_missing(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    fake.behave(wallpaper={"mode": "error"})
    outcome = session.undo()
    assert outcome.results[0].status == "unconfirmed" and session.undo_depth == 2
    assert outcome.after == {"DP-1": files["g"]} and fake.active == {"DP-1": files["b"]}
    fake.behave()
    starts = len(moving.calls)
    undo(session, 1)
    assert fake.active == {"DP-1": files["a"]} and len(moving.calls) == starts


def test_retry_after_the_animation_did_not_end(fake, moving, session, files):
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    assert "stuck" in session.undo().error_text() and session.undo_depth == 1
    moving.fail_stop = {}
    undo(session, 0)


def test_only_the_failed_monitor_is_retried(fake, moving, session, files):
    fake.set(monitors=[monitor("DP-1"), monitor("DP-2")], active=dict.fromkeys(["DP-1", "DP-2"], files["a"]))
    apply(session, files["g"], target="all")
    apply(session, files["v"], target="all")
    moving.fail_start = {"DP-2": "crashed"}
    assert not session.undo().ok and session.undo_depth == 2
    assert moving.names == {"DP-1": "g.gif", "DP-2": "v.mp4"}
    moving.fail_start = {}
    assert [r.monitor for r in undo(session, 1).results] == ["DP-2"]
    undo(session, 0)
    assert moving.running == {}


def test_still_that_the_animation_kept_covering_can_be_taken_back(fake, moving, session, files):
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    assert not session.apply("DP-1", files["b"], "cover").ok
    assert session.undo_depth == 2
    undo(session, 1)
    assert fake.active == {"DP-1": files["a"]} and moving.names == {"DP-1": "g.gif"}


def test_first_still_under_an_animation(fake, moving, session, files):
    fake.set(active={})
    apply(session, files["g"])
    apply(session, files["b"])
    undo(session, 1)
    assert moving.names == {"DP-1": "g.gif"}
    assert undo(session, 0).after == {"DP-1": files["b"]}, "hyprpaper cannot clear a wallpaper"


# Another program, failed looks and layers that are only partly back -----------


def test_still_set_while_the_animation_restarts_is_preserved(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.on_change = lambda: fake.set(active={"DP-1": files["c"]})
    assert undo(session, 1).after == {"DP-1": files["g"]}
    assert fake.active == {"DP-1": files["c"]}
    moving.on_change = lambda: None
    assert undo(session, 0).after == {"DP-1": files["c"]}


def test_failed_look_before_the_still_keeps_it_for_a_retry(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.on_change = lambda: fake.behave(listactive={"mode": "error"})
    outcome = session.undo()
    assert outcome.results[0].status == "unconfirmed" and session.undo_depth == 2
    assert fake.active == {"DP-1": files["b"]} and moving.names == {"DP-1": "g.gif"}
    fake.behave()
    undo(session, 1)
    assert fake.active == {"DP-1": files["a"]}


def test_still_only_retry_notices_that_the_animation_ended(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    fake.behave(wallpaper={"mode": "error"})
    session.undo()
    fake.behave()
    status, looks = moving.status, []

    def disappearing(deadline=None):
        looks.append(deadline)
        if len(looks) == 2:
            moving.running.clear()
        return status(deadline)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("backend.motion.motion_status", disappearing)
        outcome = session.undo()
    assert outcome.results[0].status == "failed" and session.undo_depth == 2
    assert outcome.after == {"DP-1": files["a"]}
    undo(session, 1)
    assert moving.names == {"DP-1": "g.gif"} and fake.active == {"DP-1": files["a"]}


def test_undo_with_an_unknown_result_can_be_repeated(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.on_change = lambda: setattr(moving, "status_error", "no answer")
    assert not session.undo().ok and session.undo_depth == 2
    moving.on_change, moving.status_error = lambda: None, ""
    assert "restored already" in session.undo().error_text() and session.undo_depth == 1
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_stop_after_a_failed_look_can_be_undone(moving, session, files):
    moving.play("DP-1", files["g"], "contain")
    moving.status_error = "no answer"
    moving.on_change = lambda: setattr(moving, "status_error", "")
    assert session.stop_animation("DP-1").ok and session.undo_depth == 1
    undo(session, 0)
    assert moving.names == {"DP-1": "g.gif"} and moving.running["DP-1"].fit_mode == "contain"


def test_failed_fit_of_the_same_still_stays_for_a_retry(fake, moving, session, files):
    apply(session, files["a"], "cover")
    apply(session, files["g"])
    apply(session, files["a"], "tile")
    fake.behave(wallpaper={"mode": "error"})
    outcome = session.undo()
    assert outcome.results[0].status == "unconfirmed" and session.undo_depth == 2
    assert session._fit_mode_of("DP-1", files["a"]) == "tile"
    fake.behave()
    undo(session, 1)
    assert fake.wallpaper_requests[-1] == f"DP-1, {files['a']}, cover"
    assert session._fit_mode_of("DP-1", files["a"]) == "cover"


def test_dropped_animation_does_not_resurrect_a_still_of_the_past(fake, moving, session, files):
    apply(session, files["g"])
    fake.set(active={"DP-1": files["c"]})
    apply(session, files["b"])
    os.unlink(files["g"])
    assert session.undo().results[0].status == "skipped" and session.undo_depth == 1
    assert undo(session, 0).after == {"DP-1": files["c"]}


def test_dropped_animation_keeps_the_chain_of_own_stills(fake, moving, session, files):
    apply(session, files["b"])
    apply(session, files["g"])
    apply(session, files["c"])
    os.unlink(files["g"])
    assert not session.undo().ok and session.undo_depth == 2
    assert undo(session, 1).after == {"DP-1": files["b"]}
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_files_are_checked_once_per_undo(fake, moving, session, files, monkeypatch):
    names = ["DP-1", "DP-2", "DP-3"]
    fake.set(monitors=[monitor(name) for name in names], active=dict.fromkeys(names, files["a"]))
    apply(session, files["b"], target="all")
    decoded = []
    validate = RasterDecoder.validate
    monkeypatch.setattr(
        RasterDecoder, "validate", lambda *args: decoded.append(args[1]) or validate(*args)
    )
    undo(session, 0)
    assert decoded == [files["a"]]


def test_unusable_still_under_an_animation_that_did_not_end(fake, moving, session, files):
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    assert not session.apply("DP-1", files["b"], "cover").ok
    assert fake.active == {"DP-1": files["b"]} and moving.names == {"DP-1": "g.gif"}
    moving.fail_stop = {}
    os.unlink(files["a"])
    outcome = session.undo()
    assert outcome.results[0].status == "skipped" and session.undo_depth == 1
    assert "Cannot read" in outcome.error_text() and "changed since" not in outcome.error_text()
    outcome = undo(session, 0)
    assert moving.running == {} and outcome.after == {"DP-1": files["b"]}


def test_unusable_still_does_not_break_the_chain(fake, moving, session, files):
    apply(session, files["c"])
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    assert not session.apply("DP-1", files["b"], "cover").ok
    moving.fail_stop = {}
    os.unlink(files["c"])
    assert session.undo().results[0].status == "skipped" and session.undo_depth == 2
    assert undo(session, 1).after == {"DP-1": files["b"]}
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_unusable_still_after_an_unknown_restart(fake, moving, session, files):
    apply(session, files["g"])
    apply(session, files["b"])
    fake.behave(wallpaper={"mode": "error"})
    moving.on_change = lambda: setattr(moving, "status_error", "no answer")
    assert not session.undo().ok and session.undo_depth == 2
    fake.behave()
    moving.on_change, moving.status_error = lambda: None, ""
    os.unlink(files["a"])
    assert "Cannot read" in session.undo().error_text() and session.undo_depth == 1
    assert undo(session, 0).after == {"DP-1": files["b"]} and moving.running == {}


# Restored layers that are not seen, and outputs that were unsettled ----------


def restore_only_the_animation(fake, session, files):
    """Leave an entry that still has to put a.png back below g.gif, and one below it."""
    apply(session, files["g"])
    apply(session, files["b"])
    fake.behave(wallpaper={"mode": "error"})
    assert not session.undo().ok and session.undo_depth == 2
    fake.behave()


def show(moving, visible):
    moving.play("DP-1", moving.running["DP-1"].path, visible=visible)


def retry_with_last_look(moving, session, visible):
    first = len(moving.deadlines)
    moving.on_look = lambda number: show(moving, visible) if number == first + 2 else None
    outcome = session.undo()
    moving.on_look = lambda number: None
    assert outcome.results[0].status == "failed" and session.undo_depth == 2


def test_restored_animation_of_unknown_visibility_stays_for_a_retry(fake, moving, session, files):
    restore_only_the_animation(fake, session, files)
    retry_with_last_look(moving, session, None)
    assert fake.active == {"DP-1": files["a"]}
    # Still unknown: neither restored nor a reason to go on to the older entry.
    outcome = session.undo()
    assert outcome.results[0].status == "failed" and "unknown" in outcome.error_text()
    assert session.undo_depth == 2 and moving.names == {"DP-1": "g.gif"}
    show(moving, True)
    assert "restored already" in session.undo().error_text() and session.undo_depth == 1
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_restored_animation_that_is_invisible_is_started_again(fake, moving, session, files):
    restore_only_the_animation(fake, session, files)
    retry_with_last_look(moving, session, False)
    moving.fail_start = {"DP-1": "crashed"}
    assert not session.undo().ok and session.undo_depth == 2
    moving.fail_start = {}
    assert undo(session, 1).after == {"DP-1": files["g"]}
    assert undo(session, 0).after == {"DP-1": files["a"]} and moving.running == {}


@pytest.mark.parametrize("visible", [None, False])
def test_restart_that_is_not_seen_stays_for_a_retry(moving, session, files, visible):
    apply(session, files["g"])
    apply(session, files["b"])
    moving.on_change = lambda: show(moving, visible)
    assert not session.undo().ok and session.undo_depth == 2
    moving.on_change = lambda: None
    if visible is None:
        show(moving, True)
        assert "restored already" in session.undo().error_text() and session.undo_depth == 1
    else:
        undo(session, 1)
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_restart_does_not_cover_a_still_set_meanwhile(fake, moving, session, files):
    restore_only_the_animation(fake, session, files)
    retry_with_last_look(moving, session, False)
    fake.set(active={"DP-1": files["c"]})
    starts = len(moving.calls)
    outcome = session.undo()
    assert outcome.results[0].status == "skipped" and "changed since" in outcome.error_text()
    assert len(moving.calls) == starts and outcome.after == {"DP-1": files["c"]}


def test_unusable_still_waits_until_the_animation_is_seen(fake, moving, session, files):
    restore_only_the_animation(fake, session, files)
    os.unlink(files["a"])
    show(moving, None)
    assert session.undo().results[0].status == "failed" and session.undo_depth == 2
    show(moving, True)
    assert "Cannot read" in session.undo().error_text() and session.undo_depth == 1


def settle(moving):
    """Let the next change end what was left of an earlier animation as well."""
    judge = moving.judge

    def settled(*args):
        moving.unsettled = {}
        return judge(*args)

    moving.judge = settled


@pytest.mark.parametrize("action", ["stop", "stop all", "still", "animation"])
def test_change_of_an_unsettled_monitor_can_be_undone(fake, moving, session, files, action):
    moving.play("DP-1", files["g"], "contain")
    moving.unsettled = {"DP-1": "the previous animation is still being removed"}
    settle(moving)
    if action.startswith("stop"):
        outcome = session.stop_animation("all" if action == "stop all" else "DP-1")
        assert outcome.ok and outcome.summary().startswith("Stopped the animation on DP-1")
    else:
        apply(session, files["b" if action == "still" else "v"])
    assert session.undo_depth == 1
    assert undo(session, 0).after == {"DP-1": files["g"]}
    assert moving.running["DP-1"].fit_mode == "contain" and fake.active == {"DP-1": files["a"]}


def test_undo_after_an_unsettled_stop_keeps_a_still_set_meanwhile(fake, moving, session, files):
    moving.play("DP-1", files["g"])
    moving.unsettled = {"DP-1": "still being removed"}
    settle(moving)
    assert session.stop_animation("DP-1").ok
    fake.set(active={"DP-1": files["c"]})
    assert "changed since" in session.undo().error_text()
    assert moving.running == {} and fake.active == {"DP-1": files["c"]}


# What the picker wrote, if the last look shows something else or nothing ------


def test_still_set_right_after_the_animation_ended_is_kept(fake, moving, session, files):
    apply(session, files["g"])
    moving.on_change = lambda: fake.set(active={"DP-1": files["c"]})
    assert not session.apply("DP-1", files["b"], "cover").ok
    moving.on_change = lambda: None
    for depth in (1, 0):
        outcome = session.undo()
        assert outcome.results[0].status == "skipped" and session.undo_depth == depth
        assert fake.active == {"DP-1": files["c"]} and moving.running == {}


@pytest.mark.parametrize("foreign", [False, True])
def test_own_still_is_remembered_if_the_last_look_fails(fake, moving, session, files, foreign):
    apply(session, files["g"])
    moving.on_change = lambda: fake.behave(listactive={"mode": "error"})
    outcome = session.apply("DP-1", files["b"], "tile")
    assert outcome.results[0].status == "unconfirmed" and session.undo_depth == 2
    assert session._fit_mode_of("DP-1", files["b"]) == "tile"
    moving.on_change = lambda: None
    fake.behave()
    if foreign:
        fake.set(active={"DP-1": files["c"]})
        assert "changed since" in session.undo().error_text()
        assert fake.active == {"DP-1": files["c"]} and moving.running == {}
        return
    assert undo(session, 1).after == {"DP-1": files["g"]} and fake.active == {"DP-1": files["a"]}
    assert undo(session, 0).after == {"DP-1": files["a"]}


def test_new_fit_is_remembered_if_the_last_look_fails(fake, moving, session, files):
    apply(session, files["a"], "contain")
    apply(session, files["g"])
    moving.on_change = lambda: fake.behave(listactive={"mode": "error"})
    session.apply("DP-1", files["a"], "tile")
    moving.on_change = lambda: None
    fake.behave()
    undo(session, 1)
    assert fake.wallpaper_requests[-1] == f"DP-1, {files['a']}, contain"


def test_still_that_replaced_ours_below_a_lasting_animation_is_kept(fake, moving, session, files):
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    moving.on_change = lambda: fake.set(active={"DP-1": files["c"]})
    assert not session.apply("DP-1", files["b"], "cover").ok
    moving.fail_stop, moving.on_change = {}, lambda: None
    assert "changed since" in session.undo().error_text()
    assert fake.active == {"DP-1": files["c"]} and moving.names == {"DP-1": "g.gif"}


def test_still_that_was_never_seen_as_ours_is_kept(fake, moving, session, files, monkeypatch):
    apply(session, files["g"])
    send = coordinator.send_wallpaper

    def replaced(*args):
        error = send(*args)
        fake.set(active={"DP-1": files["c"]})
        return error

    with monkeypatch.context() as patch:
        patch.setattr(coordinator, "send_wallpaper", replaced)
        assert not session.apply("DP-1", files["b"], "cover").ok
    assert undo(session, 0).after == {"DP-1": files["c"]}, "only the GIF is ours to end"


def test_lost_still_can_be_restored(fake, moving, session, files):
    apply(session, files["g"])
    moving.on_change = lambda: fake.set(active={"DP-1": ""})
    session.apply("DP-1", files["b"], "cover")
    moving.on_change = lambda: None
    undo(session, 1)
    assert fake.active == {"DP-1": files["a"]} and moving.names == {"DP-1": "g.gif"}


@pytest.mark.parametrize("foreign", [False, True])
def test_undo_that_reveals_a_still_does_not_write_it_again(fake, moving, session, files, foreign):
    # Leaves an entry that ends the GIF and restores a.png below it.
    apply(session, files["g"])
    moving.fail_stop = {"DP-1": "stuck"}
    session.apply("DP-1", files["b"], "cover")
    moving.fail_stop = {}
    first = session._undo[0]["DP-1"]
    session._undo = [{"DP-1": _join(first, session._undo[1]["DP-1"])}]

    def disturb():
        if foreign:
            fake.set(active={"DP-1": files["c"]})
        else:
            fake.behave(listactive={"mode": "error"})

    moving.on_change = disturb
    assert not session.undo().ok and session.undo_depth == 0
    assert fake.active == {"DP-1": files["c" if foreign else "a"]} and moving.running == {}


# A still over what remained of an animation that was never accepted ----------


def apply_over_a_failed_animation(moving, session, path):
    """The next change also ends the failed animation, which no entry may name."""
    failed = MotionAssignment("/failed.gif", "gif", "cover", True, accepted=False)
    moving.running, moving.unsettled = {"DP-1": failed}, {"DP-1": "still being removed"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(moving, "judge", moving.judge)
        settle(moving)
        return session.apply("DP-1", path, "cover")


def undo_keeps_a_foreign_still(fake, session, files):
    fake.set(active={"DP-1": files["c"]})
    outcome = session.undo()
    assert "changed since" in outcome.error_text() and session.undo_depth == 0
    assert fake.active == {"DP-1": files["c"]}


@pytest.mark.parametrize("foreign", [False, True])
@pytest.mark.parametrize("mode", ["ok", "apply_then_error"])
def test_still_over_a_failed_animation(fake, moving, session, files, mode, foreign):
    fake.behave(wallpaper={"mode": mode})
    outcome = apply_over_a_failed_animation(moving, session, files["b"])
    assert outcome.ok == (mode == "ok") and session.undo_depth == 1 and moving.running == {}
    fake.behave()
    if foreign:
        undo_keeps_a_foreign_still(fake, session, files)
    else:
        assert undo(session, 0).after == {"DP-1": files["a"]}


@pytest.mark.parametrize("foreign", [False, True])
@pytest.mark.parametrize(
    "problem", [{"listactive": {"mode": "error"}}, {"wallpaper": {"mode": "noop"}}], ids=str
)
def test_failed_undo_over_a_failed_animation_is_retried(
    fake, moving, session, files, problem, foreign
):
    apply_over_a_failed_animation(moving, session, files["b"])
    fake.behave(**problem)
    assert not session.undo().ok and session.undo_depth == 1
    assert fake.active == {"DP-1": files["b"]}
    fake.behave()
    if foreign:
        undo_keeps_a_foreign_still(fake, session, files)
    else:
        assert undo(session, 0).after == {"DP-1": files["a"]}


def test_foreign_still_right_after_the_failed_animation_ended_is_kept(
    fake, moving, session, files
):
    moving.on_change = lambda: fake.set(active={"DP-1": files["c"]})
    assert not apply_over_a_failed_animation(moving, session, files["b"]).ok
    moving.on_change = lambda: None
    undo_keeps_a_foreign_still(fake, session, files)


def test_still_that_was_never_seen_over_a_failed_animation_is_not_ours(
    fake, moving, session, files
):
    fake.behave(wallpaper={"mode": "noop"})
    moving.on_look = lambda number: number > 1 and fake.set(active={"DP-1": files["c"]})
    assert not apply_over_a_failed_animation(moving, session, files["b"]).ok
    assert session.undo_depth == 0 and fake.active == {"DP-1": files["c"]}


def test_joined_changes_keep_the_guard(fake, moving, session, files):
    apply(session, files["b"])
    moving.play("DP-1", files["g"])
    assert session.stop_animation("DP-1").ok and session.undo_depth == 2
    os.unlink(files["g"])
    assert session.undo().results[0].status == "skipped" and session.undo_depth == 1
    undo_keeps_a_foreign_still(fake, session, files)
