import QtQuick
import Quickshell

QtObject {
    property string target
    Component.onCompleted: Quickshell.ipc = this
}
