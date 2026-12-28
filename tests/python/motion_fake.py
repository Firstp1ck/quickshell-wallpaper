"""An in-process stand-in for backend.motion, for tests of what is built on it."""

import os
import uuid

from backend import motion
from backend.media import media_kind
from backend.motion import (
    MotionAssignment,
    MotionCapability,
    MotionFile,
    MotionStatus,
)
from backend.motion_protocol import Session
from backend.raster import WallpaperValidationError


class FakeMotion:
    """Plays animations in a dictionary. The attributes make single steps fail.

    ``status_error`` concerns only separate looks, and ``on_change`` runs after a change was
    judged. ``unsettled`` monitors stay so, whatever is started or stopped there.
    """

    def __init__(self, monkeypatch):
        self.running = {}
        self.unsettled = {}
        self.capability = MotionCapability("/usr/bin/gslapper-qsw")
        self.status_error = ""
        self.fail_start = {}
        self.fail_stop = {}
        self.invalid = {}  # path to the exception that its check raises
        self.on_change = lambda: None
        self.on_look = lambda number: None  # called with 1 for the first look
        self.calls = []
        self.deadlines = []  # of the looks
        # The real one rejects the long temporary directories of pytest.
        monkeypatch.setattr(Session, "from_environment", staticmethod(lambda: None))
        monkeypatch.setattr(motion, "motion_capability", lambda: self.capability)
        monkeypatch.setattr(motion, "validate_motion_file", self.validate)
        monkeypatch.setattr(motion, "motion_status", self.status)
        monkeypatch.setattr(motion, "start_motion", self.start)
        monkeypatch.setattr(motion, "stop_motion", self.stop)

    def play(self, monitor, path, fit_mode="cover", visible=True, request=""):
        self.running[monitor] = MotionAssignment(path, media_kind(path), fit_mode, visible, request)

    @property
    def names(self):
        return {monitor: os.path.basename(item.path) for monitor, item in self.running.items()}

    def status(self, deadline=None):
        self.deadlines.append(deadline)
        self.on_look(len(self.deadlines))
        if self.status_error:
            return MotionStatus(None, self.status_error)
        return self.actual()

    def actual(self):
        return MotionStatus(dict(self.running), unsettled=dict(self.unsettled))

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
        before, request = self.actual(), uuid.uuid4().hex
        for monitor, file in files.items():
            if not self.fail_start.get(monitor):
                self.play(monitor, file.path, file.fit_mode, request=request)
        return self.judge(files, request, before, self.fail_start)

    def stop(self, monitors, deadline):
        self.calls.append(("stop", *(["everything"] if monitors is None else monitors)))
        before = self.actual()
        if monitors is None:
            monitors = [*before.running, *before.unsettled]
        for monitor in monitors:
            if not self.fail_stop.get(monitor):
                self.running.pop(monitor, None)
        return self.judge(monitors, None, before, self.fail_stop)

    def judge(self, monitors, request, before, errors):
        # The real rules, so that tests cannot rely on results that the client never gives.
        batch = motion._batch(monitors, request, before, self.actual(), errors, "")
        self.on_change()
        return batch
