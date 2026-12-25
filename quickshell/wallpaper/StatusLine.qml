pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: strip
    required property Theme theme
    property string text
    property string tone: "info"
    implicitHeight: theme.strip

    LabelText {
        id: label
        objectName: "status"
        theme: strip.theme
        anchors.fill: parent
        text: strip.text
        color: strip.theme.tone(strip.tone)
        font.pixelSize: strip.theme.small
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    HoverHandler { id: hover }
    Loader {
        active: label.truncated && hover.hovered
        sourceComponent: Tip {
            id: tip
            theme: strip.theme
            parent: strip
            text: strip.text
            width: Math.min(implicitWidth, strip.width)
            contentItem: LabelText {
                theme: strip.theme
                text: tip.text
                font.pixelSize: strip.theme.small
                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            }
        }
    }
}
