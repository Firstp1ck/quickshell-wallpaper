"""Isolates every test from the real desktop: fake hyprctl, temporary HOME and XDG dirs."""

import json
import os
import shutil
import struct
import sys
import zlib
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
FAKES = ROOT / "tests" / "fakes"


def monitor(name, *, focused=False, width=2560, height=1440, transform=0, **extra):
    return {
        "name": name,
        "focused": focused,
        "width": width,
        "height": height,
        "scale": 1.0,
        "transform": transform,
        "disabled": False,
        **extra,
    }


class FakeHyprctl:
    """Controls tests/fakes/hyprctl through its state file."""

    def __init__(self, path: Path):
        self.path = path
        self.write(
            {
                "monitors": [
                    monitor("DP-1", focused=True),
                    monitor("DP-2", width=1920, height=1080, transform=1),
                ],
                "active": {},
                "behavior": {},
            }
        )

    def read(self):
        return json.loads(self.path.read_text())

    def write(self, state):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state))
        os.replace(temporary, self.path)

    def set(self, **changes):
        self.write({**self.read(), **changes})

    def behave(self, **behavior):
        """behave(listactive={...}) or behave(**{"wallpaper:DP-2": {...}})."""
        self.set(behavior=behavior)

    @property
    def active(self):
        return self.read()["active"]

    @property
    def calls(self):
        log = Path(f"{self.path}.calls")
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    @property
    def wallpaper_requests(self):
        return [call[2] for call in self.calls if call[:2] == ["hyprpaper", "wallpaper"]]


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path_factory):
    base = tmp_path_factory.mktemp("sandbox")
    for variable, name in (
        ("HOME", "home"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "run"),
    ):
        directory = base / name
        directory.mkdir(mode=0o700)
        monkeypatch.setenv(variable, str(directory))
    monkeypatch.setenv("PATH", f"{FAKES}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_HYPRCTL_STATE", str(base / "hyprctl.json"))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={base}/no-bus")
    monkeypatch.delenv("QUICKSHELL_WALLPAPER_DIR", raising=False)
    # Without it even the real hyprctl could not reach a compositor.
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    assert shutil.which("hyprctl") == str(FAKES / "hyprctl")
    return FakeHyprctl(base / "hyprctl.json")


@pytest.fixture
def walls(tmp_path):
    directory = tmp_path / "walls"
    directory.mkdir()
    return directory


@pytest.fixture
def make_image(walls):
    def make(name, size=(64, 36), color="red", mode="RGB", folder=None, **save):
        path = (folder or walls) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new(mode, size, color).save(path, **save)
        return str(path)

    return make


@pytest.fixture
def huge_png(walls):
    """A tiny file whose header claims more pixels than allowed."""

    def make(name="huge.png", size=(10001, 10000)):
        path = walls / name
        Image.new("1", (1, 1)).save(path)
        data = bytearray(path.read_bytes())
        data[16:24] = struct.pack(">II", *size)
        data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
        path.write_bytes(data)
        return str(path)

    return make


@pytest.fixture
def huge_webp(walls):
    """A few bytes of WebP whose header claims a canvas above the pixel cap."""

    def make(kind="VP8X", size=(12000, 11000)):
        width, height = size
        body = {
            "VP8X": bytes(4) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"),
            "VP8L": b"\x2f" + (width - 1 | (height - 1) << 14).to_bytes(4, "little") + bytes(5),
            "VP8 ": b"\x10\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width, height),
        }[kind]
        chunk = kind.encode() + struct.pack("<I", len(body)) + body
        path = walls / f"huge_{kind.strip()}.webp"
        path.write_bytes(b"RIFF" + struct.pack("<I", len(chunk) + 4) + b"WEBP" + chunk)
        return str(path)

    return make


@pytest.fixture
def stuck_decoder(monkeypatch):
    """Replace the decoder process by one that accepts some images and then hangs."""

    def install(accept=0):
        script = (
            "import sys, time\n"
            f"for _ in range({accept}):\n"
            "    sys.stdin.readline(); print('{}', flush=True)\n"
            "time.sleep(60)\n"
        )
        monkeypatch.setattr("backend.raster.DECODER_COMMAND", (sys.executable, "-c", script))

    return install


@pytest.fixture
def truncated_jpeg(walls):
    path = walls / "truncated.jpg"
    Image.effect_noise((400, 300), 80).save(path)
    path.write_bytes(path.read_bytes()[:4000])
    return str(path)
