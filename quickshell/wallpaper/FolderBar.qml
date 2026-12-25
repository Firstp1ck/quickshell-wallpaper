import QtQuick
import QtQuick.Layouts

// Shows the folder and edits it in place. The owner opens and closes the editor and answers `submitted`.
ColumnLayout {
    id: bar
    required property Theme theme
    property string displayDir
    property var recent: []
    property string home // shown as "~", like in displayDir
    property bool subfolders: false
    property bool editing: false
    property string error // of the submitted path; the typed text stays
    property alias text: entry.text
    readonly property bool typing: entry.activeFocus
    readonly property alias recentList: recents
    // Too narrow for one line, the recent folders and the subfolder switch go below the folder.
    readonly property bool wrapped: recent.length > 0 && width < 400
    property var shortcut: null // for the list, see Dropdown
    signal editRequested()
    signal submitted(string path)
    signal subfoldersToggled()
    spacing: theme.unit / 2

    function shorten(path) {
        return home && (path === home || path.startsWith(home + "/")) ? "~" + path.slice(home.length) : path
    }
    function focusEditor() { entry.focusAll() }

    GridLayout {
        Layout.fillWidth: true
        columns: bar.wrapped ? 2 : 3
        columnSpacing: bar.theme.unit
        rowSpacing: bar.theme.unit
        ActionButton {
            id: opener
            objectName: "folder"
            theme: bar.theme
            visible: !bar.editing
            Layout.columnSpan: bar.wrapped ? 2 : 1
            Layout.fillWidth: true
            Layout.preferredHeight: bar.theme.field
            outlined: true
            text: bar.displayDir || "Choose a folder"
            hint: "Change folder (Ctrl+L)"
            onClicked: bar.editRequested()
        }
        Entry {
            id: entry
            objectName: "folderEditor"
            theme: bar.theme
            visible: bar.editing
            Layout.columnSpan: bar.wrapped ? 2 : 1
            Layout.fillWidth: true
            placeholderText: "Folder path"
            invalid: bar.error !== ""
            onAccepted: bar.submitted(text)
        }
        Dropdown {
            id: recents
            objectName: "recent"
            theme: bar.theme
            visible: bar.recent.length > 0
            Layout.preferredWidth: bar.wrapped ? 86 : 96
            label: "Recent folders"
            caption: "Recent"
            options: bar.recent.map(path => ({value: path, text: bar.shorten(path)}))
            popup.width: Math.min(bar.width, 420)
            popup.x: bar.wrapped ? 0 : width - popup.width
            shortcut: bar.shortcut
            onChosen: path => bar.submitted(path)
        }
        ActionButton {
            objectName: "subfolders"
            theme: bar.theme
            Layout.fillWidth: bar.wrapped
            text: "Subfolders"
            hint: "Include subfolders"
            outlined: true
            selected: bar.subfolders
            Accessible.role: Accessible.CheckBox
            Accessible.checked: selected
            onClicked: bar.subfoldersToggled()
        }
    }
    LabelText {
        objectName: "folderError"
        theme: bar.theme
        visible: bar.editing && bar.error !== ""
        Layout.fillWidth: true
        text: bar.error
        color: bar.theme.error
        font.pixelSize: bar.theme.small
        Accessible.role: Accessible.AlertMessage
        Accessible.name: text
    }
}
