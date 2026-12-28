"""Checks wallpaper files before they are shown, and picks them for Random and Shuffle."""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from backend import motion
from backend.hyprpaper import (
    ALL_MONITORS,
    Assignment,
    Budget,
    HyprctlError,
    Monitor,
    validate_fit_mode,
    validate_wallpaper_path,
)
from backend.layers import CHECK_SECONDS, Observation, allow_motion, check_deadline, involves_motion
from backend.media import STILL, VIDEO, MediaUnavailableError, media_kind
from backend.motion import MotionCapability, MotionFile
from backend.motion_protocol import FIT_OPTIONS
from backend.raster import (
    ApplyDeadlineError,
    RasterDecoder,
    WallpaperError,
    WallpaperValidationError,
)

# A search goes on after a video that takes this long, instead of losing all its time to it.
SEARCH_CHECK_SECONDS = 4.0

Checked = Assignment | MotionFile


@dataclass(frozen=True)
class Snapshot:
    """Monitors and wallpapers read under the apply lock."""

    monitors: list[Monitor]
    observation: Observation

    @property
    def names(self) -> list[str]:
        return [monitor.name for monitor in self.monitors]

    @property
    def active(self) -> dict[str, str]:
        return self.observation.active() or {}


@dataclass(frozen=True)
class Beneath:
    """A still to restore below an animation, if ``expected`` is still the path there."""

    still: Assignment
    expected: str | None


@dataclass
class Plan:
    """What to do on each monitor.

    ``assignments`` hold checked files. ``releases`` end the animation and leave
    the still alone. ``beneath`` are stills to restore under an animation, after
    the one assigned to that monitor started. ``postponed`` could not be
    attempted for a reason that may pass; ``skipped`` never will be.
    ``releases_all`` adds every animation that turns up elsewhere to ``releases``.
    ``restored`` are skipped monitors that were seen to show what was asked for.
    """

    assignments: dict[str, Checked] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    chosen_path: str | None = None
    releases: list[str] = field(default_factory=list)
    releases_all: bool = False
    beneath: dict[str, Beneath] = field(default_factory=dict)
    postponed: dict[str, str] = field(default_factory=dict)
    renderer: str = ""
    restored: set[str] = field(default_factory=set)


Planner = Callable[[Snapshot, Budget], Plan]


def is_motion(path: object) -> bool:
    if not isinstance(path, str) or "\0" in path:
        return False
    return media_kind(os.path.realpath(path)) != STILL


def budget_for(candidates: Iterable[str]) -> Budget:
    """A time limit for picking from these, longer if there are GIFs or videos.

    The planner runs only under the apply lock, too late to allow a longer wait for it.
    """
    budget = Budget()
    if any(is_motion(path) for path in candidates):
        allow_motion(budget)
    return budget


class FileChecker:
    """Checks files within the budget of one action. Starts host tools only when needed."""

    def __init__(self, budget: Budget):
        self._budget = budget
        self._decoder = RasterDecoder()
        self._capability: MotionCapability | None = None
        self._checked: dict[tuple[str, str], MotionFile] = {}
        self._decoded: set[str] = set()

    def __enter__(self) -> FileChecker:
        return self

    def __exit__(self, *exc: object) -> None:
        self._decoder.__exit__(*exc)

    @property
    def capability(self) -> MotionCapability:
        if self._capability is None:
            self._capability = motion.motion_capability()
        return self._capability

    @property
    def renderer(self) -> str:
        """The renderer for the files checked so far; "" if all were stills."""
        return self._capability.renderer if self._capability else ""

    def seconds_left(self) -> float:
        return check_deadline(self._budget) - time.monotonic()

    def check(
        self, path: str, fit_mode: str, reserve: float = 0.0, limit: float = CHECK_SECONDS
    ) -> Checked:
        """Return what can be assigned. Reads each usable file only once.

        Raises WallpaperValidationError for an unusable file, its subclass
        MediaUnavailableError if that is not known, and ApplyDeadlineError.
        """
        if is_motion(path):
            if not self.capability.available:
                raise MediaUnavailableError(self.capability.error)
            key = (os.path.realpath(path), fit_mode)
            if key not in self._checked:
                seconds = min(limit, self.seconds_left() - reserve)
                self._checked[key] = motion.validate_motion_file(path, fit_mode, seconds)
            return self._checked[key]
        canonical = validate_wallpaper_path(path)
        if canonical not in self._decoded:
            self._decoder.validate(canonical, self.seconds_left() - reserve)
            self._decoded.add(canonical)
        return Assignment(canonical, fit_mode)


def resolve_targets(target: object, connected: list[str]) -> list[str]:
    if target == ALL_MONITORS:
        return list(connected)
    if not isinstance(target, str) or not target:
        raise WallpaperValidationError("No target monitor was given")
    if target not in connected:
        raise WallpaperValidationError(
            f"Monitor '{target}' is not connected. Connected: {', '.join(connected)}"
        )
    return [target]


# Random and shuffle ---------------------------------------------------------


def _canonical_pool(candidates: Iterable[str]) -> list[str]:
    """Canonicalize so that a symlink cannot hide an already active wallpaper."""
    return list(dict.fromkeys(os.path.realpath(p) for p in candidates if p and "\0" not in p))


def _usable_pool(
    pool: list[str], fit_mode: str, snapshot: Snapshot, budget: Budget, checker: FileChecker
) -> list[str]:
    """Leave out kinds that cannot be shown now. Raises the reason if nothing is left."""
    reasons: dict[str, str] = {}
    kinds = {media_kind(path) for path in pool}
    if snapshot.observation.stills is None:
        if kinds <= {STILL}:
            raise HyprctlError(snapshot.observation.still_error)
        reasons[STILL] = snapshot.observation.still_error
    if moving := kinds - {STILL}:
        allow_motion(budget)
        if fit_mode not in FIT_OPTIONS:
            reason = f"GIFs and videos do not support the fit mode '{fit_mode}'"
            reasons.update(dict.fromkeys(moving, reason))
        elif not checker.capability.available:
            reasons.update(dict.fromkeys(moving, checker.capability.error))
        elif checker.capability.video_error:
            reasons[VIDEO] = checker.capability.video_error
    usable = [path for path in pool if media_kind(path) not in reasons]
    if pool and not usable:
        distinct = dict.fromkeys(reasons[kind] for kind in sorted(kinds))
        raise WallpaperValidationError("; ".join(distinct))
    return usable


def _shuffled_tiers(tiers: Iterable[Iterable[str]], rng: random.Random) -> list[str]:
    ordered: dict[str, None] = {}
    for tier in tiers:
        paths = list(tier)
        rng.shuffle(paths)
        ordered.update(dict.fromkeys(paths))
    return list(ordered)


def _take_valid(
    paths: list[str],
    count: int,
    fit_mode: str,
    budget: Budget,
    checker: FileChecker,
    reserve_calls: int,
) -> tuple[list[Checked], bool]:
    """Pick up to ``count`` usable wallpapers in order, skipping broken files.

    Returns them and whether time ran out before enough were found. Only the
    apply deadline limits the search, so broken files cannot hide a good one.
    """
    chosen: list[Checked] = []
    last_error: WallpaperError | None = None
    for checked, path in enumerate(paths):
        if len(chosen) == count:
            break
        # Once there is something to apply, keep enough time to send every target monitor's call.
        # The limit of actions with animations contains that time already.
        keep = 0.0
        if chosen and not involves_motion(budget):
            keep = budget.call_timeout * max(1, reserve_calls)
        try:
            if checker.seconds_left() <= keep:
                raise ApplyDeadlineError("no time was left")
            chosen.append(checker.check(path, fit_mode, keep, SEARCH_CHECK_SECONDS))
        except WallpaperValidationError as error:
            last_error = error
        except ApplyDeadlineError as error:
            if is_motion(path) and checker.seconds_left() > keep:
                last_error = error
                continue
            if chosen:
                return chosen, True
            raise ApplyDeadlineError(
                f"Time ran out while looking for a decodable wallpaper, "
                f"after {checked} of {len(paths)} files: {error}"
            ) from error
    if chosen:
        return chosen, False
    if last_error:
        raise WallpaperValidationError(
            f"No decodable wallpaper found: {last_error}"
        ) from last_error
    raise WallpaperValidationError("No wallpapers to choose from")


def random_planner(
    candidates: Iterable[str], target: str, fit_mode: str, rng: random.Random | None = None
) -> Planner:
    """Pick one wallpaper for the target, avoiding what is already shown.

    Preference order: not active on any target, then not active on the focused
    monitor, then anything.
    """
    rng = rng or random.Random()
    pool = _canonical_pool(candidates)

    def planner(snapshot: Snapshot, budget: Budget) -> Plan:
        validate_fit_mode(fit_mode)
        targets = resolve_targets(target, snapshot.names)
        shown = {snapshot.active.get(name) for name in targets}
        focused = snapshot.active.get(_focused_name(snapshot, targets))
        with FileChecker(budget) as checker:
            usable = _usable_pool(pool, fit_mode, snapshot, budget, checker)
            tiers = (
                [path for path in usable if path not in shown],
                [path for path in usable if path != focused],
                usable,
            )
            order = _shuffled_tiers(tiers, rng)
            (file,), _ = _take_valid(order, 1, fit_mode, budget, checker, len(targets))
        return Plan(dict.fromkeys(targets, file), chosen_path=file.path, renderer=checker.renderer)

    return planner


def shuffle_planner(
    candidates: Iterable[str], fit_mode: str, rng: random.Random | None = None
) -> Planner:
    """Give each connected monitor its own wallpaper, reusing only if needed."""
    rng = rng or random.Random()
    pool = _canonical_pool(candidates)

    def planner(snapshot: Snapshot, budget: Budget) -> Plan:
        validate_fit_mode(fit_mode)
        names = snapshot.names
        shown = set(snapshot.active.values())
        with FileChecker(budget) as checker:
            usable = _usable_pool(pool, fit_mode, snapshot, budget, checker)
            order = _shuffled_tiers(([path for path in usable if path not in shown], usable), rng)
            chosen, out_of_time = _take_valid(order, len(names), fit_mode, budget, checker, len(names))
        assignments = {name: chosen[index % len(chosen)] for index, name in enumerate(names)}
        notes = []
        if len(chosen) < len(names):
            found = "checked in time" if out_of_time else "usable"
            notes.append(f"Only {len(chosen)} {found} for {len(names)} monitors, so some repeat")
        focused = _focused_name(snapshot, names)
        return Plan(
            assignments, notes=notes, chosen_path=assignments[focused].path, renderer=checker.renderer
        )

    return planner


def _focused_name(snapshot: Snapshot, targets: list[str]) -> str:
    focused = (m.name for m in snapshot.monitors if m.focused and m.name in targets)
    return next(focused, targets[0])
