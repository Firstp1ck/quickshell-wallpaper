"""Runs the watcher against a fake portal on a private D-Bus daemon."""

import queue
import shutil
import subprocess
import threading

import pytest

from backend.theme import KEY, NAMESPACE, PORTAL_NAME, PORTAL_PATH, SETTINGS_INTERFACE, ThemeWatcher

XML = f"""<node><interface name="{SETTINGS_INTERFACE}">
<method name="{{read}}"><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="v" direction="out"/></method>
<signal name="SettingChanged"><arg type="s"/><arg type="s"/><arg type="v"/></signal>
</interface></node>"""


# No service directories: the standard session config would start the real portal.
BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>
<allow own="*"/></policy></busconfig>"""


class FakePortal:
    def __init__(self, address, value, method):
        from gi.repository import Gio, GLib

        self.gio, self.glib, self.value = Gio, GLib, value
        self.context = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.context, False)
        self.ready = threading.Event()
        self.address, self.method = address, method
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        assert self.ready.wait(5)

    def variant(self, value):
        inner = self.glib.Variant("u" if isinstance(value, int) else "s", value)
        return self.glib.Variant("v", inner) if self.method == "Read" else inner

    def run(self):
        gio, glib = self.gio, self.glib
        self.context.push_thread_default()
        self.connection = gio.DBusConnection.new_for_address_sync(
            self.address,
            gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None,
            None,
        )
        interface = gio.DBusNodeInfo.new_for_xml(XML.format(read=self.method)).interfaces[0]

        def on_call(_conn, _sender, _path, _iface, _method, _params, invocation):
            invocation.return_value(glib.Variant("(v)", (self.variant(self.value),)))

        self.connection.register_object(PORTAL_PATH, interface, on_call, None, None)
        self.connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
            glib.Variant("(su)", (PORTAL_NAME, 0)), None, gio.DBusCallFlags.NONE, 2000, None,
        )
        self.ready.set()
        self.loop.run()

    def change(self, value, namespace=NAMESPACE):
        inner = self.glib.Variant("u" if isinstance(value, int) else "s", value)
        self.connection.emit_signal(
            None, PORTAL_PATH, SETTINGS_INTERFACE, "SettingChanged",
            self.glib.Variant("(ssv)", (namespace, KEY, inner)),
        )
        self.connection.flush_sync(None)


@pytest.fixture
def bus(monkeypatch, tmp_path):
    if not shutil.which("dbus-daemon"):
        pytest.skip("dbus-daemon is not installed")
    pytest.importorskip("gi")
    config = tmp_path / "bus.conf"
    config.write_text(BUS_CONFIG)
    daemon = subprocess.Popen(
        ["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
    )
    address = daemon.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    yield address
    daemon.terminate()
    daemon.wait(5)
    daemon.stdout.close()


@pytest.fixture
def watch():
    watchers = []

    def start():
        events = queue.Queue()
        watcher = ThemeWatcher(lambda *event: events.put(event))
        watchers.append(watcher)
        watcher.start()
        return watcher, events

    yield start
    for watcher in watchers:
        assert watcher.stop()


@pytest.mark.parametrize("method", ["ReadOne", "Read"])
def test_initial_value_and_live_changes(bus, watch, method):
    portal = FakePortal(bus, 2, method)
    watcher, events = watch()
    assert events.get(timeout=5) == ("light", "portal")
    portal.change(1)
    assert events.get(timeout=5) == ("dark", "portal")
    portal.change(2)
    assert events.get(timeout=5) == ("light", "portal")
    # An unusable value keeps the last theme; other namespaces are not delivered at all.
    portal.change(1, namespace="org.example.other")
    portal.change("nonsense")
    assert events.get(timeout=5) == ("light", "portal")
    portal.change(0)
    assert events.get(timeout=5) == ("dark", "fallback")
    assert watcher.current == {"scheme": "dark", "source": "fallback"}


def test_bus_without_portal_falls_back_to_dark(bus, watch):
    _, events = watch()
    assert events.get(timeout=5) == ("dark", "fallback")


def test_missing_bus_falls_back_and_stops(watch):
    watcher, events = watch()
    assert events.get(timeout=5) == ("dark", "fallback")
    assert watcher.stop()


@pytest.mark.parametrize("value", [None, "1", [1], {"a": 1}, True, 7])
def test_unusable_values_keep_the_last_theme(value):
    events = []
    watcher = ThemeWatcher(lambda *event: events.append(event))
    watcher._handle_value(2)
    watcher._handle_value(value)
    assert events == [("light", "portal")] * 2


def test_immediate_stop_does_not_hang(bus):
    for _ in range(20):
        watcher = ThemeWatcher(lambda *_: None)
        watcher.start()
        assert watcher.stop()
    assert ThemeWatcher(lambda *_: None).stop()
