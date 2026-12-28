import QtQuick
import "grid.js" as Grid

Item {
    id: tile
    required property Theme theme
    required property int index
    required property string path
    required property string displayName
    required property int pixelWidth
    required property int pixelHeight
    required property bool corrupt
    required property string mediaKind
    required property string metadataState
    required property string thumbUrl
    required property int thumbRev // counts deliveries of an unchanged thumbUrl
    required property string thumbError
    property int caption: 26 // the height of the line below the preview
    property bool current: false
    property bool focused: false // the grid has the keyboard
    property bool favorite: false
    property string monitors // that show this wallpaper
    readonly property bool motion: mediaKind !== "still"
    // Without a preview a GIF or video can still be fine.
    readonly property bool broken: corrupt || (!motion && thumbError !== "")
    readonly property string sizeText: Grid.sizeText(metadataState, pixelWidth, pixelHeight)
    readonly property alias imageStatus: image.status
    readonly property alias imageSource: image.source
    readonly property size imageSize: Qt.size(image.implicitWidth, image.implicitHeight)

    signal selected()
    signal applyRequested()
    signal favoriteRequested()
    signal thumbLost() // the delivered thumbnail cannot be loaded, for example after an eviction

    Accessible.role: Accessible.ListItem
    Accessible.name: [displayName, motion ? mediaBadge.text : "", broken ? Grid.unreadable(mediaKind) : sizeText,
        monitors ? "active on " + monitors : "", favorite ? "favorite" : ""].filter(Boolean).join(", ")
    Accessible.selected: current

    // A thumbnail that was evicted from the cache comes back under the same URL, which is no change for the binding.
    // One that is still displayed has the same content, so reloading it would only flicker.
    onThumbRevChanged: {
        if (image.status === Image.Ready) return
        image.source = ""
        image.source = Qt.binding(() => tile.thumbUrl)
    }

    HoverHandler { id: hover }
    MouseArea {
        anchors.fill: parent
        onClicked: tile.selected()
        onDoubleClicked: tile.applyRequested()
    }
    Rectangle {
        anchors.fill: parent
        radius: tile.theme.unit
        color: tile.current || hover.hovered ? tile.theme.hover : tile.monitors ? tile.theme.selection : tile.theme.surfaceRaised
        border.width: 1
        border.color: tile.current ? (tile.focused ? tile.theme.primary : tile.theme.muted)
            : hover.hovered ? tile.theme.line : "transparent"
    }
    Rectangle {
        id: frame
        readonly property int inset: 4 // keeps the square corners inside the rounded ones
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: inset }
        height: tile.height - inset - tile.caption
        color: tile.theme.surfaceRaised

        LabelText {
            objectName: "placeholder"
            theme: tile.theme
            anchors.fill: parent
            anchors.margins: tile.theme.unit
            visible: image.status !== Image.Ready || tile.broken
            text: tile.broken ? "✕\n" + Grid.unreadable(tile.mediaKind).replace("u", "U")
                : tile.motion && (tile.thumbError || tile.metadataState === "unavailable") ? "No preview" : "…"
            color: tile.broken ? tile.theme.error : tile.theme.muted
            font.pixelSize: tile.theme.tiny
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
        }
        Image {
            id: image
            anchors.fill: parent
            visible: status === Image.Ready && !tile.broken
            source: tile.thumbUrl
            sourceSize: Qt.size(480, 270)
            asynchronous: true
            cache: false
            fillMode: Image.PreserveAspectCrop
            onStatusChanged: if (status === Image.Error && tile.thumbUrl !== "" && tile.thumbError === "") tile.thumbLost()
        }
        Rectangle {
            visible: tile.monitors !== ""
            anchors { left: parent.left; top: parent.top; margins: tile.theme.unit }
            width: Math.min(badge.implicitWidth + 2 * tile.theme.unit, parent.width - star.width - 3 * tile.theme.unit)
            height: badge.implicitHeight + tile.theme.unit
            radius: tile.theme.unit
            color: tile.theme.badgeBackdrop
            border.width: 1
            border.color: tile.theme.success
            LabelText {
                id: badge
                theme: tile.theme
                anchors { fill: parent; leftMargin: tile.theme.unit; rightMargin: tile.theme.unit }
                text: tile.monitors
                color: tile.theme.success
                font.bold: true
                font.pixelSize: tile.theme.tiny
            }
        }
        Rectangle {
            visible: tile.motion
            anchors { left: parent.left; bottom: parent.bottom; margins: tile.theme.unit }
            width: mediaBadge.implicitWidth + 2 * tile.theme.unit
            height: mediaBadge.implicitHeight + tile.theme.unit
            radius: tile.theme.unit
            color: tile.theme.badgeBackdrop
            LabelText {
                id: mediaBadge
                objectName: "mediaBadge"
                theme: tile.theme
                anchors.centerIn: parent
                text: tile.mediaKind === "gif" ? "GIF" : "Video"
                font.bold: true
                font.pixelSize: tile.theme.tiny
            }
        }
        Rectangle {
            visible: star.visible
            anchors.fill: star
            radius: tile.theme.unit
            color: tile.theme.badgeBackdrop
        }
        ActionButton {
            id: star
            objectName: "star"
            theme: tile.theme
            anchors { right: parent.right; top: parent.top; margins: tile.theme.bar }
            width: 28
            height: 28
            symbol: true
            visible: tile.favorite || tile.current || hover.hovered
            text: tile.favorite ? "★" : "☆"
            hint: tile.favorite ? "Remove from favorites" : "Add to favorites"
            accent: tile.theme.warning
            selected: tile.favorite
            focusPolicy: Qt.NoFocus // F does the same, and Tab would otherwise stop at every tile
            onClicked: tile.favoriteRequested()
        }
    }
    LabelText {
        id: resolution
        theme: tile.theme
        anchors { right: parent.right; rightMargin: tile.theme.unit + 2; top: frame.bottom; bottom: parent.bottom }
        text: tile.sizeText
        color: tile.theme.muted
        font.pixelSize: tile.theme.tiny
    }
    LabelText {
        objectName: "tileName"
        theme: tile.theme
        anchors {
            left: parent.left; leftMargin: tile.theme.unit + 2
            right: resolution.left; rightMargin: tile.theme.unit
            top: frame.bottom; bottom: parent.bottom
        }
        text: tile.displayName
        elide: Text.ElideMiddle
        font.pixelSize: tile.theme.small
    }
}
