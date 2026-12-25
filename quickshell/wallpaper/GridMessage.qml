pragma ComponentBehavior: Bound
import QtQuick

// Stands in for the tiles when there are none, with what can be done about it.
Column {
    id: message
    required property Theme theme
    property string title
    property string detail
    property string tone: "info"
    property var actions: [] // [{name, text}]
    signal chosen(string name)
    spacing: theme.gap

    LabelText {
        objectName: "messageTitle"
        theme: message.theme
        width: parent.width
        horizontalAlignment: Text.AlignHCenter
        text: message.title
        color: message.tone === "error" ? message.theme.error : message.theme.ink
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    LabelText {
        theme: message.theme
        width: parent.width
        horizontalAlignment: Text.AlignHCenter
        visible: text !== ""
        text: message.detail
        color: message.theme.muted
        font.pixelSize: message.theme.small
        wrapMode: Text.WrapAtWordBoundaryOrAnywhere
        maximumLineCount: 3
    }
    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        spacing: message.theme.unit
        Repeater {
            model: message.actions
            ActionButton {
                required property var modelData
                theme: message.theme
                objectName: "message-" + modelData.name
                text: modelData.text
                outlined: true
                onClicked: message.chosen(modelData.name)
            }
        }
    }
}
