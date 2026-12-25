import QtQuick

// The only file with color values. App owns the one instance and hands it to every component.
QtObject {
    id: theme

    property string portalScheme: "dark" // "dark" or "light"
    property string portalSource: "fallback" // "portal": an explicit system preference; "fallback": none, or no portal
    property bool reducedMotion: false
    property int systemSchemeOverride: -1 // for tests: a Qt.ColorScheme in place of the toolkit's

    readonly property int systemScheme: systemSchemeOverride >= 0 ? systemSchemeOverride : Application.styleHints.colorScheme
    // An unknown toolkit preference must not turn the dark desktop light.
    readonly property bool dark: portalSource === "portal" ? portalScheme !== "light" : systemScheme !== Qt.ColorScheme.Light

    // Takes over a `theme` event. A malformed one keeps the last valid theme. Returns whether it was valid.
    function adopt(scheme, source) {
        if (!["dark", "light"].includes(scheme) || !["portal", "fallback"].includes(source)) return false
        // From an explicit preference to the other, no state between them may show the wrong palette.
        if (source === "portal") { portalScheme = scheme; portalSource = source }
        else { portalSource = source; portalScheme = scheme }
        return true
    }

    readonly property color surface: dark ? "#11111b" : "#eff1f5"
    readonly property color surfaceRaised: dark ? "#181825" : "#e6e9ef"
    readonly property color primary: dark ? "#96d8ff" : "#0468a8"
    readonly property color ink: dark ? "#cdd6f4" : "#1e2030"
    readonly property color muted: dark ? "#a6adc8" : "#5c6378"
    readonly property color warning: dark ? "#f9e2af" : "#b86b00"
    readonly property color error: dark ? "#ff7b92" : "#c81e3f"
    readonly property color success: dark ? "#a6e3a1" : "#247a37"
    readonly property color hover: dark ? "#122646" : "#d8e8f8"
    readonly property color selection: Qt.alpha(primary, dark ? 0.12 : 0.14)
    readonly property color pressed: Qt.alpha(primary, dark ? 0.22 : 0.24)
    readonly property color line: Qt.alpha(primary, dark ? 0.22 : 0.28)
    readonly property color disabled: Qt.alpha(muted, 0.55)
    readonly property color scrim: dark ? "#73000000" : "#59000000"
    readonly property color badgeBackdrop: dark ? "#cc11111b" : "#d9eff1f5"

    function tone(name) {
        switch (name) {
        case "error": return error
        case "warning": return warning
        case "success": return success
        default: return muted
        }
    }

    readonly property string face: Qt.fontFamilies().indexOf("JetBrainsMono Nerd Font") >= 0 ? "JetBrainsMono Nerd Font" : "monospace"
    readonly property int heading: 17
    readonly property int body: 14
    readonly property int button: 13
    readonly property int small: 12
    readonly property int tiny: 11

    readonly property int unit: 6
    readonly property int radius: 10
    readonly property int inset: 16
    readonly property int gap: 10
    readonly property int bar: 3
    readonly property int control: 32
    readonly property int field: 34
    readonly property int strip: 24 // the status line

    readonly property int motionFast: reducedMotion ? 0 : 90
    readonly property int motionPeek: reducedMotion ? 0 : 140
}
