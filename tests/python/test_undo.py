"""Session Undo rules, exercised through the fake hyprctl."""

import os

import pytest
from conftest import monitor

from backend.helper import ApplySession


@pytest.fixture
def session():
    return ApplySession()


@pytest.fixture
def images(make_image):
    return [make_image(f"{name}.png") for name in ("a", "b", "c")]


def test_undo_restores_paths_and_session_fit_modes(fake, session, images):
    a, b, c = images
    fake.set(active={"DP-1": a, "DP-2": a})
    session.apply("DP-1", b, "contain")
    session.apply("all", c, "tile")
    assert session.undo_depth == 2
    assert session.undo().ok
    assert fake.active == {"DP-1": b, "DP-2": a}
    assert fake.wallpaper_requests[-2:] == [f"DP-1, {b}, contain", f"DP-2, {a}, cover"]
    assert session.undo().ok
    assert fake.active == {"DP-1": a, "DP-2": a} and session.undo_depth == 0
    outcome = session.undo()
    assert outcome.error == "Nothing to undo" and outcome.after == fake.active


def test_external_change_does_not_inherit_a_remembered_fit_mode(fake, session, images):
    a, b, c = images
    session.apply("DP-1", a, "tile")
    fake.set(active={"DP-1": b})
    session.apply("DP-1", c, "cover")
    session.undo()
    assert fake.wallpaper_requests[-1] == f"DP-1, {b}, cover"


def test_nothing_is_recorded_without_an_observed_change(fake, session, images):
    a, b, _ = images
    session.apply("DP-1", a, "cover")
    assert session.undo_depth == 0, "there was no earlier wallpaper"
    session.apply("DP-1", a, "contain")
    fake.behave(wallpaper={"mode": "error"})
    session.apply("DP-1", b, "cover")
    assert session.undo_depth == 0


def test_partial_and_unacknowledged_changes_are_recorded(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-1": a, "DP-2": a})
    fake.behave(
        **{"wallpaper:DP-1": {"mode": "apply_then_error"}, "wallpaper:DP-2": {"mode": "error"}}
    )
    assert not session.apply("all", b, "cover").ok
    assert session.undo_depth == 1
    fake.behave()
    outcome = session.undo()
    assert outcome.ok and [r.monitor for r in outcome.results] == ["DP-1"]
    assert fake.active == {"DP-1": a, "DP-2": a}


def test_timed_out_change_can_be_undone(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-1": a})
    fake.behave(wallpaper={"mode": "apply_then_hang"})
    outcome = session.apply("DP-1", b, "cover")
    assert not outcome.ok and outcome.results[0].status == "unconfirmed"
    fake.behave()
    assert session.undo().ok and fake.active == {"DP-1": a}


def test_disconnected_monitor_and_deleted_file_are_skipped(fake, session, images):
    a, b, c = images
    three = [monitor("DP-1", focused=True), monitor("DP-2"), monitor("DP-3")]
    fake.set(monitors=three, active={"DP-1": a, "DP-2": a, "DP-3": b})
    session.apply("all", c, "cover")
    fake.set(monitors=[three[0], three[2]])
    os.unlink(b)
    outcome = session.undo()
    assert outcome.ok and session.undo_depth == 0
    assert {r.monitor: r.status for r in outcome.results} == {
        "DP-1": "confirmed", "DP-2": "skipped", "DP-3": "skipped",
    }
    assert "no longer connected" in outcome.summary("Restored")


def test_undo_with_nothing_left_to_restore_is_honest(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-2": a})
    session.apply("DP-2", b, "cover")
    fake.set(monitors=[monitor("DP-1")])
    outcome = session.undo()
    assert not outcome.ok and "no longer connected" in outcome.error_text()
    assert session.undo_depth == 0


def test_only_failed_connected_monitors_stay_for_retry(fake, session, images):
    a, b, _ = images
    three = [monitor("DP-1"), monitor("DP-2"), monitor("DP-3")]
    fake.set(monitors=three, active={"DP-1": a, "DP-2": a, "DP-3": a})
    session.apply("all", b, "cover")
    fake.set(monitors=three[:2])
    fake.behave(**{"wallpaper:DP-2": {"mode": "error"}})
    assert not session.undo().ok and session.undo_depth == 1
    fake.behave()
    outcome = session.undo()
    assert outcome.ok and [r.monitor for r in outcome.results] == ["DP-2"]
    assert session.undo_depth == 0


def test_undo_keeps_its_entry_when_hyprpaper_is_down(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-1": a})
    session.apply("DP-1", b, "cover")
    fake.behave(listactive={"mode": "error"})
    outcome = session.undo()
    assert outcome.after is None and session.undo_depth == 1
    fake.behave()
    assert session.undo().ok


def test_random_and_shuffle_are_undoable(fake, session, images):
    a, b, c = images
    fake.set(active={"DP-1": a, "DP-2": b})
    session.random("all", images, "cover")
    session.shuffle(images, "cover")
    while session.undo_depth:
        assert session.undo().ok
    assert fake.active == {"DP-1": a, "DP-2": b}


def test_corrupt_and_oversized_prior_files_are_skipped(fake, session, images, huge_webp):
    a, b, c = images
    three = [monitor("DP-1"), monitor("DP-2"), monitor("DP-3")]
    fake.set(monitors=three, active={"DP-1": a, "DP-2": huge_webp(), "DP-3": b})
    session.apply("all", c, "cover")
    with open(b, "wb") as stream:
        stream.write(b"overwritten")
    sent = len(fake.wallpaper_requests)
    outcome = session.undo()
    assert fake.wallpaper_requests[sent:] == [f"DP-1, {a}, cover"]
    by_name = {r.monitor: r for r in outcome.results}
    assert "too large" in by_name["DP-2"].error and "Cannot decode" in by_name["DP-3"].error
    assert by_name["DP-2"].status == by_name["DP-3"].status == "skipped"
    assert session.undo_depth == 0


def test_undo_without_any_monitor_drops_the_stale_entry(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-1": a, "DP-2": a})
    session.apply("all", b, "cover")
    fake.set(monitors=[])
    outcome = session.undo()
    assert [r.status for r in outcome.results] == ["skipped", "skipped"]
    assert "no longer connected" in outcome.error_text() and session.undo_depth == 0


def test_lost_wallpaper_can_be_restored(fake, session, images):
    a, b, _ = images
    fake.set(active={"DP-1": a})
    fake.behave(wallpaper={"mode": "clear"})
    assert not session.apply("DP-1", b, "cover").ok
    assert fake.active == {"DP-1": ""} and session.undo_depth == 1
    fake.behave()
    assert session.undo().ok and fake.active == {"DP-1": a}


def test_undo_that_runs_out_of_time_keeps_its_entry(
    fake, session, images, monkeypatch, stuck_decoder
):
    a, b, _ = images
    fake.set(active={"DP-1": a})
    session.apply("DP-1", b, "cover")
    stuck_decoder()
    monkeypatch.setattr("backend.hyprpaper.MIN_DEADLINE", 2.5)
    monkeypatch.setattr("backend.hyprpaper.DEADLINE_MARGIN", 0.0)
    assert "too long" in session.undo().error
    assert session.undo_depth == 1 and fake.active == {"DP-1": b}
