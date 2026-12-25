import QtQuick
import QtTest
import "../../quickshell/wallpaper"

// The dark values are those of the Waybar, Music, Keybinds and Calendar on this desktop.
TestCase {
    id: suite
    name: "Theme"
    property Theme theme

    readonly property var dark: ({surface: "#11111b", surfaceRaised: "#181825", primary: "#96d8ff", ink: "#cdd6f4",
        muted: "#a6adc8", warning: "#f9e2af", error: "#ff7b92", success: "#a6e3a1", hover: "#122646",
        scrim: "#73000000", badgeBackdrop: "#cc11111b"})
    readonly property var light: ({surface: "#eff1f5", surfaceRaised: "#e6e9ef", primary: "#0468a8", ink: "#1e2030",
        muted: "#5c6378", warning: "#b86b00", error: "#c81e3f", success: "#247a37", hover: "#d8e8f8",
        scrim: "#59000000", badgeBackdrop: "#d9eff1f5"})

    Component { id: themes; Theme {} }
    Component { id: spies; SignalSpy { signalName: "darkChanged" } }
    function init() { theme = createTemporaryObject(themes, suite, {systemSchemeOverride: Qt.ColorScheme.Unknown}) }

    function checkPalette(expected) {
        for (const name in expected) compare(theme[name].toString(), expected[name], name)
    }
    function checkAlpha(name, base, alpha) {
        const color = theme[name]
        fuzzyCompare(color.a, alpha, 0.001, name)
        verify(Qt.colorEqual(Qt.alpha(color, 1), base), name)
    }

    function test_dark_is_the_default() {
        verify(theme.dark)
        checkPalette(dark)
        checkAlpha("selection", dark.primary, 0.12)
        checkAlpha("pressed", dark.primary, 0.22)
        checkAlpha("line", dark.primary, 0.22)
        checkAlpha("disabled", dark.muted, 0.55)
    }
    function test_the_portal_switches_everything_at_once() {
        const spy = createTemporaryObject(spies, suite, {target: theme})
        verify(theme.adopt("light", "portal"))
        checkPalette(light)
        checkAlpha("selection", light.primary, 0.14)
        checkAlpha("pressed", light.primary, 0.24)
        checkAlpha("line", light.primary, 0.28)
        checkAlpha("disabled", light.muted, 0.55)
        verify(theme.adopt("dark", "portal"))
        checkPalette(dark)
        compare(spy.count, 2)
    }
    function test_the_portal_outranks_the_toolkit() {
        theme.systemSchemeOverride = Qt.ColorScheme.Light
        theme.adopt("dark", "portal")
        verify(theme.dark)
        theme.systemSchemeOverride = Qt.ColorScheme.Dark
        theme.adopt("light", "portal")
        verify(!theme.dark)
    }
    function test_fallback_asks_the_toolkit_data() {
        return [{tag: "unknown", scheme: Qt.ColorScheme.Unknown, dark: true},
                {tag: "light", scheme: Qt.ColorScheme.Light, dark: false},
                {tag: "dark", scheme: Qt.ColorScheme.Dark, dark: true}]
    }
    function test_fallback_asks_the_toolkit(data) {
        theme.systemSchemeOverride = data.scheme
        theme.adopt("dark", "fallback")
        compare(theme.dark, data.dark)
    }
    function test_without_override_the_toolkit_is_read() {
        theme.systemSchemeOverride = -1
        compare(theme.systemScheme, Application.styleHints.colorScheme)
    }
    function test_malformed_events_keep_the_last_theme() {
        theme.adopt("light", "portal")
        for (const bad of [["purple", "portal"], [undefined, "portal"], ["dark", "elsewhere"], [2, "portal"], ["dark", null]])
            verify(!theme.adopt(bad[0], bad[1]))
        compare(theme.portalScheme, "light")
        compare(theme.portalSource, "portal")
        checkPalette(light)
    }
    function test_measures() {
        const expected = {unit: 6, radius: 10, inset: 16, gap: 10, bar: 3, control: 32, field: 34, strip: 24,
                          heading: 17, body: 14, button: 13, small: 12, tiny: 11, motionFast: 90, motionPeek: 140}
        for (const name in expected) compare(theme[name], expected[name], name)
        verify(["JetBrainsMono Nerd Font", "monospace"].includes(theme.face))
        theme.reducedMotion = true
        compare(theme.motionPeek, 0)
        compare(theme.motionFast, 0)
    }
}
