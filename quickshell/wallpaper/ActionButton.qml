pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control
    required property Theme theme
    property bool selected: false
    property bool outlined: false
    property bool symbol: false
    property string hint: text // the accessible name, also a tooltip when it says more than the text
    property color accent: theme.primary // the text while selected or hovered

    implicitHeight: theme.control
    implicitWidth: Math.max(theme.control, contentItem.implicitWidth + (symbol ? 14 : 24))
    padding: 0
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: 1 // Theme.disabled alone marks a disabled button
    Accessible.name: hint
    // Whether Enter presses a button depends on the desktop, and a held key must not press twice.
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }

    contentItem: LabelText {
        theme: control.theme
        text: control.text
        horizontalAlignment: Text.AlignHCenter
        font.bold: true
        font.pixelSize: control.symbol ? control.theme.heading : control.theme.button
        color: !control.enabled ? control.theme.disabled
            : control.selected || control.hovered ? control.accent : control.theme.ink
    }
    background: Rectangle {
        radius: control.theme.unit
        color: !control.enabled ? "transparent" : control.down ? control.theme.pressed
            : control.hovered ? control.theme.hover : control.selected ? control.theme.selection : "transparent"
        border.width: 1
        border.color: !control.enabled ? (control.outlined ? control.theme.disabled : "transparent")
            : control.down || control.activeFocus ? control.theme.primary
            : control.outlined ? control.theme.line : "transparent"
    }
    Loader {
        active: control.hovered && control.hint !== control.text
        sourceComponent: Tip {
            theme: control.theme
            parent: control
            text: control.hint
        }
    }
}
