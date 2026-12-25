import QtQuick
import Quickshell

QtObject {
    id: panel
    component Format: QtObject { property bool opaque: true }
    component Edges: QtObject { property bool top; property bool bottom; property bool left; property bool right }

    default property list<QtObject> children
    property bool visible: true
    property var screen: null
    property color color: "white"
    property int exclusionMode: 0
    property Format surfaceFormat: Format {}
    property Edges anchors: Edges {}
    readonly property real width: backing.width
    readonly property real height: backing.height
    readonly property Item contentItem: Item { width: panel.width; height: panel.height }
    readonly property Window backing: Window { width: 1280; height: 800 }

    // The real one gets its surface only after the component is complete.
    function map() {
        contentItem.parent = backing.contentItem
        backing.visible = true
        backing.requestActivate()
    }
    // As ProxyWindowBase::setScreen does.
    onScreenChanged: {
        if (Quickshell.panel !== panel || !visible) return
        visible = false
        visible = true
    }
    Component.onCompleted: {
        Quickshell.panel = panel
        Quickshell.panels += 1
        Qt.callLater(map)
    }
}
