import json

import pytest
from conftest import ROOT
from protocol_schema import check_event

FIXTURES = ROOT / "tests" / "fixtures" / "protocol"
EVENT_FILES = sorted(p for p in FIXTURES.glob("*.json") if p.name != "requests.json")


@pytest.mark.parametrize("path", EVENT_FILES, ids=lambda p: p.stem)
def test_event_fixture_matches_the_protocol(path):
    content = json.loads(path.read_text(encoding="utf-8"))
    for event in content if isinstance(content, list) else [content]:
        check_event(event)


def test_fixtures_cover_every_event():
    contents = [json.loads(path.read_text(encoding="utf-8")) for path in EVENT_FILES]
    events = [e for c in contents for e in (c if isinstance(c, list) else [c])]
    assert {e["event"] for e in events} == {
        "ready", "state", "scan_start", "scan_chunk", "scan_done", "scan_error", "thumb_ready",
        "media_ready",
        "apply_result", "prefs_updated", "theme", "error",
    }
