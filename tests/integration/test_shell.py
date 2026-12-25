"""quickshell/wallpaper/shell.qml with stubs for Quickshell, so nothing reaches the desktop."""

import os
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
PICKER = HERE.parents[1] / "quickshell" / "wallpaper"


def test_shell(tmp_path):
    shutil.copytree(PICKER, tmp_path / "wallpaper", ignore=shutil.ignore_patterns("shell.qml"))
    # QML cannot declare attached properties, so the stubs have no WlrLayershell.
    text, removed = re.subn(r"(?m)^\s*WlrLayershell\..*\n", "", (PICKER / "shell.qml").read_text())
    assert removed == 3
    (tmp_path / "wallpaper" / "Shell.qml").write_text(text)
    shutil.copy(HERE / "shell" / "tst_shell.qml", tmp_path)
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    # Built from nothing, so the desktop's session cannot be reached.
    done = subprocess.run(
        ["/usr/lib/qt6/bin/qmltestrunner", "-input", str(tmp_path / "tst_shell.qml"),
         "-import", str(HERE / "shell" / "stubs")],
        env={"PATH": os.defpath, "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(runtime), "LC_ALL": "C.UTF-8",
             "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software", "QML_DISABLE_DISK_CACHE": "1"},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
    )
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert " 0 failed" in output and "ReferenceError" not in output and "TypeError" not in output, output
    # Written only by the one test that asks for a trace.
    assert output.count('TRACE {"point":"shown","sinceOpen":') == 1, output
