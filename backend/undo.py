"""The picker's session: applies wallpapers and remembers how to take that back."""

from __future__ import annotations

from dataclasses import dataclass, replace

from backend import coordinator
from backend.coordinator import ApplyOutcome
from backend.hyprpaper import Assignment, Budget
from backend.layers import allow_motion
from backend.media import MediaUnavailableError
from backend.motion import MotionAssignment
from backend.picks import Beneath, FileChecker, Plan, Snapshot
from backend.raster import ApplyDeadlineError, WallpaperValidationError
from backend.saved_wallpapers import Saved

MAX_UNDO_DEPTH = 50


@dataclass(frozen=True)
class LayerChange:
    """What one action changed on one monitor.

    ``still_before`` is None if there was no still or it was unknown, so that
    none can be restored. ``still_after`` is the path that the app left there, or
    None if unknown. A restored still may only replace this one. ``wrote_still``
    is whether the app replaced the still, and not some other program.
    ``uncertain`` means that an undo has tried to restore the animation and did
    not see it afterwards. ``involved_motion`` keeps the rules for animations where
    neither field names one, such as after a still replaced a failed one.
    """

    still_before: Assignment | None
    still_after: str | None
    animation_before: MotionAssignment | None = None
    animation_after: MotionAssignment | None = None
    wrote_still: bool = True
    uncertain: bool = False
    involved_motion: bool = False

    @property
    def has_motion(self) -> bool:
        animations = (self.animation_before, self.animation_after)
        return self.involved_motion or animations != (None, None)

    @property
    def reverts_something(self) -> bool:
        restores_still = self.wrote_still and self.still_before is not None
        return restores_still or self.animation_before != self.animation_after


Entry = dict[str, LayerChange]


class ApplySession:
    """Applies wallpapers and owns the in-memory Undo stack.

    Not thread-safe: only the apply worker may use it.
    """

    def __init__(self) -> None:
        self._undo: list[Entry] = []
        # listactive does not report fit modes, so remember those applied in this session.
        self._applied: dict[str, Assignment] = {}
        # The still that was saved when _applied was last known to be the newest. If another one is
        # saved now, another process has set it since.
        self._saved_then: dict[str, Assignment | None] = {}

    @property
    def undo_depth(self) -> int:
        return len(self._undo)

    def apply(self, target: str, path: str, fit_mode: str) -> ApplyOutcome:
        return self._remember(coordinator.apply_wallpapers({target: path}, fit_mode))

    def random(self, target: str, candidates: list[str], fit_mode: str) -> ApplyOutcome:
        planner = coordinator.random_planner(candidates, target, fit_mode)
        return self._remember(coordinator.apply_plan(planner, coordinator.budget_for(candidates)))

    def shuffle(self, candidates: list[str], fit_mode: str) -> ApplyOutcome:
        planner = coordinator.shuffle_planner(candidates, fit_mode)
        return self._remember(coordinator.apply_plan(planner, coordinator.budget_for(candidates)))

    def stop_animation(self, target: str) -> ApplyOutcome:
        return self._remember(coordinator.stop_animation(target))

    # Remembering ------------------------------------------------------------

    def _remember(self, outcome: ApplyOutcome) -> ApplyOutcome:
        entry = {}
        for result in outcome.results:
            change = self._change_of(result.monitor, outcome)
            if change is not None:
                entry[result.monitor] = change
        if entry:
            self._undo = [*self._undo, entry][-MAX_UNDO_DEPTH:]
        self._remember_fit_modes(outcome)
        return outcome

    def _change_of(self, monitor: str, outcome: ApplyOutcome) -> LayerChange | None:
        """Compare the layers before and after. Returns None if nothing can be taken back."""
        before = outcome.seen_before
        path_before, path_after = before.still(monitor), outcome.still_left(monitor)
        still_before = (
            Assignment(path_before, self._fit_mode_of(monitor, path_before, outcome.saved_before))
            if path_before
            else None
        )
        animation_before = before.animation(monitor)
        animation_after = outcome.animations_left.get(monitor, animation_before)
        written = outcome.written.get(monitor)
        wrote_still = (
            written is not None
            and path_after is not None
            and (path_after or None) != (path_before or None)
        )
        covered = monitor in outcome.covered
        if (animation_before or animation_after or covered) and path_after and wrote_still:
            # Any other path came from another program, and nothing shows that ours was there.
            wrote_still = path_after == written.path
        if animation_before != animation_after and written and path_after == written.path:
            # Only then is a new fit of the same still worth an entry of its own.
            wrote_still = monitor in outcome.accepted and written != still_before
        change = LayerChange(
            still_before,
            path_after,
            animation_before,
            animation_after,
            wrote_still,
            involved_motion=covered,
        )
        return change if change.reverts_something else None

    def _remember_fit_modes(self, outcome: ApplyOutcome) -> None:
        for monitor, still in self._saved_then.items():
            if _saved_still(outcome.saved_before, monitor) == still:
                self._saved_then[monitor] = _saved_still(outcome.saved_after, monitor)
        for monitor in outcome.accepted:
            self._applied[monitor] = outcome.written[monitor]
            self._saved_then[monitor] = _saved_still(outcome.saved_after, monitor)

    def _fit_mode_of(self, monitor: str, path: str, saved: Saved | None = None) -> str:
        applied, still = self._applied.get(monitor), _saved_still(saved or {}, monitor)
        is_newest = still == self._saved_then.get(monitor)
        for known in (applied, still) if is_newest else (still, applied):
            if known and known.path == path:
                return known.fit_mode
        return "cover"

    # Taking back ------------------------------------------------------------

    def undo(self) -> ApplyOutcome:
        if not self._undo:
            return coordinator.rejected("Nothing to undo")
        entry = self._undo[-1]
        attempt = _Attempt(entry)
        budget = Budget()
        if any(change.has_motion for change in entry.values()):
            allow_motion(budget)
        outcome = coordinator.apply_plan(attempt.plan, budget, allow_no_monitors=True)
        self._remember_fit_modes(outcome)
        # Without results nothing was attempted and the whole entry is still valid.
        if not outcome.results:
            return outcome
        remaining: Entry = {}
        for result in outcome.results:
            left = attempt.left_over(result, outcome)
            if left is not None:
                remaining[result.monitor] = left
        for monitor, change in attempt.unusable.items():
            self._fold(monitor, change)
        if remaining:
            self._undo[-1] = remaining
        else:
            self._undo.pop()
        return outcome

    def _fold(self, monitor: str, change: LayerChange) -> None:
        """Let the next older entry undo this change as well, since it cannot be undone alone.

        Otherwise that entry would take the wallpaper of this one for somebody else's.
        """
        for index in range(len(self._undo) - 2, -1, -1):
            older = self._undo[index].get(monitor)
            if older is None:
                continue
            joined = _join(older, change)
            if joined.reverts_something:
                self._undo[index] = {**self._undo[index], monitor: joined}
            else:
                rest = {name: item for name, item in self._undo[index].items() if name != monitor}
                self._undo[index : index + 1] = [rest] if rest else []
            return


def _saved_still(saved: Saved, monitor: str) -> Assignment | None:
    row = saved.get(monitor)
    return row.still if row else None


def _join(older: LayerChange, newer: LayerChange) -> LayerChange:
    """Combine two changes of a monitor, of which the newer one cannot be undone."""
    base = older.still_before if older.wrote_still else None
    if newer.wrote_still and newer.has_motion:
        # Unless the newer change replaced the still of the older one, what it replaced came from
        # another program and is what must return. If that still is the unusable file, undoing
        # the older change says so again and leaves the current one.
        replaced = newer.still_before.path if newer.still_before else ""
        if base is None or older.still_after != replaced:
            base = newer.still_before
    knows_still = newer.wrote_still or not older.wrote_still
    return replace(
        older,
        still_before=base,
        still_after=newer.still_after if knows_still else older.still_after,
        animation_after=newer.animation_after,
        wrote_still=base is not None,
        uncertain=False,
        involved_motion=older.has_motion or newer.has_motion,
    )


class _Attempt:
    """One try to undo an entry, and what is left of it afterwards."""

    def __init__(self, entry: Entry):
        self.entry = entry
        # Changes whose earlier file can never be shown again.
        self.unusable: dict[str, LayerChange] = {}
        self.planned = Plan()

    def plan(self, snapshot: Snapshot, budget: Budget) -> Plan:
        plan = self.planned = Plan()
        self.unusable = {}
        with FileChecker(budget) as checker:
            for monitor, change in self.entry.items():
                if monitor not in snapshot.names:
                    plan.skipped[monitor] = "monitor is no longer connected"
                    continue
                observation = snapshot.observation
                if doubt := observation.doubt(monitor):
                    plan.postponed[monitor] = f"it is unknown whether an animation is playing: {doubt}"
                elif not change.has_motion and observation.animation(monitor) is None:
                    self._plan_still(monitor, change, checker)
                elif reason := _changed_since(monitor, change, snapshot):
                    plan.skipped[monitor] = reason
                else:
                    allow_motion(budget)
                    self._plan_layers(monitor, change, snapshot, checker)
        plan.renderer = checker.renderer
        return plan

    def _plan_still(self, monitor: str, change: LayerChange, checker: FileChecker) -> None:
        prior = change.still_before
        try:
            self.planned.assignments[monitor] = checker.check(prior.path, prior.fit_mode)
        # Running out of time says nothing about the file, so that error
        # ends the undo and keeps the entry.
        except WallpaperValidationError as error:
            self.planned.skipped[monitor] = str(error)
            self.unusable[monitor] = change

    def _plan_layers(
        self, monitor: str, change: LayerChange, snapshot: Snapshot, checker: FileChecker
    ) -> None:
        plan, observation = self.planned, snapshot.observation
        current = observation.still(monitor)
        prior, still = change.animation_before, None
        restores_still = change.wrote_still and change.still_before is not None
        if restores_still and current is None:
            plan.postponed[monitor] = observation.still_error
            return
        playing = observation.animation(monitor)
        # An undo can have tried already, so this may not be what the entry says.
        seen = replace(change, animation_after=playing)
        hidden = playing is not None and playing.visible is False
        # The still is visible then. Starting the animation again must not cover a foreign one.
        foreign = None not in (current, change.still_after) and current != change.still_after
        if hidden and prior == playing and foreign:
            plan.skipped[monitor] = "its wallpaper was changed since"
            return
        start = None
        try:
            if prior is not None and (prior != playing or hidden):
                start = checker.check(prior.path, prior.fit_mode)
        # Comes first, because it is a kind of WallpaperValidationError that may pass.
        except (MediaUnavailableError, ApplyDeadlineError) as error:
            plan.postponed[monitor] = str(error)
            return
        except WallpaperValidationError as error:
            plan.skipped[monitor] = str(error)
            self.unusable[monitor] = seen
            return
        unseen = ""
        if start is None and playing is not None and prior == playing and playing.visible is None:
            reason = observation.motion.error or "the compositor did not answer"
            unseen = f"it is unknown whether the animation is shown: {reason}"
        # A still that another program set meanwhile stays.
        if restores_still and current == change.still_after:
            try:
                still = checker.check(change.still_before.path, change.still_before.fit_mode)
            except ApplyDeadlineError as error:
                plan.postponed[monitor] = str(error)
                return
            except WallpaperValidationError as error:
                if unseen:
                    plan.postponed[monitor] = unseen
                    return
                if start is None and prior == playing:
                    # The still was all that was left to restore.
                    plan.skipped[monitor] = str(error)
                    self.unusable[monitor] = seen
                    return
                plan.notes.append(f"The earlier still of {monitor} cannot be restored: {error}")
        if start is not None:
            plan.assignments[monitor] = start
        if prior is not None and still is not None:
            plan.beneath[monitor] = Beneath(still, change.still_after)
        elif still is not None:
            # Set first and revealed by the end of the animation.
            plan.assignments[monitor] = still
        elif prior is None:
            plan.releases.append(monitor)
        elif unseen:
            plan.postponed[monitor] = unseen
        elif start is None:
            if restores_still and current != change.still_before.path:
                plan.skipped[monitor] = "its wallpaper was changed since"
            else:
                plan.skipped[monitor] = "it was restored already"
                plan.restored.add(monitor)

    def left_over(
        self, result: coordinator.MonitorResult, outcome: ApplyOutcome
    ) -> LayerChange | None:
        """Return what a retry still has to do on this monitor, or None."""
        monitor, change = result.monitor, self.entry[result.monitor]
        # Skipped monitors can never be restored, so only real failures stay for a retry.
        if result.status == "skipped":
            return None
        if monitor in self.planned.postponed:
            return change
        after = outcome.seen_after
        assignment = self.planned.assignments.get(monitor)
        if not change.has_motion:
            return None if after.still(monitor) == assignment.path else change
        has_still = monitor in self.planned.beneath or isinstance(assignment, Assignment)
        still_done = not has_still or monitor in outcome.accepted | outcome.preserved
        animation = outcome.animations_left.get(monitor, change.animation_after)
        now = after.animation(monitor)
        # Equal animations can differ in whether they are visible.
        unseen = now is not None and now == change.animation_before and now.visible is not True
        uncertain = bool(after.doubt(monitor)) or unseen
        if still_done and animation == change.animation_before and not uncertain:
            return None
        return replace(
            change,
            still_after=outcome.still_left(monitor) if still_done else change.still_after,
            animation_after=animation,
            wrote_still=change.wrote_still and not still_done,
            uncertain=uncertain,
        )


def _changed_since(monitor: str, change: LayerChange, snapshot: Snapshot) -> str | None:
    """Return why this monitor must be left alone, or None if it is as the app left it."""
    observation = snapshot.observation
    current, still = observation.animation(monitor), observation.still(monitor)
    restored = change.uncertain and current == change.animation_before
    if current != change.animation_after and not restored:
        if current is None and change.animation_before is None:
            return "the animation has already ended"
        return "its wallpaper was changed since"
    # Below an animation the still is not visible, so its change only matters for the still.
    if current is None and None not in (still, change.still_after) and still != change.still_after:
        return "its wallpaper was changed since"
    return None
