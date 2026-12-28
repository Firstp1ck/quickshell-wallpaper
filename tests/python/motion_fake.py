"""An in-process stand-in for backend.motion, for tests of what is built on it."""

import os
from dataclasses import dataclass, field

from backend import motion
from backend.media import media_kind
from backend.motion import (
    MotionAssignment,
    MotionBatch,
    MotionCapability,
    MotionFile,
    MotionResult,
    MotionStatus,
)
from backend.motion_protocol import Session
from backend.raster import WallpaperValidationError


@dataclass(frozen=True)
class Status(MotionStatus):
    unsettled: dict = field(default_factory=dict)


class FakeMotion:
    """Plays animations in a dictionary. The attributes make single steps fail."""

    def __init__(self, monkeypatch):
        self.running = {}
        self.unsettled = {}
        self.capability = MotionCapability("/usr/bin/gslapper-qsw")
        self.status_error = ""
        self.fail_start = {}
        self.fail_stop = {}
        self.invalid = {}  # path to the exception that its check raises
        self.on_change = lambda: None
        self.calls = []
        # The real one rejects the long temporary directories of pytest.
        monkeypatch.setattr(Session, "from_environment", staticmethod(lambda: None))
        monkeypatch.setattr(motion, "motion_capability", lambda: self.capability)
        monkeypatch.setattr(motion, "validate_motion_file", self.validate)
        monkeypatch.setattr(motion, "motion_status", self.status)
        monkeypatch.setattr(motion, "start_motion", self.start)
        monkeypatch.setattr(motion, "stop_motion", self.stop)

    def play(self, monitor, path, fit_mode="cover", visible=True):
        self.running[monitor] = MotionAssignment(path, media_kind(path), fit_mode, visible)

    @property
    def names(self):
        return {monitor: os.path.basename(item.path) for monitor, item in self.running.items()}

    def status(self, deadline=None):
        if self.status_error:
            return Status(None, self.status_error)
        return Status(dict(self.running), unsettled=dict(self.unsettled))

    def validate(self, path, fit_mode, timeout, is_cancelled=None):
        assert timeout > 0
        path = os.path.realpath(path)
        if path in self.invalid:
            raise self.invalid[path]
        if fit_mode not in ("cover", "contain"):
            raise WallpaperValidationError(f"GIFs and videos do not support {fit_mode!r}")
        if not os.path.exists(path):
            raise WallpaperValidationError(f"Cannot read {path}")
        return MotionFile(path, media_kind(path), fit_mode, None)

    def start(self, files, renderer, deadline):
        assert renderer == self.capability.renderer and files
        self.calls.append(("start", *files))
        results = {}
        for monitor, file in files.items():
            before = self.running.get(monitor)
            if error := self.fail_start.get(monitor, ""):
                results[monitor] = MotionResult(monitor, "failed", before, before, error)
                continue
            self.play(monitor, file.path, file.fit_mode)
            results[monitor] = MotionResult(monitor, "confirmed", before, self.running[monitor])
        self.on_change()
        return MotionBatch(results)

    def stop(self, monitors, deadline):
        self.calls.append(("stop", *monitors))
        results = {}
        for monitor in monitors:
            before = self.running.get(monitor)
            if error := self.fail_stop.get(monitor, ""):
                results[monitor] = MotionResult(monitor, "failed", before, before, error)
                continue
            self.running.pop(monitor, None)
            results[monitor] = MotionResult(monitor, "confirmed", before, None)
        self.on_change()
        return MotionBatch(results)
