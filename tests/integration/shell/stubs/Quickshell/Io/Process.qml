import QtQuick
import Quickshell

QtObject {
    property var command: []
    property string workingDirectory
    property var environment: ({})
    property bool stdinEnabled: false
    property bool running: false
    property SplitParser stdout
    property SplitParser stderr
    property var written: []

    function write(text) { if (running) written = written.concat([JSON.parse(text)]) }
    Component.onCompleted: Quickshell.process = this
}
