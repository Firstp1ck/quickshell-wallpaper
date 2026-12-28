import QtQuick
import QtTest
import Quickshell
import "wallpaper"

// shell.qml with the real App, but with stubs for the window, the helper process and the commands.
TestCase {
    id: suite
    name: "Shell"
    when: windowShown
    width: 100
    height: 100
    visible: true

    property var shell
    readonly property var helper: Quickshell.process
    readonly property var ipc: Quickshell.ipc
    readonly property var app: shell?.appItem ?? null

    Component { id: shells; Shell {} }

    function init() { create({}) }
    function create(environment) {
        Quickshell.environment = environment
        Quickshell.watchFiles = true
        Quickshell.panels = 0
        shell = createTemporaryObject(shells, suite)
        verify(shell)
    }
    function say(message) { helper.stdout.read(JSON.stringify(message)) }
    function ready() { say({event: "ready", protocol_version: 1}) }
    function scans() { return helper.written.filter(each => each.cmd === "scan").map(each => each.generation) }
    function timer() { return Array.from(shell.children).find(each => each.interval === 3000) }
    function crash() { helper.running = false }

    function test_setup() {
        verify(!Quickshell.watchFiles)
        compare(helper.command, ["python3", "-u", "-B", "-m", "backend.helper"])
        compare(helper.workingDirectory, "/shell/../..")
        compare(helper.environment.QUICKSHELL_WALLPAPER_START, null)
        verify(helper.running && helper.stdinEnabled)
        compare([ipc.target, ipc.state(), ipc.ready()], ["wallpaper", "closed", false])
        ready()
        verify(ipc.ready())
        compare(Quickshell.panels, 0)
        ipc.refresh()
        ipc.close()
        compare(helper.written, [])
    }

    function test_toggle_opens_and_closes() {
        ready()
        ipc.toggle("DP-2")
        compare([ipc.state(), Quickshell.panel.screen.name], ["open", "DP-2"])
        verify(!Quickshell.panel.surfaceFormat.opaque)
        compare(app.cardSize, {width: 852, height: 636})
        compare(helper.written, [{cmd: "open"}, {cmd: "scan", generation: 1, include_motion: true}])
        tryVerify(() => app.snapshot().focused === "grid", 2000)
        ipc.toggle("DP-2")
        compare(ipc.state(), "closed")
        compare(helper.written[2], {cmd: "close"})
        compare(shell.appItem, null)
    }

    function test_every_scan_is_newer_than_the_last() {
        ready()
        for (let round = 0; round < 3; round++) {
            ipc.open("")
            ipc.refresh()
            ipc.close()
        }
        const all = scans()
        compare(all.length, 6)
        verify(all.every((each, index) => index === 0 || each > all[index - 1]), all)
        compare(Quickshell.panels, 3)
    }

    function test_a_move_keeps_the_picker() {
        ready()
        ipc.open("DP-1")
        const first = app
        app.favoritesOnly = true
        ipc.open("DP-2")
        wait(0)
        compare([ipc.state(), Quickshell.panel.screen.name], ["open", "DP-2"])
        ipc.open("unknown")
        ipc.open("")
        wait(0)
        compare(Quickshell.panel.screen.name, "DP-2")
        verify(app === first && app.favoritesOnly)
        compare(Quickshell.panels, 1)
        compare(scans(), [1])
    }

    function test_a_window_the_compositor_closed_is_given_up() {
        ready()
        ipc.open("DP-1")
        Quickshell.panel.visible = false
        compare(ipc.state(), "open")
        tryVerify(() => ipc.state() === "closed", 1000)
        compare(helper.written.pop(), {cmd: "close"})
        ipc.open("DP-1")
        wait(0)
        compare(ipc.state(), "open")
    }

    function test_close_from_the_picker() {
        ready()
        ipc.open("")
        app.closeRequested()
        compare(ipc.state(), "closed")
        compare(helper.written.pop(), {cmd: "close"})
    }

    function test_a_new_picker_has_the_last_theme() {
        ready()
        say({event: "theme", scheme: "light", source: "portal"})
        ipc.open("")
        verify(!app.theme.dark)
        say({event: "theme", scheme: "dark", source: "portal"})
        verify(app.theme.dark)
        ipc.close()
        ipc.open("")
        verify(app.theme.dark)
    }

    function test_opened_before_the_helper_is_ready() {
        ipc.open("")
        compare([app.helperRunning, app.error, helper.written.length], [false, "", 0])
        app.helperRestartRequested() // must neither start a second one nor claim that one stopped
        compare(app.error, "")
        ready()
        verify(app.helperRunning)
        compare(scans(), [1])
    }

    function test_a_stopped_helper_starts_again() {
        ready()
        ipc.open("")
        crash()
        verify(!ipc.ready() && !app.helperRunning)
        verify(app.error.includes("Restarting"), app.error)
        verify(timer().running)
        timer().interval = 1
        tryVerify(() => helper.running, 1000)
        ready()
        compare(app.error, "")
        compare(scans(), [1, 2])
        compare(shell.helperCrashCount, 0)
    }

    function test_three_failures_give_up_until_the_user_asks() {
        ipc.open("")
        const restart = timer()
        for (let round = 1; round <= 3; round++) {
            crash()
            compare([shell.helperCrashCount, shell.helperGivenUp, restart.running], [round, round === 3, round < 3])
            if (round < 3) {
                restart.stop()
                restart.triggered()
                verify(helper.running)
            }
        }
        verify(app.error.includes("keeps stopping"), app.error)
        app.helperRestartRequested()
        verify(helper.running)
        compare([shell.helperCrashCount, shell.helperGivenUp], [0, false])
        verify(app.error.includes("Restarting"), app.error)
        ready()
        compare(app.error, "")
    }

    function test_opening_retries_at_once() {
        for (let round = 0; round < 3; round++) { helper.running = true; crash() }
        verify(shell.helperGivenUp && !helper.running)
        ipc.open("")
        verify(helper.running && !shell.helperGivenUp)
        verify(app.error.includes("Restarting"), app.error)
        ready()
        compare(app.error, "")
        compare(scans().length, 1)
    }

    function test_opening_does_not_wait_for_the_timer() {
        crash()
        ipc.open("")
        verify(helper.running && !timer().running)
    }

    function test_lines_that_are_no_messages() {
        ready()
        ipc.open("")
        for (const line of ["", "{", "null", "[1]", "7", "\"ready\""]) {
            ignoreWarning(/dropped a line/)
            helper.stdout.read(line)
        }
        crash()
        ready() // the last line of a dead helper
        verify(!ipc.ready())
    }

    function test_the_trace_is_optional() {
        ready()
        ipc.open("")
        compare(ipc.snapshot(), "")
        create({WALLPAPER_TRACE: "1", QUICKSHELL_REDUCED_MOTION: "1"})
        compare(JSON.parse(ipc.snapshot()), {shown: false, generation: 0, helperReady: false})
        ready()
        ipc.open("") // test_shell.py looks for the lines this logs
        verify(JSON.parse(ipc.snapshot()).shown)
        verify(app.reducedMotion)
    }
}
