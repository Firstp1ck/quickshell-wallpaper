import QtQuick
import QtQuick.Layouts
import "grid.js" as Grid

// What is known about the highlighted wallpaper, and the actions on it. The height is fixed so that tiles never shift.
Item {
    id: bar
    required property Theme theme
    property var item: null
    property var monitor: null // that the fit hint compares with
    property string monitors // that show the item
    property string problem // why the item cannot be applied, for a GIF or video
    property bool canStop: false
    property bool applying: false
    property bool canUndo: false
    signal applyRequested()
    signal undoRequested()
    signal stopRequested()
    implicitHeight: 40

    RowLayout {
        anchors.fill: parent
        spacing: bar.theme.gap
        Column {
            Layout.fillWidth: true
            LabelText {
                objectName: "inspectorName"
                theme: bar.theme
                width: parent.width
                text: bar.item?.display_name ?? "No wallpaper selected"
                color: bar.item ? bar.theme.ink : bar.theme.muted
                font.bold: true
                elide: Text.ElideMiddle
            }
            ElidedText {
                objectName: "inspectorDetails"
                theme: bar.theme
                width: parent.width
                text: [bar.problem, Grid.describe(bar.item, bar.monitor), bar.monitors ? "Active on " + bar.monitors : ""]
                    .filter(Boolean).join(" · ")
                color: bar.item?.corrupt ? bar.theme.error
                    : bar.problem && bar.item?.metadata_state !== "pending" ? bar.theme.warning : bar.theme.muted
            }
        }
        ActionButton {
            objectName: "stopAnimation"
            theme: bar.theme
            visible: bar.canStop
            enabled: bar.canStop // an invisible button would keep the keyboard
            text: bar.width < 480 ? "Stop" : "Stop animation"
            hint: "Stop the animation and show the still behind it"
            outlined: true
            onClicked: bar.stopRequested()
        }
        ActionButton {
            objectName: "undo"
            theme: bar.theme
            text: "Undo"
            hint: "Undo the last change (Ctrl+Z)"
            outlined: true
            enabled: bar.canUndo
            onClicked: bar.undoRequested()
        }
        ActionButton {
            objectName: "apply"
            theme: bar.theme
            // Stays enabled while it works, because a disabled button would lose the keyboard.
            text: bar.applying ? "Applying…" : "Apply"
            Layout.preferredWidth: 104
            outlined: true
            selected: true
            enabled: bar.item !== null && !bar.item.corrupt && !bar.problem
            onClicked: bar.applyRequested()
        }
    }
}
