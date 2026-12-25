pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A list to pick from. The owner sets `value` when `chosen` arrives.
ComboBox {
    id: control
    required property Theme theme
    property string label // the accessible name
    property string prefix // in front of the current text
    property string caption // in place of the current text, for a list of actions
    property var options: [] // [{value, text}]
    property var value
    // Tried before the type-ahead, which would swallow every printable key: function(event) -> whether it was used
    property var shortcut: null
    property int openedBy: 0 // the key that is still held
    readonly property real windowHeight: Window.height
    signal chosen(var value)

    function sync() { currentIndex = options.findIndex(option => option.value === value) }
    onValueChanged: sync()
    onOptionsChanged: sync()
    Component.onCompleted: sync()
    onActivated: index => {
        const picked = options[index]?.value
        chosen(picked)
        sync() // the owner may have refused it
    }

    model: options
    textRole: "text"
    valueRole: "value"
    displayText: caption || prefix + currentText
    wheelEnabled: false
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: 1
    implicitHeight: theme.field
    rightPadding: 0 // the style reserves room for the arrow, and so does contentItem
    font.family: theme.face
    font.pixelSize: theme.button
    Accessible.name: label

    Keys.onPressed: event => {
        if (popup.visible) return
        const opens = [Qt.Key_Up, Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter].includes(event.key)
        if (opens && !event.isAutoRepeat) { openedBy = event.key; popup.open() }
        event.accepted = opens || Boolean(shortcut?.(event))
    }
    // ComboBox picks when Enter is released, which would close the list that the same press opened.
    Keys.onReleased: event => {
        if (event.isAutoRepeat) return
        event.accepted = event.key === openedBy
        openedBy = 0
    }

    contentItem: LabelText {
        theme: control.theme
        text: control.displayText
        color: !control.enabled ? control.theme.disabled : control.hovered ? control.theme.primary : control.theme.ink
        font: control.font
        leftPadding: 10
        rightPadding: 26
    }
    indicator: LabelText {
        theme: control.theme
        x: control.width - width - 10
        anchors.verticalCenter: parent?.verticalCenter
        text: "▾"
        color: control.enabled ? control.theme.muted : control.theme.disabled
        font: control.font
    }
    background: Rectangle {
        radius: control.theme.unit
        color: !control.enabled ? "transparent" : control.down ? control.theme.pressed : control.hovered ? control.theme.hover : "transparent"
        border.width: 1
        border.color: !control.enabled ? control.theme.disabled
            : control.activeFocus || control.popup.visible ? control.theme.primary : control.theme.line
    }
    delegate: ItemDelegate {
        id: option
        required property var modelData
        required property int index
        objectName: control.objectName + "-" + index
        width: ListView.view ? ListView.view.width : control.width
        implicitHeight: 28
        padding: 0
        leftPadding: 10
        rightPadding: 10
        highlighted: control.highlightedIndex === index
        contentItem: LabelText {
            theme: control.theme
            text: option.modelData.text
            color: option.highlighted || control.currentIndex === option.index ? control.theme.primary : control.theme.ink
            font: control.font
            elide: Text.ElideMiddle
        }
        background: Rectangle {
            radius: control.theme.unit
            color: option.down ? control.theme.pressed : option.highlighted ? control.theme.hover
                : control.currentIndex === option.index ? control.theme.selection : "transparent"
        }
    }
    popup: Popup {
        id: list
        // Modal, so that the click that closes the list does not also reach the scrim and close the picker.
        modal: true
        dim: false
        margins: control.theme.unit
        y: control.height + 2
        width: Math.max(control.width, 120)
        height: Math.min(view.contentHeight + 2 * padding, 320, (control.windowHeight || 320) - 2 * margins)
        padding: 4
        contentItem: ListView {
            id: view
            implicitHeight: contentHeight
            model: list.visible ? control.delegateModel : null
            currentIndex: control.highlightedIndex
            boundsBehavior: Flickable.StopAtBounds
            clip: true
        }
        background: Rectangle {
            radius: control.theme.unit
            color: control.theme.surfaceRaised
            border.color: control.theme.primary
        }
    }
}
