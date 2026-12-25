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
    property bool applying: false
    property bool canUndo: false
    signal applyRequested()
    signal undoRequested()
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
            LabelText {
                objectName: "inspectorDetails"
                theme: bar.theme
                width: parent.width
                text: Grid.describe(bar.item, bar.monitor) + (bar.monitors ? " · Active on " + bar.monitors : "")
                color: bar.item?.corrupt ? bar.theme.error : bar.theme.muted
                font.pixelSize: bar.theme.small
            }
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
            enabled: bar.item !== null && !bar.item.corrupt
            onClicked: bar.applyRequested()
        }
    }
}
