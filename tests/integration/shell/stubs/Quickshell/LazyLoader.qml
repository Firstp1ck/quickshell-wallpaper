import QtQuick

QtObject {
    id: loader
    default property Component component
    property bool active: false
    property QtObject item: null
    onActiveChanged: {
        const old = item
        item = active ? component.createObject(loader) : null
        old?.destroy()
    }
}
