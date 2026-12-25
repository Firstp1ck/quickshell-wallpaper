"""hyprpaper adapter: validation, monitor queries and confirmed applies.

hyprpaper is the only source of truth for what is on screen. Every apply is
followed by a fresh ``listactive`` query, and a monitor counts as assigned only
when its command exited 0 *and* that query shows the requested path.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import random
import re
import stat
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field

from backend.raster import (
    ApplyDeadlineError,
    RasterDecoder,
    WallpaperError,
    WallpaperValidationError,
)

ALLOWED_FIT_MODES = ("cover", "contain", "tile")
ALL_MONITORS = "all"

CALL_TIMEOUT = 1.5
MIN_DEADLINE = 5.0
DEADLINE_MARGIN = 2.5
LOCK_POLL_INTERVAL = 0.05
LOCK_NAME = "quickshell-wallpaper-apply.lock"


class HyprctlError(WallpaperError):
    """hyprctl was missing, timed out or reported a failure."""


class ApplyLockTimeout(WallpaperError):
    """Another process held the apply lock until our deadline."""


@dataclass(frozen=True)
class Monitor:
    """A connected monitor; ``eff_*`` and ``aspect`` account for rotation."""

    name: str
    focused: bool
    width: int
    height: int
    scale: float
    transform: int
    eff_width: int
    eff_height: int
    aspect: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Assignment:
    path: str
    fit_mode: str


@dataclass(frozen=True)
class Snapshot:
    """Monitors and active wallpapers read under the apply lock."""

    monitors: list[Monitor]
    active: dict[str, str]

    @property
    def names(self) -> list[str]:
        return [monitor.name for monitor in self.monitors]


@dataclass
class Plan:
    assignments: dict[str, Assignment]
    skipped: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    chosen_path: str | None = None


@dataclass
class MonitorResult:
    """Outcome for one monitor.

    ``status`` is ``confirmed`` (exit 0 and observed), ``unconfirmed`` (the
    wallpaper changed as requested but the command did not succeed), ``failed``
    or ``skipped``.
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
    """What was requested and what hyprpaper reports afterwards.

    ``after`` is None only when the final ``listactive`` query failed.
    """

    results: list[MonitorResult] = field(default_factory=list)
    before: dict[str, str] = field(default_factory=dict)
    after: dict[str, str] | None = None
    notes: list[str] = field(default_factory=list)
    chosen_path: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        attempted = [r for r in self.results if r.status != "skipped"]
        return self.error is None and bool(attempted) and all(r.ok for r in attempted)

    @property
    def previous(self) -> dict[str, str | None]:
        """Pre-apply path of each targeted monitor whose assignment changed."""
        return {r.monitor: self.before.get(r.monitor) for r in self.results if r.changed}

    def error_text(self) -> str | None:
        if self.ok:
            return None
        if self.error:
            return self.error
        failures = [f"{r.monitor}: {r.error}" for r in self.results if not r.ok and r.error]
        return "; ".join(failures) or "Nothing was applied"

    def summary(self, verb: str = "Assigned") -> str:
        groups: dict[tuple[str, str], list[str]] = {}
        for result in self.results:
            if result.ok:
                key = (result.requested_path or "", result.fit_mode or "")
                groups.setdefault(key, []).append(result.monitor)
        parts = [
            f"{verb} {os.path.basename(path)} to {', '.join(names)} ({fit.capitalize()})"
            for (path, fit), names in groups.items()
        ]
        parts += [
            f"{r.monitor} {r.status}: {r.error}" for r in self.results if not r.ok and r.error
        ]
        if self.error:
            parts.append(self.error)
        return "; ".join(parts + self.notes)


class Budget:
    """Overall time limit of one apply, including validation and the lock wait."""

    def __init__(self, call_timeout: float = CALL_TIMEOUT, started: float | None = None):
        self.call_timeout = call_timeout
        self.started = time.monotonic() if started is None else started
        self.deadline = self.started + MIN_DEADLINE
        self.scaled = False

    def scale_to(self, monitor_count: int) -> None:
        """Allow time for this many monitors; never shortens the limit."""
        limit = helper_deadline(monitor_count, self.call_timeout)
        self.deadline = max(self.deadline, self.started + limit)
        self.scaled = True

    def scale_to_connected(self) -> None:
        """Query the monitors, so that decoding and the lock wait get the full limit."""
        self.scale_to(len(get_monitors(self.next_call_timeout())))

    def before_final_query(self) -> float:
        """Seconds usable now while keeping one call for the final listactive."""
        return self.deadline - self.call_timeout - time.monotonic()

    def next_call_timeout(self) -> float:
        remaining = min(self.call_timeout, self.before_final_query())
        if remaining <= 0:
            raise HyprctlError("Not attempted: the apply deadline was reached")
        return remaining


Planner = Callable[[Snapshot, Budget], Plan]


def helper_deadline(monitor_count: int, call_timeout: float = CALL_TIMEOUT) -> float:
    return max(MIN_DEADLINE, call_timeout * monitor_count + DEADLINE_MARGIN)


# Validation -----------------------------------------------------------------


def validate_fit_mode(fit_mode: object) -> str:
    if isinstance(fit_mode, str) and fit_mode in ALLOWED_FIT_MODES:
        return fit_mode
    allowed = ", ".join(ALLOWED_FIT_MODES)
    if fit_mode in ("stretch", "fit", "fill"):
        raise WallpaperValidationError(
            f"Fit mode '{fit_mode}' is not supported: hyprpaper 0.8.5 passes stretch from its "
            f"IPC to its renderer under a name the renderer does not know and shows cover "
            f"instead. Use one of: {allowed}"
        )
    raise WallpaperValidationError(f"Unknown fit mode {fit_mode!r}. Use one of: {allowed}")


def validate_wallpaper_path(path: object) -> str:
    """Return the canonical path, or raise if hyprctl could not transport it."""
    if not isinstance(path, str) or not path:
        raise WallpaperValidationError("No wallpaper path was given")
    if "\0" in path:
        raise WallpaperValidationError("Wallpaper path contains a NUL character")
    canonical = os.path.realpath(path)
    for candidate in (path, canonical):
        if candidate != candidate.strip():
            raise WallpaperValidationError(
                f"hyprctl cannot apply a path with leading or trailing whitespace: {candidate!r}"
            )
    for char, name in ((",", "a comma"), ("\n", "a newline"), ("\r", "a carriage return")):
        if char in canonical:
            raise WallpaperValidationError(
                f"hyprctl cannot apply a path containing {name}: {canonical!r}"
            )
    if "/instances" in canonical:
        raise WallpaperValidationError(
            f"hyprctl ignores requests containing '/instances': {canonical}"
        )
    try:
        mode = os.stat(canonical).st_mode
    except OSError as error:
        raise WallpaperValidationError(
            f"Cannot read wallpaper {canonical}: {error.strerror}"
        ) from error
    if not stat.S_ISREG(mode):
        raise WallpaperValidationError(f"Not a regular file: {canonical}")
    if not os.access(canonical, os.R_OK):
        raise WallpaperValidationError(f"Wallpaper is not readable: {canonical}")
    return canonical


# hyprctl --------------------------------------------------------------------


# "[hw]" marks hyprwire, which reports only the errno: 111 is ECONNREFUSED, 2 is ENOENT.
_NOT_CONNECTED = re.compile(
    r"\berr: (111|2)\b|failed to connect|couldn't connect|connection refused|no such file",
    re.IGNORECASE,
)
_IPC_PREFIX = re.compile(r"^(\[hw\] err:|can't send:)\s*")


def _describe_ipc_failure(detail: str) -> str:
    """Explain a transport failure; hyprpaper's own answers are returned unchanged."""
    if _NOT_CONNECTED.search(detail):
        return "hyprpaper IPC error: cannot connect to hyprpaper (is it running?)"
    reason, is_transport = _IPC_PREFIX.subn("", detail)
    return f"hyprpaper IPC error: {reason or 'unknown failure'}" if is_transport else detail


def _hyprctl(args: list[str], timeout: float) -> str:
    try:
        done = subprocess.run(
            ["hyprctl", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise HyprctlError(f"hyprctl timed out after {timeout:.1f}s") from error
    except OSError as error:
        raise HyprctlError(f"Could not run hyprctl: {error.strerror or error}") from error
    stdout = os.fsdecode(done.stdout)
    if done.returncode != 0:
        detail = (os.fsdecode(done.stderr).strip() or stdout.strip()).split("\n")[0]
        if args[0] == "hyprpaper":
            detail = _describe_ipc_failure(detail)
        raise HyprctlError(detail or f"hyprctl exited with status {done.returncode}")
    return stdout


def get_monitors(timeout: float = CALL_TIMEOUT) -> list[Monitor]:
    output = _hyprctl(["-j", "monitors"], timeout)
    try:
        return [_parse_monitor(raw) for raw in json.loads(output) if not raw.get("disabled")]
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise HyprctlError("hyprctl returned an unreadable monitor list") from error


def _parse_monitor(raw: dict) -> Monitor:
    width, height, transform = int(raw["width"]), int(raw["height"]), int(raw.get("transform", 0))
    eff_width, eff_height = (height, width) if transform % 2 == 1 else (width, height)
    return Monitor(
        name=str(raw["name"]),
        focused=bool(raw.get("focused", False)),
        width=width,
        height=height,
        scale=float(raw.get("scale", 1.0)),
        transform=transform,
        eff_width=eff_width,
        eff_height=eff_height,
        aspect=round(eff_width / eff_height, 4) if eff_height else 0.0,
    )


def get_active(timeout: float = CALL_TIMEOUT) -> dict[str, str]:
    """Return ``{monitor: canonical_path}``; the path is "" when none is set."""
    active: dict[str, str] = {}
    for line in _hyprctl(["hyprpaper", "listactive"], timeout).split("\n"):
        monitor, separator, path = line.partition(": ")
        if not separator:
            continue
        # hyprctl reports IPC failures as "can't send: ..." or "[hw] err: ..." on the same stream.
        if path and not path.startswith("/"):
            raise HyprctlError(_describe_ipc_failure(line.strip()))
        active[monitor] = os.path.realpath(path) if path else ""
    return active


def _observe(budget: Budget) -> dict[str, str] | None:
    """Query listactive once within the deadline, and retry once if time remains."""
    first_timeout = min(budget.call_timeout, max(0.05, budget.deadline - time.monotonic()))
    try:
        return get_active(first_timeout)
    except HyprctlError:
        if budget.before_final_query() <= 0:
            return None
    retry_timeout = min(budget.call_timeout, max(0.05, budget.deadline - time.monotonic()))
    with contextlib.suppress(HyprctlError):
        return get_active(retry_timeout)
    return None


# Applying -------------------------------------------------------------------


def rejected(message: str, budget: Budget | None = None) -> ApplyOutcome:
    """Outcome of a request that failed before anything was sent."""
    return ApplyOutcome(error=message, after=_observe(budget or Budget()))


def _runtime_dir() -> str:
    # No fallback to /tmp: another user could hold the lock there, and processes
    # that disagree about the directory would not exclude each other.
    path = os.environ.get("XDG_RUNTIME_DIR")
    if not path:
        raise WallpaperError(
            "XDG_RUNTIME_DIR is not set, so wallpaper changes cannot be coordinated. "
            "Run this inside your login session"
        )
    try:
        info = os.stat(path)
    except OSError as error:
        raise WallpaperError(f"Cannot use XDG_RUNTIME_DIR {path}: {error.strerror}") from error
    if not os.path.isabs(path) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise WallpaperError(f"XDG_RUNTIME_DIR {path} is not a directory owned by you")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise WallpaperError(
            f"XDG_RUNTIME_DIR {path} is writable by other users, so lock files are unsafe"
        )
    return path


@contextlib.contextmanager
def apply_lock(deadline: float) -> Iterator[None]:
    """Hold the cross-process apply lock, or raise once ``deadline`` passes."""
    path = os.path.join(_runtime_dir(), LOCK_NAME)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise WallpaperError(f"Cannot open apply lock {path}: {error.strerror}") from error
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ApplyLockTimeout(
                        "Another wallpaper change is still running; nothing was applied"
                    ) from None
                time.sleep(LOCK_POLL_INTERVAL)
        yield
    finally:
        os.close(fd)


def apply_plan(
    planner: Planner, budget: Budget | None = None, *, allow_no_monitors: bool = False
) -> ApplyOutcome:
    """Build a plan from a fresh snapshot, apply it and reconcile the result.

    Without connected monitors this fails, unless ``allow_no_monitors`` lets the
    planner handle an empty snapshot.

    Never raises WallpaperError: failures are reported in the outcome together
    with the wallpapers hyprpaper shows afterwards.
    """
    budget = budget or Budget()
    outcome = ApplyOutcome()
    try:
        if not budget.scaled:
            budget.scale_to_connected()
        with apply_lock(budget.deadline - budget.call_timeout):
            _apply_locked(planner, budget, outcome, allow_no_monitors)
    except WallpaperError as error:
        outcome.error = str(error)
        outcome.after = _observe(budget)
    return outcome


def _apply_locked(
    planner: Planner, budget: Budget, outcome: ApplyOutcome, allow_no_monitors: bool
) -> None:
    # The count from before the lock wait may be outdated by now.
    monitors = get_monitors(budget.next_call_timeout())
    if not monitors and not allow_no_monitors:
        raise WallpaperError("No connected monitors were found")
    budget.scale_to(len(monitors))
    if not monitors and allow_no_monitors:
        # With zero connected monitors, let Undo skip and clear stale entries even if listactive fails.
        active = _observe(budget) or {}
    else:
        active = get_active(budget.next_call_timeout())
    snapshot = Snapshot(monitors, active)
    outcome.before = snapshot.active

    plan = planner(snapshot, budget)
    outcome.notes = plan.notes
    outcome.chosen_path = plan.chosen_path

    command_errors = {
        monitor: _send_wallpaper(monitor, assignment, budget)
        for monitor, assignment in plan.assignments.items()
    }
    outcome.after = _observe(budget)
    outcome.results = [
        _reconcile(monitor, plan.assignments[monitor], error, outcome)
        for monitor, error in command_errors.items()
    ]
    outcome.results += [
        MonitorResult(monitor, "skipped", error=reason) for monitor, reason in plan.skipped.items()
    ]


def _send_wallpaper(monitor: str, assignment: Assignment, budget: Budget) -> str | None:
    """Send one assignment and return the error text, or None on exit 0."""
    request = f"{monitor}, {assignment.path}, {assignment.fit_mode}"
    try:
        _hyprctl(["hyprpaper", "wallpaper", request], budget.next_call_timeout())
    except HyprctlError as error:
        return str(error)
    return None


def _reconcile(
    monitor: str, assignment: Assignment, command_error: str | None, outcome: ApplyOutcome
) -> MonitorResult:
    observed = outcome.after.get(monitor) if outcome.after is not None else None
    # "" is an observation too: the monitor lost its wallpaper. None means unknown.
    changed = observed is not None and observed != (outcome.before.get(monitor) or "")
    matches = observed == assignment.path
    if matches and command_error is None:
        status, error = "confirmed", None
    elif matches and changed:
        status, error = "unconfirmed", f"changed without confirmation ({command_error})"
    elif command_error is not None:
        status, error = "failed", command_error
    elif outcome.after is None:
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
    try:
        validate_fit_mode(fit_mode)
        if not assignments:
            raise WallpaperValidationError("No target monitor was given")
        canonical = {path: validate_wallpaper_path(path) for path in set(assignments.values())}
        budget.scale_to_connected()
        with RasterDecoder() as decoder:
            for path in set(canonical.values()):
                decoder.validate(path, budget.before_final_query())
    except WallpaperError as error:
        return rejected(str(error), budget)

    def planner(snapshot: Snapshot, _budget: Budget) -> Plan:
        planned: dict[str, Assignment] = {}
        for target in sorted(assignments, key=lambda name: name != ALL_MONITORS):
            for monitor in resolve_targets(target, snapshot.names):
                planned[monitor] = Assignment(canonical[assignments[target]], fit_mode)
        return Plan(planned, chosen_path=canonical[next(iter(assignments.values()))])

    return apply_plan(planner, budget)


# Random and shuffle ---------------------------------------------------------


def _canonical_pool(candidates: Iterable[str]) -> list[str]:
    """Canonicalize so that a symlink cannot hide an already active wallpaper."""
    return list(dict.fromkeys(os.path.realpath(p) for p in candidates if p and "\0" not in p))


def _shuffled_tiers(tiers: Iterable[Iterable[str]], rng: random.Random) -> list[str]:
    ordered: dict[str, None] = {}
    for tier in tiers:
        paths = list(tier)
        rng.shuffle(paths)
        ordered.update(dict.fromkeys(paths))
    return list(ordered)


def _take_valid(
    paths: list[str], count: int, budget: Budget, *, reserve_calls: int = 1
) -> tuple[list[str], bool]:
    """Pick up to ``count`` decodable wallpapers in order, skipping broken files.

    Returns them and whether time ran out before enough were found. Only the
    apply deadline limits the search, so broken files cannot hide a good one.
    """
    chosen: list[str] = []
    last_error: WallpaperError | None = None
    with RasterDecoder() as decoder:
        for checked, path in enumerate(paths):
            if len(chosen) == count:
                break
            # Once there is something to apply, keep enough time to send every target monitor's call.
            reserve = budget.call_timeout * max(1, reserve_calls) if chosen else 0
            try:
                if budget.before_final_query() <= reserve:
                    raise ApplyDeadlineError("no time was left")
                canonical = validate_wallpaper_path(path)
                decoder.validate(canonical, budget.before_final_query() - reserve)
                chosen.append(canonical)
            except WallpaperValidationError as error:
                last_error = error
            except ApplyDeadlineError as error:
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
        focused = _focused_name(snapshot, targets)
        order = _shuffled_tiers(
            (
                [path for path in pool if path not in shown],
                [path for path in pool if path != snapshot.active.get(focused)],
                pool,
            ),
            rng,
        )
        (path,), _ = _take_valid(order, 1, budget, reserve_calls=len(targets))
        return Plan({name: Assignment(path, fit_mode) for name in targets}, chosen_path=path)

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
        order = _shuffled_tiers(([path for path in pool if path not in shown], pool), rng)
        chosen, out_of_time = _take_valid(order, len(names), budget, reserve_calls=len(names))
        assignments = {
            name: Assignment(chosen[index % len(chosen)], fit_mode)
            for index, name in enumerate(names)
        }
        notes = []
        if len(chosen) < len(names):
            found = "checked in time" if out_of_time else "usable"
            notes.append(f"Only {len(chosen)} {found} for {len(names)} monitors, so some repeat")
        focused = _focused_name(snapshot, names)
        return Plan(assignments, notes=notes, chosen_path=assignments[focused].path)

    return planner


def _focused_name(snapshot: Snapshot, targets: list[str]) -> str:
    focused = (m.name for m in snapshot.monitors if m.focused and m.name in targets)
    return next(focused, targets[0])
