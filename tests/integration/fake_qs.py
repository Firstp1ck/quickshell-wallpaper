"""Plays Quickshell for bin/quickshell-wallpaper. FAKE_QS names its state directory; every call is logged there.

`instance` holds "open" or "closed" while an instance runs, `pid` its process. Files that change the behavior:
`loading` (calls left that a loading instance answers with "Target not found." and status 0), `helpless` (the helper is
never ready), `hang` (calls get no answer), `broken` (a start fails), `lost` (a start leaves a process that qs does not
know), `frozen` (the instance ignores being told to end) and `elsewhere` (it runs on another display).
"""

import fcntl
import json
import os
import signal
import sys
import time
from pathlib import Path

root, arguments = Path(os.environ["FAKE_QS"]), sys.argv[1:]
instance, pid_file, loading = root / "instance", root / "pid", root / "loading"


def log(name, entry):
    with open(root / name, "a") as stream:
        stream.write(json.dumps(entry) + "\n")


def has(name):
    return (root / name).exists()


def missing(more=""):
    print(f'No running instances for "{arguments[arguments.index("-p") + 1]}"{more}')
    sys.exit(255)


def daemon():
    """The detached instance: it keeps what it inherited, as the real one does."""
    os.setsid()
    if has("frozen"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    log("daemons", {"files": [os.path.realpath(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")
                              if os.path.exists(f"/proc/self/fd/{fd}")],
                    "cwd": os.getcwd(), "mark": os.environ.get("QUICKSHELL_WALLPAPER_START")})
    pid_file.write_text(str(os.getpid()))
    if not has("lost"):
        instance.write_text("closed")
    time.sleep(60)
    os._exit(0)


def ipc():
    if has("hang"):
        time.sleep(30)
    call = arguments[arguments.index("call") + 1:]
    # The real one parses a name that begins with a dash as its own option, prints help and exits with 0.
    if "--" in call:
        call.remove("--")
    elif any(argument.startswith("-") for argument in call):
        print("Call an IpcHandler function.")
        return
    if not instance.exists():
        missing()
    if loading.exists():
        left = int(loading.read_text())
        loading.write_text(str(left - 1)) if left > 1 else loading.unlink()
        print("Target not found.")
        return
    target, function, *_ = call
    assert target == "wallpaper"
    state = instance.read_text()
    if function == "state":
        print(state)
    elif function == "ready":
        print("false" if has("helpless") else "true")
    elif function == "toggle":
        instance.write_text("closed" if state == "open" else "open")
    elif function in ("open", "close"):
        instance.write_text({"open": "open", "close": "closed"}[function])


def kill():
    if has("elsewhere"):
        missing(' present on the current display "wayland-9"')
    if not instance.exists():
        missing()
    if has("frozen"):
        try:
            os.kill(int(pid_file.read_text()), 0)
            print("still there")
            return
        except ProcessLookupError:
            instance.unlink()
            missing()
    os.kill(int(pid_file.read_text()), signal.SIGTERM)
    instance.unlink()


with open(root / "lock", "w") as lock:
    log("calls", {"arguments": arguments, "selection": [name for name in os.environ if name.startswith("QS_CONFIG")]})
    if "ipc" in arguments:
        if not has("hang"):
            fcntl.flock(lock, fcntl.LOCK_EX)
        ipc()
    elif "kill" in arguments:
        kill()
    else:
        assert arguments[:2] == ["-n", "-d"]
        lock.close()
        time.sleep(0.2)  # Long enough for a second caller to miss the instance as well.
        if has("broken"):
            sys.exit(1)
        if os.fork() == 0:
            daemon()
        deadline = time.monotonic() + 3
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
