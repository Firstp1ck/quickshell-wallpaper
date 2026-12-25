import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field
    required property Theme theme
    property bool invalid: false

    implicitHeight: theme.field
    leftPadding: 10
    rightPadding: 10
    color: enabled ? theme.ink : theme.disabled
    font.family: theme.face
    font.pixelSize: theme.body
    placeholderTextColor: theme.muted
    selectByMouse: true
    selectionColor: theme.primary
    selectedTextColor: theme.surface
    // Qt's own menu takes the keyboard from the field and is not themed.
    ContextMenu.menu: null
    Accessible.name: placeholderText
    background: Rectangle {
        radius: field.theme.unit
        color: "transparent"
        border.width: 1
        border.color: !field.enabled ? field.theme.disabled : field.invalid ? field.theme.error
            : field.activeFocus ? field.theme.primary : field.theme.line
    }

    function focusAll() {
        forceActiveFocus(Qt.ShortcutFocusReason)
        selectAll()
    }
}
