pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "size.js" as Size

// The tiles. The owner keeps `currentIndex`, because GridView moves its own one while rows arrive.
Item {
    id: root
    required property Theme theme
    required property var model
    property int preferredColumns: 4
    property int currentIndex: -1
    property var favorites: ({}) // paths as keys
    property var badges: ({}) // path -> names of the monitors that show it
    readonly property bool gridFocused: view.activeFocus
    readonly property int caption: 26
    readonly property int room: Math.max(1, width - theme.gap) // the scroll bar has the gap after the last column
    readonly property int columns: Size.effectiveColumns(preferredColumns, room)
    readonly property int tileWidth: Math.max(1, Math.floor((room - (columns - 1) * theme.gap) / columns))
    // 16:9 previews, cropped more where the gallery is lower than one row, so that badges and names stay in view.
    // The smallest one still has room for the badges at its top and bottom.
    readonly property int naturalHeight: Math.round((tileWidth - 8) * 9 / 16) + 4 + caption
    readonly property int lowHeight: Math.max(64 + 4 + caption, height - theme.gap)
    readonly property bool low: height > 0 && lowHeight < naturalHeight
    readonly property int tileHeight: low ? lowHeight : naturalHeight
    readonly property bool atTop: view.contentY <= view.originY
    readonly property real baseWheelStep: 72 // Qt Quick Flickable's default vertical step per 120-unit wheel notch
    readonly property real wheelSpeed: 3

    signal selected(int index)
    signal applyRequested(int index)
    signal favoriteRequested(int index)
    signal thumbLost(string path)
    signal leftAtTop()
    signal viewMoved()

    function focusGrid() { view.forceActiveFocus(Qt.OtherFocusReason) }
    function show(index) { if (index >= 0) view.positionViewAtIndex(index, GridView.Contain) }
    function showTop() { view.positionViewAtBeginning() }
    function tileAt(index) {
        view.forceLayout()
        return view.itemAtIndex(index)
    }
    // How much of the tile is in view, in px of its height.
    function shownHeight(index) {
        if (index < 0) return 0
        view.forceLayout()
        const top = Math.floor(index / columns) * view.cellHeight - (view.contentY - view.originY)
        return Math.max(0, Math.min(top + tileHeight, view.height) - Math.max(top, 0))
    }
    // The first and last row index in view, for the order in which thumbnails are made.
    function visibleRange() {
        const top = Math.max(0, view.contentY - view.originY)
        return {first: Math.floor(top / view.cellHeight) * columns,
                last: Math.ceil((top + view.height) / view.cellHeight) * columns - 1}
    }

    function move(key) {
        const count = view.count
        if (!count) return
        const from = Math.max(0, currentIndex)
        const page = Math.max(1, Math.floor(view.height / view.cellHeight)) * columns
        const onLastRow = Math.floor(from / columns) === Math.floor((count - 1) / columns)
        let to = from
        switch (key) {
        case Qt.Key_Left: to = from - 1; break
        case Qt.Key_Right: to = from + 1; break
        case Qt.Key_Up: to = from < columns ? from : from - columns; break
        case Qt.Key_Down: to = onLastRow ? from : from + columns; break
        case Qt.Key_PageUp: to = from - page; break
        case Qt.Key_PageDown: to = from + page; break
        case Qt.Key_Home: to = 0; break
        case Qt.Key_End: to = count - 1; break
        }
        selected(Math.max(0, Math.min(count - 1, to)))
        show(currentIndex)
    }

    // Returns whether the key was used.
    function handleKey(event) {
        const letters = {[Qt.Key_H]: Qt.Key_Left, [Qt.Key_J]: Qt.Key_Down, [Qt.Key_K]: Qt.Key_Up, [Qt.Key_L]: Qt.Key_Right}
        if (event.modifiers === Qt.NoModifier && letters[event.key]) { move(letters[event.key]); return true }
        if (event.modifiers & ~Qt.KeypadModifier) return false
        switch (event.key) {
        case Qt.Key_Up:
            // A held key stops at the first row instead of running on into the search.
            if (currentIndex >= columns) move(event.key)
            else if (!event.isAutoRepeat) leftAtTop()
            return true
        case Qt.Key_Left: case Qt.Key_Right: case Qt.Key_Down:
        case Qt.Key_PageUp: case Qt.Key_PageDown: case Qt.Key_Home: case Qt.Key_End:
            move(event.key)
            return true
        case Qt.Key_Return: case Qt.Key_Enter:
            if (!event.isAutoRepeat && currentIndex >= 0) applyRequested(currentIndex)
            return true
        }
        return false
    }

    // Runs later, so the selection may have moved on. A change before there were rows must not undo a scroll since then.
    function showCurrent(indexBefore) { if (indexBefore >= 0) show(currentIndex) }
    onColumnsChanged: Qt.callLater(showCurrent, currentIndex)
    onLowChanged: Qt.callLater(showCurrent, currentIndex)
    onLowHeightChanged: if (low) Qt.callLater(showCurrent, currentIndex)

    GridView {
        id: view
        objectName: "gridView"
        anchors.fill: parent
        clip: true
        activeFocusOnTab: true
        keyNavigationEnabled: false
        currentIndex: -1
        boundsBehavior: Flickable.StopAtBounds
        cellWidth: root.tileWidth + root.theme.gap
        cellHeight: root.tileHeight + root.theme.gap
        model: root.model
        Accessible.role: Accessible.List
        Accessible.name: "Wallpapers"
        Keys.onPressed: event => { event.accepted = root.handleKey(event) }
        onContentYChanged: root.viewMoved()
        onHeightChanged: root.viewMoved()
        onCellHeightChanged: root.viewMoved()
        function scrollBy(delta) {
            if (!delta) return
            cancelFlick()
            const maxY = originY + Math.max(0, contentHeight - height)
            contentY = Math.max(originY, Math.min(maxY, contentY + delta))
        }
        WheelHandler {
            target: null
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: event => {
                if (!event.pixelDelta.y && !event.angleDelta.y) {
                    event.accepted = false
                    return
                }
                const step = event.pixelDelta.y
                    ? event.pixelDelta.y * root.wheelSpeed
                    : (event.angleDelta.y / 120) * root.baseWheelStep * root.wheelSpeed
                view.scrollBy(-step)
            }
        }
        ScrollBar.vertical: ScrollBar {
            id: bar
            policy: ScrollBar.AsNeeded
            width: 8
            padding: 1
            contentItem: Rectangle {
                radius: width / 2
                visible: bar.size < 1
                color: bar.pressed || bar.hovered ? root.theme.primary : root.theme.line
            }
        }
        delegate: WallpaperTile {
            theme: root.theme
            objectName: "tile-" + index
            width: root.tileWidth
            height: root.tileHeight
            caption: root.caption
            current: index === root.currentIndex
            focused: view.activeFocus
            favorite: root.favorites[path] === true
            monitors: root.badges[path] ?? ""
            onSelected: { root.focusGrid(); root.selected(index) }
            onApplyRequested: root.applyRequested(index)
            onFavoriteRequested: root.favoriteRequested(index)
            onThumbLost: root.thumbLost(path)
        }
    }
}
