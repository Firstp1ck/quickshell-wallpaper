import QtQuick
import QtQuick.Layouts

Rectangle {
    id: banner
    required property Theme theme
    property string text
    property bool dismissable: false
    readonly property bool hasKeyboard: retryButton.activeFocus || dismissButton.activeFocus
    signal retried()
    signal dismissed()
    implicitHeight: row.implicitHeight + theme.unit
    radius: theme.unit
    color: theme.surfaceRaised
    border.width: 1
    border.color: theme.error

    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; leftMargin: banner.theme.gap; rightMargin: banner.theme.bar }
        spacing: banner.theme.unit
        LabelText {
            objectName: "bannerText"
            theme: banner.theme
            Layout.fillWidth: true
            text: banner.text
            color: banner.theme.error
            font.pixelSize: banner.theme.small
            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            maximumLineCount: 3
            Accessible.role: Accessible.AlertMessage
            Accessible.name: text
        }
        ActionButton {
            id: retryButton
            objectName: "bannerRetry"
            theme: banner.theme
            text: "Retry"
            onClicked: banner.retried()
        }
        ActionButton {
            id: dismissButton
            objectName: "bannerDismiss"
            theme: banner.theme
            visible: banner.dismissable
            symbol: true
            text: "✕"
            hint: "Dismiss"
            onClicked: banner.dismissed()
        }
    }
}
