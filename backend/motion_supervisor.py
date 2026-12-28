"""Owns the renderer processes of one Hyprland session.

``python3 -m backend.motion_supervisor`` returns once a supervisor accepts
requests, and leaves it behind as a detached process. It runs until the
compositor exits, keeps its state in memory only, and never touches a process
that it did not start.

Everything runs on the main thread. The kernel sends a parent-death signal when
the thread that started the child ends, so a child must not come from a worker
thread. No step here may block for long, because monitor events have to be
handled while a renderer starts.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Coroutine
from dataclasses import dataclass, field

from backend.media import file_key
from backend.motion_protocol import (
    BOTTOM_LEVEL,
    CONTROL_NAME,
    FIT_OPTIONS,
    LAUNCH_PREFIX,
    LAUNCH_SECONDS,
    MAX_MESSAGE,
    MAX_STAGED,
    POLL_SECONDS,
    PROTOCOL,
    STOP_SECONDS,
    SUPERVISOR_START_SECONDS,
    MotionError,
    Session,
    check_connector,
    encode,
    query_reply,
    renderer_command,
)
from backend.raster import MAX_ERROR_CHARS, WallpaperError
from backend.scanner import file_url

HYPRLAND_TIMEOUT = 1.5
RENDERER_IPC_TIMEOUT = 0.5
REQUEST_TIMEOUT = 5.0
# STOP_SECONDS is divided into these three.
TERMINATE_SECONDS = 2.0
KILL_SECONDS = 0.5
UNMAP_SECONDS = 0.5
LOG_TAIL = 4096
PR_SET_PDEATHSIG = 1

_libc = ctypes.CDLL(None, use_errno=True)

Layers = dict[int, set[tuple[str, str]]]


async def finish(tasks: Collection[asyncio.Future]) -> None:
    """Wait for all tasks even if the caller is cancelled, then pass the cancellation on.

    ``shield()`` is not enough: the task goes on, but the caller would release `changing`.
    """
    cancelled = None
    while pending := [task for task in tasks if not task.done()]:
        try:
            await asyncio.wait(pending)
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled is not None:
        raise cancelled


@dataclass(eq=False)
class Renderer:
    """One launched renderer, from its start until its layer is known to be gone."""

    monitor: str
    path: str
    kind: str
    fit_mode: str
    request: str
    directory: str
    notify: socket.socket
    process: subprocess.Popen
    pidfd: int
    exited: asyncio.Future
    ready: bool = False
    failure: str = ""
    retiring: asyncio.Task | None = None
    log: bytearray = field(default_factory=bytearray)
    # Monitors with its layers when Hyprland was last asked.
    outputs: set[str] = field(default_factory=set)

    @property
    def ipc_path(self) -> str:
        return os.path.join(self.directory, "ipc")

    def exit_reason(self) -> str:
        """The first error it logged, else its last line, else its exit status."""
        text = re.sub(r"\x1b\[[0-9;]*m", "", self.log.decode(errors="replace"))
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        errors = [line.removeprefix("[-]").strip() for line in lines if line.startswith("[-]")]
        detail = (errors or lines[-1:] or [f"exit status {self.process.returncode}"])[0]
        return f"gSlapper ended: {detail}"[:MAX_ERROR_CHARS]


class Supervisor:
    def __init__(self, session: Session, listener: socket.socket, events: socket.socket):
        self.session = session
        self.listener = listener
        self.events = events
        self.renderers: set[Renderer] = set()
        # The verified ones. They stay here until their last picture is gone.
        self.running: dict[str, Renderer] = {}
        self.ended: dict[str, str] = {}
        self.launches = 0
        self.stopping = asyncio.Event()
        # Held by one start or stop at a time, including the cleanup after it was withdrawn.
        self.changing = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()
        self.clients: set[asyncio.Task] = set()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.add_signal_handler(number, self.stopping.set)
        reader, writer = await asyncio.open_unix_connection(sock=self.events, limit=MAX_MESSAGE)
        self.background(self.follow_events(reader))
        server = await asyncio.start_unix_server(
            self.serve, sock=self.listener, limit=MAX_MESSAGE
        )
        try:
            await self.stopping.wait()
        finally:
            server.close()
            for client in self.clients:
                client.cancel()
            await asyncio.gather(*self.clients, return_exceptions=True)
            await asyncio.gather(*[self.retire(renderer) for renderer in self.renderers])
            writer.close()

    def background(self, work: Coroutine) -> asyncio.Task:
        task = asyncio.ensure_future(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    # Compositor -------------------------------------------------------------

    async def follow_events(self, reader: asyncio.StreamReader) -> None:
        try:
            while line := await reader.readline():
                event, _, data = line.decode(errors="replace").rstrip("\n").partition(">>")
                if event == "monitorremoved":
                    # A renderer is bound to one connection of its monitor. After a fast replug
                    # it is on neither, so this must not depend on the current monitors.
                    for renderer in list(self.renderers):
                        if renderer.monitor == data:
                            self.fail(renderer, f"{data} was disconnected")
                elif event == "monitoradded" or (event == "openlayer" and data == "slapper"):
                    self.background(self.check_outputs())
        except (OSError, ValueError):
            pass
        finally:
            # Without events a disconnect would go unnoticed, so playback cannot go on.
            self.stopping.set()

    async def hyprland(self, request: bytes) -> object:
        async def ask() -> bytes:
            reader, writer = await asyncio.open_unix_connection(self.session.hyprland_requests)
            try:
                writer.write(request)
                return await reader.read()
            finally:
                writer.close()

        try:
            return json.loads(await asyncio.wait_for(ask(), HYPRLAND_TIMEOUT))
        except (OSError, ValueError, asyncio.TimeoutError) as error:
            raise MotionError("Hyprland did not report its monitors and layers") from error

    async def connected(self) -> set[str]:
        monitors = await self.hyprland(b"j/monitors")
        try:
            return {item["name"] for item in monitors if not item.get("disabled")}
        except (KeyError, TypeError, AttributeError) as error:
            raise MotionError("Hyprland returned an unreadable monitor list") from error

    async def layers(self) -> Layers:
        """Return where each process shows layers. Hyprland lists only mapped ones.

        Forgets the renderers that had ended before and show nothing anymore.
        """
        ended = [renderer for renderer in self.renderers if renderer.exited.done()]
        report = await self.hyprland(b"j/layers")
        found: Layers = {}
        try:
            for monitor, content in report.items():
                for level, items in content["levels"].items():
                    for item in items:
                        found.setdefault(item["pid"], set()).add((monitor, level))
        except (KeyError, TypeError, AttributeError) as error:
            raise MotionError("Hyprland returned an unreadable layer list") from error
        for renderer in self.renderers:
            shown = found.get(renderer.process.pid, ())
            renderer.outputs = {monitor for monitor, _level in shown}
        for renderer in ended:
            if renderer.process.pid not in found:
                self.forget(renderer)
        return found

    async def check_outputs(self) -> None:
        with contextlib.suppress(MotionError):
            layers = await self.layers()
            for renderer in list(self.renderers):
                self.reject_foreign_output(renderer, layers)

    def reject_foreign_output(self, renderer: Renderer, layers: Layers) -> None:
        shown = layers.get(renderer.process.pid, set())
        if others := {monitor for monitor, _level in shown} - {renderer.monitor}:
            self.fail(renderer, f"gSlapper also appeared on {', '.join(sorted(others))}")

    # Renderer processes -----------------------------------------------------

    def launch(self, target: dict, request: str, program: str) -> Renderer:
        self.launches += 1
        directory = os.path.join(self.session.directory, f"{LAUNCH_PREFIX}{self.launches}")
        home = os.path.join(directory, "home")
        os.makedirs(home, 0o700)
        notify = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK)
        process = None
        supervisor = os.getpid()

        def die_with_supervisor() -> None:
            # Nobody could clean up after a renderer that outlives the supervisor.
            if _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) or os.getppid() != supervisor:
                os._exit(1)

        try:
            notify.bind(os.path.join(directory, "notify"))
            command = renderer_command(
                program,
                os.path.join(directory, "ipc"),
                target["monitor"],
                file_url(target["path"]),
                target["fit_mode"],
            )
            process = subprocess.Popen(
                command,
                cwd="/",
                env=self.environment(home, os.path.join(directory, "notify")),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                preexec_fn=die_with_supervisor,
            )
            pidfd = os.pidfd_open(process.pid)
        except (OSError, subprocess.SubprocessError) as error:
            if process is not None:
                process.kill()
                process.wait()
                process.stdout.close()
            notify.close()
            shutil.rmtree(directory, ignore_errors=True)
            raise MotionError(f"Could not start gSlapper: {error}") from error
        loop = asyncio.get_running_loop()
        renderer = Renderer(
            **{name: target[name] for name in ("monitor", "path", "kind", "fit_mode")},
            request=request,
            directory=directory,
            notify=notify,
            process=process,
            pidfd=pidfd,
            exited=loop.create_future(),
        )
        self.renderers.add(renderer)
        os.set_blocking(process.stdout.fileno(), False)
        loop.add_reader(process.stdout.fileno(), self.drain, renderer)
        loop.add_reader(pidfd, self.reap, renderer)
        return renderer

    @staticmethod
    def environment(home: str, notify_path: str) -> dict[str, str]:
        user_home = os.path.expanduser("~")
        return {
            **os.environ,
            # gSlapper looks for other wallpaper tools' settings and its own saved state here.
            "HOME": home,
            "XDG_CONFIG_HOME": os.path.join(home, ".config"),
            "XDG_STATE_HOME": os.path.join(home, ".local", "state"),
            # GStreamer would search all its plugins again for every launch without its registry,
            # and rewrite it for all applications if the user's own plugins were missing.
            "XDG_CACHE_HOME": os.environ.get("XDG_CACHE_HOME") or f"{user_home}/.cache",
            "XDG_DATA_HOME": os.environ.get("XDG_DATA_HOME") or f"{user_home}/.local/share",
            "NOTIFY_SOCKET": notify_path,
        }

    def drain(self, renderer: Renderer) -> bool:
        """Read pending output. Keeps its end only, so that logging stays bounded."""
        output = renderer.process.stdout
        try:
            data = os.read(output.fileno(), 65536)
        except BlockingIOError:
            return False
        if not data:
            asyncio.get_running_loop().remove_reader(output.fileno())
            return False
        renderer.log += data
        del renderer.log[:-LOG_TAIL]
        return True

    def reap(self, renderer: Renderer) -> None:
        loop = asyncio.get_running_loop()
        renderer.process.wait()
        loop.remove_reader(renderer.pidfd)
        os.close(renderer.pidfd)
        # A process that inherited the pipe could write on without end.
        for _ in range(16):
            if not self.drain(renderer):
                break
        loop.remove_reader(renderer.process.stdout.fileno())
        renderer.process.stdout.close()
        renderer.notify.close()
        shutil.rmtree(renderer.directory, ignore_errors=True)
        renderer.exited.set_result(None)
        if renderer.retiring is None:
            self.fail(renderer, renderer.exit_reason())

    def forget(self, renderer: Renderer) -> None:
        self.renderers.discard(renderer)
        if self.running.get(renderer.monitor) is renderer:
            del self.running[renderer.monitor]
            if renderer.failure:
                self.ended[renderer.monitor] = renderer.failure

    def fail(self, renderer: Renderer, reason: str) -> None:
        renderer.failure = renderer.failure or reason
        self.retire(renderer)

    def retire(self, renderer: Renderer) -> asyncio.Task:
        """End a renderer. The task goes on without its callers and returns an error text.

        Tries again if an earlier attempt could not confirm that it is gone.
        """
        if renderer.retiring is None or (
            renderer.retiring.done() and renderer in self.renderers
        ):
            renderer.retiring = self.background(self._retire(renderer))
        return renderer.retiring

    async def _retire(self, renderer: Renderer) -> str:
        # send_signal() does nothing once the process was reaped, so no other one can be hit.
        for number, seconds in (
            (signal.SIGTERM, TERMINATE_SECONDS),
            (signal.SIGKILL, KILL_SECONDS),
        ):
            if not renderer.exited.done():
                renderer.process.send_signal(number)
                await asyncio.wait({renderer.exited}, timeout=seconds)
        if not renderer.exited.done():
            return "gSlapper does not end"
        deadline = time.monotonic() + UNMAP_SECONDS
        while True:
            try:
                await asyncio.wait_for(self.layers(), max(0, deadline - time.monotonic()))
            except (MotionError, asyncio.TimeoutError) as error:
                detail = str(error) or "Hyprland did not answer in time"
                if renderer in self.renderers:
                    return f"The animation ended, but its removal is not confirmed: {detail}"
            if renderer not in self.renderers:
                return ""
            if time.monotonic() + POLL_SECONDS >= deadline:
                return "gSlapper ended, but its last picture is still shown"
            await asyncio.sleep(POLL_SECONDS)

    # Starting ---------------------------------------------------------------

    async def verify(self, renderer: Renderer, limit: float, is_gone: Callable[[], bool]) -> None:
        """Return once it plays the right file on the right monitor only.

        Does not yield between the last check and the return, so the caller can
        commit the result before anything else happens.
        """
        expected = query_reply(file_url(renderer.path))
        missing = "it did not report that it plays"

        def check() -> None:
            if renderer.failure:
                raise MotionError(renderer.failure)
            if renderer.exited.done() or renderer.process.poll() is not None:
                # Let reap() collect the output that explains it.
                raise ProcessLookupError
            if is_gone():
                raise MotionError("The request was withdrawn")
            if time.monotonic() >= limit:
                raise MotionError(f"gSlapper was not ready in time: {missing}")

        while True:
            check()
            if not renderer.ready:
                with contextlib.suppress(BlockingIOError):
                    renderer.ready = b"READY=1" in renderer.notify.recv(4096).split(b"\n")
                if renderer.ready:
                    # It reports every return to playback. Unread messages would block it in the end.
                    renderer.notify.close()
            if renderer.ready:
                answer = await self.query(renderer)
                if answer.startswith(b"STATUS: playing image "):
                    raise MotionError(
                        "gSlapper shows a still picture, because GStreamer has no GIF decoder. "
                        "Install gst-libav"
                    )
                if answer != expected:
                    missing = "it does not play the requested file"
                else:
                    layers = await self.layers()
                    self.reject_foreign_output(renderer, layers)
                    check()
                    if layers.get(renderer.process.pid) == {(renderer.monitor, BOTTOM_LEVEL)}:
                        return
                    missing = f"it is not shown on {renderer.monitor}"
            await asyncio.sleep(POLL_SECONDS)

    async def query(self, renderer: Renderer) -> bytes:
        async def ask() -> bytes:
            reader, writer = await asyncio.open_unix_connection(renderer.ipc_path)
            try:
                writer.write(b"query\n")
                return await reader.readline()
            finally:
                writer.close()

        try:
            return await asyncio.wait_for(ask(), RENDERER_IPC_TIMEOUT)
        except (OSError, ValueError, asyncio.TimeoutError):
            return b""

    async def replace(
        self, target: dict, request: dict, slots: asyncio.Semaphore, is_gone: Callable[[], bool]
    ) -> str:
        """Start one renderer, then end the previous one. Returns an error text."""
        monitor = target["monitor"]
        async with slots:
            renderer = None
            committed = False
            failure = leftover = ""
            limit = min(time.monotonic() + LAUNCH_SECONDS, request["deadline"] - STOP_SECONDS)
            try:
                if time.monotonic() >= limit:
                    raise MotionError("Not attempted: the deadline was reached")
                if monitor not in await self.connected():
                    raise MotionError(f"{monitor} is not connected")
                self.check_identity(target)
                # Hyprland may have taken long to answer.
                if is_gone():
                    raise MotionError("The request was withdrawn")
                if time.monotonic() >= limit:
                    raise MotionError("Not attempted: the deadline was reached")
                renderer = self.launch(target, request["request"], request["renderer"])
                await self.verify(renderer, limit, is_gone)
                self.running[monitor] = renderer
                self.ended.pop(monitor, None)
                committed = True
            except ProcessLookupError:
                await asyncio.wait({renderer.exited}, timeout=KILL_SECONDS)
                failure = renderer.failure or renderer.exit_reason()
            except MotionError as error:
                failure = str(error)
            finally:
                # Also when the request was cancelled. It keeps `changing` until this is done.
                if renderer is not None and not committed:
                    leftover = await self.end([renderer])
            if failure:
                return ". ".join(filter(None, (failure, leftover)))
            # Besides the previous one, any that an earlier request could not remove.
            await self.end(
                [r for r in self.renderers if self.affects(r, {monitor}) and r is not renderer]
            )
            # What could not be removed is reported as unsettled.
            return ""

    @staticmethod
    def affects(renderer: Renderer, monitors: set[str]) -> bool:
        """Whether it has to go before these monitors show what was asked for."""
        if renderer.monitor in monitors:
            return True
        return renderer.retiring is not None and not renderer.outputs.isdisjoint(monitors)

    async def end(self, renderers: Collection[Renderer]) -> str:
        """Retire these, and return only once that is done or was given up."""
        tasks = [self.retire(renderer) for renderer in renderers]
        await finish(tasks)
        return next(filter(None, (task.result() for task in tasks)), "")

    @staticmethod
    def check_identity(target: dict) -> None:
        path = target["path"]
        try:
            if file_key(path, os.stat(path)) == target["identity"]:
                return
        except OSError as error:
            raise MotionError(f"Cannot read {path}: {error.strerror}") from error
        raise MotionError(f"{os.path.basename(path)} changed after it was checked")

    async def start(self, request: dict, is_gone: Callable[[], bool]) -> dict:
        targets = self.check_start(request)
        async with self.changing:
            previous = self.playing({target["monitor"] for target in targets})
            slots = asyncio.Semaphore(MAX_STAGED)
            work = [
                asyncio.ensure_future(self.replace(target, request, slots, is_gone))
                for target in targets
            ]
            try:
                errors = await asyncio.gather(*work)
            finally:
                for task in work:
                    task.cancel()
                await finish(work)
            monitors = (target["monitor"] for target in targets)
            return await self.report(dict(zip(monitors, errors))) | {"previous": previous}

    @staticmethod
    def check_start(request: dict) -> list[dict]:
        targets = request["targets"]
        for target in targets:
            check_connector(target["monitor"])
            if target["fit_mode"] not in FIT_OPTIONS or not target["path"].startswith("/"):
                raise ValueError("bad target")
            target["identity"] = tuple(target["identity"])
        if len({target["monitor"] for target in targets}) != len(targets):
            raise ValueError("a monitor was named twice")
        if not os.path.isabs(request["renderer"]):
            raise ValueError("bad renderer")
        request["deadline"] = float(request["deadline"])
        request["request"] = str(request["request"])
        return targets

    # Requests ---------------------------------------------------------------

    async def stop(self, request: dict) -> dict:
        monitors = request.get("monitors")
        wanted = None if monitors is None else set(monitors)
        # Clients of protocol 1 send no deadline.
        deadline = float(request.get("deadline", math.inf))
        async with self.changing:
            # Includes candidates that an earlier request could not remove.
            targets = [r for r in self.renderers if wanted is None or self.affects(r, wanted)]
            names = {renderer.monitor for renderer in targets}
            previous = self.playing(names)
            if time.monotonic() >= deadline:
                errors = dict.fromkeys(names, "Not attempted: the deadline was reached")
                return await self.report(errors) | {"previous": previous}
            await self.end(targets)
            for name in names if wanted is None else wanted:
                self.ended.pop(name, None)
            # What could not be removed is reported as unsettled.
            return await self.report({}) | {"previous": previous}

    def playing(self, monitors: Collection[str]) -> list[dict[str, str]]:
        """What was accepted on these monitors and did not end by itself.

        Includes what an earlier stop could not remove. That stop changed nothing that
        could be undone, so the one that succeeds has to name it.
        """
        return [
            {name: getattr(renderer, name) for name in ("monitor", "path", "kind", "fit_mode")}
            for monitor, renderer in self.running.items()
            if monitor in monitors and self.is_accepted(renderer)
        ]

    def is_accepted(self, renderer: Renderer) -> bool:
        """Whether it passed its checks and did not end by itself or give way to another one."""
        return self.running.get(renderer.monitor) is renderer and not renderer.failure

    async def report(self, errors: dict[str, str]) -> dict:
        problem = ""
        try:
            layers = await self.layers()
        except MotionError as error:
            layers, problem = None, str(error)
        shown = dict(self.running)
        unsettled = {}
        for renderer in self.renderers:
            if renderer.retiring is None:
                continue
            reason = "The previous animation is still being removed"
            if renderer.retiring.done():
                reason = renderer.retiring.result()
                # A candidate that cannot be removed is what this monitor shows.
                shown.setdefault(renderer.monitor, renderer)
            unsettled.update(dict.fromkeys({renderer.monitor, *renderer.outputs}, reason))
        running = [
            {
                "monitor": renderer.monitor,
                "path": renderer.path,
                "kind": renderer.kind,
                "fit_mode": renderer.fit_mode,
                "request": renderer.request,
                "accepted": self.is_accepted(renderer),
                "visible": None
                if layers is None
                else layers.get(renderer.process.pid) == {(renderer.monitor, BOTTOM_LEVEL)},
            }
            for renderer in shown.values()
        ]
        return {
            "protocol": PROTOCOL,
            "running": running,
            "ended": self.ended,
            "unsettled": unsettled,
            "error": problem,
            "errors": {name: text for name, text in errors.items() if text},
        }

    async def answer(self, request: dict, is_gone: Callable[[], bool]) -> dict:
        operation = request.get("op")
        # Other versions must be able to look and to stop, so these ignore the protocol number.
        if operation == "status":
            if request.get("settle"):
                async with self.changing:
                    # Also those that ended without a request, such as after a disconnect.
                    if retiring := [r.retiring for r in self.renderers if r.retiring]:
                        await asyncio.wait(retiring)
            return await self.report({})
        if operation == "stop":
            return await self.stop(request)
        if operation != "start":
            return {"rejected": True, "error": "The animation process does not know this request"}
        if request.get("protocol") != PROTOCOL:
            return {
                "rejected": True,
                "retiring": not self.renderers and not self.changing.locked(),
                "error": "The running animations belong to another version of Quickshell "
                "Wallpaper. Stop all animations, then try again",
            }
        return await self.start(request, is_gone)

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients.add(asyncio.current_task())
        waiting: list[asyncio.Task] = []
        reply = {}
        try:
            line = await asyncio.wait_for(reader.readline(), REQUEST_TIMEOUT)
            request = json.loads(line)
            if not isinstance(request, dict):
                return
            work = asyncio.ensure_future(self.answer(request, reader.at_eof))
            # A client sends nothing more, so this ends when it closes the connection.
            waiting = [work, asyncio.ensure_future(reader.read(1))]
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                return
            try:
                reply = work.result()
            except (KeyError, TypeError, ValueError, AttributeError, WallpaperError) as error:
                reply = {"rejected": True, "error": f"Unusable request: {error}"}
            writer.write(encode(reply))
            await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT)
        except (OSError, ValueError, asyncio.TimeoutError):
            pass
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)
            writer.close()
            self.clients.discard(asyncio.current_task())
            if reply.get("retiring"):
                self.stopping.set()


# Process --------------------------------------------------------------------


def _remove_leftovers(session: Session) -> None:
    """Remove what a supervisor created here. Only for the holder of the lock."""
    for entry in os.scandir(session.directory):
        if entry.name == CONTROL_NAME:
            os.unlink(entry.path)
        elif re.fullmatch(rf"{LAUNCH_PREFIX}\d+", entry.name) and entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)


def _take_over(session: Session) -> int | None:
    """Become the supervisor of the session, or return None if another one serves."""
    deadline = time.monotonic() + SUPERVISOR_START_SECONDS - 0.5
    while True:
        lock = session.try_lock()
        if lock is not None:
            return lock
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(POLL_SECONDS)
            with contextlib.suppress(OSError):
                probe.connect(session.control)
                return None
        if time.monotonic() >= deadline:
            raise MotionError("the previous one does not end")
        time.sleep(POLL_SECONDS)


def _open_sockets(session: Session) -> tuple[socket.socket, socket.socket]:
    # Subscribed before the first request, so that no launch can miss a disconnect.
    events = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    events.settimeout(HYPRLAND_TIMEOUT)
    try:
        events.connect(session.hyprland_events)
    except OSError as error:
        raise MotionError(f"cannot follow Hyprland events: {error}") from error
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(session.control)
    listener.listen(16)
    return listener, events


def _detach() -> None:
    os.chdir("/")
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(null, descriptor)
    os.close(null)


async def _supervise(session: Session, listener: socket.socket, events: socket.socket) -> None:
    await Supervisor(session, listener, events).run()


def main() -> int:
    os.umask(0o077)
    try:
        session = Session.from_environment()
        lock = _take_over(session)
        if lock is None:
            return 0
        _remove_leftovers(session)
        listener, events = _open_sockets(session)
    except (WallpaperError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    # The caller reaps this process and learns that requests are accepted. Its child has no
    # parent that waits for it, and shares the lock.
    if os.fork():
        os._exit(0)
    _detach()
    try:
        asyncio.run(_supervise(session, listener, events))
    finally:
        with contextlib.suppress(OSError):
            _remove_leftovers(session)
            os.unlink(session.lock)
            os.rmdir(session.directory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
