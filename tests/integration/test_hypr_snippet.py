"""hypr/wallpaper.lua against a stand-in for Hyprland's `hl`."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SNIPPET = ROOT / "hypr" / "wallpaper.lua"
LUA = shutil.which("lua") or shutil.which("luajit")
pytestmark = pytest.mark.skipif(LUA is None, reason="missing tool: lua")

# Runs the file in arg[1], presses the bound key on the monitor arg[2] and logs in. Prints one line per event.
# An unknown member of `hl`, such as a layer rule, is an error.
STAND_IN = r"""
local press, login
hl = {
    bind = function(keys, action, options)
        assert(type(options.description) == "string")
        press = action
        print("bind " .. keys)
    end,
    exec_cmd = function(command) print("exec " .. command) end,
    get_monitor_at_cursor = function() return arg[2] and { name = arg[2] } end,
    on = function(event, action) login = action; print("on " .. event) end,
}
dofile(arg[1])
print("loaded")
press()
login()
"""


@pytest.fixture
def play(tmp_path):
    def run(configuration, *monitor):
        file = tmp_path / "configuration.lua"
        file.write_text(configuration)
        done = subprocess.run([LUA, "-", str(file), *monitor], input=STAND_IN, capture_output=True, text=True,
                              timeout=10, cwd=tmp_path, env={"PATH": os.defpath})
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout.splitlines()

    return run


def checkout(path):
    """A checkout with the snippet and a command that prints the arguments it gets."""
    (path / "hypr").mkdir(parents=True)
    shutil.copy(SNIPPET, path / "hypr")
    command = path / "bin" / "quickshell-wallpaper"
    command.parent.mkdir()
    command.write_text("#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    command.chmod(0o755)
    return path


def called(lines):
    """Hand every command to the shell as Hyprland does, and return the arguments that arrived."""
    commands = [line.removeprefix("exec ") for line in lines if line.startswith("exec ")]
    return [json.loads(subprocess.run(["sh", "-c", command], check=True, capture_output=True, text=True,
                                      timeout=10, env={"PATH": os.defpath}).stdout) for command in commands]


def test_syntax():
    subprocess.run([LUA, "-e", "assert(loadfile(arg[1]))", "-", str(SNIPPET)], check=True, timeout=10,
                   stdin=subprocess.DEVNULL)


def test_defaults(play, tmp_path):
    path = checkout(tmp_path / "checkout")
    lines = play(f'dofile("{path}/hypr/wallpaper.lua")', "DP-1")
    assert lines == ["bind SUPER + SHIFT + ALT + W", "on hyprland.start", "loaded",
                     f"exec '{path}/bin/quickshell-wallpaper' toggle 'DP-1'",
                     f"exec '{path}/bin/quickshell-wallpaper' start"]


@pytest.mark.parametrize("monitor", ["DP-1", "it's", "two words", "'; echo no; '", "$(id) `id` \"x\"", "-h", None])
def test_the_shell_gets_every_name_whole(play, tmp_path, monitor):
    path = checkout(tmp_path / "it's $HOME; a \"checkout\"")
    lines = play(f"dofile([==[{path}/hypr/wallpaper.lua]==])", *([monitor] if monitor else []))
    assert called(lines) == [["toggle", monitor or ""], ["start"]]


def test_the_configuration_chooses_keys_and_checkout(play, tmp_path):
    path, other = checkout(tmp_path / "checkout"), checkout(tmp_path / "other")
    lines = play(f'QUICKSHELL_WALLPAPER = {{ keys = "SUPER + ALT + W", repository = "{other}" }}\n'
                 f'dofile("{path}/hypr/wallpaper.lua")', "DP-1")
    assert lines[0] == "bind SUPER + ALT + W"
    assert f"exec '{other}/bin/quickshell-wallpaper' start" in lines


def test_a_relative_path_says_what_to_do(play, tmp_path):
    checkout(tmp_path / "checkout")
    done = subprocess.run([LUA, "-e", 'print(pcall(dofile, "hypr/wallpaper.lua"))'], cwd=tmp_path / "checkout",
                          capture_output=True, text=True, timeout=10)
    assert done.stdout.startswith("false\t") and "absolute path, or set QUICKSHELL_WALLPAPER.repository" in done.stdout
