"""Live color-scheme preference from the XDG desktop portal."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable

PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SETTINGS_INTERFACE = "org.freedesktop.portal.Settings"
NAMESPACE = "org.freedesktop.appearance"
KEY = "color-scheme"

DEFAULT_SCHEME = "dark"
SCHEMES = {1: "dark", 2: "light"}
CALL_TIMEOUT_MS = 1500
JOIN_TIMEOUT = 3.0


class ThemeWatcher:
    """Reports the color scheme once at startup and on every portal change.

    ``on_change(scheme, source)`` runs on the watcher thread.
    """

    def __init__(self, on_change: Callable[[str, str], None]):
        self._on_change = on_change
        self._lock = threading.Lock()
        self._current = (DEFAULT_SCHEME, "fallback")
        self._stopping = False
        self._request_stop: Callable[[], None] | None = None
        self._thread = threading.Thread(target=self._run, name="theme-watcher", daemon=True)

    @property
    def current(self) -> dict:
        with self._lock:
            scheme, source = self._current
        return {"scheme": scheme, "source": source}

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> bool:
        """Quit the main loop and join. Returns whether the thread ended."""
        with self._lock:
            self._stopping = True
            request_stop = self._request_stop
        if request_stop:
            request_stop()
        if self._thread.ident is not None:
            self._thread.join(JOIN_TIMEOUT)
        return not self._thread.is_alive()

    def _run(self) -> None:
        try:
            self._watch()
        # Theme detection is optional: without a session bus the picker stays dark.
        except Exception as error:
            print(f"theme: portal unavailable: {error}", file=sys.stderr)
            self._publish(*self._current)

    def _watch(self) -> None:
        # Imported here so that a missing PyGObject only costs live theming.
        from gi.repository import Gio, GLib

        context = GLib.MainContext.new()
        loop = GLib.MainLoop.new(context, False)
        cancellable = Gio.Cancellable.new()

        def request_stop() -> None:
            cancellable.cancel()
            # quit() before run() has no effect, so queue it on the loop itself.
            source = GLib.idle_source_new()
            source.set_callback(lambda *_args: loop.quit())
            source.attach(context)

        with self._lock:
            if self._stopping:
                return
            self._request_stop = request_stop

        context.push_thread_default()
        connection = None
        try:
            # A private connection can be closed here without affecting the shared bus singleton.
            connection = Gio.DBusConnection.new_for_address_sync(
                Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, cancellable),
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
                cancellable,
            )
            # Subscribe before reading so that a change in between is not lost.
            connection.signal_subscribe(
                PORTAL_NAME,
                SETTINGS_INTERFACE,
                "SettingChanged",
                PORTAL_PATH,
                NAMESPACE,
                Gio.DBusSignalFlags.NONE,
                self._on_signal,
            )
            self._handle_value(self._read(connection, cancellable, Gio, GLib))
            loop.run()
        finally:
            if connection is not None and not connection.is_closed():
                connection.close_sync(None)
            context.pop_thread_default()

    def _read(self, connection, cancellable, gio, glib) -> object:
        # Portals older than Settings version 2 only have the deprecated Read.
        for method in ("ReadOne", "Read"):
            try:
                reply = connection.call_sync(
                    PORTAL_NAME,
                    PORTAL_PATH,
                    SETTINGS_INTERFACE,
                    method,
                    glib.Variant("(ss)", (NAMESPACE, KEY)),
                    None,
                    gio.DBusCallFlags.NONE,
                    CALL_TIMEOUT_MS,
                    cancellable,
                )
                return reply.unpack()[0]
            except glib.Error as error:
                if not error.matches(gio.dbus_error_quark(), gio.DBusError.UNKNOWN_METHOD):
                    print(f"theme: portal read failed: {error.message}", file=sys.stderr)
                    break
        return None

    def _on_signal(self, _connection, _sender, _path, _interface, _signal, parameters, *_data):
        namespace, key, value = parameters.unpack()
        if (namespace, key) == (NAMESPACE, KEY):
            self._handle_value(value)

    def _handle_value(self, value: object) -> None:
        if type(value) is not int:
            self._publish(*self._current)
        elif value in SCHEMES:
            self._publish(SCHEMES[value], "portal")
        elif value == 0:
            self._publish(DEFAULT_SCHEME, "fallback")
        else:
            self._publish(*self._current)

    def _publish(self, scheme: str, source: str) -> None:
        with self._lock:
            self._current = (scheme, source)
            if self._stopping:
                return
        self._on_change(scheme, source)
