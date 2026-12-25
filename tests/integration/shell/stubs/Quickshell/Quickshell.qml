pragma Singleton
import QtQuick

// Stands in for Quickshell. The other stubs leave themselves here, where the test finds them.
QtObject {
    property bool watchFiles: true
    property var environment: ({})
    property var screens: [{name: "DP-1", width: 1280, height: 800}, {name: "DP-2", width: 900, height: 700}]
    property var process: null
    property var ipc: null
    property var panel: null
    property int panels: 0

    function env(name) { return environment[name] ?? null }
    function shellPath(path) { return "/shell/" + path }
}
