pragma ComponentBehavior: Bound
import QtQuick

// One line that shows the whole text under the pointer when there is no room for it.
LabelText {
    id: label
    font.pixelSize: theme.small

    HoverHandler { id: hover }
    Loader {
        active: label.truncated && hover.hovered
        sourceComponent: Tip {
            id: tip
            theme: label.theme
            parent: label
            text: label.text
            width: Math.min(implicitWidth, label.width)
            contentItem: LabelText {
                theme: label.theme
                text: tip.text
                font.pixelSize: label.theme.small
                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
            }
        }
    }
}
