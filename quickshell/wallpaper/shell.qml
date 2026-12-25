//@ pragma AppId quickshell.wallpaper
//@ pragma Env QT_QUICK_CONTROLS_STYLE = Basic
pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

// The window, the helper process and the commands of bin/quickshell-wallpaper. App.qml says what it needs from here.
// Whatever must outlive a closed picker is kept in the root, because closing destroys the window and App.
ShellRoot {
    id: root

    property bool opened: false
    property var targetScreen: null // null lets the compositor choose
    property var panelWindow: null
    property App appItem: null
    property real openedAt: 0 // ms, for the trace

    property int lastGeneration: 0 // the helper refuses a scan that is not newer than this
    property var lastThemeEvent: null

    property bool helperReady: false
    property int helperCrashCount: 0 // since the last `ready`
    property bool helperGivenUp: false

    readonly property bool tracing: !!Quickshell.env("WALLPAPER_TRACE")
    readonly property bool reducedMotion: Quickshell.env("QUICKSHELL_REDUCED_MOTION") === "1"

    // An update replaces the files of the running instance. Loading them half-written would break it.
    Component.onCompleted: Quickshell.watchFiles = false

    // Opening and closing

    function screenNamed(name) { return Quickshell.screens.find(each => each.name === name) ?? null }

    // An open picker only moves, so the search, the filters and the selection stay.
    function openOverlay(monitor) {
        const wanted = screenNamed(monitor)
        if (opened) {
            if (wanted) targetScreen = wanted
            return
        }
        openedAt = Date.now()
        targetScreen = wanted
        opened = true
    }

    function overlayLoaded() {
        if (lastThemeEvent) appItem.receive(lastThemeEvent)
        // A new App has not seen the helper stop and would only say that it is not connected.
        if (helperCrashCount > 0) appItem.helperStopped(false)
        appItem.show()
        if (!helper.running) startHelper()
    }

    function closeOverlay() {
        if (!opened) return
        appItem?.hide()
        appItem = null
        panelWindow = null
        opened = false
    }

    // The compositor closes the surface when its monitor goes away. Later, because a move to another monitor also turns
    // `visible` off, and on again at once.
    function settle() { if (opened && !panelWindow?.visible) closeOverlay() }

    // The helper

    // At once and with a fresh count, because the user asked for it.
    function startHelper() {
        restart.stop()
        helperCrashCount = 0
        helperGivenUp = false
        helper.running = true
    }

    function helperEnded() {
        helperReady = false
        helperCrashCount += 1
        helperGivenUp = helperCrashCount >= 3
        appItem?.helperStopped(helperGivenUp)
        if (!helperGivenUp) restart.restart()
    }

    function receive(line) {
        let message
        try {
            message = JSON.parse(line)
        } catch (error) {}
        if (typeof message !== "object" || message === null || Array.isArray(message)) {
            console.warn(`Helper: dropped a line of ${line.length} characters that is not a JSON object`)
            return
        }
        // The last lines of a helper can arrive after its end; ignore all trailing events from a dead helper
        // so stale state (such as undo_depth > 0) cannot overwrite helperStopped().
        if (!helper.running) return
        if (message.event === "ready") {
            helperReady = true
            helperCrashCount = 0
            helperGivenUp = false
            appItem?.helperStarted()
        } else if (message.event === "theme") lastThemeEvent = message
        appItem?.receive(message)
    }

    Process {
        id: helper
        command: ["python3", "-u", "-B", "-m", "backend.helper"]
        workingDirectory: Quickshell.shellPath("../..")
        // `stop` ends whatever carries this mark of bin/quickshell-wallpaper. The helper ends by itself with its stdin,
        // after an apply that is under way.
        environment: ({QUICKSHELL_WALLPAPER_START: null}) // qmllint disable incompatible-type
        stdinEnabled: true
        running: true
        stdout: SplitParser { onRead: line => root.receive(line) }
        stderr: SplitParser { onRead: line => console.warn("Helper:", line) }
        // Also reached when python3 cannot be started, unlike onExited.
        onRunningChanged: if (!running) root.helperEnded()
    }
    Timer {
        id: restart
        interval: 3000
        onTriggered: helper.running = true
    }

    LazyLoader {
        id: loader
        active: root.opened
        onItemChanged: if (item) root.overlayLoaded()

        PanelWindow { // qmllint disable uncreatable-type
            id: panel
            readonly property var area: screen ?? panel
            visible: true
            screen: root.targetScreen
            color: "transparent"
            surfaceFormat.opaque: false
            anchors { top: true; bottom: true; left: true; right: true }
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.namespace: "quickshell-wallpaper"
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
            onVisibleChanged: if (!visible) Qt.callLater(root.settle)
            Component.onCompleted: {
                root.panelWindow = panel
                root.appItem = app
            }

            App {
                id: app
                parent: panel.contentItem
                anchors.fill: parent
                focus: true
                screenWidth: panel.area.width
                screenHeight: panel.area.height
                reducedMotion: root.reducedMotion
                tracing: root.tracing
                helperRunning: root.helperReady
                // App counts on from here, which ends the binding.
                generation: root.lastGeneration
                onGenerationChanged: root.lastGeneration = generation
                onSend: message => helper.write(JSON.stringify(message) + "\n")
                onCloseRequested: root.closeOverlay()
                onHelperRestartRequested: {
                    if (helper.running) return // it is still starting
                    app.helperStopped(false)
                    root.startHelper()
                }
                onTraced: (point, state) => console.info("TRACE " + JSON.stringify({
                    point: point, sinceOpen: Date.now() - root.openedAt, state: state}))
            }
        }
    }

    IpcHandler {
        target: "wallpaper"

        function toggle(monitor: string): void {
            if (root.opened) root.closeOverlay()
            else root.openOverlay(monitor)
        }
        function open(monitor: string): void { root.openOverlay(monitor) }
        function close(): void { root.closeOverlay() }
        function refresh(): void { root.appItem?.refresh() }
        function state(): string { return root.opened ? "open" : "closed" }
        function ready(): bool { return root.helperReady }

        // Only with a trace, because the answer tells other programs what the picker shows.
        function snapshot(): string {
            if (!root.tracing) return ""
            return JSON.stringify(root.appItem ? root.appItem.snapshot()
                : {shown: false, generation: root.lastGeneration, helperReady: root.helperReady})
        }
    }
}
