"""Shows the saved wallpapers again, after a login or a restart of hyprpaper.

Runs only for `quickshell-wallpaper restore`, never by itself. It changes neither the
saved wallpapers nor the picker's Undo stack, so a failed restore can be repeated.
"""

from __future__ import annotations

import time

from backend import coordinator, hyprpaper, saved_wallpapers
from backend.coordinator import ApplyOutcome, MonitorResult
from backend.hyprpaper import Assignment, Budget
from backend.layers import allow_motion
from backend.motion import MotionAssignment
from backend.picks import Beneath, FileChecker, Plan, Planner, Snapshot, is_motion
from backend.raster import WallpaperError, WallpaperValidationError

# At login this can run before hyprpaper answers and before every monitor is there.
READY_SECONDS = 15.0
# A saved monitor that is unplugged must not hold up the others for that long.
MONITOR_SECONDS = 2.0
POLL_SECONDS = 0.2


def restore() -> ApplyOutcome:
    """Restore the connected monitors. Without results or error there was nothing to restore."""
    deadline = time.monotonic() + READY_SECONDS
    try:
        saved = saved_wallpapers.load()
    except WallpaperError as error:
        return ApplyOutcome(error=str(error))
    if not saved:
        return ApplyOutcome(notes=["No wallpaper was saved yet"])
    _wait_until_ready(saved, deadline)

    # The stills come first and separately, so they stay if an animation cannot be shown.
    # Each step reads the saved wallpapers under its own lock. If somebody chooses another
    # wallpaper in between, the second step therefore follows that choice.
    results: dict[str, MonitorResult] = {}
    while True:
        done = {monitor for monitor, result in results.items() if not _can_retry(result)}
        outcome = _apply(_still_planner(done))
        results |= {result.monitor: result for result in outcome.results}
        # hyprpaper can answer before it knows every monitor.
        waiting = any(map(_can_retry, results.values()))
        if not waiting or time.monotonic() >= deadline:
            break
        time.sleep(POLL_SECONDS)
    # The last attempt covers only the stills that it repeated.
    outcome.results = list(results.values())
    final = outcome
    if any(row.animation for row in saved.values()):
        final = _apply(_animation_planner)
        final.error = "; ".join(dict.fromkeys(filter(None, [outcome.error, final.error]))) or None
        final.results = [*outcome.results, *final.results]
    if not final.results and final.error is None:
        final.notes = ["No wallpaper is saved for the connected monitors"]
    return final


def _apply(planner: Planner) -> ApplyOutcome:
    budget = Budget()
    # Also for stills, because an action with animations can hold the lock for long.
    allow_motion(budget)
    return coordinator.apply_plan(planner, budget, remember=False)


def _can_retry(result: MonitorResult) -> bool:
    # An unusable file was never requested.
    return not result.ok and result.requested_path is not None


def _wait_until_ready(saved: saved_wallpapers.Saved, deadline: float) -> None:
    """Wait for hyprpaper and the saved monitors. What is still missing then is reported later."""
    needs_hyprpaper = any(row.still for row in saved.values())
    monitors_deadline = min(deadline, time.monotonic() + MONITOR_SECONDS)
    while (now := time.monotonic()) < deadline:
        try:
            timeout = min(hyprpaper.CALL_TIMEOUT, deadline - now)
            connected = {monitor.name for monitor in hyprpaper.get_monitors(timeout)}
            if needs_hyprpaper:
                hyprpaper.get_active(timeout)
        except WallpaperError:
            pass
        else:
            if saved.keys() <= connected or (connected and time.monotonic() >= monitors_deadline):
                return
        time.sleep(POLL_SECONDS)


def _plays(playing: MotionAssignment | None, wanted: Assignment | None) -> bool:
    return (
        playing is not None
        and wanted is not None
        and playing.visible is True
        and (playing.path, playing.fit_mode) == (wanted.path, wanted.fit_mode)
    )


def _still_planner(done: set[str]) -> Planner:
    def planner(snapshot: Snapshot, budget: Budget) -> Plan:
        plan = Plan()
        saved = saved_wallpapers.load()
        with FileChecker(budget) as checker:
            for monitor in snapshot.names:
                row = saved.get(monitor)
                if monitor in done or row is None or row.still is None:
                    continue
                try:
                    if is_motion(row.still.path):
                        raise WallpaperValidationError(f"Not a still any more: {row.still.path}")
                    still = checker.check(row.still.path, row.still.fit_mode)
                except WallpaperError as error:
                    plan.postponed[monitor] = str(error)
                    continue
                seen = snapshot.observation
                if _plays(seen.animation(monitor), row.animation):
                    # The right animation covers it already and stays.
                    plan.beneath[monitor] = Beneath(still, seen.still(monitor))
                else:
                    plan.assignments[monitor] = still
        return plan

    return planner


def _animation_planner(snapshot: Snapshot, budget: Budget) -> Plan:
    plan = Plan()
    saved = saved_wallpapers.load()
    with FileChecker(budget) as checker:
        for monitor in snapshot.names:
            row = saved.get(monitor)
            if row is None or row.animation is None:
                continue
            if row.still and _plays(snapshot.observation.animation(monitor), row.animation):
                continue
            try:
                if not is_motion(row.animation.path):
                    raise WallpaperValidationError(f"Not a GIF or video any more: {row.animation.path}")
                plan.assignments[monitor] = checker.check(row.animation.path, row.animation.fit_mode)
            except WallpaperError as error:
                plan.postponed[monitor] = str(error)
    plan.renderer = checker.renderer
    return plan
