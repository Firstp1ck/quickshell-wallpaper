import QtQuick

Item {
    id: strip
    required property Theme theme
    property string text
    property string tone: "info"
    implicitHeight: theme.strip

    ElidedText {
        objectName: "status"
        theme: strip.theme
        anchors.fill: parent
        text: strip.text
        color: strip.theme.tone(strip.tone)
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
}
