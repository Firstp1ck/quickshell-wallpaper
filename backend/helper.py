"""Persistent JSONL helper behind the picker. See docs/protocol.md.

The main thread reads stdin and only dispatches, so a new scan generation
cancels the old one immediately. Everything that talks to hyprctl, and the
session Undo stack, belongs to the single apply worker.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import queue
import select
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import BinaryIO

from backend import hyprpaper
from backend.hyprpaper import ApplyOutcome, Assignment, Budget, Monitor, Plan, Snapshot
from backend.media import (
    CORRUPT,
    GIF,
    PENDING,
    STILL,
    UNAVAILABLE,
    VIDEO,
    CancelledJobError,
    FileChangedError,
    FileKey,
    MediaCache,
    MediaInfo,
    check_unchanged,
    probe_video,
    render_video_poster,
)
from backend.prefs import PrefsStore
from backend.raster import PROJECT_ROOT, RasterDecoder, WallpaperValidationError
from backend.scanner import (
    ScanError,
    WallpaperItem,
    check_folder,
    file_url,
    media_fields,
    resolve_folder,
    scan_folder,
    shorten_home,
)
from backend.theme import ThemeWatcher
from backend.thumbs import THUMB_SIZE, ThumbnailCache

PROTOCOL_VERSION = 1
MAX_UNDO_DEPTH = 50
THUMB_WORKERS = min(8, max(2, (os.cpu_count() or 4) // 2))
THUMB_IDLE_REAP_SECONDS = 1.5
# Each job runs one ffprobe and one ffmpeg, so a folder of videos must not take every core.
VIDEO_WORKERS = 2
GIF_POSTER_TIMEOUT = 10.0
CANCEL_POLL_SECONDS = 0.05

Emit = Callable[[dict], None]


class RequestError(Exception):
    """A malformed request."""


class EventWriter:
    """Writes one JSON event per line; safe to call from any thread."""

    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._lock = threading.Lock()
        self._closed = False

    def emit(self, event: dict) -> None:
        # ASCII output carries undecodable file names as escaped surrogates.
        line = json.dumps(event, separators=(",", ":")).encode("ascii") + b"\n"
        with self._lock:
            if self._closed:
                return
            try:
                self._stream.write(line)
                self._stream.flush()
            except (BrokenPipeError, ValueError):
                # The picker is gone. Its closed stdin ends the helper.
                self._closed = True


class GenerationGate:
    """Publishes scan and thumbnail events of the open generation only.

    Checking the generation and writing the event happen under one lock. So once
    switch_to() returns, no event of an earlier generation can follow. It may
    have to wait for an event that is being written at that moment.
    """

    def __init__(self, emit: Emit):
        self._emit = emit
        self._pub_lock = threading.Lock()
        self._generation: int | None = None

    def switch_to(self, generation: int | None) -> None:
        with self._pub_lock:
            self._generation = generation

    def emit(self, generation: int, event: dict) -> None:
        with self._pub_lock:
            if generation == self._generation:
                self._emit({**event, "generation": generation})


# Thumbnails -----------------------------------------------------------------


@dataclass(frozen=True)
class ThumbJob:
    path: str
    mtime_ns: int
    size_bytes: int
    kind: str = STILL
    source_key: FileKey | None = None


class _ThumbWorkerProcess:
    """One short-lived subprocess serving backend.thumbs --worker requests."""

    def __init__(self, cache_dir: str):
        self._cache_dir = cache_dir
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def render(self, job: ThumbJob, cancelled: threading.Event) -> tuple[str, str | None]:
        payload = (
            json.dumps(
                {
                    "path": job.path,
                    "mtime_ns": job.mtime_ns,
                    "size_bytes": job.size_bytes,
                    "kind": job.kind,
                    "source_key": job.source_key,
                },
                ensure_ascii=True,
            ).encode("ascii")
            + b"\n"
        )
        with self._lock:
            if job.kind == GIF and cancelled.is_set():
                return "", "Rendering the GIF preview was cancelled"
            proc = self._ensure_started()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(payload)
                proc.stdin.flush()
                if job.kind == GIF and not self._answers_in_time(proc, cancelled):
                    self._stop_locked(kill=True)
                    return "", "Rendering the GIF preview took too long"
                line = proc.stdout.readline()
            except OSError as error:
                self._stop_locked()
                return "", str(error) or type(error).__name__
            if not line:
                self._stop_locked()
                return "", "Thumbnail worker exited unexpectedly"
            answer = json.loads(line)
            return answer.get("thumb", ""), answer.get("error")

    @staticmethod
    def _answers_in_time(proc: subprocess.Popen[bytes], cancelled: threading.Event) -> bool:
        deadline = time.monotonic() + GIF_POSTER_TIMEOUT
        while not cancelled.is_set() and time.monotonic() < deadline:
            if select.select([proc.stdout], [], [], CANCEL_POLL_SECONDS)[0]:
                return True
        return False

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            (sys.executable, "-B", "-u", "-m", "backend.thumbs", "--worker", self._cache_dir),
            cwd=PROJECT_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        return self._proc

    def _stop_locked(self, kill: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if kill:
            proc.kill()
        with contextlib.suppress(OSError):
            if proc.stdin:
                proc.stdin.close()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=0.5)
        with contextlib.suppress(OSError):
            if proc.stdout:
                proc.stdout.close()


@dataclass(frozen=True)
class VideoJob:
    """``info`` is None until the video was probed.

    ``pending`` is whether its row still waits for a ``media_ready``.
    """

    path: str
    source_key: FileKey
    poster: str
    info: MediaInfo | None
    pending: bool
    has_poster: bool = False


class VideoPool:
    """Probes videos and renders their posters, visible ones first.

    Has its own few threads, so slow videos never hold up stills and GIFs. A new
    generation cancels running jobs, which kills and reaps their tools.
    """

    def __init__(
        self,
        cache: ThumbnailCache,
        media_cache: MediaCache,
        gate: GenerationGate,
        workers: int = VIDEO_WORKERS,
    ):
        self._cache = cache
        self._media_cache = media_cache
        self._gate = gate
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="video")
        self._lock = threading.Lock()
        self._generation: int | None = None
        self._cancelled = threading.Event()
        self._pending: dict[str, VideoJob] = {}
        self._urgent: list[str] = []
        self._in_flight = 0
        self._needs_prune = False
        self._rendered: dict[str, VideoJob] = {}

    def reset(self, generation: int | None) -> None:
        with self._lock:
            self._cancelled.set()
            self._cancelled = threading.Event()
            self._generation = generation
            self._pending.clear()
            self._urgent.clear()
            self._rendered.clear()

    def enqueue(self, generation: int, items: list[WallpaperItem]) -> None:
        hits: list[VideoJob] = []
        with self._lock:
            if generation != self._generation:
                return
            for item in items:
                if item.corrupt:
                    continue
                key = item.source_key
                poster = self._cache.poster_path_for(key, VIDEO)
                # A poster outlives the helper but its metadata does not, so a hit may still need a probe.
                has_poster = os.path.exists(poster) and _is_unchanged(key)
                pending = item.metadata_state == PENDING
                info = None if pending else self._media_cache.get(key)
                job = VideoJob(item.path, key, poster, info, pending, has_poster)
                if has_poster:
                    self._cache.touch_if_stale(poster)
                    hits.append(job)
                    if not pending:
                        self._rendered[item.path] = job
                        continue
                self._pending[item.path] = job
                self._executor.submit(self._run_next)
        for job in hits:
            self._emit_thumb(generation, job.path, file_url(job.poster), None)

    def prioritize(self, generation: int, paths: list[str]) -> None:
        with self._lock:
            if generation != self._generation:
                return
            for path in paths:
                job = self._rendered.get(path)
                if job and not os.path.exists(job.poster):
                    del self._rendered[path]
                    self._pending[path] = replace(job, has_poster=False)
                    self._executor.submit(self._run_next)
            self._urgent = list(reversed(paths))

    def shutdown(self) -> None:
        self.reset(None)
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _take(self) -> tuple[int, VideoJob, threading.Event] | None:
        with self._lock:
            if self._generation is None or not self._pending:
                return None
            job = None
            while self._urgent and job is None:
                job = self._pending.pop(self._urgent.pop(), None)
            if job is None:
                job = self._pending.pop(next(iter(self._pending)))
            self._in_flight += 1
            return self._generation, job, self._cancelled

    def _run_next(self) -> None:
        taken = self._take()
        if taken is None:
            return
        generation, job, cancelled = taken
        try:
            self._run(generation, job, cancelled.is_set)
        except CancelledJobError:
            pass
        finally:
            with self._lock:
                self._in_flight -= 1
                prune = self._needs_prune and not self._pending and not self._in_flight
                if prune:
                    self._needs_prune = False
            if prune:
                self._cache.prune()

    def _run(self, generation: int, job: VideoJob, is_cancelled: Callable[[], bool]) -> None:
        info = job.info
        if info is None:
            # Also needed for a row that was ready if the cache has dropped its result since.
            info = self._probe(job.source_key, is_cancelled)
        if job.pending:
            self._gate.emit(
                generation, {"event": "media_ready", "path": job.path, **media_fields(info)}
            )
        if job.pending and info.state == CORRUPT:
            return
        error = None
        if not job.has_poster:
            try:
                if not info.playable:
                    raise RuntimeError(info.error)
                check_unchanged(job.source_key)
                jpeg = render_video_poster(job.path, info, THUMB_SIZE, is_cancelled=is_cancelled)
                check_unchanged(job.source_key)
                self._cache.store(job.poster, jpeg)
            except CancelledJobError:
                raise
            # A full disk or a damaged frame must not affect the other videos.
            except Exception as failure:
                error = str(failure) or type(failure).__name__
        with self._lock:
            if generation == self._generation and error is None:
                self._rendered[job.path] = replace(job, info=info, pending=False, has_poster=True)
            self._needs_prune |= error is None and not job.has_poster
        if not job.has_poster:
            self._emit_thumb(generation, job.path, "" if error else file_url(job.poster), error)

    def _probe(self, key: FileKey, is_cancelled: Callable[[], bool]) -> MediaInfo:
        try:
            check_unchanged(key)
            info = self._media_cache.get(key) or probe_video(key[0], is_cancelled=is_cancelled)
            # The probe opened the path again, so it may have seen a replacement.
            check_unchanged(key)
        except CancelledJobError:
            raise
        except FileChangedError as error:
            return MediaInfo(UNAVAILABLE, error=str(error))
        # Every pending row needs an answer, also when a tool reports something unforeseen.
        except Exception as error:
            traceback.print_exc()
            return MediaInfo(UNAVAILABLE, error=f"Cannot check the video: {error}")
        self._media_cache.put(key, info)
        return info

    def _emit_thumb(self, generation: int, path: str, url: str, error: str | None) -> None:
        self._gate.emit(
            generation, {"event": "thumb_ready", "path": path, "thumb_url": url, "error": error}
        )


def _is_unchanged(key: FileKey) -> bool:
    try:
        check_unchanged(key)
    except FileChangedError:
        return False
    return True


class ThumbnailPool:
    """Renders thumbnails of the current generation, visible ones first.

    Warm cache hits are resolved inline from a directory snapshot without
    spawning worker processes. Cache misses run in short-lived subprocess
    workers (multi-core decode/resize with zero GIL contention) that exit
    automatically when idle or closed so Pillow's C heap is reclaimed by the OS.
    """

    def __init__(self, cache: ThumbnailCache, gate: GenerationGate, workers: int = THUMB_WORKERS):
        self._cache = cache
        self._gate = gate
        self.media_cache = MediaCache()
        self._videos = VideoPool(cache, self.media_cache, gate)
        self._cancelled = threading.Event()
        self._use_subprocesses = isinstance(cache, ThumbnailCache)
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="thumb")
        self._lock = threading.Lock()
        self._generation: int | None = None
        self._pending: dict[str, ThumbJob] = {}
        self._urgent: list[str] = []
        self._in_flight = 0
        self._existing: dict[str, float] = {}
        self._reap_timer: threading.Timer | None = None
        self._worker_local = threading.local()
        self._subprocesses: list[_ThumbWorkerProcess] = []
        self._subprocesses_lock = threading.Lock()
        # Finished jobs of this generation and their files, which prune() may evict later.
        # Failed ones are left out, so that scrolling does not retry broken images.
        self._rendered: dict[str, tuple[ThumbJob, str]] = {}

    def reset(self, generation: int | None) -> None:
        """Drop all queued work and accept only ``generation`` from now on."""
        existing = self._cache.lookup_existing() if (self._use_subprocesses and generation is not None) else {}
        self._videos.reset(generation)
        with self._lock:
            self._cancelled.set()
            self._cancelled = threading.Event()
            self._generation = generation
            self._pending.clear()
            self._urgent.clear()
            self._rendered.clear()
            self._existing = existing
            if self._reap_timer is not None:
                self._reap_timer.cancel()
                self._reap_timer = None
        if generation is None:
            self._reap_idle_workers()
        else:
            self._schedule_reap()

    def enqueue(self, generation: int, items: list[WallpaperItem]) -> None:
        refused = [item for item in items if item.media_error and not item.corrupt]
        items = [item for item in items if not item.media_error]
        videos = [item for item in items if item.media_kind == VIDEO]
        if videos:
            self._videos.enqueue(generation, videos)
        hits: list[tuple[ThumbJob, str]] = []
        with self._lock:
            if generation != self._generation:
                return
            for item in items:
                if item.corrupt or item.media_kind == VIDEO:
                    continue
                still, key = item.media_kind == STILL, item.source_key
                job = ThumbJob(item.path, item.mtime_ns, item.size_bytes, item.media_kind, key)
                if self._use_subprocesses:
                    name = (
                        self._cache.filename_for(item.path, item.mtime_ns, item.size_bytes)
                        if still
                        else self._cache.poster_filename_for(key, item.media_kind)
                    )
                    if name in self._existing and (still or _is_unchanged(key)):
                        target = os.path.join(self._cache.directory, name)
                        try:
                            st = os.stat(target)
                        except FileNotFoundError:
                            self._existing.pop(name, None)
                        else:
                            self._cache.touch_if_stale(target, st.st_mtime)
                            self._rendered[item.path] = (job, target)
                            hits.append((job, target))
                            continue
                self._pending[item.path] = job
                if self._reap_timer is not None:
                    self._reap_timer.cancel()
                    self._reap_timer = None
                self._executor.submit(self._run_next)
        for item in refused:
            self._gate.emit(
                generation,
                {"event": "thumb_ready", "path": item.path, "thumb_url": "", "error": item.media_error},
            )
        for job, target in hits:
            self._gate.emit(
                generation,
                {"event": "thumb_ready", "path": job.path, "thumb_url": file_url(target), "error": None},
            )

    def prioritize(self, generation: int, paths: list[str]) -> None:
        """Render these next, including finished ones whose file was evicted."""
        self._videos.prioritize(generation, paths)
        requeued = False
        with self._lock:
            if generation != self._generation:
                return
            for path in paths:
                job, thumbnail = self._rendered.get(path, (None, ""))
                if job and not os.path.exists(thumbnail):
                    del self._rendered[path]
                    self._existing.pop(os.path.basename(thumbnail), None)
                    self._pending[path] = job
                    if self._reap_timer is not None:
                        self._reap_timer.cancel()
                        self._reap_timer = None
                    self._executor.submit(self._run_next)
                    requeued = True
            # Reversed because _take() pops from the end.
            self._urgent = list(reversed(paths))
        if requeued:
            self.prune_after_queue()

    def prune_after_queue(self) -> None:
        # The executor is first-in first-out, so this runs after the queued thumbnails.
        self._executor.submit(self._cache.prune)

    def shutdown(self) -> None:
        self.reset(None)
        self._videos.shutdown()
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._reap_idle_workers()

    def _get_worker(self) -> _ThumbWorkerProcess:
        worker = getattr(self._worker_local, "proc", None)
        if worker is None:
            worker = _ThumbWorkerProcess(self._cache.directory)
            self._worker_local.proc = worker
            with self._subprocesses_lock:
                self._subprocesses.append(worker)
        return worker

    def _reap_idle_workers(self) -> None:
        with self._lock:
            if self._pending or self._in_flight > 0:
                return
        with self._subprocesses_lock:
            workers = list(self._subprocesses)
        for worker in workers:
            worker.stop()

    def _schedule_reap(self) -> None:
        if not self._use_subprocesses:
            return
        with self._lock:
            if self._pending or self._in_flight > 0:
                return
            if self._reap_timer is not None:
                self._reap_timer.cancel()
            timer = threading.Timer(THUMB_IDLE_REAP_SECONDS, self._reap_idle_workers)
            timer.daemon = True
            self._reap_timer = timer
            timer.start()

    def _take(self) -> tuple[int, ThumbJob, threading.Event] | None:
        with self._lock:
            if self._generation is None or not self._pending:
                return None
            while self._urgent:
                job = self._pending.pop(self._urgent.pop(), None)
                if job:
                    self._in_flight += 1
                    return self._generation, job, self._cancelled
            self._in_flight += 1
            job = self._pending.pop(next(iter(self._pending)))
            return self._generation, job, self._cancelled

    def _run_next(self) -> None:
        # Each submission only stands for "one more job"; which job is decided
        # here, so prioritize() also affects work that was submitted earlier.
        taken = self._take()
        if taken is None:
            return
        generation, job, cancelled = taken
        thumbnail, url, error = "", "", None
        try:
            if self._use_subprocesses:
                thumbnail, error = self._get_worker().render(job, cancelled)
                if thumbnail and not error:
                    url = file_url(thumbnail)
            else:
                thumbnail = self._cache.get_or_create(job.path, job.mtime_ns, job.size_bytes)
                url = file_url(thumbnail)
        # Decoders raise many unrelated types; one bad file must not affect the others.
        except Exception as failure:
            error = str(failure) or type(failure).__name__
        finally:
            with self._lock:
                self._in_flight -= 1
                if url and generation == self._generation:
                    self._rendered[job.path] = job, thumbnail
                    if self._use_subprocesses:
                        self._existing[os.path.basename(thumbnail)] = time.time()
        self._gate.emit(
            generation,
            {"event": "thumb_ready", "path": job.path, "thumb_url": url, "error": error},
        )
        self._schedule_reap()


# Scanning -------------------------------------------------------------------


@dataclass(frozen=True)
class ScanJob:
    generation: int
    folder: str
    subfolders: bool
    include_motion: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


class ScanWorker:
    """Runs only the newest scan; submitting another one cancels it."""

    def __init__(self, thumbs: ThumbnailPool, gate: GenerationGate):
        self._thumbs = thumbs
        self._gate = gate
        self._condition = threading.Condition()
        self._next: ScanJob | None = None
        self._active: ScanJob | None = None
        self._stopping = False
        self._metadata_cache: dict[tuple[str, int, int, int, int, int], tuple[int, int, bool]] = {}
        self._thread = threading.Thread(target=self._run, name="scan", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, job: ScanJob) -> None:
        with self._condition:
            self._cancel_locked()
            self._next = job
            self._condition.notify()

    def cancel(self) -> None:
        with self._condition:
            self._cancel_locked()

    def stop(self) -> None:
        with self._condition:
            self._cancel_locked()
            self._stopping = True
            self._condition.notify()
        self._thread.join()

    def _cancel_locked(self) -> None:
        self._next = None
        if self._active:
            self._active.cancelled.set()

    def _run(self) -> None:
        while True:
            with self._condition:
                self._active = None
                self._condition.wait_for(lambda: self._next or self._stopping)
                if self._stopping:
                    return
                job, self._next = self._next, None
                self._active = job
            self._scan(job)

    def _scan(self, job: ScanJob) -> None:
        def emit(event: str, **fields: object) -> None:
            self._gate.emit(job.generation, {"event": event, **fields})

        def emit_chunk(items: list[WallpaperItem]) -> None:
            emit("scan_chunk", items=[item.to_dict() for item in items])
            self._thumbs.enqueue(job.generation, items)

        folder = job.folder
        try:
            folder = check_folder(job.folder)
            emit(
                "scan_start",
                folder=folder,
                display_dir=shorten_home(folder),
                subfolders=job.subfolders,
            )
            summary = scan_folder(
                folder,
                job.subfolders,
                emit_chunk,
                job.cancelled.is_set,
                metadata_cache=self._metadata_cache,
                include_motion=job.include_motion,
                media_cache=self._thumbs.media_cache,
            )
            if summary is not None:
                emit("scan_done", folder=folder, **summary.to_dict())
                self._thumbs.prune_after_queue()
        except ScanError as error:
            emit("scan_error", folder=folder, error=str(error))
        except Exception as error:
            traceback.print_exc()
            emit("scan_error", folder=folder, error=f"Scan failed: {error}")


# Applying -------------------------------------------------------------------


class ApplySession:
    """Applies wallpapers and owns the in-memory Undo stack.

    Not thread-safe: only the apply worker may use it.
    """

    def __init__(self) -> None:
        self._undo: list[dict[str, Assignment]] = []
        # listactive does not report fit modes, so remember those applied in this session.
        self._applied: dict[str, Assignment] = {}

    @property
    def undo_depth(self) -> int:
        return len(self._undo)

    def apply(self, target: str, path: str, fit_mode: str) -> ApplyOutcome:
        return self._remember(hyprpaper.apply_wallpapers({target: path}, fit_mode))

    def random(self, target: str, candidates: list[str], fit_mode: str) -> ApplyOutcome:
        planner = hyprpaper.random_planner(candidates, target, fit_mode)
        return self._remember(hyprpaper.apply_plan(planner))

    def shuffle(self, candidates: list[str], fit_mode: str) -> ApplyOutcome:
        return self._remember(
            hyprpaper.apply_plan(hyprpaper.shuffle_planner(candidates, fit_mode))
        )

    def undo(self) -> ApplyOutcome:
        if not self._undo:
            return hyprpaper.rejected("Nothing to undo")
        entry = self._undo[-1]

        def planner(snapshot: Snapshot, budget: Budget) -> Plan:
            plan = Plan({})
            decoded: set[str] = set()
            with RasterDecoder() as decoder:
                for monitor, prior in entry.items():
                    if monitor not in snapshot.names:
                        plan.skipped[monitor] = "monitor is no longer connected"
                        continue
                    try:
                        path = hyprpaper.validate_wallpaper_path(prior.path)
                        if path not in decoded:
                            decoder.validate(path, budget.before_final_query())
                            decoded.add(path)
                    # Running out of time says nothing about the file, so that error
                    # ends the undo and keeps the entry.
                    except WallpaperValidationError as error:
                        plan.skipped[monitor] = str(error)
                        continue
                    plan.assignments[monitor] = Assignment(path, prior.fit_mode)
            return plan

        outcome = hyprpaper.apply_plan(planner, allow_no_monitors=True)
        self._remember_fit_modes(outcome)
        # Skipped monitors can never be restored, so only real failures stay for a retry.
        # Without results nothing was attempted and the whole entry is still valid.
        if outcome.results:
            restored_or_skipped = {
                r.monitor
                for r in outcome.results
                if r.status == "skipped" or r.observed_path == r.requested_path
            }
            remaining = {m: prior for m, prior in entry.items() if m not in restored_or_skipped}
            if remaining:
                self._undo[-1] = remaining
            else:
                self._undo.pop()
        return outcome

    def _remember(self, outcome: ApplyOutcome) -> ApplyOutcome:
        # A monitor without an earlier wallpaper has nothing hyprpaper could restore.
        entry = {
            monitor: Assignment(path, self._fit_mode_of(monitor, path))
            for monitor, path in outcome.previous.items()
            if path
        }
        if entry:
            self._undo = [*self._undo, entry][-MAX_UNDO_DEPTH:]
        self._remember_fit_modes(outcome)
        return outcome

    def _remember_fit_modes(self, outcome: ApplyOutcome) -> None:
        for result in outcome.results:
            shows_request = result.changed and result.observed_path == result.requested_path
            if result.ok or shows_request:
                self._applied[result.monitor] = Assignment(result.requested_path, result.fit_mode)

    def _fit_mode_of(self, monitor: str, path: str) -> str:
        applied = self._applied.get(monitor)
        return applied.fit_mode if applied and applied.path == path else "cover"


# Requests -------------------------------------------------------------------


def _field(request: dict, name: str, kind: type, default: object = ...) -> object:
    value = request.get(name)
    if value is None and default is not ...:
        return default
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise RequestError(f"'{name}' must be of type {kind.__name__}")
    return value


def _paths(request: dict, name: str) -> list[str]:
    value = _field(request, name, list)
    if not all(isinstance(item, str) for item in value):
        raise RequestError(f"'{name}' must contain only strings")
    return value


def _echo(request: dict, name: str, *kinds: type) -> object:
    """Return a correlation value, or None if it breaks the protocol's types."""
    value = request.get(name)
    return value if type(value) in kinds else None


def _request_id(request: dict) -> str | int:
    value = request.get("request_id")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise RequestError("'request_id' must be a string or an integer")
    return value


class Helper:
    def __init__(self, stdin: BinaryIO, stdout: BinaryIO):
        self._stdin = stdin
        self._emit = EventWriter(stdout).emit
        self._prefs = PrefsStore()
        self._theme = ThemeWatcher(self._on_theme)
        self._gate = GenerationGate(self._emit)
        self._thumbs = ThumbnailPool(ThumbnailCache(), self._gate)
        self._scans = ScanWorker(self._thumbs, self._gate)
        self._session = ApplySession()
        self._monitors: list[Monitor] = []
        self._generation = -1
        self._stopping = threading.Event()
        self._apply_queue: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._apply_thread = threading.Thread(target=self._run_apply, name="apply", daemon=True)
        self._handlers: dict[str, Callable[[dict], None]] = {
            "init": self._queue_state,
            "open": self._queue_state,
            "refresh": self._queue_state,
            "scan": self._scan,
            "prioritize": self._prioritize,
            "apply": self._queue_apply,
            "random": self._queue_apply,
            "shuffle": self._queue_apply,
            "undo": self._queue_apply,
            "set_prefs": self._set_prefs,
            "toggle_favorite": self._toggle_favorite,
            "close": self._close,
        }

    def run(self) -> int:
        """Serve requests until stdin closes."""
        self._emit({"event": "ready", "protocol_version": PROTOCOL_VERSION})
        self._scans.start()
        self._apply_thread.start()
        self._theme.start()
        try:
            for line in iter(self._stdin.readline, b""):
                if line.strip():
                    self._dispatch(line)
        finally:
            self._shutdown()
        return 0

    def _shutdown(self) -> None:
        self._stopping.set()
        self._apply_queue.put(None)
        self._gate.switch_to(None)
        self._scans.stop()
        self._thumbs.shutdown()
        self._theme.stop()
        # An apply that already started finishes within its own deadline.
        self._apply_thread.join()

    def _dispatch(self, line: bytes) -> None:
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            self._emit_error("bad_request", "Request is not valid JSON", {})
            return
        if not isinstance(request, dict):
            self._emit_error("bad_request", "Request must be an object", {})
            return
        command = request.get("cmd")
        handler = self._handlers.get(command) if isinstance(command, str) else None
        if handler is None:
            self._emit_error("unknown_command", f"Unknown command {command!r}", request)
            return
        try:
            handler(request)
        except (RequestError, ValueError) as error:
            self._emit_error("bad_request", str(error), request)
        except Exception as error:
            traceback.print_exc()
            self._emit_error("internal", f"{command} failed: {error}", request)

    def _emit_error(self, code: str, message: str, request: dict) -> None:
        self._emit(
            {
                "event": "error",
                "code": code,
                "message": message,
                "cmd": _echo(request, "cmd", str),
                "id": _echo(request, "id", str, int),
                "generation": _echo(request, "generation", int),
                "request_id": _echo(request, "request_id", str, int),
            }
        )

    # Handled on the reader thread

    def _scan(self, request: dict) -> None:
        generation = _field(request, "generation", int)
        if generation <= self._generation:
            raise RequestError(f"'generation' must be greater than {self._generation}")
        prefs = self._prefs.data
        folder = _field(request, "folder", str, None) or resolve_folder(prefs["folder"])
        subfolders = _field(request, "subfolders", bool, prefs["subfolders"])
        include_motion = _field(request, "include_motion", bool, False)
        self._generation = generation
        self._gate.switch_to(generation)
        self._thumbs.reset(generation)
        self._scans.submit(ScanJob(generation, folder, subfolders, include_motion))

    def _prioritize(self, request: dict) -> None:
        self._thumbs.prioritize(_field(request, "generation", int), _paths(request, "paths"))

    def _close(self, _request: dict) -> None:
        self._gate.switch_to(None)
        self._scans.cancel()
        self._thumbs.reset(None)

    def _set_prefs(self, request: dict) -> None:
        self._emit_prefs(self._prefs.update(_field(request, "patch", dict)), request)

    def _toggle_favorite(self, request: dict) -> None:
        self._emit_prefs(self._prefs.toggle_favorite(_field(request, "path", str)), request)

    def _emit_prefs(self, prefs: dict, request: dict) -> None:
        self._emit(
            {
                "event": "prefs_updated",
                "id": _echo(request, "id", str, int),
                "prefs": prefs,
                "warning": self._prefs.warning,
            }
        )

    def _on_theme(self, scheme: str, source: str) -> None:
        self._emit({"event": "theme", "scheme": scheme, "source": source})

    # Handled on the apply worker

    def _run_apply(self) -> None:
        while (task := self._apply_queue.get()) is not None:
            if not self._stopping.is_set():
                task()

    def _queue_state(self, request: dict) -> None:
        # Queued behind applies so that badges never show a half-finished apply.
        self._apply_queue.put(lambda: self._emit_state(request))

    def _emit_state(self, request: dict) -> None:
        errors: list[str] = []
        active = None
        try:
            self._monitors = hyprpaper.get_monitors()
        except hyprpaper.WallpaperError as error:
            errors.append(f"Monitors: {error}")
        try:
            active = hyprpaper.get_active()
        except hyprpaper.WallpaperError as error:
            detail = str(error)
            errors.append(detail if detail.lower().startswith("hyprpaper") else f"hyprpaper: {detail}")
        prefs = self._prefs.data
        self._emit(
            {
                "event": "state",
                "id": _echo(request, "id", str, int),
                "monitors": [monitor.to_dict() for monitor in self._monitors],
                "active": active,
                "prefs": prefs,
                "folder": resolve_folder(prefs["folder"]),
                "undo_depth": self._session.undo_depth,
                "theme": self._theme.current,
                "warning": self._prefs.warning,
                "error": "; ".join(errors) or None,
            }
        )

    def _queue_apply(self, request: dict) -> None:
        request_id, action = _request_id(request), request["cmd"]
        try:
            run = self._apply_call(action, request)
        except RequestError as error:
            # Answer with a result so the picker does not stay in its applying state.
            run = functools.partial(hyprpaper.rejected, str(error))
        self._apply_queue.put(lambda: self._run_action(request_id, action, run))

    def _apply_call(self, action: str, request: dict) -> Callable[[], ApplyOutcome]:
        session = self._session
        if action == "undo":
            return session.undo
        fit_mode = _field(request, "fit_mode", str)
        if action == "shuffle":
            candidates = _paths(request, "candidates")
            return lambda: session.shuffle(candidates, fit_mode)
        target = _field(request, "target", str)
        if action == "random":
            candidates = _paths(request, "candidates")
            return lambda: session.random(target, candidates, fit_mode)
        path = _field(request, "path", str)
        return lambda: session.apply(target, path, fit_mode)

    def _run_action(
        self, request_id: str | int, action: str, run: Callable[[], ApplyOutcome]
    ) -> None:
        try:
            outcome = run()
        except Exception as error:
            traceback.print_exc()
            outcome = hyprpaper.rejected(f"{action} failed: {error}")
        self._emit(
            {
                "event": "apply_result",
                "request_id": request_id,
                "ok": outcome.ok,
                "action": action,
                "summary": outcome.summary("Restored" if action == "undo" else "Assigned"),
                "per_monitor": [result.to_dict() for result in outcome.results],
                "active": outcome.after,
                "undo_depth": self._session.undo_depth,
                "error": outcome.error_text(),
                "chosen_path": outcome.chosen_path,
            }
        )


def main() -> int:
    # Under -u sys.stdout.buffer is a raw file, whose write() may be partial.
    stdout = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    # Keep stray library prints out of the event stream.
    sys.stdout = sys.stderr
    return Helper(sys.stdin.buffer, stdout).run()


if __name__ == "__main__":
    sys.exit(main())
