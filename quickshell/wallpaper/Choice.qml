pragma ComponentBehavior: Bound
import QtQuick

// A row of buttons of which one is selected. The owner sets `value` when `chosen` arrives.
Row {
    id: choice
    required property Theme theme
    property var options: [] // [{value, text, hint?}]
    property var value
    property string label
    signal chosen(var value)
    spacing: theme.unit
    Accessible.role: Accessible.Grouping
    Accessible.name: label

    function step(from, by) {
        const next = from + by
        if (next < 0 || next >= options.length) return
        buttons.itemAt(next).forceActiveFocus(Qt.TabFocusReason)
        chosen(options[next].value)
    }

    Repeater {
        id: buttons
        model: choice.options
        ActionButton {
            required property var modelData
            required property int index
            theme: choice.theme
            objectName: choice.objectName + "-" + modelData.value
            text: modelData.text
            hint: modelData.hint ?? text
            selected: modelData.value === choice.value
            outlined: true
            Accessible.role: Accessible.RadioButton
            Accessible.checked: selected
            onClicked: if (!selected) choice.chosen(modelData.value)
            Keys.onLeftPressed: choice.step(index, -1)
            Keys.onRightPressed: choice.step(index, 1)
        }
    }
}
