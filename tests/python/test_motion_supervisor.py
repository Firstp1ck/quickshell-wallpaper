"""The supervisor with real processes and sockets, a fake renderer and a fake compositor."""

import contextlib
import json
import os
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from backend import motion, motion_protocol
from backend.media import file_key
from backend.motion import (
    MotionAssignment,
    MotionFile,
    motion_capability,
    motion_status,
    start_motion,
    start_seconds,
    stop_motion,
    stop_seconds,
)
from backend.motion_protocol import Session, encode
from backend.raster import PROJECT_ROOT


def peer_pid(connection):
    data = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", data)[0]


def wait_for(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)
    return value


def is_alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


class Compositor:
    """Monitors, layers and the event stream of Hyprland, on its real socket paths."""

    def __init__(self, runtime: Path):
        self.lock = threading.RLock()
        self.monitors = ["DP-1", "eDP-1"]
        self.surfaces = {}
        self.followers = []
        self.muted = False
        self.monitors_delay = 0
        self.monitors_asked = threading.Event()
        # While cleared, layers outlive the process that showed them.
        self.released = threading.Event()
        self.released.set()
        instance = runtime / "hypr" / "test"
        instance.mkdir(parents=True)
        self.servers = [
            self.listen(runtime / "wayland-test", self.serve_surface),
            self.listen(instance / ".socket.sock", self.serve_request),
            self.listen(instance / ".socket2.sock", self.serve_events),
        ]

    @staticmethod
    def listen(path, serve):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                with contextlib.suppress(OSError):
                    serve(self.request)

        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        return server

    def serve_surface(self, connection):
        request = json.loads(connection.makefile("rb").readline())
        with self.lock:
            if request["monitor"] not in self.monitors:
                return
            shown = self.monitors if request["everywhere"] else [request["monitor"]]
            self.surfaces[connection] = {
                "pid": peer_pid(connection),
                "bound": request["monitor"],
                "level": request["level"],
                "monitors": list(shown) if request["mapped"] else [],
            }
            self.announce("openlayer>>slapper")
        with contextlib.suppress(OSError):
            connection.recv(1)
        self.released.wait(20)
        with self.lock:
            self.surfaces.pop(connection, None)
            self.announce("closelayer>>slapper")

    def serve_request(self, connection):
        request = connection.recv(4096)
        if self.muted:
            time.sleep(3)
            return
        if request == b"j/monitors":
            self.monitors_asked.set()
            time.sleep(self.monitors_delay)
        with self.lock:
            if request == b"j/monitors":
                reply = [{"name": name, "disabled": False} for name in self.monitors]
            else:
                assert request == b"j/layers"
                reply = {
                    name: {
                        "levels": {
                            level: [
                                {"namespace": "slapper", "pid": surface["pid"]}
                                for surface in self.surfaces.values()
                                if name in surface["monitors"] and surface["level"] == level
                            ]
                            for level in "0123"
                        }
                    }
                    for name in self.monitors
                }
        connection.sendall(json.dumps(reply).encode())

    def serve_events(self, connection):
        with self.lock:
            self.followers.append(connection)
        connection.recv(1)

    def announce(self, event):
        for follower in self.followers:
            with contextlib.suppress(OSError):
                follower.sendall(event.encode() + b"\n")

    def unplug(self, name, *, close_surfaces=True):
        with self.lock:
            self.monitors.remove(name)
            self.announce(f"monitorremoved>>{name}")
            for connection, surface in self.surfaces.items():
                if surface["bound"] == name:
                    surface["monitors"] = []
                    if close_surfaces:
                        connection.shutdown(socket.SHUT_RDWR)

    def plug(self, name):
        with self.lock:
            self.monitors.append(name)
            self.announce(f"monitoradded>>{name}")

    def shown(self):
        with self.lock:
            return {(name, s["pid"]) for s in self.surfaces.values() for name in s["monitors"]}

    def exit(self):
        self.released.set()
        for server in self.servers:
            server.shutdown()
            server.server_close()
        with self.lock:
            for connection in [*self.followers, *self.surfaces]:
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
            self.followers = []


class Desk:
    """What the tests need of one fake session."""

    def __init__(self, compositor, files, log):
        self.compositor = compositor
        self.session = Session.from_environment()
        self.renderer = motion_capability().renderer
        self.files = files
        self.log = log

    def file(self, name, fit_mode="cover"):
        path = self.files / name
        path.touch()
        kind = "gif" if name.endswith(".gif") else "video"
        return MotionFile(str(path), kind, fit_mode, file_key(str(path), path.stat()))

    def start(self, seconds=None, **names):
        """start(DP_1="a.gif") with underscores for the dashes of monitor names."""
        files = {
            monitor.replace("_", "-"): self.file(name) if isinstance(name, str) else name
            for monitor, name in names.items()
        }
        return start_motion(
            files, self.renderer, time.monotonic() + (seconds or start_seconds(len(files)))
        )

    def stop(self, *monitors):
        return stop_motion(monitors or None, time.monotonic() + stop_seconds())

    @property
    def launches(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    @property
    def supervisor(self):
        with self.session.connect(time.monotonic() + 1) as connection:
            return peer_pid(connection)

    def send(self, **message):
        """Send a request as a client that can leave at any time."""
        connection = self.session.connect(time.monotonic() + 1)
        connection.settimeout(6)
        connection.sendall(encode({"protocol": motion_protocol.PROTOCOL, **message}))
        return connection

    def send_start(self, **names):
        files = {monitor.replace("_", "-"): self.file(name) for monitor, name in names.items()}
        return self.send(
            op="start",
            request="x",
            renderer=self.renderer,
            deadline=time.monotonic() + 10,
            targets=[
                {
                    "monitor": monitor,
                    "path": file.path,
                    "kind": file.kind,
                    "fit_mode": file.fit_mode,
                    "identity": file.key,
                }
                for monitor, file in files.items()
            ],
        )

    def names(self):
        running = motion_status().running
        return {monitor: os.path.basename(item.path) for monitor, item in running.items()}

    def leftovers(self):
        try:
            return [n for n in os.listdir(self.session.directory) if n not in ("control", "lock")]
        except FileNotFoundError:
            return []


@pytest.fixture
def desk(monkeypatch, tmp_path):
    # Socket paths are limited to 107 bytes, which the directory of pytest can exceed.
    runtime = Path(tempfile.mkdtemp(prefix="qsw-", dir="/tmp"))
    log = tmp_path / "launches"
    log.touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "test")
    monkeypatch.setenv("FAKE_QSW_LOG", str(log))
    files = tmp_path / "files"
    files.mkdir()
    compositor = Compositor(runtime)
    desk = Desk(compositor, files, log)
    try:
        yield desk
        compositor.exit()
        # The supervisor must end with its compositor and leave nothing behind.
        wait_for(lambda: not os.path.exists(desk.session.directory), 8)
        assert not [entry["pid"] for entry in desk.launches if is_alive(entry["pid"])]
    finally:
        for pid in {entry["ppid"] for entry in desk.launches}:
            with contextlib.suppress(OSError):
                if b"backend.motion_supervisor" in Path(f"/proc/{pid}/cmdline").read_bytes():
                    os.kill(pid, signal.SIGKILL)
        shutil.rmtree(runtime, ignore_errors=True)


def test_plays_on_two_monitors_and_stops_one(desk):
    batch = desk.start(DP_1="a b,#%ü.gif", eDP_1="b.mp4")
    assert batch.ok, batch
    first = batch.results["DP-1"]
    assert first.changed and first.previous is None
    assert first.current == MotionAssignment(str(desk.files / "a b,#%ü.gif"), "gif", "cover")
    pids = {entry["args"][11]: entry["pid"] for entry in desk.launches}
    assert desk.compositor.shown() == set(pids.items())

    stopped = desk.stop("DP-1")
    assert stopped.ok and stopped.results["DP-1"].previous == first.current
    assert desk.compositor.shown() == {("eDP-1", pids["eDP-1"])}
    assert desk.names() == {"eDP-1": "b.mp4"}
    assert len(desk.leftovers()) == 1
    # Nothing to stop is what was asked for.
    assert desk.stop("DP-1").ok
    assert desk.stop().ok and desk.names() == {}


def test_isolates_the_renderer(desk, monkeypatch):
    monkeypatch.setenv("QUICKSHELL_WALLPAPER_START", "mark")
    assert desk.start(DP_1=desk.file("a.gif", "contain"), eDP_1="b.gif").ok
    launches = {entry["args"][11]: entry for entry in desk.launches}
    one, two = launches["DP-1"], launches["eDP-1"]
    assert one["args"][8] == "no-audio loop panscan=1.0"
    assert two["args"][8] == "no-audio loop fill"
    for name in ("HOME", "NOTIFY_SOCKET", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        assert one["env"][name].startswith(desk.session.directory)
        assert one["env"][name] != two["env"][name]
    assert one["args"][10] != two["args"][10]
    # Shared, or GStreamer would search its plugins for every launch.
    assert one["env"]["XDG_CACHE_HOME"] == os.environ["XDG_CACHE_HOME"]
    # Standard streams, and the log and the directory listing that the fake opened itself.
    assert one["fds"] == [0, 1, 2, 3, 4]
    # `quickshell-wallpaper stop` ends every process that carries this mark.
    for pid in (one["pid"], one["ppid"]):
        assert b"QUICKSHELL_WALLPAPER_START" not in Path(f"/proc/{pid}/environ").read_bytes()
    assert os.getsid(one["ppid"]) != os.getsid(0)


def test_replaces_with_a_different_fit_only_after_the_new_one_plays(desk):
    assert desk.start(DP_1="a.gif").ok
    overlap = []
    original = desk.compositor.announce

    def record(event):
        if event == "openlayer>>slapper":
            overlap.append(len(desk.compositor.shown()))
        original(event)

    desk.compositor.announce = record
    batch = desk.start(DP_1=desk.file("a.gif", "contain"))
    result = batch.results["DP-1"]
    assert batch.ok and result.changed
    assert (result.previous.fit_mode, result.current.fit_mode) == ("cover", "contain")
    assert overlap == [2]
    assert desk.compositor.shown() == {("DP-1", desk.launches[-1]["pid"])}


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("crash.gif", "Pipeline failed to preroll"),
        ("image.gif", "gst-libav"),
        ("everywhere.gif", "also appeared on eDP-1"),
    ],
)
def test_a_failed_replacement_keeps_the_old_one(desk, name, reason):
    assert desk.start(DP_1="old.gif").ok
    batch = desk.start(DP_1=name, eDP_1="good.gif")
    failed = batch.results["DP-1"]
    assert not batch.ok and failed.status == "failed" and reason in failed.error
    assert not failed.changed and failed.current == failed.previous
    # The other monitor of the same request is not affected.
    assert batch.results["eDP-1"].ok
    assert desk.names() == {"DP-1": "old.gif", "eDP-1": "good.gif"}
    assert len(desk.leftovers()) == 2


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("never.gif", "did not report"),
        ("paused.gif", "does not play"),
        ("otherfile.gif", "does not play"),
        ("unmapped.gif", "not shown on DP-1"),
        ("background.gif", "not shown on DP-1"),
    ],
)
def test_needs_every_kind_of_evidence(desk, name, reason):
    seconds = motion.RECONCILE_SECONDS + motion_protocol.STOP_SECONDS + 1.5
    batch = desk.start(seconds, DP_1=name)
    assert batch.results["DP-1"].status == "failed"
    assert reason in batch.results["DP-1"].error
    assert desk.names() == {} and desk.compositor.shown() == set() and desk.leftovers() == []


def test_one_supervisor_for_concurrent_first_starts(desk):
    batches = {}

    def start(monitor):
        batches[monitor] = desk.start(**{monitor: "a.gif"})

    threads = [threading.Thread(target=start, args=(name,)) for name in ("DP_1", "eDP_1")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(batch.ok for batch in batches.values()), batches
    assert len({entry["ppid"] for entry in desk.launches}) == 1
    assert set(desk.names()) == {"DP-1", "eDP-1"}


def test_outlives_its_caller_without_holding_the_callers_output(desk):
    path = desk.file("a.gif").path
    script = (
        "import sys, time\n"
        "from backend.media import file_key\n"
        "from backend.motion import *\n"
        "import os\n"
        f"file = MotionFile({path!r}, 'gif', 'cover', file_key({path!r}, os.stat({path!r})))\n"
        "batch = start_motion({'DP-1': file}, motion_capability().renderer, time.monotonic() + 17)\n"
        "print(batch.ok)\n"
    )
    # Waits for the end of the output, which an inherited descriptor would delay.
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=15
    )
    assert (done.stdout, done.stderr) == ("True\n", "")
    assert desk.names() == {"DP-1": "a.gif"}


def test_ends_a_renderer_that_ignores_sigterm(desk):
    assert desk.start(DP_1="stubborn.gif").ok
    assert desk.stop("DP-1").ok
    assert not is_alive(desk.launches[0]["pid"])
    assert desk.leftovers() == []


def test_drains_output(desk):
    assert desk.start(DP_1="chatty.gif").ok


def test_reports_a_crash_once_it_happened(desk):
    assert desk.start(DP_1="a.gif", eDP_1="b.gif").ok
    victim = next(entry["pid"] for entry in desk.launches if entry["args"][11] == "DP-1")
    os.kill(victim, signal.SIGKILL)
    wait_for(lambda: desk.names() == {"eDP-1": "b.gif"})
    assert "DP-1" in motion_status().ended
    assert len(desk.leftovers()) == 1


@pytest.mark.parametrize("exits_itself", [True, False])
def test_fast_replug_ends_the_animation(desk, exits_itself):
    assert desk.start(DP_1="a.gif", eDP_1="b.gif").ok
    with desk.compositor.lock:
        desk.compositor.unplug("DP-1", close_surfaces=exits_itself)
        desk.compositor.plug("DP-1")
    wait_for(lambda: desk.names() == {"eDP-1": "b.gif"})
    assert motion_status().ended == {"DP-1": "DP-1 was disconnected"}
    # The monitor can be used again.
    assert desk.start(DP_1="a.gif").ok
    assert motion_status().ended == {}


def test_replug_during_startup_fails_the_candidate(desk):
    batches = []
    thread = threading.Thread(target=lambda: batches.append(desk.start(DP_1="late.gif")))
    thread.start()
    wait_for(lambda: desk.compositor.shown())
    started = time.monotonic()
    with desk.compositor.lock:
        desk.compositor.unplug("DP-1", close_surfaces=False)
        desk.compositor.plug("DP-1")
    thread.join()
    # Long before the renderer reports readiness.
    assert time.monotonic() - started < 1.2
    assert "was disconnected" in batches[0].results["DP-1"].error
    assert desk.names() == {} and desk.compositor.shown() == set()


def test_unexpected_monitor_later_ends_only_that_animation(desk):
    assert desk.start(DP_1="a.gif", eDP_1="b.gif").ok
    victim = next(entry["pid"] for entry in desk.launches if entry["args"][11] == "DP-1")
    with desk.compositor.lock:
        surface = next(s for s in desk.compositor.surfaces.values() if s["pid"] == victim)
        surface["monitors"].append("DP-10")
        desk.compositor.plug("DP-10")
    wait_for(lambda: desk.names() == {"eDP-1": "b.gif"})
    assert "DP-10" in motion_status().ended["DP-1"]


def test_disconnected_monitor(desk):
    batch = desk.start(DP_3="a.gif", eDP_1="b.gif")
    assert batch.results["DP-3"].error == "DP-3 is not connected"
    assert batch.results["eDP-1"].ok


def test_a_client_that_leaves_withdraws_its_request(desk):
    assert desk.start(DP_1="old.gif").ok
    with desk.send_start(DP_1="late.gif"):
        wait_for(lambda: len(desk.compositor.shown()) == 2)
    # The next request sees the final state, not one that may still change.
    status = motion._status(time.monotonic() + 3, settle=True)
    assert os.path.basename(status.running["DP-1"].path) == "old.gif"
    assert len(desk.compositor.shown()) == 1
    time.sleep(1.7)
    assert desk.names() == {"DP-1": "old.gif"}


def test_nothing_is_committed_after_the_deadline(desk):
    seconds = motion.RECONCILE_SECONDS + motion_protocol.STOP_SECONDS + 0.8
    batch = desk.start(seconds, DP_1="late.gif")
    assert "not ready in time" in batch.results["DP-1"].error
    time.sleep(1.2)
    assert desk.names() == {} and desk.compositor.shown() == set()

    # Without enough time nothing is launched at all.
    launched = len(desk.launches)
    batch = desk.start(motion.RECONCILE_SECONDS + 1, DP_1="a.gif")
    assert "deadline" in batch.results["DP-1"].error
    assert len(desk.launches) == launched


def test_a_withdrawn_request_is_settled_only_after_all_its_teardown(desk):
    assert desk.start(DP_1="old.gif").ok
    # One candidate ends at once, the other only when it is killed after two seconds.
    with desk.send_start(DP_1="late.gif", eDP_1="stubborn-late.gif"):
        wait_for(lambda: len(desk.compositor.shown()) == 3)
    assert "eDP-1" in wait_for(lambda: motion_status().unsettled)
    status = motion._status(time.monotonic() + 4, settle=True)
    assert status.known and status.unsettled == {}
    assert len(desk.compositor.shown()) == 1
    assert desk.names() == {"DP-1": "old.gif"}


def ask_to_stop(desk, **message):
    with desk.send(op="stop", **message) as connection:
        return json.loads(connection.makefile("rb").readline())


def test_stop_names_what_it_ended(desk):
    assert desk.start(DP_1=desk.file("a.gif", "contain"), eDP_1="b.mp4").ok
    (item,) = ask_to_stop(desk, monitors=["DP-1"])["previous"]
    path = str(desk.files / "a.gif")
    assert item == {"monitor": "DP-1", "path": path, "kind": "gif", "fit_mode": "contain"}
    # Nothing was attempted here, so this is also what still plays.
    late = ask_to_stop(desk, monitors=None, deadline=time.monotonic())
    assert [item["monitor"] for item in late["previous"]] == ["eDP-1"] and late["errors"]
    assert [item["monitor"] for item in ask_to_stop(desk, monitors=None)["previous"]] == ["eDP-1"]
    assert ask_to_stop(desk, monitors=None)["previous"] == []


def test_stop_names_what_an_earlier_stop_left_but_no_failed_candidate(desk):
    desk.compositor.released.clear()
    # A candidate that was never accepted, and one that an earlier stop could not remove.
    assert not desk.start(DP_1="everywhere.gif").ok
    desk.compositor.plug("DP-2")
    assert desk.start(DP_2="b.gif").ok
    assert not desk.stop("DP-2").ok
    assert set(desk.names()) == {"DP-1", "DP-2"}
    assert [item["monitor"] for item in ask_to_stop(desk, monitors=None)["previous"]] == ["DP-2"]
    desk.compositor.released.set()


def test_a_client_that_leaves_during_a_stop_does_not_hide_the_rest_of_it(desk):
    assert desk.start(DP_1="a.gif", eDP_1="stubborn.gif").ok
    pids = {entry["args"][11]: entry["pid"] for entry in desk.launches}
    with desk.send(op="stop", monitors=None):
        wait_for(lambda: not is_alive(pids["DP-1"]))
        assert is_alive(pids["eDP-1"])
    status = motion._status(time.monotonic() + 4, settle=True)
    assert (status.running, status.unsettled) == ({}, {})
    assert desk.compositor.shown() == set() and not is_alive(pids["eDP-1"])


def test_a_client_that_leaves_during_a_replacement_does_not_hide_the_rest_of_it(desk):
    assert desk.start(DP_1="stubborn.gif").ok
    with desk.send_start(DP_1="new.gif"):
        wait_for(lambda: desk.names() == {"DP-1": "new.gif"})
        assert is_alive(desk.launches[0]["pid"])
    status = motion._status(time.monotonic() + 4, settle=True)
    assert status.unsettled == {} and status.running["DP-1"].visible is True
    assert desk.compositor.shown() == {("DP-1", desk.launches[1]["pid"])}


def test_stop_does_nothing_once_its_deadline_passed(desk):
    assert desk.start(DP_1="a.gif").ok
    batch = stop_motion(["DP-1"], time.monotonic() + motion.RECONCILE_SECONDS - 0.5)
    assert batch.results["DP-1"].status == "failed" and "deadline" in batch.error
    assert not batch.results["DP-1"].changed

    # It expires while another change is running.
    with desk.send_start(eDP_1="late.gif") as other:
        wait_for(lambda: len(desk.launches) == 2)
        deadline = time.monotonic() + 0.3
        with desk.send(op="stop", monitors=["DP-1"], deadline=deadline) as connection:
            reply = json.loads(connection.makefile("rb").readline())
        assert other.recv(1)
    assert time.monotonic() > deadline
    assert "deadline" in reply["errors"]["DP-1"]
    assert desk.names() == {"DP-1": "a.gif", "eDP-1": "late.gif"}
    assert is_alive(desk.launches[0]["pid"])

    # Clients of protocol 1 send none.
    with desk.send(op="stop", protocol=1, monitors=["DP-1"]) as connection:
        assert json.loads(connection.makefile("rb").readline())["running"][0]["monitor"] == "eDP-1"
    assert desk.names() == {"eDP-1": "late.gif"}


def test_stop_waits_until_the_layer_is_gone(desk):
    assert desk.start(DP_1="a.gif").ok
    renderer = desk.launches[0]["pid"]
    desk.compositor.released.clear()
    batches = []
    thread = threading.Thread(target=lambda: batches.append(desk.stop("DP-1")))
    thread.start()
    wait_for(lambda: not is_alive(renderer))
    status = motion_status()
    assert status.running["DP-1"].visible is True and "DP-1" in status.unsettled
    desk.compositor.released.set()
    thread.join()
    assert batches[0].ok and desk.compositor.shown() == set()


@pytest.mark.parametrize("answered", [True, False])
def test_stop_is_not_confirmed_while_the_layer_remains(desk, monkeypatch, answered):
    assert desk.start(DP_1="a.gif", eDP_1="b.gif").ok
    desk.compositor.released.clear()
    if not answered:
        lose_answers(monkeypatch, "stop")
    result = desk.stop("DP-1").results["DP-1"]
    assert result.status == "failed" and result.current.visible is True
    assert result.error == "lost" or "still shown" in result.error
    # Trying again does not turn it into a success either.
    assert not desk.stop("DP-1").ok
    assert set(desk.names()) == {"DP-1", "eDP-1"}
    desk.compositor.released.set()
    wait_for(lambda: desk.names() == {"eDP-1": "b.gif"})
    assert desk.stop("DP-1").ok


def test_stop_is_unknown_without_a_layer_list(desk):
    assert desk.start(DP_1="a.gif").ok
    desk.compositor.muted = True
    batch = desk.stop("DP-1")
    assert batch.results["DP-1"].status == "unknown" and not batch.ok
    assert not is_alive(desk.launches[0]["pid"])
    desk.compositor.muted = False
    assert motion_status().running == {}


@pytest.mark.parametrize("answered", [True, False])
def test_start_is_not_confirmed_while_the_previous_layer_remains(desk, monkeypatch, answered):
    assert desk.start(DP_1="old.gif").ok
    desk.compositor.released.clear()
    if not answered:
        lose_answers(monkeypatch, "start")
    batch = desk.start(DP_1="new.gif", eDP_1="b.gif")
    result = batch.results["DP-1"]
    assert result.status == "failed" and os.path.basename(result.current.path) == "new.gif"
    assert batch.results["eDP-1"].ok
    desk.compositor.released.set()
    wait_for(lambda: motion_status().unsettled == {})
    assert desk.names() == {"DP-1": "new.gif", "eDP-1": "b.gif"}


@pytest.mark.parametrize("answered", [True, False])
def test_a_candidate_that_cannot_be_removed_stays_visible_to_clients(desk, monkeypatch, answered):
    desk.compositor.released.clear()
    if not answered:
        lose_answers(monkeypatch, "start")
    batch = desk.start(DP_1="everywhere.gif", eDP_1="good.gif")
    result = batch.results["DP-1"]
    assert result.status == "failed"
    assert os.path.basename(result.current.path) == "everywhere.gif"
    # Its last picture covers the good one, too.
    sibling = batch.results["eDP-1"]
    assert sibling.status == "failed" and sibling.current.visible is True
    assert "still shown" in sibling.error or not answered
    assert set(motion_status().unsettled) == {"DP-1", "eDP-1"}
    desk.compositor.plug("DP-2")
    assert desk.start(DP_2="independent.gif").results["DP-2"].ok
    assert not desk.stop("eDP-1").ok
    if answered:
        assert "also appeared on eDP-1" in result.error and "still shown" in result.error
    assert not desk.stop("DP-1").ok
    desk.compositor.released.set()
    wait_for(lambda: desk.names() == {"DP-2": "independent.gif"})
    assert desk.stop("DP-1", "eDP-1").ok


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.parametrize("all_monitors", [True, False])
def test_a_supervisor_that_dies_during_a_stop_confirms_nothing(
    desk, monkeypatch, sent, all_monitors
):
    assert desk.start(DP_1="stubborn.gif").ok
    desk.compositor.released.clear()
    supervisor = desk.supervisor

    def kill():
        os.kill(supervisor, signal.SIGKILL)
        wait_for(lambda: not desk.session.is_supervised())

    exchange = motion._exchange

    def kill_first(session, message, deadline):
        if message["op"] == "stop":
            kill()
        return exchange(session, message, deadline)

    if sent:
        batches = []
        names = () if all_monitors else ("DP-1",)
        thread = threading.Thread(target=lambda: batches.append(desk.stop(*names)))
        thread.start()
        wait_for(lambda: motion_status().unsettled)
        kill()
        thread.join()
        batch = batches[0]
    else:
        monkeypatch.setattr(motion, "_exchange", kill_first)
        batch = desk.stop(*(() if all_monitors else ("DP-1",)))
    assert desk.compositor.shown() != set()
    assert batch.results["DP-1"].status == "unknown" and not batch.ok
    shutil.rmtree(desk.session.directory)


def test_a_slow_monitor_list_does_not_delay_a_launch_past_its_limit(desk):
    assert desk.start(eDP_1="a.gif").ok
    desk.compositor.monitors_delay = 1
    seconds = motion.RECONCILE_SECONDS + motion_protocol.STOP_SECONDS + 0.6
    desk.compositor.monitors_asked.clear()
    batch = desk.start(seconds, DP_1="b.gif")
    assert desk.compositor.monitors_asked.is_set()
    assert "deadline" in batch.results["DP-1"].error
    assert len(desk.launches) == 1


def test_a_client_that_leaves_during_the_monitor_list_launches_nothing(desk):
    assert desk.start(eDP_1="a.gif").ok
    desk.compositor.monitors_delay = 0.5
    desk.compositor.monitors_asked.clear()
    with desk.send_start(DP_1="b.gif"):
        assert desk.compositor.monitors_asked.wait(2)
    time.sleep(0.7)
    assert motion._status(time.monotonic() + 3, settle=True).running.keys() == {"eDP-1"}
    assert len(desk.launches) == 1


def lose_answers(monkeypatch, operation):
    converse = motion._converse

    def lose_answer(connection, message, deadline):
        reply = converse(connection, message, deadline)
        if message["op"] == operation:
            raise motion.MotionError("lost")
        return reply

    monkeypatch.setattr(motion, "_converse", lose_answer)


def test_a_lost_answer_is_settled_by_asking_again(desk, monkeypatch):
    lose_answers(monkeypatch, "start")
    batch = desk.start(DP_1="a.gif", eDP_1="crash.gif")
    assert batch.results["DP-1"].ok
    assert batch.results["eDP-1"].status == "failed"
    assert batch.error == "lost"


def test_unanswered_layer_query_confirms_nothing(desk):
    assert desk.start(DP_1="a.gif").ok
    desk.compositor.muted = True
    status = motion_status()
    assert status.known and status.running["DP-1"].visible is None and status.error


def test_hung_supervisor_is_unknown_not_empty(desk):
    assert desk.start(DP_1="a.gif").ok
    supervisor = desk.supervisor
    os.kill(supervisor, signal.SIGSTOP)
    try:
        assert motion_status(time.monotonic() + 0.3).running is None
        batch = stop_motion(["DP-1"], time.monotonic() + 1)
        assert batch.results["DP-1"].status == "unknown" and not batch.ok
        assert not batch.results["DP-1"].changed
    finally:
        os.kill(supervisor, signal.SIGCONT)


def test_supervisor_death_ends_renderers_and_the_next_one_cleans_up(desk):
    assert desk.start(DP_1="a.gif").ok
    supervisor, renderer = desk.supervisor, desk.launches[0]["pid"]
    os.kill(supervisor, signal.SIGKILL)
    wait_for(lambda: not is_alive(renderer))
    wait_for(lambda: not desk.session.is_supervised())
    assert motion_status().running == {}
    assert desk.leftovers() == ["l1"] and os.path.exists(desk.session.control)

    foreign = Path(desk.session.directory, "notes")
    foreign.mkdir()
    assert desk.start(eDP_1="b.gif").ok
    assert desk.supervisor != supervisor
    assert sorted(desk.leftovers()) == ["l1", "notes"]
    assert desk.names() == {"eDP-1": "b.gif"}
    foreign.rmdir()


def test_termination_cleans_up(desk):
    assert desk.start(DP_1="a.gif").ok
    os.kill(desk.supervisor, signal.SIGTERM)
    wait_for(lambda: not os.path.exists(desk.session.directory))
    assert not is_alive(desk.launches[0]["pid"])


def test_an_older_supervisor_still_stops_but_starts_nothing(desk, monkeypatch):
    assert desk.start(DP_1="a.gif").ok
    old = desk.supervisor
    monkeypatch.setattr(motion, "PROTOCOL", motion_protocol.PROTOCOL + 1)
    batch = desk.start(DP_1="b.gif")
    assert "Stop all animations" in batch.results["DP-1"].error
    assert desk.names() == {"DP-1": "a.gif"}
    assert desk.stop().ok

    # Without animations it leaves. Its successor speaks the same protocol, hence the refusal.
    assert not desk.start(DP_1="b.gif").ok
    wait_for(lambda: not is_alive(old))
    monkeypatch.undo()


def test_answers_clients_of_protocol_1(desk):
    assert desk.start(DP_1="a.gif").ok

    def ask(line):
        with desk.session.connect(time.monotonic() + 1) as connection:
            connection.settimeout(6)
            connection.sendall(line)
            return json.loads(connection.makefile("rb").readline())

    status = ask(b'{"op":"status","protocol":1,"settle":true}\n')
    path = str(desk.files / "a.gif")
    (item,) = status["running"]
    assert (item["monitor"], item["path"], item["visible"]) == ("DP-1", path, True)
    assert status["error"] == "" and status["ended"] == {}
    refused = ask(
        b'{"op":"start","protocol":1,"request":"x","renderer":"/r","deadline":1,"targets":[]}\n'
    )
    assert refused["rejected"] and not refused["retiring"]
    stopped = ask(b'{"op":"stop","protocol":1,"monitors":["DP-1"]}\n')
    assert stopped["running"] == [] and stopped["errors"] == {}


@pytest.mark.parametrize(
    "line",
    [
        b"\n",
        b"[]\n",
        b"{}\n",
        b"not json\n",
        b'{"op":"start","protocol":2}\n',
        b'{"op":"stop","monitors":3}\n',
    ],
)
def test_survives_unusable_requests(desk, line):
    assert desk.start(DP_1="a.gif").ok
    with desk.session.connect(time.monotonic() + 1) as connection:
        connection.settimeout(2)
        connection.sendall(line)
        connection.recv(4096)
    assert desk.names() == {"DP-1": "a.gif"}


def test_a_file_that_changed_after_its_check_is_not_played(desk):
    file = desk.file("a.gif")
    Path(file.path).write_bytes(b"other")
    batch = desk.start(DP_1=file, eDP_1="b.gif")
    assert "changed after it was checked" in batch.results["DP-1"].error
    assert batch.results["eDP-1"].ok
    assert [entry["args"][11] for entry in desk.launches] == ["eDP-1"]


@pytest.mark.parametrize("replace", [True, False])
def test_a_file_that_changes_while_it_waits_for_its_turn_is_not_played(desk, replace):
    desk.compositor.plug("DP-2")
    file = desk.file("c.gif")
    batches = []

    def start():
        batches.append(desk.start(DP_1="late.gif", eDP_1="also-late.gif", DP_2=file))

    thread = threading.Thread(target=start)
    thread.start()
    wait_for(lambda: len(desk.launches) == motion_protocol.MAX_STAGED)
    if replace:
        os.replace(desk.file("other.gif").path, file.path)
    else:
        os.unlink(file.path)
    thread.join()
    results = batches[0].results
    assert results["DP-1"].ok and results["eDP-1"].ok
    assert results["DP-2"].status == "failed"
    assert ("changed after" if replace else "Cannot read") in results["DP-2"].error
    assert len(desk.launches) == 2


def test_reports_why_the_supervisor_did_not_start(desk):
    os.unlink(desk.session.hyprland_events)
    batch = desk.start(DP_1="a.gif")
    assert "cannot follow Hyprland events" in batch.results["DP-1"].error
    assert batch.results["DP-1"].status == "failed"
    shutil.rmtree(desk.session.directory)
