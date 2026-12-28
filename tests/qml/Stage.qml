import QtQuick
import "../../quickshell/wallpaper"

// The picker with a helper that only records what it is asked. Events come from tests/fixtures/protocol.
Item {
    id: stage
    required property var test // the TestCase
    property alias app: app
    property var sent: []
    property int closings: 0
    property int restarts: 0
    property var traces: []
    width: test.width
    height: test.height

    App {
        id: app
        anchors.fill: parent
        reducedMotion: true
        onSend: message => stage.sent = stage.sent.concat([JSON.parse(JSON.stringify(message))])
        onCloseRequested: stage.closings += 1
        onHelperRestartRequested: stage.restarts += 1
        onTraced: (point, state) => stage.traces = stage.traces.concat([point])
    }
    // Reads files without QML_XHR_ALLOW_FILE_READ, which XMLHttpRequest would need.
    TextEdit { id: reader; visible: false; textFormat: TextEdit.PlainText }

    TextEdit { id: writer; visible: false; textFormat: TextEdit.PlainText; text: "not an image" }
    Rectangle { id: paper; z: -1; width: 48; height: 27; color: "red" }

    // Leaves an unreadable image at the url.
    function spoil(url) { writer.textDocument.saveAs(url) }
    // Leaves a red image at the url.
    function paint(url) {
        let saved = false
        paper.grabToImage(result => { saved = result.saveToFile(url) })
        test.tryVerify(() => saved, 2000, "image written")
    }

    function fixture(name) {
        reader.textDocument.source = Qt.resolvedUrl("../fixtures/protocol/" + name + ".json")
        test.tryVerify(() => reader.text.length > 0, 2000, "fixture " + name)
        return JSON.parse(reader.text)
    }
    function find(name) { return test.findChild(app, name) }
    function commands() { return sent.map(each => each.cmd) }
    function last(cmd) { return sent.filter(each => each.cmd === cmd).pop() ?? null }
    function count(cmd) { return sent.filter(each => each.cmd === cmd).length }
    function names() { return app.rows.map(each => each.display_name) }

    // Plays the recorded scan as the answer to the newest request.
    function scan(change) {
        for (const event of fixture("scan_chunks"))
            app.receive(Object.assign(event, {generation: app.generation}, event.event === "scan_start" ? change : {}))
    }
    function thumbs() {
        return fixture("thumb_ready").map(event => Object.assign(event, {generation: app.generation}))
    }
    function open() {
        app.show()
        app.receive(fixture("state_initial"))
        scan()
        test.waitForRendering(app)
        sent = []
    }
    readonly property var player: ({available: true, error: "", video_error: ""})
    // The picker with stills, GIFs and videos, of which some are still being checked. `state` changes the state event.
    function openMedia(state) {
        app.show()
        app.receive(Object.assign(fixture("state_initial"), {motion: player, animations: {}, motion_timeout_ms: 25000}, state))
        for (const event of fixture("scan_media")) app.receive(Object.assign(event, {generation: app.generation}))
        test.waitForRendering(app)
        sent = []
    }
    function media() { return fixture("media_ready").map(event => Object.assign(event, {generation: app.generation})) }
    function choose(name) { app.choose(app.rows.findIndex(each => each.display_name === name)) }
    // The recorded result as the answer to the newest request.
    function answer(name, more) {
        app.receive(Object.assign(fixture(name), {request_id: app.activeApplyRequestId}, more))
    }
    function tile(name) {
        const tile = find("grid").tileAt(app.rows.findIndex(each => each.display_name === name))
        test.verify(tile, "tile of " + name)
        return tile
    }
}
