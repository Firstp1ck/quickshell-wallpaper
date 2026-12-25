import QtQuick
import QtQuick.Controls.Basic

// A themed tooltip. Its owner loads it while the pointer is over it.
ToolTip {
    id: tip
    required property Theme theme
    visible: true
    delay: 500
    margins: theme.unit
    closePolicy: Popup.NoAutoClose
    contentItem: LabelText {
        theme: tip.theme
        text: tip.text
        font.pixelSize: tip.theme.small
    }
    background: Rectangle {
        radius: tip.theme.unit
        color: tip.theme.surface
        border.color: tip.theme.primary
    }
}
