"""Changes wallpapers for the picker and the CLI: stills with hyprpaper, animations with gSlapper.

Every action holds one cross-process lock from its first observation to its
last one. A monitor counts as assigned only if its command succeeded *and* the
observation afterwards shows the requested file. See backend/layers.py for what
covers what.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace

from backend import motion, saved_wallpapers
from backend.hyprpaper import (
    ALL_MONITORS,
    CALL_TIMEOUT,
    Assignment,
    Budget,
    HyprctlError,
    apply_lock,
    get_active,
    get_monitors,
    observe,
    send_wallpaper,
    validate_fit_mode,
)
from backend.layers import (
    MOTION_QUERY_SECONDS,
    Observation,
    allow_motion,
    lock_deadline,
    observe_all,
    observe_motion,
)
from backend.motion import MotionAssignment, MotionBatch, MotionFile, MotionResult
from backend.picks import (
    Checked,
    FileChecker,
    Plan,
    Planner,
    Snapshot,
    budget_for,
    is_motion,
    random_planner,
    resolve_targets,
    shuffle_planner,
)
from backend.raster import WallpaperError, WallpaperValidationError
from backend.saved_wallpapers import Saved, SavedWallpaper

__all__ = [
    "ApplyOutcome",
    "MonitorResult",
    "apply_plan",
    "apply_wallpapers",
    "budget_for",
    "random_planner",
    "rejected",
    "shuffle_planner",
    "stop_animation",
]


@dataclass
class MonitorResult:
    """Outcome for one monitor.

    ``status`` is ``confirmed`` (succeeded and observed), ``unconfirmed`` (the
    wallpaper changed as requested but not everything succeeded), ``failed`` or
    ``skipped``. Ending an animation requests no path. The paths are those of
    what is visible.
    """

    monitor: str
    status: str
    requested_path: str | None = None
    observed_path: str | None = None
    fit_mode: str | None = None
    changed: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "confirmed"

    def to_dict(self) -> dict:
        return {"ok": self.ok, **asdict(self)}


@dataclass
class ApplyOutcome:
    """What was requested and what is visible afterwards."""

    results: list[MonitorResult] = field(default_factory=list)
    seen_before: Observation = field(default_factory=Observation)
    seen_after: Observation = field(default_factory=Observation)
    notes: list[str] = field(default_factory=list)
    chosen_path: str | None = None
    error: str | None = None
    connected: list[str] = field(default_factory=list)
    # Stills sent to hyprpaper, whether or not that worked.
    written: dict[str, Assignment] = field(default_factory=dict)
    # Those of them that hyprpaper took, also if the last look shows something else or failed.
    # An unchanged path alone is no evidence for a new fit mode.
    accepted: set[str] = field(default_factory=set)
    # Where a still was not restored, because another program had replaced it meanwhile.
    preserved: set[str] = field(default_factory=set)
    # Monitors where an animation could have covered the new still, also if none is known.
    covered: set[str] = field(default_factory=set)
    # Animations after the change, also if the last observation failed.
    animations_left: dict[str, MotionAssignment | None] = field(default_factory=dict)
    # What was saved before this action. The only source of fit modes from an earlier session.
    saved_before: Saved = field(default_factory=dict)
    # What is saved now, which is the same if saving failed.
    saved_after: Saved = field(default_factory=dict)

    @property
    def before(self) -> dict[str, str]:
        return self.seen_before.active() or {}

    @property
    def after(self) -> dict[str, str] | None:
        return self.seen_after.active()

    @property
    def animations(self) -> dict[str, str | None] | None:
        return self.seen_after.animations()

    @property
    def ok(self) -> bool:
        attempted = [r for r in self.results if r.status != "skipped"]
        return self.error is None and bool(attempted) and all(r.ok for r in attempted)

    @property
    def previous(self) -> dict[str, str | None]:
        """Pre-apply path of each targeted monitor whose assignment changed."""
        return {r.monitor: self.before.get(r.monitor) for r in self.results if r.changed}

    def still_left(self, monitor: str) -> str | None:
        """The still as the app left it, "" if the monitor lost it, or None if unknown.

        Another program can have replaced it before the last look, which is no change of the app.
        """
        last = self.seen_after.still(monitor)
        return self.written[monitor].path if monitor in self.accepted and last != "" else last

    def error_text(self) -> str | None:
        if self.ok:
            return None
        if self.error:
            return self.error
        failures = [f"{r.monitor}: {r.error}" for r in self.results if not r.ok and r.error]
        return "; ".join(failures) or "Nothing was applied"

    def summary(self, verb: str = "Assigned") -> str:
        groups: dict[tuple[str, str], list[str]] = {}
        parts = []
        for result in self.results:
            if result.ok and result.requested_path is None:
                parts.append(self._describe_release(result))
            elif result.ok:
                key = (result.requested_path, result.fit_mode or "")
                groups.setdefault(key, []).append(result.monitor)
        parts = [
            f"{verb} {os.path.basename(path)} to {', '.join(names)} ({fit.capitalize()})"
            for (path, fit), names in groups.items()
        ] + parts
        parts += [
            f"{r.monitor} {r.status}: {r.error}" for r in self.results if not r.ok and r.error
        ]
        if self.error:
            parts.append(self.error)
        return "; ".join(parts + self.notes)

    def _describe_release(self, result: MonitorResult) -> str:
        if self.seen_before.doubt(result.monitor):
            return f"No animation is playing on {result.monitor} now"
        if not result.changed:
            return f"No animation was playing on {result.monitor}"
        if result.monitor not in self.connected:
            now = "not connected"
        elif result.observed_path is None:
            now = "the wallpaper below it is unknown"
        else:
            now = f"now shows {os.path.basename(result.observed_path) or 'no wallpaper'}"
        return f"Stopped the animation on {result.monitor} ({now})"


# Running a plan -------------------------------------------------------------


def rejected(message: str, budget: Budget | None = None) -> ApplyOutcome:
    """Outcome of a request that failed before anything was sent."""
    return ApplyOutcome(error=message, seen_after=observe_all(budget or Budget()))


def apply_plan(
    planner: Planner,
    budget: Budget | None = None,
    *,
    allow_no_monitors: bool = False,
    remember: bool = True,
) -> ApplyOutcome:
    """Build a plan from a fresh snapshot, apply it and reconcile the result.

    Without connected monitors this fails, unless ``allow_no_monitors`` lets the
    planner handle an empty snapshot. What was confirmed is saved for a later
    restore, unless ``remember`` is false.

    Never raises WallpaperError: failures are reported in the outcome together
    with what the monitors show afterwards.
    """
    budget = budget or Budget()
    outcome = ApplyOutcome()
    try:
        if not budget.scaled:
            budget.scale_to_connected()
        with apply_lock(lock_deadline(budget)):
            plan = _apply_locked(planner, budget, outcome, allow_no_monitors)
            if remember:
                _save_confirmed(plan, outcome, budget)
    except WallpaperError as error:
        outcome.error = str(error)
        outcome.seen_after = observe_all(budget)
    return outcome


def _apply_locked(
    planner: Planner, budget: Budget, outcome: ApplyOutcome, allow_no_monitors: bool
) -> Plan:
    # The count from before the lock wait may be outdated by now.
    monitors = get_monitors(budget.next_call_timeout())
    if not monitors and not allow_no_monitors:
        raise WallpaperError("No connected monitors were found")
    budget.scale_to(len(monitors))
    outcome.connected = [monitor.name for monitor in monitors]
    # Leaves time for both listactive queries, before and after the change.
    status = observe_motion(budget.deadline - 2 * budget.call_timeout)
    if monitors:
        try:
            before = Observation(get_active(budget.next_call_timeout()), status)
        except HyprctlError as error:
            before = Observation(None, status, str(error))
    else:
        # With zero connected monitors, let Undo skip and clear stale entries even if listactive fails.
        before = Observation(observe(budget) or {}, status)
    outcome.seen_before = before

    plan = planner(Snapshot(monitors, before), budget)
    outcome.notes = plan.notes
    outcome.chosen_path = plan.chosen_path
    _Change(plan, before, budget, outcome).run()
    return plan


def _save_confirmed(plan: Plan, outcome: ApplyOutcome, budget: Budget) -> None:
    """Save both layers of each confirmed monitor. The others keep what was saved before."""
    after = outcome.seen_after
    monitors = {result.monitor for result in outcome.results if result.ok}
    monitors |= {name for name in plan.restored if _is_still_restored(name, outcome)}
    if plan.releases_all:
        # The results name only monitors where something played. An animation that could not be
        # restored at login is not among them, but must not return after everything was stopped.
        judged = {result.monitor for result in outcome.results}
        monitors |= {
            name
            for name in set(outcome.connected) - judged
            if not after.doubt(name) and not after.animation(name)
        }
    if not outcome.results:
        return
    try:
        saved = outcome.saved_before = outcome.saved_after = saved_wallpapers.load_for_update()
        gone = {
            name
            for name in monitors
            if after.still(name) == "" and name in saved and saved[name].still is not None
        }
        emptied = gone & _connected_now(budget) if gone else gone
        changes = {}
        for name in sorted(monitors):
            before = saved.get(name, SavedWallpaper())
            animation = after.animation(name)
            changes[name] = SavedWallpaper(
                None if name in emptied else _still_to_save(name, before.still, outcome),
                Assignment(animation.path, animation.fit_mode) if animation else None,
            )
        saved_wallpapers.save(saved, changes)
        outcome.saved_after = {**saved, **changes}
    except WallpaperError as error:
        # The wallpaper itself did change, so this is no failure of the action.
        outcome.notes.append(f"Not saved for the next login: {error}")


def _connected_now(budget: Budget) -> set[str]:
    """Look again, because a monitor unplugged during the change also has no still. Empty if unknown."""
    try:
        timeout = min(budget.call_timeout, max(0.05, budget.deadline - time.monotonic()))
        return {monitor.name for monitor in get_monitors(timeout)}
    except HyprctlError:
        return set()


def _is_still_restored(monitor: str, outcome: ApplyOutcome) -> bool:
    """Whether the last look confirms what the plan found: the same still and a visible animation."""
    before, after = outcome.seen_before, outcome.seen_after
    animation, still = after.animation(monitor), after.still(monitor)
    return (
        animation is not None
        and animation.visible is True
        and animation == before.animation(monitor)
        and still is not None
        and still == before.still(monitor)
    )


def _still_to_save(monitor: str, before: Assignment | None, outcome: ApplyOutcome) -> Assignment | None:
    path = outcome.seen_after.still(monitor)
    if not path or is_motion(path):
        # hyprpaper did not answer, or cannot know this monitor because it is disconnected.
        return before
    written = outcome.written.get(monitor)
    if written and written.path == path and monitor in outcome.accepted:
        return written
    # hyprpaper does not report fit modes.
    return before if before and before.path == path else Assignment(path, "cover")


class _Change:
    """Carries out one plan under the apply lock and judges each monitor."""

    def __init__(self, plan: Plan, before: Observation, budget: Budget, outcome: ApplyOutcome):
        self.plan = plan
        self.before = before
        self.budget = budget
        self.outcome = outcome
        self.stills = {m: a for m, a in plan.assignments.items() if isinstance(a, Assignment)}
        self.files = {m: a for m, a in plan.assignments.items() if isinstance(a, MotionFile)}
        # Also where the state is unknown, because an animation would hide the new still.
        self.covered = [m for m in self.stills if self._may_play(m)]
        outcome.covered = set(self.covered)
        self.errors: dict[str, str | None] = {}
        self.stopped = MotionBatch({})
        self.started = MotionBatch({})
        self.stops_unseen = False

    def _may_play(self, monitor: str) -> bool:
        return bool(self.before.doubt(monitor)) or self.before.animation(monitor) is not None

    def run(self) -> None:
        plan = self.plan
        has_motion = bool(self.files or plan.releases or plan.releases_all or plan.beneath)
        if self.stills and self.before.stills is None and not has_motion:
            raise HyprctlError(self.before.still_error)
        if has_motion or self.covered:
            allow_motion(self.budget)

        for monitor, assignment in self.stills.items():
            self.send_still(monitor, assignment)
        # The animation stays until the still below it is known to be the requested one.
        ending = [m for m in plan.releases if self._may_play(m)]
        if self.covered:
            stills = observe(self.budget)
            self.outcome.accepted = self.accepted_in(stills)
            ending += [
                m for m in self.covered if self.judge_still(m, stills).status != "failed"
            ]
        # Only the animation process can name those on disconnected monitors.
        self.stops_unseen = plan.releases_all and not self.before.motion.known
        if ending or self.stops_unseen:
            ending = None if self.stops_unseen else ending
            self.stopped = motion.stop_motion(ending, self.motion_deadline(motion.stop_seconds()))
        if self.files:
            limit = self.motion_deadline(motion.start_seconds(len(self.files)))
            self.started = motion.start_motion(self.files, plan.renderer, limit)
        self.recall_animations()
        for monitor in plan.beneath:
            # Without the animation this would replace the visible wallpaper by an intermediate one.
            if monitor not in self.files or self.started.results[monitor].ok:
                self.restore_beneath(monitor)

        after = self.outcome.seen_after = observe_all(self.budget)
        self.outcome.animations_left = self.animations_left(after)
        self.outcome.accepted |= self.accepted_in(after.stills)
        releases = plan.releases
        if plan.releases_all:
            left = after.animations() or {}
            releases = list(dict.fromkeys([*releases, *self.stopped.results, *left]))
            if not releases:
                reason = self.stopped.error or after.motion_error()
                raise WallpaperError(reason or "No connected monitors were found")
        self.outcome.results = [
            *(self.judge_visible_still(m) for m in self.stills),
            *(self.judge_animation(m) for m in self.files),
            *(self.judge_beneath(m) for m in plan.beneath if m not in self.files),
            *(self.judge_release(m) for m in releases),
            *(MonitorResult(m, "failed", error=reason) for m, reason in plan.postponed.items()),
            *(MonitorResult(m, "skipped", error=reason) for m, reason in plan.skipped.items()),
        ]
        # In the planned order, with the others at the end.
        order = {monitor: index for index, monitor in enumerate(plan.assignments)}
        self.outcome.results.sort(key=lambda result: order.get(result.monitor, len(order)))

    def send_still(self, monitor: str, assignment: Assignment) -> None:
        if self.before.stills is None:
            self.errors[monitor] = self.before.still_error
            return
        self.outcome.written[monitor] = assignment
        self.errors[monitor] = send_wallpaper(monitor, assignment, self.budget)

    def accepted_in(self, stills: Mapping[str, str] | None) -> set[str]:
        return {
            monitor
            for monitor, still in self.outcome.written.items()
            if (stills or {}).get(monitor) == still.path
            and (self.errors[monitor] is None or self.before.still(monitor) != still.path)
        }

    def restore_beneath(self, monitor: str) -> None:
        # Starting an animation takes seconds, in which another program can have set a wallpaper.
        try:
            now = get_active(self.budget.next_call_timeout()).get(monitor, "")
        except HyprctlError as error:
            self.errors[monitor] = str(error)
            return
        beneath = self.plan.beneath[monitor]
        if now == beneath.expected:
            self.send_still(monitor, beneath.still)
        else:
            self.outcome.preserved.add(monitor)

    def recall_animations(self) -> None:
        """Complete the first look, where it was in doubt, with what the change itself found."""
        results = {**self.stopped.results, **self.started.results}
        recalled = {
            monitor: result.previous
            for monitor, result in results.items()
            if result.previous and self.before.doubt(monitor)
        }
        self.before = self.outcome.seen_before = replace(self.before, recalled=recalled)

    def motion_deadline(self, seconds: float) -> float:
        final = MOTION_QUERY_SECONDS + 2 * self.budget.call_timeout
        final += 2 * self.budget.call_timeout * len(self.plan.beneath)
        return min(time.monotonic() + seconds, self.budget.deadline - final)

    def animations_left(self, after: Observation) -> dict[str, MotionAssignment | None]:
        """What plays now, from the reply to the change if asking again failed."""
        results = {**self.stopped.results, **self.started.results}
        monitors = [*self.stills, *self.files, *self.plan.releases, *self.plan.beneath]
        left = {
            # What remains of a failed animation is about to go, and no change to take back.
            m: None if result.current and result.current.accepted is False else result.current
            for m, result in results.items()
            if result.status != "unknown"
        }
        return left | {m: after.animation(m) for m in monitors if not after.doubt(m)}

    # Judging ----------------------------------------------------------------

    def judge_still(self, monitor: str, stills: Mapping[str, str] | None) -> MonitorResult:
        """Judge the still alone, whatever covers it."""
        assignment, command_error = self.stills[monitor], self.errors[monitor]
        observed = stills.get(monitor) if stills is not None else None
        # "" is an observation too: the monitor lost its wallpaper. None means unknown.
        changed = observed is not None and observed != (self.before.still(monitor) or "")
        matches = observed == assignment.path
        if matches and command_error is None:
            status, error = "confirmed", None
        elif matches and changed:
            status, error = "unconfirmed", f"changed without confirmation ({command_error})"
        elif command_error is not None:
            status, error = "failed", command_error
        elif stills is None:
            status, error = "failed", "hyprpaper did not report its active wallpapers afterwards"
        elif changed:
            shown = observed or "no wallpaper"
            status, error = "failed", f"hyprctl reported success but the monitor now shows {shown}"
        else:
            status, error = "failed", "hyprctl reported success but the wallpaper did not change"
        return MonitorResult(
            monitor=monitor,
            status=status,
            requested_path=assignment.path,
            observed_path=observed,
            fit_mode=assignment.fit_mode,
            changed=changed,
            error=error,
        )

    def judge_visible_still(self, monitor: str) -> MonitorResult:
        """Judge a still by what is visible, also where no animation was expected.

        One that was started for another monitor can end up on this one.
        """
        after = self.outcome.seen_after
        result = self.judge_still(monitor, after.stills)
        still_changed = result.changed
        result.observed_path = after.shown(monitor)
        result.changed = self.visibly_changed(monitor)
        if after.stills is None and monitor in self.outcome.accepted:
            # Seen before the animation ended.
            result.status = "unconfirmed"
            result.error = f"changed without confirmation ({result.error})"
        if result.status == "failed":
            return result
        stopped = self.stopped.results.get(monitor)
        doubt = after.doubt(monitor)
        reason = (stopped.error if stopped else "") or self.stopped.error or doubt
        name = os.path.basename(result.requested_path or "")
        if doubt:
            result.status = "failed" if monitor in self.covered else "unconfirmed"
            result.changed = still_changed
            result.error = f"{name} was set, but an animation may still cover it: {reason}"
        elif after.animation(monitor) is not None:
            result.status = "failed"
            result.error = f"{name} was set, but an animation covers it: {reason or 'it did not end'}"
        elif stopped is not None and not stopped.ok:
            result.status = "unconfirmed"
            result.error = f"changed without confirmation ({reason})"
        return result

    def judge_animation(self, monitor: str) -> MonitorResult:
        file, after = self.files[monitor], self.outcome.seen_after
        started = self.started.results.get(monitor) or MotionResult(monitor, "unknown")
        wanted = MotionAssignment(file.path, file.kind, file.fit_mode)
        now = after.animation(monitor)
        matches = now == wanted and now.visible is True
        changed = self.visibly_changed(monitor)
        reason = started.error or self.started.error
        doubt = after.doubt(monitor)
        if now == wanted and now.visible is None:
            doubt = after.motion.error or "the compositor did not answer"
        if matches and started.ok:
            status, error = "confirmed", None
        elif matches and changed:
            status, error = "unconfirmed", f"changed without confirmation ({reason})"
        elif started.ok and doubt:
            status = "unconfirmed"
            error = f"started, but it is unknown whether it is shown ({doubt})"
        elif started.ok and now is not None:
            status, error = "failed", f"The animation runs, but it is not shown on {monitor}"
        elif started.ok:
            status = "failed"
            error = after.motion.ended.get(monitor) or "The animation ended right after it started"
        else:
            status, error = "failed", reason or "The animation did not start"
        if status == "confirmed" and (still_error := self.beneath_error(monitor)):
            status, error = "unconfirmed", still_error
        return MonitorResult(
            monitor, status, file.path, after.shown(monitor), file.fit_mode, changed, error
        )

    def judge_beneath(self, monitor: str) -> MonitorResult:
        """Judge a still restored below an animation that stays."""
        after = self.outcome.seen_after
        animation, now = self.before.animation(monitor), after.animation(monitor)
        status, error = "confirmed", None
        doubt = after.doubt(monitor)
        if doubt or (now == animation and now is not None and now.visible is None):
            reason = doubt or after.motion.error or "the compositor did not answer"
            status, error = "failed", f"it is unknown whether the animation is shown: {reason}"
        elif now != animation or now is None or now.visible is False:
            status = "failed"
            error = after.motion.ended.get(monitor) or "The animation is not shown any more"
        elif error := self.beneath_error(monitor):
            status = "failed"
        elif monitor in self.outcome.preserved:
            return MonitorResult(monitor, "skipped", error="its wallpaper was changed since")
        return MonitorResult(
            monitor,
            status,
            animation.path if animation else None,
            after.shown(monitor),
            animation.fit_mode if animation else None,
            self.visibly_changed(monitor),
            error,
        )

    def beneath_error(self, monitor: str) -> str | None:
        if monitor not in self.plan.beneath or monitor in self.outcome.preserved:
            return None
        assignment = self.plan.beneath[monitor].still
        reason = self.errors.get(monitor)
        if reason is None and self.outcome.seen_after.still(monitor) != assignment.path:
            reason = "hyprpaper does not report it"
        name = os.path.basename(assignment.path)
        return f"{name} was not restored below the animation: {reason}" if reason else None

    def judge_release(self, monitor: str) -> MonitorResult:
        after = self.outcome.seen_after
        stopped = self.stopped.results.get(monitor)
        doubt, animation = after.doubt(monitor), after.animation(monitor)
        # Without a result of its own, a monitor shares the failure of a stop that named none.
        stop_ok = stopped.ok if stopped else not (self.stops_unseen and self.stopped.error)
        status, error = "confirmed", None
        if doubt or animation is not None or not stop_ok:
            status = "failed" if animation or (doubt and not stop_ok) else "unconfirmed"
            reason = (stopped.error if stopped else "") or self.stopped.error or doubt
            error = reason or "The animation did not end"
        played = self.before.animation(monitor) is not None
        gone = not doubt and animation is None
        return MonitorResult(
            monitor, status, None, after.shown(monitor), None, played and gone, error
        )

    def visibly_changed(self, monitor: str) -> bool:
        """Whether another file is visible, or the same animation with another fit."""
        before, after = self.before, self.outcome.seen_after
        shown = after.shown(monitor)
        if shown is None:
            return False
        if before.shown(monitor) is None:
            # An unknown layer is no evidence of a change, so only the other one counts.
            still_changed = before.still(monitor) != after.still(monitor)
            return still_changed or after.animation(monitor) is not None
        if before.shown(monitor) != shown:
            return True
        return before.animation(monitor) != after.animation(monitor)


# Actions --------------------------------------------------------------------


def apply_wallpapers(
    assignments: Mapping[str, str],
    fit_mode: str,
    *,
    call_timeout: float = CALL_TIMEOUT,
) -> ApplyOutcome:
    """Apply ``{monitor or "all": path}`` with one fit mode.

    ``"all"`` means the monitors connected at apply time. An entry for a named
    monitor takes precedence over it.
    """
    budget = Budget(call_timeout)
    files: dict[str, Checked] = {}
    try:
        validate_fit_mode(fit_mode)
        if not assignments:
            raise WallpaperValidationError("No target monitor was given")
        if any(is_motion(path) for path in assignments.values()):
            allow_motion(budget)
        budget.scale_to_connected()
        with FileChecker(budget) as checker:
            for path in dict.fromkeys(assignments.values()):
                files[path] = checker.check(path, fit_mode)
    except WallpaperError as error:
        return rejected(str(error), budget)

    def planner(snapshot: Snapshot, _budget: Budget) -> Plan:
        planned: dict[str, Checked] = {}
        for target in sorted(assignments, key=lambda name: name != ALL_MONITORS):
            for monitor in resolve_targets(target, snapshot.names):
                planned[monitor] = files[assignments[target]]
        chosen = files[next(iter(assignments.values()))].path
        return Plan(planned, chosen_path=chosen, renderer=checker.renderer)

    return apply_plan(planner, budget)


def stop_animation(target: str) -> ApplyOutcome:
    """End the app's animation on a monitor or on ``"all"``, which reveals the still there.

    Works without hyprpaper, and succeeds if nothing was playing. ``"all"`` includes
    monitors that were disconnected, as long as something is left of their animations.
    """

    def planner(snapshot: Snapshot, _budget: Budget) -> Plan:
        seen = snapshot.observation
        monitors = resolve_targets(target, snapshot.names) if snapshot.names else []
        if target == ALL_MONITORS:
            monitors = list(dict.fromkeys([*monitors, *(seen.animations() or {})]))
        # If the look failed, the stop itself still finds what plays on disconnected monitors.
        if not monitors and (target != ALL_MONITORS or seen.motion.known):
            raise WallpaperError("No connected monitors were found")
        playing = [name for name in monitors if seen.doubt(name) or seen.animation(name)]
        if target == ALL_MONITORS and playing:
            monitors = playing
        return Plan(releases=monitors, releases_all=target == ALL_MONITORS)

    budget = Budget()
    # Before the wait for the lock, which another action with animations can hold for long.
    allow_motion(budget)
    return apply_plan(planner, budget, allow_no_monitors=True)
