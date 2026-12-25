import fcntl
import os
import random
import tempfile
import threading
import time

import pytest
from conftest import monitor

from backend import hyprpaper, raster
from backend.hyprpaper import (
    Budget,
    HyprctlError,
    apply_plan,
    apply_wallpapers,
    get_active,
    get_monitors,
    helper_deadline,
    random_planner,
    shuffle_planner,
    validate_fit_mode,
    validate_wallpaper_path,
)
from backend.raster import WallpaperValidationError, validate_raster_image


@pytest.mark.parametrize("mode", ["cover", "contain", "tile"])
def test_supported_fit_modes(mode):
    assert validate_fit_mode(mode) == mode


@pytest.mark.parametrize("mode", ["stretch", "fit", "fill"])
def test_broken_upstream_fit_modes_are_explained(mode):
    with pytest.raises(WallpaperValidationError, match=r"hyprpaper 0\.8\.5"):
        validate_fit_mode(mode)


@pytest.mark.parametrize("mode", ["", "Cover", "zoom", None, 1, ["cover"]])
def test_unknown_fit_modes(mode):
    with pytest.raises(WallpaperValidationError, match="Unknown fit mode"):
        validate_fit_mode(mode)


@pytest.mark.parametrize(
    "name",
    ["a,b.png", "a\nb.png", "a\rb.png", "trailing.png ", "trailing.png\t", "instances/a.png"],
)
def test_untransportable_paths_are_rejected(make_image, name):
    path = make_image(name, format="PNG")
    with pytest.raises(WallpaperValidationError):
        validate_wallpaper_path(path)


def test_path_checks_apply_to_the_symlink_target(make_image, walls):
    target = make_image("a,b.png")
    link = walls / "fine.png"
    link.symlink_to(target)
    with pytest.raises(WallpaperValidationError, match="comma"):
        validate_wallpaper_path(str(link))


def test_unusable_files_are_rejected(walls, make_image):
    os.mkfifo(walls / "fifo.png")
    unreadable = make_image("secret.png")
    os.chmod(unreadable, 0)
    for path in ("", None, "a\0b", " /x.png", str(walls), str(walls / "no.png"),
                 str(walls / "fifo.png"), unreadable):
        with pytest.raises(WallpaperValidationError):
            validate_wallpaper_path(path)


def test_path_is_canonicalized_through_links(make_image, walls, tmp_path):
    real = make_image("real.png")
    (tmp_path / "linked").symlink_to(walls)
    assert validate_wallpaper_path(str(tmp_path / "linked" / "real.png")) == os.path.realpath(real)


def test_raster_validation(make_image, truncated_jpeg, walls):
    assert validate_raster_image(make_image("ok.webp", size=(30, 20))) == (30, 20)
    with pytest.raises(WallpaperValidationError, match="Cannot decode"):
        validate_raster_image(truncated_jpeg)
    (walls / "text.png").write_text("not an image")
    with pytest.raises(WallpaperValidationError, match="Cannot decode"):
        validate_raster_image(str(walls / "text.png"))
    gif = make_image("really_a_gif.png", format="GIF")
    with pytest.raises(WallpaperValidationError, match="Cannot decode"):
        validate_raster_image(gif)


@pytest.mark.parametrize("size", [(10001, 10000), (20000, 20000)])
def test_pixel_cap_is_enforced_before_decoding(huge_png, size):
    # With Pillow's default limit the first size only warns and the second raises.
    with pytest.raises(WallpaperValidationError, match="too large"):
        validate_raster_image(huge_png(size=size))


def test_pixel_cap_allows_exactly_the_limit():
    raster.check_pixel_cap(10000, 10000)
    with pytest.raises(WallpaperValidationError):
        raster.check_pixel_cap(100_000_001, 1)


@pytest.mark.parametrize("kind", ["VP8X", "VP8L", "VP8 "])
def test_oversized_webp_never_reaches_pillow(fake, huge_webp, monkeypatch, kind):
    path = huge_webp(kind)
    outcome = apply_wallpapers({"all": path}, "cover")
    assert "too large: 12000×11000" in outcome.error and fake.wallpaper_requests == []
    # Pillow allocates the canvas inside open(), so it must not even get that far.
    monkeypatch.setattr("PIL.Image.open", lambda *_a, **_k: pytest.fail("opened by Pillow"))
    with pytest.raises(WallpaperValidationError, match="too large"):
        validate_raster_image(path)


def test_pillow_pixel_guard_stays_enabled(make_image):
    path = make_image("guard.png")
    with raster.open_raster(path):
        from PIL import Image

        assert Image.MAX_IMAGE_PIXELS == raster.MAX_PIXELS


def test_damaged_webp_header_is_not_handed_to_pillow(huge_webp, monkeypatch):
    path = huge_webp()
    with open(path, "r+b") as stream:
        stream.seek(12)
        stream.write(b"JUNK")
    monkeypatch.setattr("PIL.Image.open", lambda *_a, **_k: pytest.fail("opened by Pillow"))
    with pytest.raises(WallpaperValidationError, match="header is damaged"):
        validate_raster_image(path)


def test_monitors_swap_dimensions_when_rotated(fake):
    fake.set(monitors=[*fake.read()["monitors"], monitor("OFF", disabled=True)])
    first, second = get_monitors()
    assert (first.name, first.focused, first.eff_width, first.eff_height) == (
        "DP-1", True, 2560, 1440,
    )
    assert (second.width, second.height, second.transform) == (1920, 1080, 1)
    assert (second.eff_width, second.eff_height, second.aspect) == (1080, 1920, 0.5625)


def test_monitor_query_failures(fake, monkeypatch):
    fake.behave(monitors={"mode": "malformed"})
    with pytest.raises(HyprctlError, match="unreadable"):
        get_monitors()
    fake.behave(monitors={"mode": "hang"})
    with pytest.raises(HyprctlError, match="timed out"):
        get_monitors(timeout=0.3)
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(HyprctlError, match="Could not run hyprctl"):
        get_monitors()


def test_active_splits_on_the_first_separator_and_canonicalizes(fake, make_image, walls):
    odd = make_image("a: b.png")
    link = walls / "link.png"
    link.symlink_to(odd)
    fake.set(active={"DP-1": odd, "DP-2": str(link), "DP-3": ""})
    assert get_active() == {"DP-1": odd, "DP-2": odd, "DP-3": ""}


def test_ipc_error_text_is_not_mistaken_for_a_monitor(fake):
    fake.set(active={"can't send": "failed to connect to hyprpaper (is it running?)"})
    with pytest.raises(HyprctlError, match="is it running"):
        get_active()


NOT_CONNECTED = "hyprpaper IPC error: cannot connect to hyprpaper (is it running?)"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("[hw] err: err: 111", NOT_CONNECTED),
        ("[hw] err: err: 111\ncan't send: failed to connect to hyprpaper (is it running?)", NOT_CONNECTED),
        ("[hw] err: err: 2", NOT_CONNECTED),
        ("can't send: failed to connect to hyprpaper (is it running?)", NOT_CONNECTED),
        ("failed to connect to hyprpaper", NOT_CONNECTED),
        ("Connection refused", NOT_CONNECTED),
        ("[hw] err: err: 22", "hyprpaper IPC error: err: 22"),
        ("[hw] err:", "hyprpaper IPC error: unknown failure"),
        ("can't send: wire handshake failed", "hyprpaper IPC error: wire handshake failed"),
        ("failed to set wallpaper: Invalid path", "failed to set wallpaper: Invalid path"),
    ],
)
def test_ipc_failures_are_explained(fake, make_image, raw, shown):
    path = make_image("a.png")
    fake.behave(listactive={"mode": "error", "message": raw})
    with pytest.raises(HyprctlError) as caught:
        get_active()
    assert str(caught.value) == shown
    assert apply_wallpapers({"all": path}, "cover").error_text() == shown

    fake.behave(wallpaper={"mode": "error", "message": raw})
    outcome = apply_wallpapers({"DP-1": path}, "cover")
    assert outcome.error_text() == f"DP-1: {shown}" and "[hw]" not in outcome.summary()


def test_ipc_failure_printed_with_exit_zero_is_explained(fake):
    fake.set(active={"[hw] err": "err: 111"})
    with pytest.raises(HyprctlError) as caught:
        get_active()
    assert str(caught.value) == NOT_CONNECTED


def test_missing_hyprctl_is_not_blamed_on_hyprpaper(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(HyprctlError, match="Could not run hyprctl"):
        get_active()


def test_apply_all_targets_exactly_the_connected_monitors(fake, make_image):
    path = make_image("ünï #1.png")
    outcome = apply_wallpapers({"all": path}, "contain")
    assert outcome.ok and outcome.error_text() is None
    assert fake.wallpaper_requests == [f"DP-1, {path}, contain", f"DP-2, {path}, contain"]
    assert outcome.after == {"DP-1": path, "DP-2": path}
    assert outcome.summary() == "Assigned ünï #1.png to DP-1, DP-2 (Contain)"


def test_apply_single_monitor_through_a_symlink(fake, make_image, walls):
    path = make_image("real.png")
    (walls / "link.png").symlink_to(path)
    outcome = apply_wallpapers({"DP-2": str(walls / "link.png")}, "cover")
    assert outcome.ok
    assert fake.wallpaper_requests == [f"DP-2, {path}, cover"]


@pytest.mark.parametrize("target", ["DP-9", "dp-1", "", " DP-1"])
def test_unconnected_target_sends_nothing(fake, make_image, target):
    outcome = apply_wallpapers({target: make_image("a.png")}, "cover")
    assert not outcome.ok and outcome.error
    assert fake.wallpaper_requests == []


def test_invalid_requests_send_nothing_but_still_observe(fake, make_image, truncated_jpeg):
    shown = make_image("shown.png")
    fake.set(active={"DP-1": shown})
    for path, mode in ((truncated_jpeg, "cover"), (make_image("a,b.png"), "cover"), (shown, "stretch")):
        outcome = apply_wallpapers({"all": path}, mode)
        assert not outcome.ok and "Assigned" not in outcome.summary()
        assert outcome.after == {"DP-1": shown}
    assert fake.wallpaper_requests == []


def test_exit_zero_without_effect_is_not_confirmed(fake, make_image):
    fake.behave(wallpaper={"mode": "noop"})
    outcome = apply_wallpapers({"DP-1": make_image("a.png")}, "cover")
    assert not outcome.ok
    assert outcome.results[0].status == "failed"
    assert "did not change" in outcome.error_text()


def test_partial_failure_is_reported_per_monitor(fake, make_image):
    old, new = make_image("old.png"), make_image("new.png")
    fake.set(active={"DP-1": old, "DP-2": old})
    fake.behave(**{"wallpaper:DP-2": {"mode": "error", "message": "boom"}})
    outcome = apply_wallpapers({"all": new}, "cover")
    assert not outcome.ok
    assert [r.status for r in outcome.results] == ["confirmed", "failed"]
    assert outcome.previous == {"DP-1": old}
    assert outcome.after == {"DP-1": new, "DP-2": old}
    assert outcome.summary() == "Assigned new.png to DP-1 (Cover); DP-2 failed: boom"


@pytest.mark.parametrize("mode", ["apply_then_hang", "apply_then_error"])
def test_change_without_acknowledgement(fake, make_image, mode):
    old, new = make_image("old.png"), make_image("new.png")
    fake.set(active={"DP-1": old})
    fake.behave(wallpaper={"mode": mode})
    outcome = apply_wallpapers({"DP-1": new}, "cover", call_timeout=0.5)
    assert not outcome.ok
    assert outcome.results[0].status == "unconfirmed"
    assert outcome.previous == {"DP-1": old}
    assert "Assigned" not in outcome.summary()


def test_failed_reapply_of_the_shown_wallpaper_is_a_failure(fake, make_image):
    path = make_image("a.png")
    fake.set(active={"DP-1": path})
    fake.behave(wallpaper={"mode": "error"})
    outcome = apply_wallpapers({"DP-1": path}, "tile")
    assert outcome.results[0].status == "failed" and outcome.previous == {}


def test_failed_final_query_never_confirms(fake, make_image):
    fake.behave(listactive={"mode": "error", "after": 1})
    outcome = apply_wallpapers({"DP-1": make_image("a.png")}, "cover")
    assert not outcome.ok and outcome.after is None
    assert outcome.results[0].status == "failed"


def test_stopped_hyprpaper_is_reported_before_changing_anything(fake, make_image):
    fake.behave(listactive={"mode": "error"})
    outcome = apply_wallpapers({"all": make_image("a.png")}, "cover")
    assert "is it running" in outcome.error_text()
    assert fake.wallpaper_requests == []


def test_deadline_scales_and_keeps_time_for_the_final_query(fake, make_image, monkeypatch):
    assert [helper_deadline(n) for n in (1, 2, 4)] == [5.0, 5.5, 8.5]
    monkeypatch.setattr(hyprpaper, "MIN_DEADLINE", 1.5)
    monkeypatch.setattr(hyprpaper, "DEADLINE_MARGIN", 0.0)
    fake.set(monitors=[monitor(f"DP-{n}") for n in range(1, 4)])
    fake.behave(wallpaper={"mode": "hang"})
    started = time.monotonic()
    outcome = apply_wallpapers({"all": make_image("a.png")}, "cover", call_timeout=0.5)
    assert time.monotonic() - started < 2.5
    assert outcome.after == {}
    assert "Not attempted" in outcome.results[-1].error


def test_lock_wait_is_bounded_and_recovers(fake, make_image, monkeypatch):
    path = make_image("a.png")
    lock = os.path.join(os.environ["XDG_RUNTIME_DIR"], hyprpaper.LOCK_NAME)
    with open(lock, "w") as holder, monkeypatch.context() as limits:
        limits.setattr(hyprpaper, "MIN_DEADLINE", 1.0)
        limits.setattr(hyprpaper, "DEADLINE_MARGIN", 0.0)
        fcntl.flock(holder, fcntl.LOCK_EX)
        started = time.monotonic()
        outcome = apply_wallpapers({"all": path}, "cover", call_timeout=0.4)
        assert time.monotonic() - started < 2
        assert "still running" in outcome.error and fake.wallpaper_requests == []
    assert apply_wallpapers({"all": path}, "cover").ok


@pytest.mark.parametrize("action", ["apply", "random"])
def test_lock_wait_uses_the_limit_for_all_monitors(fake, make_image, monkeypatch, action):
    # Unscaled, the wait would end after 0.5 s; four monitors allow 3.5 s.
    monkeypatch.setattr(hyprpaper, "MIN_DEADLINE", 1.0)
    monkeypatch.setattr(hyprpaper, "DEADLINE_MARGIN", 2.0)
    fake.set(monitors=[monitor(f"DP-{n}") for n in range(1, 5)])
    path = make_image("a.png")
    holder = os.open(
        os.path.join(os.environ["XDG_RUNTIME_DIR"], hyprpaper.LOCK_NAME), os.O_RDWR | os.O_CREAT
    )
    fcntl.flock(holder, fcntl.LOCK_EX)
    started = time.monotonic()
    release = threading.Timer(1.2, os.close, (holder,))
    release.start()
    try:
        if action == "apply":
            outcome = apply_wallpapers({"all": path}, "cover", call_timeout=0.5)
        else:
            outcome = apply_plan(random_planner([path], "all", "cover"), Budget(0.5))
    finally:
        release.join()
    assert outcome.ok, outcome.error_text()
    assert time.monotonic() - started >= 1.2 and len(outcome.results) == 4


def test_limit_grows_with_new_monitors_and_never_shrinks():
    budget = Budget()
    for count, expected in ((3, 7.0), (4, 8.5), (1, 8.5)):
        budget.scale_to(count)
        assert budget.deadline - budget.started == pytest.approx(expected)


def test_slow_decode_keeps_time_for_the_final_query(fake, make_image, monkeypatch, stuck_decoder):
    monkeypatch.setattr(hyprpaper, "MIN_DEADLINE", 2.0)
    monkeypatch.setattr(hyprpaper, "DEADLINE_MARGIN", 0.0)
    shown = make_image("shown.png")
    fake.set(active={"DP-1": shown})
    stuck_decoder()
    started = time.monotonic()
    outcome = apply_wallpapers({"all": make_image("slow.png")}, "cover", call_timeout=1.0)
    assert time.monotonic() - started < 2.0
    assert outcome.error == "Decoding slow.png took too long"
    assert outcome.after == {"DP-1": shown} and fake.wallpaper_requests == []


def test_decoder_is_stopped_on_timeout_and_replaced_after_a_crash(make_image, stuck_decoder, monkeypatch):
    path = make_image("a.png")
    with raster.RasterDecoder() as decoder:
        with monkeypatch.context() as broken:
            broken.setattr(raster, "DECODER_COMMAND", (raster.sys.executable, "-c", ""))
            with pytest.raises(WallpaperValidationError, match="crashed"):
                decoder.validate(path, 10)
        decoder.validate(path, 10)
    stuck_decoder()
    with raster.RasterDecoder() as decoder:
        process = decoder._start()
        with pytest.raises(raster.ApplyDeadlineError):
            decoder.validate(path, 0.1)
        assert process.poll() is not None


@pytest.mark.parametrize("value", [None, "", "/nonexistent", "/", "relative"])
def test_apply_needs_an_own_runtime_directory(fake, make_image, monkeypatch, tmp_path, value):
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    if value is None:
        monkeypatch.delenv("XDG_RUNTIME_DIR")
    else:
        monkeypatch.setenv("XDG_RUNTIME_DIR", value)
    outcome = apply_wallpapers({"all": make_image("a.png")}, "cover")
    assert not outcome.ok and "XDG_RUNTIME_DIR" in outcome.error
    assert fake.wallpaper_requests == [] and os.listdir(temporary) == []


@pytest.mark.parametrize("after", [0, 1])
def test_malformed_active_list_is_an_error_and_never_confirms(fake, make_image, after):
    fake.behave(listactive={"mode": "malformed", "after": after})
    outcome = apply_wallpapers({"DP-1": make_image("a.png")}, "cover")
    assert not outcome.ok and outcome.after is None
    assert len(fake.wallpaper_requests) == after


def test_losing_the_wallpaper_is_an_observed_change(fake, make_image):
    old = make_image("old.png")
    fake.set(active={"DP-1": old})
    fake.behave(wallpaper={"mode": "clear"})
    outcome = apply_wallpapers({"all": make_image("new.png")}, "cover")
    first, second = outcome.results
    assert (first.status, first.changed, first.observed_path) == ("failed", True, "")
    assert "shows no wallpaper" in first.error
    assert not second.changed, "DP-2 had no wallpaper before either"
    assert outcome.previous == {"DP-1": old}


def test_no_monitors_is_an_error_for_everything_but_undo(fake, make_image):
    fake.set(monitors=[])
    path = make_image("a.png")
    for outcome in (
        apply_wallpapers({"all": path}, "cover"),
        apply_plan(random_planner([path], "all", "cover")),
        apply_plan(shuffle_planner([path], "cover")),
    ):
        assert outcome.error == "No connected monitors were found"


def plan_random(candidates, target="all", seed=0):
    return apply_plan(random_planner(candidates, target, "cover", random.Random(seed)))


def test_random_avoids_every_shown_wallpaper(fake, make_image):
    a, b, c = (make_image(f"{name}.png") for name in "abc")
    for seed in range(4):
        fake.set(active={"DP-1": a, "DP-2": b})
        outcome = plan_random([a, b, c], seed=seed)
        assert outcome.ok and outcome.chosen_path == c


def test_random_falls_back_to_avoiding_the_focused_monitor(fake, make_image):
    a, b = make_image("a.png"), make_image("b.png")
    for seed in range(4):
        fake.set(active={"DP-1": a, "DP-2": b})
        assert plan_random([a, b], seed=seed).chosen_path == b


def test_random_for_one_monitor_ignores_the_others(fake, make_image):
    a, b = make_image("a.png"), make_image("b.png")
    fake.set(active={"DP-1": a, "DP-2": b})
    outcome = plan_random([a, b], target="DP-2")
    assert outcome.chosen_path == a and outcome.after == {"DP-1": a, "DP-2": a}


def test_random_with_one_candidate_empty_list_and_broken_files(fake, make_image, truncated_jpeg):
    a = make_image("a.png")
    fake.set(active={"DP-1": a, "DP-2": a})
    assert plan_random([a]).ok
    assert plan_random([truncated_jpeg, a]).chosen_path == a
    assert "No wallpapers" in plan_random([]).error
    assert "Cannot decode" in plan_random([truncated_jpeg]).error


def test_shuffle_uses_distinct_wallpapers_and_reports_reuse(fake, make_image, walls):
    paths = [make_image(f"{name}.png") for name in "abc"]
    outcome = apply_plan(shuffle_planner(paths, "cover"))
    assert outcome.ok and len(set(outcome.after.values())) == 2
    assert outcome.chosen_path == outcome.after["DP-1"]

    (walls / "alias.png").symlink_to(paths[0])
    outcome = apply_plan(shuffle_planner([paths[0], str(walls / "alias.png")], "cover"))
    assert outcome.ok and set(outcome.after.values()) == {paths[0]}
    assert "repeat" in outcome.summary()


@pytest.fixture
def mostly_corrupt(walls, make_image, monkeypatch):
    """Twelve corrupt files that are tried before the only good one."""
    monkeypatch.setattr(random.Random, "shuffle", lambda _self, paths: paths.sort())
    corrupt = [walls / f"{index:02}.png" for index in range(12)]
    for path in corrupt:
        path.write_bytes(b"broken")
    return [*map(str, corrupt), make_image("good.png")]


def test_random_and_shuffle_search_past_many_corrupt_files(fake, mostly_corrupt):
    good = mostly_corrupt[-1]
    outcome = plan_random(mostly_corrupt)
    assert outcome.ok and outcome.chosen_path == good
    fake.set(active={})
    outcome = apply_plan(shuffle_planner(mostly_corrupt, "cover"))
    assert outcome.ok and outcome.after == {"DP-1": good, "DP-2": good}
    assert "Only 1 usable for 2 monitors" in outcome.summary()
    assert plan_random(mostly_corrupt[:-1]).error.startswith("No decodable wallpaper found")


def test_search_reports_running_out_of_time(fake, make_image, monkeypatch, stuck_decoder):
    monkeypatch.setattr(hyprpaper, "MIN_DEADLINE", 3.0)
    monkeypatch.setattr(hyprpaper, "DEADLINE_MARGIN", 0.0)
    paths = [make_image(f"{name}.png") for name in "abc"]
    stuck_decoder()
    outcome = apply_plan(random_planner(paths, "all", "cover"), Budget(0.8))
    assert outcome.error.startswith("Time ran out") and "0 of 3" in outcome.error
    assert outcome.after == {} and fake.wallpaper_requests == []

    stuck_decoder(accept=1)
    outcome = apply_plan(shuffle_planner(paths, "cover"), Budget(0.8))
    assert outcome.ok and len(set(outcome.after.values())) == 1
    assert "Only 1 checked in time for 2 monitors" in outcome.summary()
