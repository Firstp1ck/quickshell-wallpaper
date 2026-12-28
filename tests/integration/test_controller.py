"""bin/quickshell-wallpaper with fake qs and hyprctl; the real ones are not even on the PATH."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
COMMAND = ROOT / "bin" / "quickshell-wallpaper"
CONFIG = str(ROOT / "quickshell" / "wallpaper" / "shell.qml")
TOOLS = ("bash", "env", "readlink", "dirname", "timeout", "flock", "sleep", "cat", "grep", "stat")


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)
    return path


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


def wait_until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


class Desk:
    """One isolated session."""

    def __init__(self, base):
        self.base, self.fake = base, base / "fake"
        for name in ("home", "run", "cache", "config", "tools", "fake", "walls"):
            (base / name).mkdir(mode=0o700)
        for name in TOOLS:
            (base / "tools" / name).symlink_to(shutil.which(name))
        shell = shutil.which("bash")
        python = shlex.quote(sys.executable)
        executable(base / "tools" / "python3", f'#!{shell}\nexec {python} "$@"\n')
        (base / "tools" / "hyprctl").symlink_to(ROOT / "tests" / "fakes" / "hyprctl")
        # Not called qs, so that a call which ignores QS_BIN fails.
        fake_qs = shlex.quote(str(HERE / "fake_qs.py"))
        self.qs = executable(base / "fake-qs", f'#!{shell}\nexec {python} -B {fake_qs} "$@"\n')
        self.hyprctl = base / "hyprctl.json"
        self.hyprctl.write_text(json.dumps({
            "monitors": [{"name": name, "focused": name == "DP-1", "width": 1920, "height": 1080, "scale": 1.0,
                          "transform": 0, "disabled": False} for name in ("DP-1", "DP-2")],
            "active": {}, "behavior": {}}))
        # Built from nothing, so the desktop's session cannot be reached.
        self.environment = {
            "PATH": str(base / "tools"), "HOME": str(base / "home"), "LC_ALL": "C.UTF-8", "QS_BIN": str(self.qs),
            "XDG_RUNTIME_DIR": str(base / "run"), "XDG_CACHE_HOME": str(base / "cache"),
            "XDG_CONFIG_HOME": str(base / "config"), "FAKE_QS": str(self.fake),
            "FAKE_HYPRCTL_STATE": str(self.hyprctl), "QUICKSHELL_WALLPAPER_DIR": str(base / "walls"),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={base}/no-bus"}
        for name in ("qs", "quickshell"):
            assert shutil.which(name, path=self.environment["PATH"]) is None
        assert Path(shutil.which("hyprctl", path=self.environment["PATH"])).resolve() == ROOT / "tests/fakes/hyprctl"

    def start(self, *arguments, program=COMMAND, cwd=None):
        return subprocess.Popen([program, *arguments], env=self.environment, cwd=cwd or self.base,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def run(self, *arguments, **options):
        process = self.start(*arguments, **options)
        output, errors = process.communicate(timeout=30)
        return process.returncode, output, errors

    def log(self, name):
        path = self.fake / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def functions(self):
        """The IPC functions called so far, with their arguments."""
        calls = [call["arguments"] for call in self.log("calls")]
        return [call[call.index("wallpaper") + 1:] for call in calls if "ipc" in call]

    def set(self, name, text=""):
        (self.fake / name).write_text(text)

    def unset(self, name):
        (self.fake / name).unlink()

    @property
    def state(self):
        path = self.fake / "instance"
        return path.read_text() if path.exists() else None

    @property
    def pid(self):
        return int((self.fake / "pid").read_text())

    @property
    def active(self):
        return json.loads(self.hyprctl.read_text())["active"]

    def image(self, name, color="red"):
        path = self.base / "walls" / name
        Image.new("RGB", (64, 36), color).save(path)
        return str(path)


@pytest.fixture
def desk(tmp_path):
    desk = Desk(tmp_path)
    yield desk
    if (desk.fake / "pid").exists() and alive(desk.pid):
        os.kill(desk.pid, signal.SIGKILL)


def test_appimage_session(desk):
    image = os.environ.get("TEST_WALLPAPER_APPIMAGE")
    if not image:
        pytest.skip("set TEST_WALLPAPER_APPIMAGE to test a built AppImage")

    for name in ("cp", "mkdir", "mktemp", "mv", "rm"):
        (desk.base / "tools" / name).symlink_to(shutil.which(name))
    data_home = desk.base / "appimage data"
    desk.environment.update(APPIMAGE_EXTRACT_AND_RUN="1", XDG_DATA_HOME=str(data_home))

    assert desk.run("--help", program=image)[0] == 0
    assert desk.run("start", program=image) == (0, "", "")
    assert desk.run("status", program=image) == (0, "running\n", "")
    assert desk.run(program=image) == (0, "", "")
    assert desk.state == "open"

    wallpaper = desk.image("packaged.png")
    assert desk.run("apply", "DP-1", "walls/packaged.png", program=image) == (
        0, "Assigned packaged.png to DP-1 (Cover)\n", ""
    )
    assert desk.active["DP-1"] == wallpaper
    assert desk.run("stop", program=image) == (0, "", "")
    assert desk.run("status", program=image) == (1, "stopped\n", "")
    configs = {Path(call["arguments"][call["arguments"].index("-p") + 1]) for call in desk.log("calls")}
    config, = configs
    assert config.is_relative_to(data_home)
    assert config.is_file()


def test_a_session(desk):
    # A selection inherited from another Quickshell application must not get in the way.
    desk.environment.update(QS_CONFIG_PATH="/other", QS_CONFIG_NAME="other")
    assert desk.run("status") == (1, "stopped\n", "")
    assert desk.run("start") == (0, "", "")
    assert desk.run("start") == (0, "", "")
    assert desk.run("status") == (0, "running\n", "")
    for arguments, function, state in (
        (["toggle", "DP-1"], ["toggle", "DP-1"], "open"),
        (["toggle"], ["toggle", ""], "closed"),
        (["open", ""], ["open", ""], "open"),
        (["open", "-weird-mon"], ["open", "-weird-mon"], "open"),
        (["open", "--help"], ["open", "--help"], "open"),
        (["refresh"], ["refresh"], "open"),
        (["close"], ["close"], "closed"),
    ):
        before = len(desk.log("calls"))
        assert desk.run(*arguments) == (0, "", ""), arguments
        assert (desk.functions()[-1], desk.state) == (function, state)
        assert len(desk.log("calls")) == before + 1  # Nothing else delays a warm key press.
    pid = desk.pid
    assert desk.run("stop") == (0, "", "")
    assert desk.state is None and not alive(pid)
    assert desk.run("status") == (1, "stopped\n", "")
    assert desk.run("stop") == (0, "", "")
    assert len(desk.log("daemons")) == 1
    for call in desk.log("calls"):
        assert call["arguments"][call["arguments"].index("-p") + 1] == CONFIG and call["selection"] == []


def test_close_and_refresh_start_nothing(desk):
    assert desk.run("close") == desk.run("refresh") == (0, "", "")
    assert desk.log("daemons") == []


@pytest.mark.parametrize("command", ["toggle", "open"])
def test_a_cold_opening_waits_for_a_loading_instance(desk, command):
    desk.set("loading", "4")
    assert desk.run(command, "DP-2") == (0, "", "")
    assert (desk.state, desk.functions()[-1]) == ("open", [command, "DP-2"])
    assert desk.functions().count(["state"]) >= 5


def test_a_loading_instance_does_not_count_as_running(desk):
    desk.set("instance", "closed")
    desk.set("loading", "1")
    assert desk.run("status") == (1, "stopped\n", "")


def test_the_daemon_does_not_inherit_the_lock(desk):
    assert desk.run("toggle")[0] == 0
    [daemon] = desk.log("daemons")
    lock = str(desk.base / "run" / "quickshell-wallpaper.lock")
    assert Path(lock).exists() and lock not in daemon["files"]
    assert daemon["cwd"] == desk.environment["HOME"]
    assert subprocess.run(["flock", "-n", lock, "true"], timeout=5).returncode == 0
    assert desk.run("stop")[0] == 0 and desk.run("start")[0] == 0


def test_concurrent_cold_toggles_start_once(desk):
    processes = [desk.start("toggle") for _ in range(2)]
    for process in processes:
        assert (process.communicate(timeout=30), process.returncode) == (("", ""), 0)
    assert len(desk.log("daemons")) == 1
    assert desk.state == "closed"  # Two toggles, as with a running instance.


def test_through_a_symlink(desk):
    link = desk.base / "link"
    link.symlink_to(COMMAND)
    assert desk.run("open", program=link) == (0, "", "")
    assert CONFIG in desk.log("calls")[0]["arguments"]


def test_the_lock_file_is_neither_emptied_nor_followed(desk):
    lock, other = desk.base / "run" / "quickshell-wallpaper.lock", desk.base / "other"
    lock.write_text("text")
    assert desk.run("start")[0] == 0
    assert lock.read_text() == "text"
    lock.unlink()
    other.write_text("text")
    lock.symlink_to(other)
    status, _, errors = desk.run("stop")
    assert status == 1 and "belongs to something else" in errors
    assert other.read_text() == "text" and desk.state == "closed"


@pytest.mark.parametrize("value, message", [(None, "is not set"), ("", "is not set"), ("run", "not a directory"),
                                            ("/nowhere", "not a directory"), ("/", "not a directory")])
def test_the_runtime_directory_is_required(desk, value, message):
    del desk.environment["XDG_RUNTIME_DIR"]
    if value is not None:
        desk.environment["XDG_RUNTIME_DIR"] = value
    for command in ("start", "stop", "toggle", "open"):
        status, _, errors = desk.run(command)
        assert status == 1 and "XDG_RUNTIME_DIR" in errors and message in errors
    assert desk.log("calls") == []


def test_a_failed_start(desk):
    desk.set("broken")
    status, output, errors = desk.run("toggle")
    assert (status, output) == (1, "") and "did not start" in errors


def test_a_start_that_never_answers_leaves_nothing_behind(desk):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             env={"QUICKSHELL_WALLPAPER_START": f"/another/session:{CONFIG}:1-1"})
    try:
        desk.set("lost")
        status, _, errors = desk.run("toggle")
        assert status == 1 and "did not answer within" in errors
        assert not alive(desk.pid)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_start_waits_for_the_helper(desk):
    desk.set("helpless")
    status, _, errors = desk.run("start")
    assert status == 1 and "its helper does not" in errors
    assert desk.run("toggle")[0] == 0  # The picker opens all the same and says what is wrong.


def test_an_instance_that_hangs_gets_no_rival(desk):
    desk.set("instance", "closed")
    desk.set("hang")
    status, _, errors = desk.run("toggle")
    assert status == 1 and "does not answer" in errors
    assert desk.log("daemons") == []


def test_stop_ends_an_instance_that_ignores_it(desk):
    desk.set("frozen")
    assert desk.run("start")[0] == 0
    status, _, errors = desk.run("stop")
    assert (status, errors) == (0, "") and not alive(desk.pid)


def test_the_runtime_directory_rejects_symlinks_and_shared_permissions(desk, tmp_path):
    target = tmp_path / "real-run"
    target.mkdir(mode=0o700)
    link = tmp_path / "link-run"
    link.symlink_to(target)
    desk.environment["XDG_RUNTIME_DIR"] = str(link)
    status, _, errors = desk.run("start")
    assert status == 1 and "not a directory" in errors

    for bad_mode in (0o770, 0o777):
        shared = tmp_path / f"shared-{oct(bad_mode)}"
        shared.mkdir()
        shared.chmod(bad_mode)
        desk.environment["XDG_RUNTIME_DIR"] = str(shared)
        status, _, errors = desk.run("start")
        assert status == 1 and "writable by other users" in errors


def test_stop_does_not_claim_an_instance_on_another_display(desk):
    desk.set("frozen")
    desk.environment["WAYLAND_DISPLAY"] = "wayland-1"
    assert desk.run("start")[0] == 0
    pid = desk.pid
    assert alive(pid)
    try:
        desk.environment["WAYLAND_DISPLAY"] = "wayland-2"
        desk.set("elsewhere")
        status, _, errors = desk.run("stop")
        assert status == 1 and "still runs" in errors and "wayland-9" in errors
        assert alive(pid)
        (desk.fake / "elsewhere").unlink()
        desk.environment["WAYLAND_DISPLAY"] = "wayland-1"
        status, output, errors = desk.run("stop")
        assert (status, output, errors) == (0, "", "") and not alive(pid)
    finally:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


def refreshes(desk):
    return desk.functions().count(["refresh"])


def test_wallpaper_commands_without_a_picker(desk):
    path = desk.image("a.png")
    assert desk.run("apply", "DP-1", path, "contain") == (0, "Assigned a.png to DP-1 (Contain)\n", "")
    assert desk.active == {"DP-1": path}
    assert desk.run("random")[0] == 0
    assert desk.active == {"DP-1": path, "DP-2": path}
    assert desk.log("daemons") == []


def test_wallpaper_commands_refresh_a_running_picker(desk):
    a, b = desk.image("a.png"), desk.image("b.png", "blue")
    assert desk.run("start")[0] == 0
    assert desk.run("apply", "all", a)[0] == 0
    wait_until(lambda: refreshes(desk) == 1)
    assert desk.active == {"DP-1": a, "DP-2": a}
    assert desk.run("random", "DP-2")[0] == 0
    wait_until(lambda: refreshes(desk) == 2)
    assert desk.active == {"DP-1": a, "DP-2": b}


def test_stop_animation_refreshes_a_running_picker(desk):
    assert desk.run("start")[0] == 0
    status, output, errors = desk.run("stop-animation", "DP-1")
    assert (status, errors) == (0, "") and output == "No animation was playing on DP-1\n"
    wait_until(lambda: refreshes(desk) == 1)
    status, _output, errors = desk.run("random", "--media", "video")
    assert status == 1 and "found" in errors


def test_restore_in_a_new_session(desk):
    a, b = desk.image("a.png"), desk.image("b.png", "blue")
    assert desk.run("start")[0] == 0
    assert desk.run("restore") == (0, "No wallpaper was saved yet\n", "")
    assert desk.run("apply", "DP-1", a, "contain")[0] == 0
    assert desk.run("apply", "DP-2", b, "tile")[0] == 0
    desk.hyprctl.write_text(json.dumps({**json.loads(desk.hyprctl.read_text()), "active": {}}))
    wait_until(lambda: refreshes(desk) == 3)
    # Each monitor is reported once.
    assert desk.run("restore") == (0, "Restored a.png to DP-1 (Contain); Restored b.png to DP-2 (Tile)\n", "")
    assert desk.active == {"DP-1": a, "DP-2": b}
    wait_until(lambda: refreshes(desk) == 4)


def test_a_picker_that_hangs_does_not_delay_a_wallpaper(desk):
    path = desk.image("a.png")
    desk.set("instance", "closed")
    desk.set("hang")
    begin = time.monotonic()
    assert desk.run("apply", "all", path)[0] == 0
    assert time.monotonic() - begin < 4


def test_failed_wallpaper_commands(desk):
    path = desk.image("a.png")
    assert desk.run("start")[0] == 0
    for arguments, message in (
        (["apply", "all", path, ""], "Unknown fit mode"),
        (["apply", "all", path, "stretch"], "0.8.5"),
        (["apply", "", path], "No target monitor"),
        (["apply", "DP-1", ""], ""),
        (["apply", "-weird", path], "not connected"),
        (["random", ""], "No target monitor"),
        (["random", "-weird"], "not connected"),
    ):
        status, output, errors = desk.run(*arguments)
        assert (status, output) == (1, ""), arguments
        assert message in errors and errors.startswith("quickshell-wallpaper: ")
    time.sleep(0.5)  # A refresh would come from the background.
    assert refreshes(desk) == 0 and desk.active == {}


def test_a_relative_path_means_the_callers_directory(desk):
    path = desk.image("-a b.png")
    assert desk.run("apply", "DP-1", "-a b.png", cwd=desk.base / "walls")[0] == 0
    assert desk.active == {"DP-1": path}


def test_the_exit_status_of_the_backend_is_kept(desk):
    executable(desk.base / "tools" / "python3", f'#!{shutil.which("bash")}\nprintf "%s|" "$PWD" "$@"\nexit 7\n')
    assert desk.run("apply", "all", "/x", "") == (7, f"{ROOT}|-B|-m|backend.cli|apply|--|all|/x||", "")
    assert desk.run("random") == (7, f"{ROOT}|-B|-m|backend.cli|random|--|", "")
    for arguments, forwarded in (
        (["random", "--media", "gif"], "random|--media|gif|--"),
        (["random", "--media=all", "-weird"], "random|--media|all|--|-weird"),
        (["random", "--media", "still", ""], "random|--media|still|--|"),
        (["stop-animation"], "stop-animation|--"),
        (["stop-animation", "-weird"], "stop-animation|--|-weird"),
        (["restore"], "restore"),
    ):
        assert desk.run(*arguments) == (7, f"{ROOT}|-B|-m|backend.cli|{forwarded}|", "")


def test_usage(desk):
    for arguments in ([], ["frobnicate"], ["toggle", "a", "b"], ["random", "a", "b"], ["close", "a"], ["status", "a"],
                      ["apply"], ["apply", "all"], ["apply", "all", "/x", "cover", "y"],
                      ["random", "--media"], ["random", "--media", "audio"], ["random", "--media="],
                      ["random", "--media", "gif", "a", "b"], ["stop-animation", "a", "b"], ["restore", "a"]):
        status, output, errors = desk.run(*arguments)
        assert (status, output) == (2, "") and "Usage: quickshell-wallpaper" in errors
    status, output, errors = desk.run("--help")
    assert (status, errors) == (0, "") and "toggle [monitor]" in output
    assert desk.log("calls") == []
