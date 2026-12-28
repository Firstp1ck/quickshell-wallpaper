import QtQuick
import QtTest

TestCase {
    id: suite
    name: "App"
    when: windowShown
    width: 1280
    height: 860
    visible: true

    property var stage
    property var app

    Component { id: stages; Stage { test: suite } }

    function init() {
        mouseMove(suite, 1, 1)
        stage = createTemporaryObject(stages, suite)
        app = stage.app
    }

    function find(name) { return stage.find(name) }
    function focused() { return app.snapshot().focused }
    function current() { return app.current?.display_name }
    function active() { return app.activeWallpapers }
    readonly property string base: "/home/user/Pictures/Wallpapers/"
    readonly property var byName: ["broken.jpg", "city lights.png", "forest.jpg", "größe #1.webp", "square.bmp", "tower.jpg"]

    // Sessions

    function test_show_asks_for_state_and_scan() {
        app.show()
        compare(stage.sent, [{cmd: "open"}, {cmd: "scan", generation: 1, include_motion: true}])
        compare(focused(), "grid")
        compare(app.view, "")
    }
    function test_generation_goes_on_from_the_given_one() {
        app.generation = 41
        app.show()
        compare(stage.last("scan").generation, 42)
    }
    function test_hide_drops_what_is_still_coming() {
        stage.open()
        const generation = app.generation
        const late = stage.fixture("scan_chunks")[1]
        app.hide()
        compare(stage.commands(), ["close"])
        compare(app.generation, generation + 1)
        app.receive(Object.assign(late, {generation: generation}))
        app.receive(Object.assign(late, {generation: app.generation}))
        compare(app.visibleModel.count, 0)
        app.hide()
        compare(stage.count("close"), 1)
    }
    function test_show_starts_afresh() {
        stage.open()
        find("search").text = "forest"
        app.favoritesOnly = true
        app.hide()
        app.show()
        compare(find("search").text, "")
        verify(!app.favoritesOnly)
        compare(app.visibleModel.count, 0)
    }

    // Events of the helper

    function test_state() {
        app.show()
        app.receive(stage.fixture("state_initial"))
        compare(app.monitors.length, 2)
        compare(app.badges, {[base + "forest.jpg"]: "DP-1", [base + "city lights.png"]: "DP-2"})
        compare(app.prefs.subfolders, true)
        compare(app.reference.name, "DP-1")
        compare(app.applyTimeout, 63500 + 3000)
        verify(!find("undo").enabled)
        app.target = "DP-2"
        const state = stage.fixture("state_initial")
        state.monitors = state.monitors.slice(0, 1)
        app.receive(state)
        compare(app.target, "all")
    }
    function test_scan() {
        stage.open()
        compare(stage.names(), byName)
        compare(app.folder, "/home/user/Pictures/Wallpapers")
        compare(app.displayDir, "~/Pictures/Wallpapers")
        compare(app.view, "grid")
        compare(current(), "broken.jpg")
        verify(app.status.startsWith("6 wallpapers"))
        verify(stage.tile("broken.jpg").broken)
        verify(!stage.tile("forest.jpg").broken)
        compare(stage.tile("forest.jpg").monitors, "DP-1")
        verify(stage.tile("forest.jpg").favorite)
    }
    function test_other_generations_are_dropped() {
        app.show()
        for (const event of stage.fixture("scan_chunks")) app.receive(event) // generation 3
        for (const event of stage.fixture("thumb_ready")) app.receive(event)
        app.receive(stage.fixture("scan_error"))
        compare(app.visibleModel.count, 0)
        compare(app.folderError, "")
        verify(app.scanning)
    }
    function test_thumbnails_change_their_row() {
        stage.open()
        const thumbs = stage.thumbs()
        const forest = stage.tile("forest.jpg")
        for (const event of thumbs) app.receive(event)
        const row = app.visibleModel.get(2)
        compare(row.thumbUrl, thumbs[0].thumb_url)
        compare(row.thumbRev, 0)
        compare(stage.tile("forest.jpg"), forest) // the same delegate
        compare(forest.imageSource.toString(), thumbs[0].thumb_url)
        verify(!forest.broken)
        verify(stage.tile("city lights.png").broken)
        compare(stage.tile("city lights.png").imageSource.toString(), "")
    }
    function test_a_thumbnail_reaches_the_screen() {
        stage.open()
        const forest = stage.tile("forest.jpg")
        app.receive(Object.assign(stage.thumbs()[0], {thumb_url: Qt.resolvedUrl("red.png").toString()}))
        tryCompare(forest, "imageStatus", Image.Ready)
        const place = forest.mapToItem(suite, forest.width / 2, 100)
        tryVerify(() => Qt.colorEqual(grabImage(suite).pixel(place.x, place.y), "red"), 2000)
    }
    function test_a_lost_thumbnail_is_asked_for_once() {
        stage.open()
        wait(100) // the request for the visible rows
        stage.sent = []
        const event = Object.assign(stage.thumbs()[0], {thumb_url: Qt.resolvedUrl("missing.png").toString()})
        const forest = stage.tile("forest.jpg"), city = stage.tile("city lights.png")
        const lost = [forest, city].map(tile => createTemporaryObject(spies, suite, {target: tile, signalName: "thumbLost"}))
        app.receive(event)
        app.receive(Object.assign({}, event, {path: base + "city lights.png"}))
        tryVerify(() => lost.every(spy => spy.count === 1))
        tryVerify(() => stage.count("prioritize") === 1)
        const request = stage.last("prioritize")
        compare(request.generation, app.generation)
        verify(request.paths.includes(base + "forest.jpg") && request.paths.includes(base + "city lights.png"))
        // The answer is as unreadable as before.
        app.receive(event)
        tryCompare(lost[0], "count", 2)
        wait(100)
        compare(stage.count("prioritize"), 1)
        // Another visible tile failing later must not re-include the already-capped paths in prioritize.
        app.thumbLost(base + "größe #1.webp")
        tryVerify(() => stage.count("prioritize") === 2)
        const secondRequest = stage.last("prioritize")
        verify(secondRequest.paths.includes(base + "größe #1.webp"))
        verify(!secondRequest.paths.includes(base + "forest.jpg"))
        verify(!secondRequest.paths.includes(base + "city lights.png"))
        // A new generation may try again.
        app.refresh()
        stage.scan()
        wait(100)
        stage.sent = []
        app.receive(Object.assign(event, {generation: app.generation}))
        tryVerify(() => stage.count("prioritize") === 1)
    }
    function test_a_lost_thumbnail_outside_the_view_is_asked_for() {
        stage.height = 420
        stage.open()
        wait(100)
        stage.sent = []
        app.thumbLost("/mnt/photos/tower.jpg")
        app.thumbLost("/mnt/photos/tower.jpg")
        tryVerify(() => stage.count("prioritize") === 1)
        const paths = stage.last("prioritize").paths
        compare(paths.filter(path => path === "/mnt/photos/tower.jpg").length, 1)
        verify(paths.length > 1, "the visible ones stay requested")
    }
    // The file is unreadable at first and readable when the helper reports the same URL again.
    function test_the_same_url_recovers() {
        const url = Qt.resolvedUrl("generated-thumb.png")
        stage.spoil(url)
        stage.open()
        wait(100)
        stage.sent = []
        const forest = stage.tile("forest.jpg")
        const event = Object.assign(stage.thumbs()[0], {thumb_url: url.toString()})
        app.receive(event)
        tryCompare(forest, "imageStatus", Image.Error)
        tryVerify(() => stage.count("prioritize") === 1)
        verify(stage.last("prioritize").paths.includes(base + "forest.jpg"))
        stage.paint(url)
        compare(forest.imageStatus, Image.Error)
        app.receive(event)
        compare(app.visibleModel.get(2).thumbRev, 1)
        tryCompare(forest, "imageStatus", Image.Ready)
        verify(forest.imageSize.width > 0 && forest.imageSize.height > 0)
        compare(forest.imageSource, url)
        const place = forest.mapToItem(suite, forest.width / 2, 100)
        tryVerify(() => Qt.colorEqual(grabImage(suite).pixel(place.x, place.y), "red"), 2000)
    }
    function test_thumbnails_survive_a_filter() {
        stage.open()
        app.receive(stage.thumbs()[0])
        find("search").text = "city"
        find("search").text = ""
        compare(app.visibleModel.get(2).thumbUrl, stage.thumbs()[0].thumb_url)
    }
    function test_visible_thumbnails_come_first() {
        stage.open()
        wait(100)
        const request = stage.last("prioritize")
        compare(request.generation, app.generation)
        compare(request.paths[0], base + "city lights.png")
        verify(!request.paths.includes(base + "broken.jpg"))
        stage.sent = []
        find("search").text = "tower"
        tryVerify(() => stage.count("prioritize") === 1)
        compare(stage.last("prioritize").paths, ["/mnt/photos/tower.jpg"])
    }
    function test_only_reported_rows_are_prioritized_during_a_refresh() {
        stage.open()
        app.refresh()
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        wait(100)
        stage.sent = []
        app.receive(events[0])
        find("grid").viewMoved()
        app.thumbLost("/mnt/photos/tower.jpg")
        wait(100)
        compare(stage.count("prioritize"), 0)
        app.receive(events[1])
        tryVerify(() => stage.count("prioritize") === 1)
        compare(stage.last("prioritize").paths, ["city lights.png", "forest.jpg", "größe #1.webp"].map(name => base + name))
        app.receive(events[2])
        tryVerify(() => stage.count("prioritize") === 2)
        compare(stage.last("prioritize").paths, app.rows.filter(item => !item.corrupt).map(item => item.path))
        compare(stage.last("prioritize").generation, app.generation)
    }
    function test_live_theme() {
        app.theme.systemSchemeOverride = Qt.ColorScheme.Unknown
        app.show()
        verify(app.theme.dark)
        app.receive(stage.fixture("theme_light"))
        verify(!app.snapshot().dark)
        compare(find("card").color, app.theme.surface)
        app.receive({event: "theme", scheme: "beige", source: "portal"})
        verify(!app.theme.dark)
        app.receive({event: "theme", scheme: "dark", source: "portal"})
        verify(app.theme.dark)
    }
    function test_hyprpaper_down() {
        app.show()
        const state = stage.fixture("state_hyprpaper_down")
        app.receive(state)
        stage.scan()
        compare(app.view, "grid") // the error does not hide the tiles
        compare(app.badges, {})
        verify(find("banner").visible)
        compare(find("bannerText").text, state.error)
        waitForRendering(app)
        stage.sent = []
        mouseClick(find("bannerRetry"))
        compare(stage.commands().slice(0, 2), ["refresh", "scan"])
        app.receive(stage.fixture("state_initial"))
        verify(!find("banner").visible)
    }
    function test_prefs_answer_to_an_earlier_change() {
        stage.open()
        app.setPrefs({columns: 5})
        app.setPrefs({columns: 3})
        const answer = stage.fixture("prefs_updated")
        app.receive(Object.assign(answer, {id: stage.sent[0].id, prefs: Object.assign({}, app.prefs, {columns: 5})}))
        compare(app.prefs.columns, 3)
        compare(app.status, answer.warning)
        app.receive(stage.fixture("prefs_updated"))
        compare(app.prefs.columns, 4)
    }
    function test_a_preference_warning_replaces_an_earlier_success() {
        stage.open()
        app.choose(1)
        keyClick(Qt.Key_Return)
        stage.answer("apply_ok")
        compare(app.tone, "success")
        keyClick(Qt.Key_F)
        const answer = stage.fixture("prefs_updated")
        app.receive(Object.assign(answer, {id: stage.last("toggle_favorite").id}))
        compare(find("status").text, answer.warning)
        compare(app.tone, "warning")
        keyClick(Qt.Key_Return)
        stage.answer("apply_ok")
        compare(find("status").text, stage.fixture("apply_ok").summary)
    }
    function test_refused_preference() {
        stage.open()
        app.receive(stage.fixture("error"))
        compare(app.status, "Unknown preference 'opacity'")
        compare(stage.commands(), ["refresh"])
    }

    // States of the grid

    function test_scanning_has_patience() {
        app.show()
        compare(find("messageTitle").visible, false)
        tryCompare(app, "view", "scanning", 1000)
        compare(find("messageTitle").text, "Scanning folder…")
    }
    function test_missing_folder() {
        app.show()
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: app.generation}))
        compare(app.view, "folderError")
        compare(find("messageTitle").text, "Folder not found or unreadable")
        waitForRendering(app)
        stage.sent = []
        mouseClick(find("message-retry"))
        compare(stage.last("scan").folder, "/mnt/missing")
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: app.generation}))
        mouseClick(find("message-folder"))
        compare(focused(), "folder")
        compare(find("folderEditor").text, "/mnt/missing")
    }
    function test_empty_folder() {
        app.show()
        const events = stage.fixture("scan_chunks")
        app.receive(Object.assign(events[0], {generation: app.generation, subfolders: false}))
        compare(app.view, "") // not known yet
        app.receive(Object.assign(events[3], {generation: app.generation, total: 0}))
        compare(app.view, "empty")
        compare(find("messageTitle").text, "No wallpapers in this folder")
        waitForRendering(app)
        stage.sent = []
        mouseClick(find("message-subfolders"))
        compare(stage.sent[0].patch, {subfolders: true})
        compare(stage.sent[1].subfolders, true)
    }
    function test_no_match() {
        stage.open()
        find("search").text = "zzz"
        compare(app.view, "noMatches")
        compare(find("messageTitle").text, "No wallpapers match your filters")
        waitForRendering(app)
        mouseClick(find("message-clear"))
        compare(app.visibleModel.count, 6)
        compare(find("search").text, "")
    }

    // Rows

    function test_selection_follows_its_wallpaper() {
        stage.open()
        app.choose(2)
        app.sortBy("resolution")
        compare(stage.last("set_prefs").patch, {sort: "resolution", sort_dir: "desc"})
        compare(stage.names()[0], "city lights.png")
        compare(current(), "forest.jpg")
        find("search").text = "tower"
        compare(current(), "tower.jpg")
        find("search").text = "zzz"
        compare(current(), undefined)
        find("search").text = ""
        compare(current(), "forest.jpg")
    }
    function test_sorted_insertion_keeps_rows_and_model_together() {
        stage.open()
        const names = []
        for (let index = 0; index < app.visibleModel.count; index++) names.push(app.visibleModel.get(index).displayName)
        compare(names, stage.names())
    }
    function test_reading_the_folder_again_changes_only_what_differs() {
        stage.open()
        app.receive(stage.thumbs()[0])
        app.choose(2)
        const forest = stage.tile("forest.jpg")
        app.refresh()
        compare(stage.commands(), ["refresh", "scan"])
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        events[2].items = events[2].items.slice(0, 2) // square.bmp was deleted
        for (const event of events) { app.receive(event); verify(app.visibleModel.count >= 5) }
        compare(stage.names(), byName.filter(each => each !== "square.bmp"))
        compare(stage.tile("forest.jpg"), forest)
        compare(app.visibleModel.get(2).thumbUrl, stage.thumbs()[0].thumb_url)
        compare(current(), "forest.jpg")
    }
    function test_reading_the_folder_again_takes_over_new_names() {
        stage.open()
        app.receive(stage.thumbs()[0])
        app.choose(2)
        const forest = stage.tile("forest.jpg")
        app.refresh()
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        Object.assign(events[1].items[1], {display_name: "zebra.jpg", rel_path: "alias/zebra.jpg"}) // same file, size and time
        for (const event of events) app.receive(event)
        compare(stage.names(), byName.filter(each => each !== "forest.jpg").concat(["zebra.jpg"]))
        for (let index = 0; index < 6; index++) compare(app.visibleModel.get(index).displayName, stage.names()[index])
        compare(stage.tile("zebra.jpg"), forest) // the same delegate
        compare(forest.displayName, "zebra.jpg")
        compare(forest.thumbUrl, stage.thumbs()[0].thumb_url)
        compare(current(), "zebra.jpg")
        compare(find("inspectorName").text, "zebra.jpg")
        find("search").text = "alias/"
        compare(stage.names(), ["zebra.jpg"])
        find("search").text = "forest"
        compare(app.visibleModel.count, 0)
    }
    function test_reading_the_folder_again_respects_the_filter() {
        stage.open()
        find("search").text = "forest"
        app.refresh()
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        events[1].items[0].rel_path = "forest/city lights.png"
        Object.assign(events[1].items[1], {display_name: "zebra.jpg", rel_path: "zebra.jpg"})
        for (const event of events) app.receive(event)
        compare(stage.names(), ["city lights.png"])
        compare(app.visibleModel.count, 1)
        compare(current(), "city lights.png")
    }
    function test_an_image_that_became_unreadable_loses_its_thumbnail() {
        stage.open()
        app.receive(stage.thumbs()[0])
        app.refresh()
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        Object.assign(events[1].items[1], {corrupt: true, width: 0, height: 0, aspect: 0, orientation: "unknown"})
        for (const event of events) app.receive(event)
        compare(app.visibleModel.get(2).thumbUrl, "")
        verify(stage.tile("forest.jpg").broken)
    }
    function test_favorites() {
        stage.open()
        app.favoritesOnly = true
        compare(stage.names(), ["forest.jpg"])
        app.toggleFavorite(0)
        compare(app.visibleModel.count, 0)
        compare(stage.last("toggle_favorite").path, base + "forest.jpg")
    }

    // Applying

    function test_click_selects_and_double_click_applies() {
        stage.open()
        const tile = stage.tile("forest.jpg")
        mouseClick(tile, 40, 60)
        compare(current(), "forest.jpg")
        compare(find("inspectorName").text, "forest.jpg")
        verify(find("inspectorDetails").text.includes("Matches DP-1"))
        compare(stage.count("apply"), 0)
        wait(Application.styleHints.mouseDoubleClickInterval + 50)
        mouseDoubleClickSequence(tile, 40, 60)
        compare(stage.count("apply"), 1)
        const request = stage.last("apply")
        compare(request.path, base + "forest.jpg")
        compare(request.target, "all")
        compare(request.fit_mode, "cover")
    }
    function test_enter_applies_once() {
        stage.open()
        app.choose(1)
        keyClick(Qt.Key_Return)
        verify(app.applying)
        compare(app.status, "Applying…")
        keyClick(Qt.Key_Return)
        keyClick(Qt.Key_R)
        mouseClick(find("apply"))
        mouseClick(find("shuffle"))
        app.undoDepth = 1
        app.undo()
        compare(stage.commands().filter(each => each !== "prioritize"), ["apply"])
        stage.answer("apply_ok")
        verify(!app.applying)
        compare(app.status, "Assigned city lights.png to DP-1 (Cover)")
        compare(app.undoDepth, 1)
        compare(app.badges[base + "city lights.png"], "DP-1, DP-2")
        verify(find("undo").enabled)
    }
    function test_enter_on_an_unreadable_image() {
        stage.open()
        keyClick(Qt.Key_Return)
        compare(stage.count("apply"), 0)
        verify(!app.applying)
        verify(find("banner").visible)
        compare(find("bannerText").text, "Cannot apply broken.jpg: image header is unreadable")
        verify(find("bannerRetry").visible)
        compare(current(), "broken.jpg")
        verify(!app.status.includes("Assigned"))
        waitForRendering(app)
        mouseClick(find("bannerRetry"))
        compare(stage.last("apply").path, base + "broken.jpg")
        stage.answer("apply_partial_failure", {summary: "Cannot decode broken.jpg", per_monitor: [], chosen_path: null})
        verify(find("banner").visible)
        compare(find("bannerText").text, "Cannot decode broken.jpg")
        compare(current(), "broken.jpg")
        compare(stage.count("scan"), 0)
    }
    function test_double_click_on_an_unreadable_image() {
        stage.open()
        mouseDoubleClickSequence(stage.tile("broken.jpg"), 40, 60)
        compare(stage.count("apply"), 0)
        verify(find("banner").visible)
        waitForRendering(app)
        mouseClick(find("bannerDismiss"))
        verify(!find("banner").visible)
        compare(focused(), "grid")
    }
    function test_retry_after_an_unreadable_image_was_replaced() {
        stage.open()
        keyClick(Qt.Key_Return)
        waitForRendering(app)
        mouseClick(find("bannerRetry"))
        stage.answer("apply_ok", {chosen_path: base + "broken.jpg", summary: "Assigned broken.jpg to DP-1 (Cover)"})
        verify(!find("banner").visible)
        compare(app.status, "Assigned broken.jpg to DP-1 (Cover)")
        compare(stage.count("scan"), 1) // the tile still shows the unreadable file
        const events = stage.fixture("scan_chunks").map(each => Object.assign(each, {generation: app.generation}))
        for (const event of events) {
            for (const item of event.items ?? [])
                if (item.path === base + "broken.jpg") Object.assign(item, {corrupt: false, width: 1920, height: 1080})
            app.receive(event)
        }
        verify(!stage.tile("broken.jpg").broken)
        compare(current(), "broken.jpg")
        compare(focused(), "grid") // not the hidden Retry button
        keyClick(Qt.Key_Return)
        compare(stage.count("apply"), 2)
    }
    function test_an_unreadable_image_does_not_replace_a_pending_change() {
        stage.open()
        app.choose(1)
        keyClick(Qt.Key_Return)
        app.applyRow(0)
        compare(app.error, "")
        compare(app.lastApply.fields.path, base + "city lights.png")
    }
    function test_star_does_not_apply() {
        stage.open()
        const tile = stage.tile("city lights.png")
        mouseMove(tile, 40, 60)
        const star = findChild(tile, "star")
        tryVerify(() => star.visible)
        mouseClick(star)
        compare(stage.count("toggle_favorite"), 1)
        mouseDoubleClickSequence(star)
        compare(stage.count("apply"), 0)
        compare(current(), "broken.jpg")
    }
    function test_partial_failure() {
        stage.open()
        app.choose(3)
        keyClick(Qt.Key_Return)
        const first = stage.last("apply")
        const result = stage.fixture("apply_partial_failure")
        stage.answer("apply_partial_failure")
        verify(!app.applying)
        compare(active(), result.active)
        compare(app.badges, {[base + "größe #1.webp"]: "DP-1", [base + "city lights.png"]: "DP-2"})
        compare(app.undoDepth, 2)
        compare(app.error, result.summary)
        compare(current(), "größe #1.webp")
        waitForRendering(app)
        mouseClick(find("bannerRetry"))
        const second = stage.last("apply")
        compare(second.path, first.path)
        verify(second.request_id !== first.request_id)
        compare(app.error, "")
    }
    function test_foreign_result_updates_only_the_badges() {
        stage.open()
        keyClick(Qt.Key_Right)
        keyClick(Qt.Key_Return)
        const result = stage.fixture("apply_ok") // another request
        app.receive(result)
        verify(app.applying)
        compare(active(), result.active)
        compare(app.undoDepth, 1)
    }
    function test_apply_outlives_a_scan() {
        stage.open()
        app.choose(1)
        keyClick(Qt.Key_Return)
        app.refresh()
        stage.answer("apply_ok")
        verify(!app.applying)
    }
    function test_no_answer() {
        stage.open()
        app.choose(1)
        keyClick(Qt.Key_Return)
        const timer = app.resources.find(each => each.interval === app.applyTimeout)
        verify(timer.running)
        timer.interval = 20
        tryCompare(app, "applying", false)
        verify(app.error.startsWith("No answer"))
        compare(stage.count("refresh"), 1)
    }
    function test_helper_stops() {
        stage.open()
        app.choose(1)
        app.undoDepth = 2
        keyClick(Qt.Key_Return)
        app.helperStopped()
        verify(!app.applying)
        compare(app.undoDepth, 0)
        verify(find("banner").visible)
        stage.sent = []
        keyClick(Qt.Key_Return)
        verify(!app.applying)
        compare(stage.sent, [])
        compare(stage.restarts, 1)
        app.helperStarted()
        compare(app.error, "")
        compare(stage.commands(), ["open", "scan"])
    }
    function test_undo() {
        stage.open()
        app.undoDepth = 1
        keyClick(Qt.Key_Z, Qt.ControlModifier)
        compare(stage.last("undo").request_id, app.activeApplyRequestId)
        stage.answer("undo_skipped_monitor")
        compare(app.status, "Restored forest.jpg to DP-1 (Cover); DP-2 skipped: monitor is no longer connected")
        compare(app.tone, "warning")
        compare(app.badges, {[base + "forest.jpg"]: "DP-1"})
        compare(app.undoDepth, 0)
        keyClick(Qt.Key_Z, Qt.ControlModifier)
        compare(stage.count("undo"), 1)
    }
    function test_undo_button_hands_the_keyboard_on() {
        stage.open()
        app.undoDepth = 1
        find("undo").forceActiveFocus()
        keyClick(Qt.Key_Return)
        stage.answer("undo_skipped_monitor")
        tryVerify(() => focused() === "grid")
    }
    function test_random_and_shuffle() {
        stage.open()
        app.receive(stage.thumbs()[1]) // city lights.png could not be decoded
        app.target = "DP-2"
        keyClick(Qt.Key_R)
        const random = stage.last("random")
        compare(random.target, "DP-2")
        compare(random.candidates.length, 4)
        verify(!find("shuffle").enabled)
        stage.answer("apply_ok", {action: "random", chosen_path: base + "forest.jpg"})
        compare(current(), "forest.jpg")
        app.target = "all"
        waitForRendering(app)
        mouseClick(find("shuffle"))
        compare(Object.keys(stage.last("shuffle")).sort(), ["candidates", "cmd", "fit_mode", "request_id"])
    }

    // GIFs and videos

    readonly property var mediaNames: ["cover art only.mp4", "damaged.gif", "drive.mkv", "forest.jpg", "huge.mov", "ocean.mp4",
                                       "phone.mp4", "poster.gif", "rain.gif"]
    function details() { return find("inspectorDetails").text }

    function test_the_gallery_shows_all_media_with_badges() {
        stage.openMedia()
        compare(stage.names(), mediaNames)
        const badge = name => findChild(stage.tile(name), "mediaBadge")
        verify(!badge("forest.jpg").visible)
        verify(badge("rain.gif").visible)
        compare(badge("rain.gif").text, "GIF")
        compare(badge("ocean.mp4").text, "Video")
        verify(!find("banner").visible)
    }
    function test_media_filter_data() {
        return [{tag: "still", names: ["forest.jpg"]}, {tag: "gif", names: ["damaged.gif", "poster.gif", "rain.gif"]},
                {tag: "video", names: ["cover art only.mp4", "drive.mkv", "huge.mov", "ocean.mp4", "phone.mp4"]}]
    }
    function test_media_filter(data) {
        stage.openMedia()
        find("media").chosen(data.tag)
        compare(stage.names(), data.names)
        app.clearFilters()
        compare(stage.names(), mediaNames)
        compare(find("media").displayText, "All media")
    }
    function test_pending_is_not_corrupt() {
        stage.openMedia()
        const drive = stage.tile("drive.mkv"), cover = stage.tile("cover art only.mp4")
        const placeholder = tile => findChild(tile, "placeholder").text
        verify(!drive.broken && !cover.broken && stage.tile("damaged.gif").broken)
        compare(drive.sizeText, "checking…")
        compare(placeholder(drive), "…")
        compare(placeholder(stage.tile("damaged.gif")), "✕\nUnreadable GIF")
        stage.choose("drive.mkv")
        verify(details().startsWith("The video is still being checked"))
        verify(!find("apply").enabled)
        for (const event of stage.media()) app.receive(event)
        verify(!drive.broken)
        compare(drive.sizeText, "not checked")
        compare(placeholder(drive), "No preview")
        verify(details().startsWith("Install ffmpeg to check videos: ffprobe was not found"))
        verify(cover.broken)
        compare(placeholder(cover), "✕\nUnreadable video")
        stage.choose("cover art only.mp4")
        verify(details().startsWith("The file has no video stream"))
        compare(stage.tile("phone.mp4").sizeText, "1080×1920")
    }
    function test_metadata_updates_the_inspector_and_apply() {
        stage.openMedia()
        stage.choose("phone.mp4")
        app.receive(Object.assign(stage.media()[0], {rotation: 0}))
        compare(details(), "1080×1920 (9:16 · Taller than DP-1) · 0:08 · 5.0 MB")
        verify(find("apply").enabled)
        keyClick(Qt.Key_Return)
        compare(stage.last("apply").path, base + "phone.mp4")
    }
    function test_metadata_moves_rows_and_keeps_the_selection() {
        stage.openMedia()
        app.sortBy("resolution")
        compare(stage.names(), ["poster.gif", "ocean.mp4", "forest.jpg", "rain.gif", "cover art only.mp4", "damaged.gif", "drive.mkv", "huge.mov", "phone.mp4"])
        compare(app.chosenPath, "")
        compare(current(), "poster.gif")
        const phone = stage.tile("phone.mp4")
        for (const event of stage.media())
            app.receive(Object.assign(event, event.path.endsWith("huge.mov") ? {width: 16000} : {}))
        const sorted = ["huge.mov", "poster.gif", "ocean.mp4", "forest.jpg", "phone.mp4", "rain.gif", "cover art only.mp4", "damaged.gif", "drive.mkv"]
        compare(stage.names(), sorted)
        for (let index = 0; index < sorted.length; index++) compare(app.visibleModel.get(index).displayName, sorted[index])
        compare(stage.tile("phone.mp4"), phone) // the same delegate
        compare(current(), "poster.gif", "not the new first one")
        compare(app.currentIndex, 1)
        app.setPrefs({sort_dir: "asc"})
        compare(stage.names().slice(6), sorted.slice(6), "unknown sizes stay last")
    }
    function test_metadata_keeps_the_chosen_wallpaper() {
        stage.openMedia()
        app.sortBy("resolution")
        stage.choose("huge.mov")
        for (const event of stage.media()) app.receive(event)
        compare(current(), "huge.mov")
        compare(app.currentIndex, 1)
        verify(details().startsWith("Video is too large"))
    }
    function test_metadata_brings_a_row_into_the_orientation_filter() {
        stage.openMedia()
        app.orientation = "portrait"
        compare(stage.names(), [])
        for (const event of stage.media()) app.receive(event)
        compare(stage.names(), ["phone.mp4"])
        compare(app.visibleModel.count, 1)
        compare(current(), "phone.mp4")
    }
    function test_metadata_keeps_the_selection_in_view_data() {
        return [{tag: "in view", away: false}, {tag: "scrolled away", away: true}]
    }
    function test_metadata_keeps_the_selection_in_view(data) {
        stage.width = 800
        stage.height = 450
        stage.openMedia()
        app.sortBy("resolution")
        stage.choose("huge.mov")
        const grid = find("grid"), view = find("gridView")
        wait(50)
        compare(app.currentIndex, 7)
        if (data.away) grid.showTop()
        else grid.show(7)
        const position = view.contentY
        compare(position > 0, !data.away)
        for (const name of ["huge.mov", "phone.mp4"]) { // to the first row, then one that leaves it there
            app.receive(stage.media().find(each => each.path === base + name))
            compare(current(), "huge.mov")
            compare(app.currentIndex, 1)
        }
        wait(50)
        verify(grid.atTop)
        // The other way: the selection leaves for a later row while the user looks at another one.
        app.setPrefs({sort_dir: "asc"})
        wait(50)
        stage.choose("drive.mkv")
        grid.show(app.currentIndex)
        if (data.away) grid.showTop()
        const before = view.contentY
        app.receive(Object.assign(stage.media()[3], {width: 100, height: 100, aspect: 1, metadata_state: "ready"}))
        compare(app.currentIndex, 0)
        wait(50)
        compare(grid.shownHeight(0), grid.tileHeight)
        if (!data.away) verify(view.contentY < before)
    }
    function test_metadata_does_not_scroll_back_to_the_selection() {
        stage.width = 800
        stage.height = 450
        stage.openMedia()
        app.sortBy("resolution")
        wait(50)
        stage.choose("phone.mp4")
        find("grid").showTop()
        const position = find("gridView").contentY
        app.receive(Object.assign(stage.media()[0], {width: 100, height: 100, aspect: 1}))
        compare(app.currentIndex, 4) // another row that is not in view
        wait(50)
        compare(find("gridView").contentY, position)
    }
    // Reads the same folder again after ocean.mp4 changed, so that it has to be checked again.
    function rescanOcean(gone = false) {
        app.refresh()
        for (const event of stage.fixture("scan_media")) {
            if (event.items) event.items = event.items.filter(each => !gone || each.display_name !== "ocean.mp4")
            for (const item of event.items ?? []) if (item.display_name === "ocean.mp4")
                Object.assign(item, {metadata_state: "pending", width: 0, height: 0, aspect: 0, orientation: "unknown",
                                     duration_ms: 0, mtime_ns: item.mtime_ns + 1})
            app.receive(Object.assign(event, {generation: app.generation}))
        }
    }
    function oceanReady(change) {
        app.receive(Object.assign({event: "media_ready", generation: app.generation, path: base + "ocean.mp4", width: 3840,
            height: 2160, aspect: 16 / 9, orientation: "landscape", corrupt: false, metadata_state: "ready", media_error: "",
            duration_ms: 12000, rotation: 0, mirrored: false, sample_aspect: "1:1"}, change))
    }
    function test_rescan_keeps_the_highlighted_video_while_it_is_checked() {
        stage.openMedia()
        app.orientation = "landscape"
        stage.choose("ocean.mp4")
        const names = stage.names(), tile = stage.tile("ocean.mp4")
        rescanOcean()
        compare(stage.names(), names)
        compare(stage.tile("ocean.mp4"), tile)
        compare(current(), "ocean.mp4")
        verify(!find("apply").enabled)
        keyClick(Qt.Key_Return)
        compare(stage.count("apply"), 0)
        verify(app.status.includes("still being checked"))
        rescanOcean() // once more before the answer
        compare(current(), "ocean.mp4")
        oceanReady()
        compare(stage.names(), names)
        compare(current(), "ocean.mp4")
        keyClick(Qt.Key_Return)
        compare(stage.count("apply"), 1)
        compare(stage.last("apply").path, base + "ocean.mp4")
    }
    function test_rescan_hides_the_video_once_it_does_not_match_data() {
        return [{tag: "portrait", change: {width: 1080, height: 1920, aspect: 9 / 16, orientation: "portrait"}},
                {tag: "corrupt", change: {width: 0, height: 0, aspect: 0, orientation: "unknown", corrupt: true, metadata_state: "corrupt"}},
                {tag: "unavailable", change: {width: 0, height: 0, aspect: 0, orientation: "unknown", metadata_state: "unavailable"}}]
    }
    function test_rescan_hides_the_video_once_it_does_not_match(data) {
        stage.openMedia()
        app.orientation = "landscape"
        stage.choose("ocean.mp4")
        rescanOcean()
        oceanReady(data.change)
        compare(stage.names(), ["forest.jpg", "poster.gif", "rain.gif"])
        compare(current(), "forest.jpg")
        rescanOcean()
        compare(stage.names(), ["forest.jpg", "poster.gif", "rain.gif"], "not held again")
    }
    function test_rescan_drops_a_checked_video_that_is_gone() {
        stage.openMedia()
        app.orientation = "landscape"
        stage.choose("ocean.mp4")
        rescanOcean()
        rescanOcean(true)
        compare(stage.names(), ["forest.jpg", "poster.gif", "rain.gif"])
        compare(current(), "forest.jpg")
    }
    function test_rescan_respects_a_new_selection() {
        stage.openMedia()
        app.orientation = "landscape"
        stage.choose("ocean.mp4")
        rescanOcean()
        keyClick(Qt.Key_Left)
        compare(current(), "forest.jpg")
        rescanOcean()
        compare(current(), "forest.jpg")
        oceanReady()
        compare(current(), "forest.jpg")
        keyClick(Qt.Key_Return)
        compare(stage.last("apply").path, base + "forest.jpg")
    }
    function test_rescan_respects_a_new_filter_data() {
        return [{tag: "orientation", change: () => { app.orientation = "portrait"; app.orientation = "landscape" }},
                {tag: "media", change: () => { app.media = "still"; app.media = "all" }},
                {tag: "query", change: () => { app.query = "o" }}]
    }
    function test_rescan_respects_a_new_filter(data) {
        stage.openMedia()
        app.orientation = "landscape"
        stage.choose("ocean.mp4")
        rescanOcean()
        data.change()
        verify(!stage.names().includes("ocean.mp4"))
        compare(current(), "forest.jpg")
        oceanReady()
        verify(stage.names().includes("ocean.mp4"))
        compare(current(), "forest.jpg", "the highlighted fallback stays")
    }
    function test_rescan_keeps_a_highlighted_fallback() {
        stage.openMedia()
        stage.choose("forest.jpg")
        app.media = "video"
        app.orientation = "landscape"
        compare(current(), "ocean.mp4")
        rescanOcean()
        compare(current(), "ocean.mp4")
        compare(app.chosenPath, base + "forest.jpg")
        oceanReady()
        compare(current(), "ocean.mp4")
    }
    function test_rescan_keeps_the_checked_video_in_view_when_sorted() {
        stage.width = 800
        stage.height = 450
        stage.openMedia()
        app.orientation = "landscape"
        app.setPrefs({columns: 1})
        app.sortBy("resolution")
        stage.choose("ocean.mp4")
        const grid = find("grid")
        wait(50)
        grid.show(app.currentIndex)
        const shown = grid.shownHeight(app.currentIndex)
        verify(shown > 0)
        rescanOcean()
        compare(app.currentIndex, 3)
        verify(grid.shownHeight(3) >= shown)
        app.sortBy("name")
        compare(current(), "ocean.mp4")
        verify(grid.shownHeight(app.currentIndex) >= shown)
        app.sortBy("resolution")
        oceanReady()
        compare(app.currentIndex, 1)
        verify(grid.shownHeight(1) >= shown)
    }
    function test_metadata_of_a_hidden_choice_does_not_take_the_selection() {
        stage.openMedia()
        stage.choose("huge.mov")
        app.orientation = "landscape"
        const highlighted = current()
        verify(highlighted !== "huge.mov")
        app.receive(stage.media()[1])
        verify(stage.names().includes("huge.mov"))
        compare(current(), highlighted)
        compare(find("inspectorName").text, highlighted)
        app.receive(stage.media()[0])
        compare(current(), highlighted)
    }
    function test_old_metadata_is_dropped() {
        stage.openMedia()
        const late = stage.media()
        app.refresh()
        for (const event of late) app.receive(event)
        compare(app.itemsByPath[base + "phone.mp4"].metadata_state, "pending")
        app.receive(Object.assign({}, late[0], {generation: app.generation, path: "/elsewhere.mp4"}))
        compare(app.itemCount, 9)
        app.hide()
        app.receive(Object.assign({}, late[0], {generation: app.generation}))
        compare(app.itemCount, 0)
    }
    function test_a_missing_preview_blocks_nothing() {
        stage.openMedia()
        stage.choose("ocean.mp4")
        app.receive({event: "thumb_ready", generation: app.generation, path: base + "ocean.mp4", thumb_url: "",
                     error: "Install ffmpeg to show video previews: ffmpeg was not found"})
        const ocean = stage.tile("ocean.mp4")
        verify(!ocean.broken)
        compare(findChild(ocean, "placeholder").text, "No preview")
        verify(details().includes("no preview: Install ffmpeg to show video previews"))
        app.randomMedia = "video"
        compare(app.candidates(), [base + "ocean.mp4"])
        verify(find("apply").enabled)
        keyClick(Qt.Key_Return)
        compare(stage.last("apply").path, base + "ocean.mp4")
    }
    function test_a_preview_can_come_before_the_metadata() {
        stage.openMedia()
        const url = Qt.resolvedUrl("red.png").toString()
        app.receive({event: "thumb_ready", generation: app.generation, path: base + "phone.mp4", thumb_url: url, error: null})
        app.receive(stage.media()[0])
        tryCompare(stage.tile("phone.mp4"), "imageStatus", Image.Ready)
        compare(stage.tile("phone.mp4").thumbUrl, url)
    }
    function test_tile_is_only_for_stills() {
        stage.openMedia()
        app.setPrefs({fit_mode: "tile"})
        stage.sent = []
        stage.choose("ocean.mp4")
        verify(!find("apply").enabled)
        verify(details().startsWith("Tile works only with stills, choose Cover or Contain"))
        keyClick(Qt.Key_Return)
        mouseDoubleClickSequence(stage.tile("ocean.mp4"), 40, 60)
        compare(stage.count("apply"), 0)
        compare(app.status, "Cannot apply ocean.mp4: Tile works only with stills, choose Cover or Contain")
        verify(!find("banner").visible)
        compare(app.fitMode, "tile")
        compare(stage.count("set_prefs"), 0)
        app.randomMedia = "all"
        compare(app.candidates(), [base + "forest.jpg"])
        stage.choose("forest.jpg")
        keyClick(Qt.Key_Return)
        compare(stage.last("apply").fit_mode, "tile")
    }
    function test_without_a_player_stills_work_as_before() {
        const motion = stage.fixture("state_hyprpaper_down").motion, reason = motion.error
        verify(!motion.available && reason)
        stage.openMedia({motion: motion})
        compare(app.error, "")
        verify(!find("banner").visible)
        verify(!find("stopAnimation").visible)
        verify(app.status.startsWith("9 wallpapers"))
        stage.choose("rain.gif")
        verify(details().startsWith(reason))
        verify(!find("apply").enabled)
        stage.choose("forest.jpg")
        verify(!details().includes(reason))
        verify(find("apply").enabled)
        keyClick(Qt.Key_R)
        compare(stage.last("random").candidates, [base + "forest.jpg"])
    }
    function test_an_unreadable_video_can_be_retried() {
        stage.openMedia()
        app.receive(stage.media()[2])
        stage.choose("cover art only.mp4")
        keyClick(Qt.Key_Return)
        compare(stage.count("apply"), 0)
        compare(find("bannerText").text, "Cannot apply cover art only.mp4: The file has no video stream")
        waitForRendering(app)
        mouseClick(find("bannerRetry"))
        compare(stage.last("apply").path, base + "cover art only.mp4")
    }
    function test_random_picks_stills_until_asked_otherwise() {
        stage.openMedia()
        for (const event of stage.media()) app.receive(event)
        keyClick(Qt.Key_R)
        compare(stage.last("random").candidates, [base + "forest.jpg"])
        stage.answer("apply_ok")
        waitForRendering(app)
        mouseClick(find("shuffle"))
        compare(stage.last("shuffle").candidates, [base + "forest.jpg"])
        stage.answer("apply_ok")
        // Browsing GIFs is not the wish to have one applied at random.
        app.media = "gif"
        find("grid").focusGrid()
        stage.sent = []
        keyClick(Qt.Key_R)
        compare(stage.count("random"), 0)
        verify(app.status.startsWith("No stills to choose from."))
    }
    function test_random_media_data() {
        // phone.mp4 is rotated, huge.mov and poster.gif are too large, drive.mkv not checked, and the others are unreadable.
        return [{tag: "gif", names: ["rain.gif"]}, {tag: "video", names: ["ocean.mp4"]},
                {tag: "all", names: ["forest.jpg", "ocean.mp4", "rain.gif"]}]
    }
    function test_random_media(data) {
        stage.openMedia()
        const paths = data.names.map(name => base + name)
        find("randomMedia").chosen(data.tag)
        compare(app.candidates(), paths, "while videos are pending")
        for (const event of stage.media()) app.receive(event)
        for (const cmd of ["random", "shuffle"]) {
            app.randomize(cmd)
            compare(stage.last(cmd).candidates, paths)
            stage.answer("apply_ok")
        }
        compare(stage.names(), mediaNames, "the gallery stays")
    }
    function test_random_says_why_nothing_fits() {
        stage.openMedia({motion: {available: false, error: "No player", video_error: ""}})
        app.media = app.randomMedia = "gif"
        find("search").text = "rain"
        app.randomize("random")
        compare(stage.count("random"), 0)
        compare(app.status, "No GIFs to choose from: No player")
    }
    function test_random_names_the_blocker_that_matters_data() {
        const none = {available: false, error: "No player", video_error: ""}
        const unchecked = {available: true, error: "", video_error: "Install ffprobe"}
        const ffprobe = "Install ffmpeg to check videos: ffprobe was not found"
        // The first GIF and the first video are unreadable.
        return [{tag: "no player", media: "gif", motion: none, reason: "No GIFs to choose from: No player"},
                {tag: "tile", media: "gif", fit: "tile", reason: "No GIFs to choose from: Tile works only with stills, choose Cover or Contain"},
                {tag: "no ffprobe", media: "video", motion: unchecked, reason: "No videos to choose from: Install ffprobe"},
                {tag: "pending", media: "video", hide: "ocean", reason: "No videos to choose from: The video is still being checked"},
                {tag: "not checked", media: "video", hide: "ocean", done: true, reason: "No videos to choose from: " + ffprobe},
                {tag: "only unreadable", media: "gif", hide: "rain", reason: "No GIFs to choose from: Cannot read the GIF: GIF header is damaged"}]
    }
    function test_random_names_the_blocker_that_matters(data) {
        stage.openMedia(data.motion ? {motion: data.motion} : {})
        if (data.fit) app.setPrefs({fit_mode: data.fit})
        if (data.hide) app.dropItems(item => item.display_name.startsWith(data.hide))
        app.receive(stage.media()[2])
        if (data.done) for (const event of stage.media()) app.receive(event)
        app.randomMedia = data.media
        app.randomize("random")
        compare(stage.count("random"), 0)
        compare(app.status, data.reason)
    }
    function test_stop_stays_while_an_animation_is_unknown_data() {
        const none = {available: false, error: "No player", video_error: ""}
        return [{tag: "everywhere", state: "state_animations_unknown"}, {tag: "on one monitor", state: "state_animation_unsettled"},
                {tag: "everywhere without a player", state: "state_animations_unknown", motion: none},
                {tag: "on one monitor without a player", state: "state_animation_unsettled", motion: none}]
    }
    function test_stop_stays_while_an_animation_is_unknown(data) {
        stage.openMedia(data.motion ? {motion: data.motion} : {}, data.state)
        const stop = find("stopAnimation")
        compare(find("bannerText").text, stage.fixture(data.state).error)
        verify(stop.visible)
        app.target = "DP-2"
        compare(stop.visible, data.state === "state_animations_unknown")
        app.target = "DP-1"
        waitForRendering(app)
        mouseClick(stop)
        compare(stage.last("stop_animation").target, "DP-1")
        stage.answer("stop_animation")
        verify(!stop.visible)
        verify(!find("banner").visible)
    }
    function test_an_older_helper_plays_nothing() {
        const state = stage.fixture("state_animated")
        for (const key of ["motion", "animations", "motion_timeout_ms"]) delete state[key]
        stage.openMedia()
        app.receive(state)
        compare(app.animations, {})
        compare(app.applyTimeout, 5500 + 3000)
        verify(!find("stopAnimation").visible)
        stage.choose("ocean.mp4")
        verify(details().startsWith("Playing GIFs and videos is not available"))
    }
    function test_stop_animation() {
        stage.openMedia({}, "state_animated")
        const stop = find("stopAnimation")
        verify(stop.visible)
        compare(stage.tile("ocean.mp4").monitors, "DP-1")
        app.target = "DP-2"
        verify(!stop.visible)
        app.target = "all"
        waitForRendering(app)
        mouseClick(stop)
        const wanted = stage.fixture("requests").find(each => each.cmd === "stop_animation")
        compare(stage.last("stop_animation"), Object.assign(wanted, {request_id: app.activeApplyRequestId}))
        compare(app.status, "Stopping the animation…")
        const result = stage.fixture("stop_animation")
        stage.answer("stop_animation")
        compare(app.status, result.summary)
        compare(app.tone, "success")
        verify(!stop.visible)
        compare(active(), result.active)
        compare(stage.tile("ocean.mp4").monitors, "")
        compare(app.undoDepth, 2)
        tryVerify(() => focused() === "grid")
    }
    function test_results_update_the_animations() {
        stage.openMedia()
        verify(!find("stopAnimation").visible)
        const partial = stage.fixture("shuffle_motion_partial")
        app.randomMedia = "all"
        app.randomize("shuffle")
        stage.answer("shuffle_motion_partial")
        compare(app.error, partial.summary)
        compare(app.animations, partial.animations)
        compare(stage.tile("rain.gif").monitors, "DP-1")
        verify(find("stopAnimation").visible)
        const older = stage.fixture("apply_ok")
        delete older.animations
        app.receive(older)
        compare(app.animations, partial.animations, "it says nothing about them")
        app.receive(stage.fixture("apply_ok"))
        compare(app.animations, {})
        verify(!find("stopAnimation").visible)
        app.receive(Object.assign(stage.fixture("apply_ok"), {animations: null}))
        verify(find("stopAnimation").visible, "it may still run")
    }
    function test_watchdog_waits_for_the_player() {
        stage.openMedia({motion_timeout_ms: 25000})
        compare(app.applyTimeout, 25000 + 3000)
        app.receive(Object.assign(stage.fixture("state_initial"), {motion_timeout_ms: 1000}))
        compare(app.applyTimeout, 5500 + 3000, "never less than for stills")
    }
    function test_stop_animation_on_a_portrait_screen() {
        stage.width = 400
        stage.openMedia({animations: {"DP-1": base + "rain.gif"}})
        const card = find("card")
        for (const name of ["media", "randomMedia", "stopAnimation", "undo", "apply"]) {
            const item = find(name), start = item.mapToItem(card, 0, 0).x
            verify(item.visible && start >= 0 && start + item.width <= card.width, name)
        }
        verify(find("inspectorName").width >= 60)
        verify(find("grid").height >= find("grid").tileHeight)
    }

    // Escape

    function test_escape_goes_step_by_step() {
        stage.open()
        const search = find("search"), sort = find("sort")
        search.text = "o"
        search.forceActiveFocus()
        app.openEditor()
        sort.forceActiveFocus()
        keyClick(Qt.Key_Down)
        tryVerify(() => sort.popup.opened)
        app.enterPeek()
        verify(!sort.popup.visible)
        keyClick(Qt.Key_Escape)
        verify(!app.peeking)
        verify(sort.activeFocus)
        keyClick(Qt.Key_Down)
        tryVerify(() => sort.popup.opened)
        keyClick(Qt.Key_Escape)
        tryVerify(() => !sort.popup.visible)
        verify(sort.activeFocus)
        verify(find("folderEditor").visible)
        keyClick(Qt.Key_Escape)
        verify(!find("folderEditor").visible)
        compare(focused(), "search") // which opened the editor
        compare(search.text, "o")
        keyClick(Qt.Key_Escape)
        compare(search.text, "")
        compare(stage.closings, 0)
        keyClick(Qt.Key_Escape)
        compare(stage.closings, 1)
    }

    // Peek

    function test_peek_takes_all_keys() {
        stage.open()
        app.choose(2)
        keyClick(Qt.Key_P)
        verify(app.peeking)
        compare(focused(), "peek")
        verify(!find("card").enabled)
        compare(find("card").opacity, 0)
        compare(find("scrim").opacity, 0)
        verify(find("peekPill").visible)
        for (const key of [Qt.Key_Slash, Qt.Key_Tab, Qt.Key_R, Qt.Key_F, Qt.Key_Return, Qt.Key_F5, Qt.Key_Right]) keyClick(key)
        for (const key of [Qt.Key_F, Qt.Key_L, Qt.Key_R, Qt.Key_Z, Qt.Key_P]) keyClick(key, Qt.ControlModifier)
        verify(app.peeking)
        compare(focused(), "peek")
        compare(stage.sent.filter(each => each.cmd !== "prioritize"), [])
        compare(current(), "forest.jpg")
    }
    function test_leaving_peek_data() {
        return [{tag: "Escape", key: Qt.Key_Escape}, {tag: "P", key: Qt.Key_P}, {tag: "Space", key: Qt.Key_Space},
                {tag: "click"}, {tag: "right click", button: Qt.RightButton}]
    }
    function test_leaving_peek(data) {
        stage.open()
        keyClick(Qt.Key_Space)
        verify(app.peeking)
        // Over the close button, which must not notice.
        if (data.key) keyClick(data.key)
        else mouseClick(find("close"), 5, 5, data.button ?? Qt.LeftButton)
        verify(!app.peeking)
        compare(focused(), "grid")
        verify(find("card").enabled)
        compare(stage.closings, 0)
    }
    function test_peek_restores_the_focus() {
        stage.open()
        const button = find("peek")
        button.forceActiveFocus()
        keyClick(Qt.Key_Space)
        verify(app.peeking)
        keyClick(Qt.Key_Space)
        verify(!app.peeking)
        verify(button.activeFocus)
        find("search").forceActiveFocus()
        app.enterPeek()
        mouseClick(stage, 3, 3) // on the scrim
        compare(focused(), "search")
        compare(stage.closings, 0)
    }

    // The scrim

    function test_scrim() {
        stage.open()
        const card = find("card")
        mouseClick(stage, 5, 5)
        compare(stage.closings, 1)
        mouseClick(stage, 5, 5, Qt.RightButton)
        mouseClick(card, 3, 60)
        mousePress(card, 3, 60)
        mouseMove(stage, 5, 5)
        mouseRelease(stage, 5, 5)
        compare(stage.closings, 1, "a drag out of the card")
        mousePress(stage, 5, 5)
        mouseMove(card, 100, 60)
        mouseRelease(card, 100, 60)
        compare(stage.closings, 1, "a drag into the card")
        mousePress(find("search"), 20, 10)
        mouseMove(stage, 5, 5)
        mouseRelease(stage, 5, 5)
        compare(stage.closings, 1, "a text selection that ends outside")
    }
    function test_click_beside_an_open_list_only_closes_it() {
        stage.open()
        const fit = find("fit")
        mouseClick(fit)
        tryVerify(() => fit.popup.opened)
        mouseClick(stage, 5, 5)
        tryVerify(() => !fit.popup.visible)
        compare(stage.closings, 0)
    }

    // Keys

    function test_slash_data() {
        return [{tag: "plain", key: "/", modifiers: Qt.NoModifier, works: true},
                {tag: "Swiss German", key: "/", modifiers: Qt.ShiftModifier, works: true},
                {tag: "number pad", key: "/", modifiers: Qt.KeypadModifier, works: true},
                {tag: "Ctrl", key: "/", modifiers: Qt.ControlModifier, works: false},
                {tag: "Alt", key: "/", modifiers: Qt.AltModifier, works: false},
                {tag: "Meta", key: "/", modifiers: Qt.MetaModifier, works: false}]
    }
    function test_slash(data) {
        stage.open()
        const search = find("search")
        search.text = "o"
        for (const name of ["grid", "peek", "sort"]) {
            if (name === "grid") find("grid").focusGrid()
            else find(name).forceActiveFocus()
            keyClick(data.key, data.modifiers)
            compare(search.activeFocus, data.works, name)
        }
        compare(search.text, "o")
        compare(search.selectedText, data.works ? "o" : "")
    }
    function test_slash_in_a_path() {
        stage.open()
        keyClick(Qt.Key_L, Qt.ControlModifier)
        compare(focused(), "folder")
        const editor = find("folderEditor")
        compare(editor.selectedText, "/home/user/Pictures/Wallpapers")
        keyClick("/")
        keyClick("m")
        keyClick("/", Qt.ShiftModifier)
        keyClick("/", Qt.KeypadModifier)
        compare(editor.text, "/m//")
        compare(focused(), "folder")
        find("search").forceActiveFocus()
        keyClick("/")
        compare(find("search").text, "/")
    }
    function test_control_keys_are_not_letters() {
        stage.open()
        const favorites = app.prefs.favorites.length
        app.choose(1)
        keyClick(Qt.Key_R, Qt.ControlModifier)
        compare(stage.commands().filter(each => each !== "prioritize"), ["refresh", "scan"])
        keyClick(Qt.Key_F, Qt.ControlModifier)
        compare(focused(), "search")
        compare(app.prefs.favorites.length, favorites)
        find("grid").focusGrid()
        keyClick(Qt.Key_L, Qt.ControlModifier)
        compare(focused(), "folder")
        compare(app.currentIndex, 1)
        compare(stage.count("random"), 0)
        compare(stage.count("toggle_favorite"), 0)
    }
    function test_letters_type_in_the_search() {
        stage.open()
        app.undoDepth = 1
        keyClick(Qt.Key_Slash)
        for (const key of ["p", "r", "f", "h", " "]) keyClick(key)
        compare(find("search").text, "prfh ")
        verify(!app.peeking)
        keyClick(Qt.Key_Z, Qt.ControlModifier)
        compare(stage.count("undo"), 0)
        compare(stage.count("random"), 0)
    }
    function test_grid_keys() {
        stage.open()
        const steps = [[Qt.Key_Right, 1], [Qt.Key_L, 2], [Qt.Key_H, 1], [Qt.Key_J, 5], [Qt.Key_Down, 5], [Qt.Key_K, 1],
                       [Qt.Key_K, 1], [Qt.Key_End, 5], [Qt.Key_Up, 1], [Qt.Key_Home, 0], [Qt.Key_Left, 0],
                       [Qt.Key_PageDown, 5], [Qt.Key_PageUp, 0]]
        for (const step of steps) {
            keyClick(step[0])
            compare(app.currentIndex, step[1])
        }
        keyClick(Qt.Key_Up)
        compare(focused(), "search")
        keyClick(Qt.Key_Down)
        compare(focused(), "grid")
        keyClick(Qt.Key_F)
        compare(stage.count("toggle_favorite"), 1)
    }
    function test_enter_in_the_search_only_moves_the_focus() {
        stage.open()
        const search = find("search")
        app.focusSearch()
        search.text = "zzz"
        keyClick(Qt.Key_Return)
        compare(focused(), "search")
        search.text = "city"
        keyClick(Qt.Key_Return)
        compare(focused(), "grid")
        compare(stage.count("apply"), 0)
    }
    function test_tab_reaches_every_control() {
        stage.open()
        app.choose(1)
        app.undoDepth = 1
        const reached = {}
        for (let step = 0; step < 60; step++) {
            keyClick(Qt.Key_Tab)
            verify(app.activeFocus)
            reached[app.focusItem.objectName] = true
        }
        for (const name of ["folder", "recent", "subfolders", "peek", "refresh", "close", "search", "target-all", "target-DP-2", "fit",
                            "favorites-true", "orientation-portrait", "sort", "sortDirection", "columns-5", "random", "randomMedia", "media", "shuffle",
                            "gridView", "undo", "apply"])
            verify(reached[name], name)
    }
    function test_lists_work_with_the_keyboard() {
        stage.open()
        const fit = find("fit")
        fit.forceActiveFocus()
        keyClick(Qt.Key_Return)
        tryVerify(() => fit.popup.opened)
        keyClick(Qt.Key_Down)
        keyClick(Qt.Key_Return)
        tryVerify(() => !fit.popup.visible)
        compare(app.fitMode, "contain")
        compare(stage.last("set_prefs").patch, {fit_mode: "contain"})
        compare(fit.displayText, "Fit: Contain")
        app.receive(stage.fixture("state_initial"))
        compare(fit.displayText, "Fit: Cover")
        compare(stage.closings, 0)
    }

    // Folders

    function test_invalid_folder_keeps_text_and_grid() {
        stage.open()
        app.openEditor()
        find("folderEditor").text = "/mnt/missing"
        keyClick(Qt.Key_Return)
        const request = stage.last("scan")
        compare(request.folder, "/mnt/missing")
        compare(app.visibleModel.count, 6)
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: app.generation}))
        compare(find("folderEditor").text, "/mnt/missing")
        verify(find("folderEditor").invalid)
        verify(find("folderError").text.includes("No such file"))
        compare(focused(), "folder")
        compare(app.visibleModel.count, 6)
        compare(app.folder, "/home/user/Pictures/Wallpapers")
        // The shown folder is read again, because the helper dropped its thumbnails.
        compare(stage.last("scan").folder, app.folder)
        verify(stage.last("scan").generation > request.generation)
        stage.scan()
        compare(app.visibleModel.count, 6)
        compare(app.editError.length > 0, true)
        compare(stage.count("set_prefs"), 0)
    }
    function test_valid_folder() {
        stage.open()
        app.openEditor()
        find("folderEditor").text = "~/other"
        keyClick(Qt.Key_Return)
        app.receive({event: "scan_start", generation: app.generation, folder: "/home/user/other", display_dir: "~/other", subfolders: true})
        compare(app.visibleModel.count, 0)
        verify(!find("folderEditor").visible)
        compare(focused(), "grid")
        compare(stage.last("set_prefs").patch, {folder: "/home/user/other"})
        compare(find("folder").text, "~/other")
    }
    function test_escape_cancels_a_folder_that_is_not_open_yet() {
        stage.open()
        app.openEditor()
        find("folderEditor").text = "/mnt/slow"
        keyClick(Qt.Key_Return)
        const cancelled = stage.last("scan")
        compare(cancelled.folder, "/mnt/slow")
        keyClick(Qt.Key_Escape)
        verify(!find("folderEditor").visible)
        const resumed = stage.last("scan")
        compare(resumed.folder, "/home/user/Pictures/Wallpapers")
        verify(resumed.generation > cancelled.generation)
        compare(app.generation, resumed.generation)
        app.receive({event: "scan_start", generation: cancelled.generation, folder: "/mnt/slow", display_dir: "/mnt/slow", subfolders: true})
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: cancelled.generation}))
        const unchanged = () => {
            compare(app.folder, "/home/user/Pictures/Wallpapers")
            compare(app.displayDir, "~/Pictures/Wallpapers")
            compare(app.visibleModel.count, 6)
            compare(stage.count("set_prefs"), 0)
            verify(!find("folderEditor").visible)
            compare(app.editError, "")
            compare(app.folderError, "")
        }
        unchanged()
        stage.scan()
        unchanged()
        verify(!app.scanning)
        compare(stage.closings, 0)
    }
    function test_escape_without_a_submitted_folder_scans_nothing() {
        stage.open()
        app.openEditor()
        keyClick(Qt.Key_Escape)
        compare(stage.count("scan"), 0)
    }
    function test_the_default_folder_stays_in_the_recent_folders() {
        stage.open()
        app.home = "/home/user"
        app.prefs = Object.assign({}, app.prefs, {folder: null, recent_folders: []})
        verify(!find("recent").visible)
        app.submitFolder("/home/user/other")
        app.receive({event: "scan_start", generation: app.generation, folder: "/home/user/other", display_dir: "~/other", subfolders: true})
        const requests = stage.sent.filter(each => each.cmd === "set_prefs")
        compare(requests.map(each => each.patch), [{folder: "/home/user/Pictures/Wallpapers"}, {folder: "/home/user/other"}])
        // As PrefsStore answers them: each folder goes to the front.
        const answer = (id, folders) => app.receive({event: "prefs_updated", id: id, warning: null,
            prefs: Object.assign({}, app.prefs, {folder: folders[0], recent_folders: folders})})
        answer(requests[0].id, ["/home/user/Pictures/Wallpapers"])
        compare(app.prefs.folder, "/home/user/other")
        answer(requests[1].id, ["/home/user/other", "/home/user/Pictures/Wallpapers"])
        const recent = find("recent")
        compare(recent.options.map(each => each.text), ["~/other", "~/Pictures/Wallpapers"])
        waitForRendering(app)
        mouseClick(recent)
        tryVerify(() => recent.popup.opened)
        tryVerify(() => recent.popup.contentItem.itemAtIndex(1))
        mouseClick(recent.popup.contentItem.itemAtIndex(1))
        compare(stage.last("scan").folder, "/home/user/Pictures/Wallpapers")
        stage.scan()
        compare(app.folder, "/home/user/Pictures/Wallpapers")
        // The folder that was left is already in front, so only the new one is stored.
        compare(stage.count("set_prefs"), 3)
    }
    function test_a_folder_that_failed_is_not_recent() {
        app.show()
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: app.generation}))
        app.submitFolder("/home/user/Pictures/Wallpapers")
        stage.scan()
        compare(stage.sent.filter(each => each.cmd === "set_prefs").map(each => each.patch),
            [{folder: "/home/user/Pictures/Wallpapers"}])
    }
    function test_recent_labels_shorten_only_the_home_folder() {
        stage.open()
        verify(app.home.startsWith("/"), app.home)
        app.home = "/home/user"
        app.prefs = Object.assign({}, app.prefs, {recent_folders: ["/home/user", "/home/user/a b", "/home/username/x", "/mnt/photos"]})
        compare(find("recent").options, [{value: "/home/user", text: "~"}, {value: "/home/user/a b", text: "~/a b"},
            {value: "/home/username/x", text: "/home/username/x"}, {value: "/mnt/photos", text: "/mnt/photos"}])
    }
    function test_refresh_shortcuts() {
        stage.open()
        compare(find("refresh").Accessible.name, "Refresh (Ctrl+R / F5)")
        keyClick(Qt.Key_F5)
        compare(stage.count("refresh"), 1)
        keyClick(Qt.Key_R, Qt.ControlModifier)
        compare(stage.count("refresh"), 2)
    }
    function test_recent_folder_that_is_gone() {
        stage.open()
        app.submitFolder("/mnt/photos")
        app.receive(Object.assign(stage.fixture("scan_error"), {generation: app.generation}))
        compare(find("folderEditor").text, "/mnt/photos")
        verify(find("folderError").visible)
    }

    // Size and outside view

    function test_narrow_screen() {
        stage.width = 853
        stage.height = 480
        stage.open()
        const card = find("card"), grid = find("grid")
        compare([card.width, card.height], [805, 416])
        compare(grid.columns, 4)
        verify(grid.tileWidth >= 180)
        verify(grid.height >= grid.tileHeight, "one whole row: " + grid.height + " of " + grid.tileHeight)
        verify(find("orientationList").visible)
        for (const name of ["favorites", "randomMedia"])
            compare(find(name).mapToItem(card, 0, 0).y, find("random").mapToItem(card, 0, 0).y, name)
        compare(find("media").mapToItem(card, 0, 0).y, find("search").mapToItem(card, 0, 0).y, "one line above them")
        compare(find("shuffle").mapToItem(card, 0, 0).y, find("random").mapToItem(card, 0, 0).y, "one line of filters")
        for (const name of ["search", "media", "fit", "randomMedia", "shuffle", "apply", "close", "strip"]) {
            const item = find(name), corner = item.mapToItem(card, item.width, item.height)
            verify(corner.x <= card.width && corner.y <= card.height, name)
        }
    }
    // The tile of the current wallpaper is in view with its badge and name, and every control is inside the card.
    function verifyWholeRow() {
        const grid = find("grid"), card = find("card")
        const tile = grid.tileAt(app.currentIndex)
        const top = () => tile.mapToItem(grid, 0, 0).y
        tryVerify(() => top() >= 0 && top() + tile.height <= grid.height, 1000, "a whole row in " + grid.height)
        const badge = findChild(tile, "mediaBadge"), name = findChild(tile, "tileName")
        verify(badge.visible)
        verify(badge.mapToItem(tile, 0, badge.height).y <= name.mapToItem(tile, 0, 0).y, "the badge is above the name")
        verify(name.height >= name.implicitHeight && name.mapToItem(tile, 0, name.height).y <= tile.height)
        for (const each of ["search", "media", "target", "fit", "favorites", "orientationList", "sort", "sortDirection",
                            "random", "randomMedia", "shuffle", "stopAnimation", "undo", "apply"]) {
            const item = find(each), corner = () => item.mapToItem(card, item.width, item.height)
            tryVerify(() => item.visible && corner().x <= card.width && corner().y <= card.height, 1000, each)
        }
        for (const each of ["media", "fit", "sort", "orientationList", "randomMedia"])
            verify(!find(each).contentItem.truncated, each + " is readable")
    }
    function test_low_screen_data() {
        return [{tag: "first open", from: [800, 450]}, {tag: "after a resize", from: [1280, 860]},
                {tag: "from a narrow one", from: [400, 860]}]
    }
    function test_low_screen(data) {
        stage.width = data.from[0]
        stage.height = data.from[1]
        stage.openMedia({animations: {"DP-1": base + "rain.gif"}})
        for (const name of ["cover art only.mp4", "ocean.mp4", "rain.gif"]) { // of the first, a middle and the last row
            stage.width = data.from[0]
            stage.height = data.from[1]
            waitForRendering(app)
            stage.choose(name)
            find("grid").show(app.currentIndex)
            stage.width = 800
            stage.height = 450
            verifyWholeRow()
            compare(current(), name)
        }
        const card = find("card"), y = name => find(name).mapToItem(card, 0, 0).y
        compare(y("shuffle"), y("favorites"), "one line of filters")
        compare(y("columnsAbove"), y("fit"))
        verify(find("columnsAbove").visible && !find("columns").visible)
        verify(find("grid").tileWidth >= 180)
        app.applyError = "The wallpaper was not changed"
        waitForRendering(app)
        verifyWholeRow()
    }
    function test_a_selection_during_a_layout_change_stays_in_view() {
        stage.width = 800
        stage.height = 450
        stage.openMedia()
        wait(50)
        const grid = find("grid"), view = find("gridView")
        grid.lowHeightChanged() // as a layout does, with the first wallpaper selected
        app.choose(7)
        grid.show(7)
        const position = view.contentY
        verify(position > 0)
        wait(50)
        compare(view.contentY, position)
    }
    function test_low_screen_with_long_monitor_names() {
        stage.width = 800
        stage.height = 450
        const monitors = stage.fixture("state_initial").monitors
        monitors[0].name = "eDP-1"
        monitors[1].name = "HDMI-A-1"
        stage.openMedia({monitors: monitors, animations: {"eDP-1": base + "rain.gif"}})
        verifyWholeRow()
        const card = find("card"), y = name => find(name).mapToItem(card, 0, 0).y
        compare(y("search"), y("fit"))
        compare(y("shuffle"), y("favorites"))
    }
    function test_columns_work_from_either_line() {
        stage.openMedia()
        verify(find("columns").visible && !find("columnsAbove").visible)
        stage.width = 800
        stage.height = 450
        waitForRendering(app)
        mouseClick(find("columnsAbove-3"))
        compare(stage.last("set_prefs").patch, {columns: 3})
        verify(find("columnsAbove-3").selected)
        stage.width = 1280
        tryVerify(() => find("columns").visible)
        verify(find("columns-3").selected)
        tryVerify(() => focused() === "grid", 1000, "not a hidden button")
    }
    function test_recent_folders_on_a_portrait_screen() {
        stage.width = 400
        stage.height = 860
        stage.open()
        const card = find("card"), recent = find("recent")
        compare(card.width, 352)
        for (const name of ["folder", "recent", "subfolders", "peek", "refresh", "close"]) {
            const item = find(name), start = item.mapToItem(card, 0, 0), end = item.mapToItem(card, item.width, item.height)
            verify(item.visible && item.width >= 28, name)
            verify(start.x >= 0 && end.x <= card.width, name + " is inside the card")
        }
        verify(recent.mapToItem(card, 0, 0).y >= find("folder").mapToItem(card, 0, find("folder").height).y)
        for (const name of ["recent", "subfolders"]) verify(!find(name).contentItem.truncated, name + " is readable")
        mouseClick(recent)
        tryVerify(() => recent.popup.opened)
        tryVerify(() => recent.popup.contentItem.itemAtIndex(1))
        const option = recent.popup.contentItem.itemAtIndex(1)
        const left = option.mapToItem(stage, 0, 0).x
        verify(left >= 0 && left + option.width <= stage.width)
        mouseClick(option)
        compare(stage.last("scan").folder, "/mnt/photos")
    }
    function test_snapshot() {
        stage.open()
        const state = JSON.parse(JSON.stringify(app.snapshot()))
        compare(Object.keys(state).sort(), ["applying", "currentIndex", "dark", "error", "fitMode", "focused", "folder", "generation",
            "peeking", "shown", "shownItems", "status", "target", "totalItems", "undoDepth"])
        compare(state.totalItems, 6)
        compare(state.focused, "grid")
    }
    function test_wheel_scrolls_at_triple_speed() {
        app.show()
        app.receive(stage.fixture("state_initial"))
        app.receive({event: "scan_start", generation: app.generation, folder: "/p", display_dir: "/p", subfolders: true})
        const items = []
        for (let i = 0; i < 40; i++)
            items.push({path: "/p/" + i + ".jpg", display_name: "w" + i + ".jpg", rel_path: "w" + i + ".jpg",
                width: 1920, height: 1080, size_bytes: 1000, mtime_ns: i, aspect: 1.7778, orientation: "landscape",
                corrupt: false, thumb_url: ""})
        app.receive({event: "scan_chunk", generation: app.generation, items: items})
        app.receive({event: "scan_done", generation: app.generation, total: items.length})
        const grid = find("grid"), view = find("gridView")
        view.forceLayout()
        verify(view.contentHeight > view.height + 500)
        const startY = view.contentY
        mouseWheel(view, view.width / 2, view.height / 2, 0, -120)
        wait(50)
        compare(view.contentY - startY, 216)
        mouseWheel(view, view.width / 2, view.height / 2, 0, 120)
        wait(50)
        compare(view.contentY, startY)
        // Wheel events during Peek stay swallowed and do not scroll the grid.
        app.enterPeek()
        mouseWheel(view, view.width / 2, view.height / 2, 0, -120)
        wait(50)
        compare(view.contentY, startY)
    }
    function test_trace() {
        stage.open()
        compare(stage.traces, [])
        app.hide()
        app.tracing = true
        app.show()
        stage.scan()
        tryVerify(() => stage.traces.includes("rowsPainted"))
        compare(stage.traces.slice(0, 3), ["shown", "rows", "scanned"])
        verify(stage.traces.includes("painted"))
    }

    Component { id: spies; SignalSpy {} }
}
