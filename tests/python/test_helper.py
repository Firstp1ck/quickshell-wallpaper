"""End-to-end tests of the helper process; every event is checked against the protocol."""

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from conftest import ROOT
from PIL import Image
from protocol_schema import check_event

from backend.helper import GenerationGate, Helper, ThumbnailPool
from backend.scanner import WallpaperItem

FIXTURES = ROOT / "tests" / "fixtures" / "protocol"


class HelperProcess:
    def __init__(self):
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-B", "-m", "backend.helper"],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.events = queue.Queue()
        self.seen = []
        self.unclaimed = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.events.put(line)
        self.events.put(None)

    def send(self, cmd, **fields):
        self.send_raw(json.dumps({"cmd": cmd, **fields}).encode())

    def send_raw(self, line):
        self.process.stdin.write(line + b"\n")
        self.process.stdin.flush()

    def next(self, timeout=10):
        line = self.events.get(timeout=timeout)
        if line is None:
            return None
        assert line.isascii()
        event = json.loads(line)
        check_event(event)
        self.seen.append(event)
        self.unclaimed.append(event)
        return event

    def expect(self, name, **fields):
        """Return the first such event not returned before, whatever arrived around it."""
        checked = 0
        while checked < len(self.unclaimed) or self.next():
            event = self.unclaimed[checked]
            if event["event"] == name and all(event.get(k) == v for k, v in fields.items()):
                return self.unclaimed.pop(checked)
            checked += 1
        raise AssertionError(f"helper ended without {name}")

    def finish(self):
        """Close stdin, return the exit code, and collect the remaining events."""
        self.process.stdin.close()
        while self.next():
            pass
        code = self.process.wait(10)
        self.stderr = self.process.stderr.read().decode()
        return code


@pytest.fixture
def helper(fake):
    running = HelperProcess()
    yield running
    if running.process.poll() is None:
        running.process.kill()
        running.process.wait()
    running.process.stdout.close()
    running.process.stderr.close()


def test_startup_state_and_clean_exit(helper, make_image, fake):
    path = make_image("a.png")
    fake.set(active={"DP-1": path})
    assert helper.next()["event"] == "ready"
    helper.send("init", id=1)
    state = helper.expect("state", id=1)
    assert state["active"] == {"DP-1": path} and state["error"] is None
    assert [m["name"] for m in state["monitors"]] == ["DP-1", "DP-2"]
    helper.expect("theme")
    assert helper.finish() == 0
    themes = [e for e in helper.seen if e["event"] == "theme"]
    assert themes == [{"event": "theme", "scheme": "dark", "source": "fallback"}]
    assert "Traceback" not in helper.stderr


def test_state_keeps_known_monitors_when_queries_fail(helper, fake):
    helper.send("init")
    helper.expect("state")
    fake.behave(monitors={"mode": "error", "message": "no compositor"}, listactive={"mode": "error"})
    helper.send("refresh", id="r")
    state = helper.expect("state", id="r")
    assert len(state["monitors"]) == 2 and state["active"] is None
    assert "no compositor" in state["error"] and "is it running" in state["error"]


def test_scan_streams_chunks_then_thumbnails(helper, make_image, walls, truncated_jpeg):
    make_image("ä #1.png")
    (walls / "corrupt.png").write_bytes(b"no")
    helper.send("scan", generation=1, folder=str(walls))
    assert helper.expect("scan_start")["folder"] == str(walls)
    items = {i["display_name"]: i for i in helper.expect("scan_chunk")["items"]}
    assert items["corrupt.png"]["corrupt"] and not items["truncated.jpg"]["corrupt"]
    thumbs = {}
    while len(thumbs) < 2:
        event = helper.expect("thumb_ready", generation=1)
        thumbs[os.path.basename(event["path"])] = event
    assert thumbs["truncated.jpg"]["error"]
    with Image.open(unquote(urlsplit(thumbs["ä #1.png"]["thumb_url"]).path)) as image:
        assert image.size == (480, 270)
    assert helper.finish() == 0
    (done,) = [e for e in helper.seen if e["event"] == "scan_done"]
    assert (done["total"], done["corrupt"]) == (3, 1)
    assert not [e for e in helper.seen if e["event"] == "thumb_ready" and "corrupt" in e["path"]]


def test_motion_rows_need_an_explicit_request(helper, make_image, walls):
    make_image("still.png")
    make_image("loop.gif")
    (walls / "clip.mp4").write_bytes(b"no video")
    helper.send("scan", generation=1, folder=str(walls))
    assert helper.expect("scan_done", generation=1)["total"] == 1
    helper.send("scan", generation=2, folder=str(walls), include_motion="yes")
    assert "include_motion" in helper.expect("error", generation=2)["message"]
    helper.send("scan", generation=2, folder=str(walls), include_motion=True)
    items = {i["display_name"]: i for i in helper.expect("scan_chunk", generation=2)["items"]}
    assert items["clip.mp4"]["metadata_state"] == "pending"
    assert items["loop.gif"]["metadata_state"] == "ready"
    # Corrupt with ffprobe, unavailable without it.
    assert helper.expect("media_ready", generation=2)["media_error"]
    helper.expect("thumb_ready", generation=2, path=items["loop.gif"]["path"], error=None)
    assert helper.finish() == 0
    assert "Traceback" not in helper.stderr


def test_undecodable_file_names_round_trip(helper, make_image, walls):
    path = make_image("plain.png")
    odd = os.path.join(os.fsencode(walls), b"odd\xff.png")
    os.rename(path, odd)
    helper.send("scan", generation=1, folder=str(walls))
    item = helper.expect("scan_chunk")["items"][0]
    assert os.fsencode(item["path"]) == odd
    helper.send("toggle_favorite", path=item["path"])
    assert helper.expect("prefs_updated")["prefs"]["favorites"] == [item["path"]]


def test_new_scan_cancels_the_old_one(helper, make_image, walls, tmp_path):
    source = make_image("0.png")
    for index in range(1, 3000):
        os.link(source, walls / f"{index}.png")
    other = make_image("only.png", folder=tmp_path / "other")
    helper.send("scan", generation=1, folder=str(walls))
    helper.expect("scan_chunk", generation=1)
    helper.send("scan", generation=2, folder=os.path.dirname(other))
    assert helper.expect("scan_done", generation=2)["total"] == 1
    helper.expect("thumb_ready", generation=2)
    assert helper.finish() == 0
    assert not [e for e in helper.seen if e["event"] == "scan_done" and e["generation"] == 1]


def test_scan_errors_and_stale_generations(helper, walls):
    helper.send("scan", generation=5, folder=str(walls / "missing"))
    assert "missing" in helper.expect("scan_error", generation=5)["error"]
    helper.send("scan", generation=5, folder=str(walls))
    assert helper.expect("error", generation=5)["code"] == "bad_request"
    helper.send("scan", generation=6, folder=str(walls))
    assert helper.expect("scan_done", generation=6)["total"] == 0


def test_apply_is_not_dropped_by_scans_and_undo_survives_close(helper, make_image, walls, fake):
    a, b = make_image("a.png"), make_image("b.png")
    fake.set(active={"DP-1": a, "DP-2": a})
    fake.behave(wallpaper={"delay": 0.3})
    helper.send("apply", request_id=1, target="all", path=b, fit_mode="cover")
    helper.send("scan", generation=1, folder=str(walls))
    helper.send("scan", generation=2, folder=str(walls))
    helper.expect("scan_done", generation=2)
    result = helper.expect("apply_result", request_id=1)
    assert result["ok"] and result["undo_depth"] == 1 and result["chosen_path"] == b
    helper.send("close")
    helper.send("open", id=2)
    assert helper.expect("state", id=2)["undo_depth"] == 1
    helper.send("undo", request_id="u")
    result = helper.expect("apply_result", request_id="u")
    assert result["ok"] and result["active"] == {"DP-1": a, "DP-2": a}
    assert result["summary"].startswith("Restored")


def test_requests_stay_responsive_during_an_apply(helper, make_image, walls, fake):
    path = make_image("a.png")
    fake.behave(wallpaper={"delay": 1.0})
    helper.send("apply", request_id=1, target="DP-1", path=path, fit_mode="cover")
    helper.send("set_prefs", id=9, patch={"columns": 3})
    helper.send("scan", generation=1, folder=str(walls))
    helper.expect("scan_done")
    helper.expect("apply_result")
    names = [e["event"] for e in helper.seen]
    assert names.index("prefs_updated") < names.index("scan_done") < names.index("apply_result")


def test_bad_requests_are_answered(helper, make_image):
    for line in (b"{oops", b"[1]", b"\xff\xfe", b'"text"'):
        helper.send_raw(line)
        assert helper.expect("error")["code"] == "bad_request"
    helper.send("explode", id=3)
    assert helper.expect("error", id=3)["code"] == "unknown_command"
    helper.send_raw(b'{"cmd": ["apply"]}')
    assert helper.expect("error")["code"] == "unknown_command"
    helper.send("refresh", id={"not": "scalar"}, generation="1")
    assert helper.expect("state")["id"] is None
    helper.send("apply", target="all")
    helper.expect("error", cmd="apply", code="bad_request")
    helper.send("apply", request_id=1, target="all", path=5, fit_mode="cover")
    assert "'path'" in helper.expect("apply_result", request_id=1)["error"]
    helper.send("apply", request_id=2, target="all", path=make_image("a.png"), fit_mode="stretch")
    assert "0.8.5" in helper.expect("apply_result", request_id=2)["error"]
    helper.send("set_prefs", id=4, patch={"columns": 99})
    assert helper.expect("error", id=4)["code"] == "bad_request"
    assert helper.finish() == 0


def test_eof_during_work_lets_the_running_apply_finish(helper, make_image, walls, fake):
    paths = [make_image(f"{index}.png", size=(1500, 1500)) for index in range(30)]
    fake.behave(wallpaper={"delay": 0.5})
    helper.send("scan", generation=1, folder=str(walls))
    helper.send("apply", request_id=1, target="DP-1", path=paths[0], fit_mode="cover")
    helper.send("apply", request_id=2, target="DP-1", path=paths[1], fit_mode="cover")
    deadline = time.monotonic() + 5
    while not fake.wallpaper_requests and time.monotonic() < deadline:
        time.sleep(0.01)
    assert helper.finish() == 0
    results = [e["request_id"] for e in helper.seen if e["event"] == "apply_result"]
    assert results == [1] and fake.active == {"DP-1": paths[0]}
    cache = Path(os.environ["XDG_CACHE_HOME"], "quickshell-wallpaper", "thumbs")
    assert not list(cache.glob("*.tmp"))


def test_every_documented_request_succeeds(helper, fake, make_image, walls):
    text = (FIXTURES / "requests.json").read_text()
    requests = json.loads(text.replace("/home/user/Pictures/Wallpapers", str(walls)))
    forest, city = make_image("forest.jpg"), make_image("city lights.png")
    # Each pick is forced, because it avoids the wallpaper that is already shown.
    expected = {
        "apply-1": {"DP-1": city},
        "random-1": {"DP-1": forest, "DP-2": forest},
        "shuffle-1": {"DP-1": city, "DP-2": forest},
        "stop-1": {"DP-1": city, "DP-2": forest},
        "undo-1": {"DP-1": forest, "DP-2": forest},
    }
    assert set(expected) == {r["request_id"] for r in requests if "request_id" in r}
    for request in requests:
        helper.send_raw(json.dumps(request).encode())
        if "request_id" in request:
            result = helper.expect("apply_result", request_id=request["request_id"])
            assert result["ok"] is True, result["error"]
            assert result["active"] == fake.active == expected[request["request_id"]]
        if request["cmd"] == "scan" and "folder" in request:
            helper.expect("scan_done", generation=request["generation"], total=2)
    assert fake.wallpaper_requests == [
        f"DP-1, {city}, cover",
        f"DP-1, {forest}, tile", f"DP-2, {forest}, tile",
        f"DP-1, {city}, contain", f"DP-2, {forest}, contain",
        f"DP-1, {forest}, tile",
    ]
    assert helper.finish() == 0
    assert not [e for e in helper.seen if e["event"] == "error"]


def test_evicted_thumbnail_is_rendered_again_on_prioritize(helper, make_image, walls):
    path = make_image("a.png")
    helper.send("scan", generation=1, folder=str(walls))
    first = helper.expect("thumb_ready", path=path)
    helper.expect("scan_done")
    thumbnail = Path(unquote(urlsplit(first["thumb_url"]).path))
    helper.send("prioritize", generation=1, paths=[path])
    # Answered by the same thread, so the request above has been handled while the file existed.
    helper.send("set_prefs", id="handled", patch={})
    helper.expect("prefs_updated", id="handled")
    for _ in range(2):
        thumbnail.unlink()
        helper.send("prioritize", generation=1, paths=[path])
        assert helper.expect("thumb_ready", path=path) == first
        with Image.open(thumbnail) as image:
            assert image.size == (480, 270)


class SlowPipe:
    """Stands in for stdout and holds back the first event of one kind."""

    def __init__(self, event):
        self.held = f'"event":"{event}"'.encode()
        self.writing, self.release = threading.Event(), threading.Event()
        self.lines = []

    def write(self, line):
        if self.held in line and not self.writing.is_set():
            self.writing.set()
            assert self.release.wait(10)
        self.lines.append(line)

    def flush(self):
        pass


@pytest.mark.parametrize("held", ["scan_start", "scan_chunk", "thumb_ready"])
@pytest.mark.parametrize("command", ["close", "scan"])
def test_nothing_of_a_cancelled_generation_follows(fake, make_image, walls, tmp_path, held, command):
    source = make_image("0.png")
    for index in range(1, 200):
        os.link(source, walls / f"{index}.png")
    request = {"cmd": command}
    if command == "scan":
        request |= {"generation": 2, "folder": str(tmp_path / "missing")}
    pipe = SlowPipe(held)
    helper = Helper(None, pipe)
    helper._scans.start()
    helper._dispatch(json.dumps({"cmd": "scan", "generation": 1, "folder": str(walls)}).encode())
    assert pipe.writing.wait(10)

    written_at_return = []

    def cancel():
        helper._dispatch(json.dumps(request).encode())
        written_at_return.append(sum(b'"generation":1' in line for line in list(pipe.lines)))

    reader = threading.Thread(target=cancel)
    reader.start()
    # Long enough for a cancel that does not wait for the write to return too early.
    reader.join(0.2)
    pipe.release.set()
    reader.join(10)
    assert written_at_return
    helper._scans.stop()
    helper._thumbs.shutdown()
    assert sum(b'"generation":1' in line for line in pipe.lines) == written_at_return[0]


class BlockingCache:
    """Lets the test queue jobs while the only worker is busy."""

    def __init__(self):
        self.started, self.release, self.order = threading.Event(), threading.Event(), []

    def get_or_create(self, path, _mtime, _size):
        self.order.append(path)
        self.started.set()
        assert self.release.wait(5)
        return path

    def prune(self):
        self.order.append("prune")


def item(path):
    return WallpaperItem(path, path, path, 1, 1, 1, 1, 1.0, "landscape", False)


def test_visible_thumbnails_come_first_and_old_generations_are_dropped():
    cache, events = BlockingCache(), []
    gate = GenerationGate(events.append)
    pool = ThumbnailPool(cache, gate, workers=1)
    gate.switch_to(1)
    pool.reset(1)
    pool.enqueue(1, [item(f"/{n}") for n in range(5)])
    assert cache.started.wait(5)
    pool.prioritize(1, ["/3", "/unknown", "/2"])
    pool.prioritize(0, ["/4"])
    pool.prune_after_queue()
    cache.release.set()
    deadline = time.monotonic() + 5
    while "prune" not in cache.order and time.monotonic() < deadline:
        time.sleep(0.01)
    assert cache.order == ["/0", "/3", "/2", "/1", "/4", "prune"]
    assert [e["path"] for e in events] == cache.order[:-1]

    cache.started.clear()
    cache.release.clear()
    pool.enqueue(1, [item("/old"), item("/never")])
    assert cache.started.wait(5)
    gate.switch_to(2)
    pool.reset(2)
    pool.enqueue(1, [item("/late")])
    pool.enqueue(2, [item("/new")])
    cache.release.set()
    deadline = time.monotonic() + 5
    while events[-1]["path"] != "/new" and time.monotonic() < deadline:
        time.sleep(0.01)
    pool.shutdown()
    assert cache.order[6:] == ["/old", "/new"]
    assert [e["path"] for e in events][5:] == ["/new"]
