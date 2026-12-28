"""The AppImage payload and what its processes inherit. Animations need every backend module and unchanged host tools.

build.sh runs for real, except that its downloads are replaced: the packaging tool keeps the AppDir instead of
building an image. Set TEST_WALLPAPER_APPIMAGE to check a built AppImage and its runtime as well.
"""

import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGED = ("backend", "bin", "hypr", "quickshell")
# Set by bash, or by the AppImage runtime for the name it was called with.
SHELL_VARIABLES = {"PWD", "OLDPWD", "SHLVL", "_", "ARGV0"}

PACKAGING_TOOL = """#!/usr/bin/env bash
# Called with ... <AppDir> <output file>
cp -R -- "${@: -2:1}" "$KEEP_APPDIR"
printf 'image' > "${@: -1}"
"""
CURL = """#!/usr/bin/env bash
while [[ $1 != --output ]]; do shift; done
cp -- "$PACKAGING_TOOL" "$2"
"""
# Only the replaced downloads are checked this way. The payload digest is a real one.
SHA256SUM = """#!/usr/bin/env bash
if [[ ${1:-} == --check ]]; then exec cat >/dev/null; fi
exec %s "$@"
"""
IMPORT_ALL = """
import importlib, json, sys
from pathlib import Path
names = sorted(path.stem for path in Path("backend").glob("*.py"))
files = [importlib.import_module(f"backend.{name}").__file__ for name in names if name != "__init__"]
from backend.motion import motion_capability
capability = motion_capability()
print(json.dumps({"files": files, "renderer": capability.renderer, "error": capability.error}))
"""


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)
    return path


def sources(root):
    return {str(path.relative_to(root)) for name in PACKAGED for path in (root / name).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts}


@pytest.fixture(scope="module")
def appdir(tmp_path_factory):
    if platform.machine() != "x86_64":
        pytest.skip("build.sh supports x86_64 only")
    base = tmp_path_factory.mktemp("packaging")
    tools = base / "tools"
    tools.mkdir()
    executable(tools / "curl", CURL)
    executable(tools / "sha256sum", SHA256SUM % shlex.quote(shutil.which("sha256sum")))
    environment = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "KEEP_APPDIR": str(base / "AppDir"),
                   "PACKAGING_TOOL": str(executable(base / "appimagetool", PACKAGING_TOOL))}
    subprocess.run([ROOT / "packaging/appimage/build.sh", "v0.0.0", base / "dist"], env=environment, check=True,
                   capture_output=True, timeout=60)
    return base / "AppDir"


def test_the_payload_has_every_source_file(appdir):
    assert sources(appdir / "payload") == sources(ROOT)


@pytest.fixture
def runtime():
    # Not below tmp_path, which can be too long for a socket.
    with tempfile.TemporaryDirectory(prefix="qsw-", dir="/tmp") as path:
        yield path


@pytest.mark.parametrize("libraries", [None, "/host/libraries"])
@pytest.mark.parametrize("built", [False, True], ids=["AppRun", "AppImage"])
def test_the_backend_finds_host_tools_after_the_image_is_gone(appdir, tmp_path, runtime, built, libraries):
    image = os.environ.get("TEST_WALLPAPER_APPIMAGE")
    if built and not image:
        pytest.skip("set TEST_WALLPAPER_APPIMAGE to test a built AppImage")
    tools, seen = tmp_path / "tools", tmp_path / "seen"
    tools.mkdir()
    seen.mkdir()
    # In place of the backend, which would change the wallpaper.
    executable(tools / "python3", '#!/usr/bin/env bash\nenv -0 > "$SEEN/environment"\npwd -P > "$SEEN/directory"\n')
    renderer = executable(tools / "gslapper-qsw", "#!/bin/sh\necho qsw-exact-v1\n")
    given = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "LC_ALL": "C.UTF-8", "SEEN": str(seen),
             "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_RUNTIME_DIR": runtime, "WAYLAND_DISPLAY": "test",
             "HYPRLAND_INSTANCE_SIGNATURE": "test", "QS_BIN": "/bin/true"}
    if libraries:
        given["LD_LIBRARY_PATH"] = libraries
    if built:
        program = image
        given["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    else:
        program = shutil.copytree(appdir, tmp_path / "AppDir") / "AppRun"
    subprocess.run([program, "apply", "all", "clip.mp4"], env=given, cwd=tmp_path, check=True, timeout=30)
    shutil.rmtree(tmp_path / "AppDir", ignore_errors=True)

    entries = (seen / "environment").read_text().split("\0")
    inherited = dict(entry.split("=", 1) for entry in entries if entry)
    assert {name for name, _ in inherited.items() ^ given.items()} <= SHELL_VARIABLES

    installed = Path((seen / "directory").read_text().rstrip("\n"))
    assert installed.is_relative_to(tmp_path / "data")
    answer = subprocess.run([sys.executable, "-B", "-c", IMPORT_ALL], env=inherited, cwd=installed, check=True,
                            stdout=subprocess.PIPE, timeout=30)
    found = json.loads(answer.stdout)
    assert {Path(file).name for file in found["files"]} == {
        path.name for path in (ROOT / "backend").glob("*.py")} - {"__init__.py"}
    assert all(Path(file).is_relative_to(installed) for file in found["files"])
    assert (found["renderer"], found["error"]) == (str(renderer), "")
