pragma ComponentBehavior: Bound
import QtCore
import QtQuick
import QtQuick.Layouts
import "grid.js" as Grid
import "size.js" as Size

// The whole picker without its window and helper process. docs/protocol.md defines the messages.
//
// What shell.qml has to do:
//   - Let App fill a transparent window that covers the screen, and give that window the keyboard.
//   - Set `reducedMotion` and `tracing`. Set `screenWidth` and `screenHeight` only if they differ from App's size.
//   - Write every object of send(message) to the helper as one JSON line, and pass every parsed line of the helper
//     to receive(message).
//   - Keep `generation` for as long as the helper runs, also when App is created again: the helper refuses a scan
//     whose generation is not greater than the previous one. Set it before show() and store it when it changes.
//   - Call show() once the window appears and hide() before it goes away. App never shows or hides a window;
//     on closeRequested(), do both.
//   - Call helperStopped(givenUp) when the helper exits or cannot be started, and helperStarted() when a new one accepts
//     messages. Create App with `helperRunning: false` if it can be shown before that.
//   - On helperRestartRequested(), start a new helper even if automatic restarts were given up.
//   - Moving the window to another screen needs no call; the search, filters and selection stay.
FocusScope {
    id: app
    readonly property Theme theme: Theme { reducedMotion: app.reducedMotion }

    property bool reducedMotion: false
    property bool tracing: false
    property real screenWidth: width
    property real screenHeight: height
    readonly property var cardSize: Size.clampOverlay(screenWidth, screenHeight)
    readonly property bool compact: cardSize.width < 880

    property string home: decodeURIComponent(String(StandardPaths.writableLocation(StandardPaths.HomeLocation)).replace("file://", ""))

    property bool shown: false
    property bool helperRunning: true
    property int generation: 0 // of the newest scan

    // From the helper
    property var monitors: []
    property var activeWallpapers: null // monitor name -> path as hyprpaper reports it; null if unknown
    property int undoDepth: 0
    property var prefs: ({folder: null, recent_folders: [], subfolders: false, sort: "name", sort_dir: "asc",
                          fit_mode: "cover", columns: 4, favorites: []})
    property var motion: ({available: false, error: "", video_error: ""}) // whether GIFs and videos can be played, or why not
    property var animations: ({}) // monitor name -> path of the running GIF or video; null if unknown
    property int motionTimeout: 0 // ms, 0 if the helper has none
    property int prefsRequest: 0 // id of the newest change of a preference
    readonly property string fitMode: prefs.fit_mode
    readonly property var favorites: Grid.keyed(prefs.favorites.map(path => [path, true]))
    readonly property var badges: Grid.badges(activeWallpapers)

    // The folder and its wallpapers
    property string folder: "" // whose wallpapers are shown
    property string displayDir: ""
    property bool folderSubfolders: false // whether `items` include subfolders
    property var scan: ({chosen: false, folder: "", confirmed: false}) // the newest request
    property bool scanning: false
    property bool scanned: false // completely, so that an empty list means an empty folder
    property bool slow: false // the scan is taking long enough to mention
    property string folderError: "" // of the shown folder
    property string editError: "" // of a folder that was asked for and could not be opened
    property var items: [] // every wallpaper of the folder: items of the protocol with thumbUrl, thumbRev and thumbError
    property var itemsByPath: ({})
    property var seen: null // paths found so far while the same folder is read again
    property var lostThumbs: ({}) // paths whose delivered thumbnail could not be loaded, until they are asked for again
    property var retriedThumbs: ({}) // paths that were asked for again in this generation
    property int itemCount: 0

    // The part of it that is shown
    property string query: ""
    property bool favoritesOnly: false
    property string orientation: "any"
    property string media: "all"
    property string randomMedia: "still" // what Random and Shuffle pick from; animations only after the user chose them
    property var rows: [] // the items behind `visibleModel`, in the same order
    property var rowIndex: null // path -> row, made when needed
    readonly property alias visibleModel: listModel
    property int currentIndex: -1
    property var current: null
    property string chosenPath: "" // of the row that the user or a random pick chose; it survives a filter that hides it
    // {path, filter} of the highlighted video that a new scan of the same folder has to check again. Its orientation is
    // unknown meanwhile, so it stays shown until that is known or the user changes a filter.
    property var held: null
    property string target: "all"
    readonly property var reference: Grid.referenceMonitor(monitors, target)

    // Changes of the wallpaper
    property bool applying: false
    property string activeApplyRequestId: ""
    property int applyRequests: 0
    property var lastApply: null // {cmd, fields} for Retry
    // The helper's limit and 3 s. Any change can start or stop an animation, for example Undo.
    readonly property int applyTimeout: Math.max(5000, 1500 * monitors.length + 2500, motionTimeout) + 3000

    property bool peeking: false
    property Item priorFocusItem: null // before Peek
    property Item editorOpener: null // the focus before the folder editor

    // Messages
    property var notice: null // {text, tone} of the last action
    property string warning: "" // about the preferences
    property string helperError: ""
    property string applyError: ""
    property string stateError: ""
    readonly property string error: helperError || applyError || stateError
    readonly property string view: folderError && !items.length ? "folderError"
        : itemCount === 0 ? (scanning ? (slow ? "scanning" : "") : scanned ? "empty" : "")
        : listModel.count === 0 ? "noMatches" : "grid"
    readonly property string status: applying ? (lastApply?.cmd === "stop_animation" ? "Stopping the animation…" : "Applying…")
        : notice ? notice.text
        : warning ? warning
        : scanning && slow ? "Scanning… " + itemCount + " found"
        : !helperRunning ? "Not connected"
        : (listModel.count === itemCount ? countText(itemCount) : listModel.count + " of " + countText(itemCount))
            + " · Enter apply · Space/P peek · / search · Esc close"
    readonly property string tone: applying ? "info" : notice?.tone ?? (warning ? "warning" : "info")

    readonly property Item focusItem: Window.activeFocusItem
    readonly property bool typing: search.activeFocus || folderBar.typing
    readonly property var dropdowns: [mediaList, orientationList, sortList, randomList, fitList, targetList, folderBar.recentList]
    readonly property int patience: 120 // ms

    signal send(var message)
    signal closeRequested()
    signal helperRestartRequested()
    signal traced(string point, var state) // only while `tracing`

    // Opening and closing

    function show() {
        shown = true
        resetSession()
        search.clear()
        openSession()
        grid.focusGrid()
        trace("shown")
        traceFrame("painted")
    }

    function hide() {
        if (!shown) return
        shown = false
        prioritizer.stop()
        generation += 1 // whatever is still in the pipe belongs to an older one
        if (helperRunning) send({cmd: "close"})
        resetSession()
        trace("hidden")
    }

    // An apply that is under way and Undo survive, because the helper goes on with them.
    function resetSession() {
        peeking = false
        folderBar.editing = false
        for (const each of dropdowns) each.popup.close()
        clearItems()
        endScan()
        scanned = false
        folder = displayDir = folderError = editError = applyError = query = ""
        favoritesOnly = false
        orientation = "any"
        media = "all"
        randomMedia = "still"
        notice = null
        unpainted = []
    }

    function openSession() {
        if (!helperRunning) return
        send({cmd: "open"})
        // Without a folder the helper takes the saved one, so the scan need not wait for the answer to `open`.
        startScan({folder: folder})
    }

    function helperStopped(givenUp = false) {
        helperRunning = false
        applying = false
        activeApplyRequestId = ""
        applyTimer.stop()
        undoDepth = 0
        endScan()
        helperError = givenUp ? "The wallpaper helper keeps stopping." : "The wallpaper helper stopped. Restarting…"
    }

    function helperStarted() {
        helperRunning = true
        helperError = ""
        if (shown) openSession()
    }

    function refresh() {
        if (!helperRunning) { helperRestartRequested(); return }
        notice = null
        send({cmd: "refresh"})
        startScan({folder: folder})
    }

    // Messages of the helper

    function receive(message) {
        switch (message.event) {
        case "state": receiveState(message); break
        case "scan_start": if (isCurrent(message)) scanStarted(message); break
        case "scan_chunk": if (isCurrent(message)) ingest(message.items); break
        case "scan_done": if (isCurrent(message)) scanDone(message); break
        case "scan_error": if (isCurrent(message)) scanFailed(message.error, message.folder); break
        case "media_ready": if (isCurrent(message)) mediaReady(message); break
        case "thumb_ready": if (isCurrent(message)) thumbReady(message); break
        case "apply_result": applyDone(message); break
        case "prefs_updated":
            warning = message.warning ?? ""
            if (warning) notice = null // an earlier success must not hide that nothing is saved
            // An answer to an earlier change would undo a later one for a moment.
            if (!(message.id < prefsRequest)) prefs = message.prefs
            break
        case "theme": theme.adopt(message.scheme, message.source); break
        case "error": receiveError(message); break
        }
    }

    function isCurrent(message) { return shown && message.generation === generation }

    function receiveState(message) {
        // The same list again would rebuild the target buttons and take the keyboard from them.
        if (JSON.stringify(message.monitors) !== JSON.stringify(monitors)) monitors = message.monitors
        if (target !== "all" && !monitors.some(each => each.name === target)) target = "all"
        activeWallpapers = message.active
        motion = message.motion ?? {available: false, error: "", video_error: ""}
        animations = message.animations === undefined ? {} : message.animations
        motionTimeout = message.motion_timeout_ms ?? 0
        prefs = message.prefs
        undoDepth = message.undo_depth
        warning = message.warning ?? ""
        stateError = message.error ?? ""
        theme.adopt(message.theme?.scheme, message.theme?.source)
    }

    function receiveError(message) {
        if (applying && message.request_id === activeApplyRequestId) {
            endApply()
            applyError = message.message
        } else if (message.cmd === "scan") {
            if (message.generation === generation) scanFailed(message.message, scan.folder)
        } else notice = {text: message.message, tone: "error"}
        // The change was shown before it was confirmed.
        if (helperRunning && (message.cmd === "set_prefs" || message.cmd === "toggle_favorite")) send({cmd: "refresh"})
    }

    // Scanning

    // `chosen`: the user asked for this folder, which replaces the shown one only once it could be opened.
    function startScan(request) {
        if (!helperRunning) return
        generation += 1
        lostThumbs = ({})
        retriedThumbs = ({})
        scan = {folder: request.folder ?? "", chosen: request.chosen ?? false, confirmed: false}
        scanning = true
        patienceTimer.restart()
        const message = {cmd: "scan", generation: generation, include_motion: true}
        if (scan.folder) {
            message.folder = scan.folder
            message.subfolders = prefs.subfolders
        }
        send(message)
    }

    function endScan() {
        scanning = false
        slow = false
        seen = null
        patienceTimer.stop()
    }

    function scanStarted(message) {
        // Reading the same folder again only changes what differs, so the scroll position and the thumbnails stay.
        const again = message.folder === folder && message.subfolders === folderSubfolders && items.length > 0
        seen = again ? ({}) : null
        if (!again) clearItems()
        const chosen = scan.chosen
        const previous = folderError ? "" : folder
        scan = {folder: message.folder, chosen: false, confirmed: true}
        folder = message.folder
        displayDir = message.display_dir
        folderSubfolders = message.subfolders
        folderError = ""
        scanned = false
        if (!chosen) return
        editError = ""
        // The default folder was never stored, so without this the recent folders would offer no way back to it.
        // Two changes instead of a list, because the stored list may not have arrived yet.
        if (previous && previous !== folder && prefs.recent_folders[0] !== previous) setPrefs({folder: previous})
        setPrefs({folder: folder})
        if (folderBar.editing) {
            folderBar.editing = false
            grid.focusGrid()
        }
    }

    function scanDone(message) {
        if (seen) dropItems(item => !seen[item.path])
        endScan()
        scanned = true
        if (message.unreadable_dirs > 0)
            notice = {text: message.unreadable_dirs + (message.unreadable_dirs === 1 ? " subfolder" : " subfolders") + " could not be read", tone: "warning"}
        trace("scanned")
    }

    function scanFailed(text, failedFolder) {
        const chosen = scan.chosen
        endScan()
        if (!chosen) {
            clearItems()
            if (failedFolder) folder = failedFolder
            displayDir = displayDir || folder
            folderError = text
            return
        }
        if (!folderBar.editing) openEditor(scan.folder)
        editError = text
        // The helper dropped the scan and the thumbnails of the folder that is still shown.
        if (folder && !folderError) startScan({folder: folder})
    }

    // Items and rows

    function clearItems() {
        items = []
        itemsByPath = ({})
        itemCount = 0
        rows = []
        rowIndex = null
        listModel.clear()
        held = null
        chosenPath = ""
        select(-1)
    }

    function ingest(incoming) {
        const first = itemCount === 0
        const stayAtTop = grid.atTop && !chosenPath
        const shownBefore = seen ? grid.shownHeight(currentIndex) : 0
        const fresh = []
        const changed = []
        for (const each of incoming) {
            const known = itemsByPath[each.path]
            if (seen) seen[each.path] = true
            if (known && Object.keys(each).every(key => known[key] === each[key])) continue
            // The old thumbnail stays until the new one arrives.
            const kept = known && !each.corrupt ? known : {thumbUrl: each.thumb_url, thumbRev: 0, thumbError: ""}
            const item = Object.assign({}, each, {thumbUrl: kept.thumbUrl, thumbRev: kept.thumbRev, thumbError: kept.thumbError})
            itemsByPath[item.path] = item
            if (seen && item.metadata_state === "pending" && item.path === current?.path)
                held = {path: item.path, filter: JSON.stringify(filter())}
            else releaseChecked(item)
            if (known) changed.push(item)
            else fresh.push(item)
        }
        // New objects instead of changed ones, so that bindings to `current` notice.
        if (changed.length) items = items.map(item => itemsByPath[item.path])
        for (const item of fresh) items.push(item)
        itemCount = items.length
        const added = Grid.filterItems(fresh.concat(changed.filter(item => !updateRow(item))), filter(), favorites)
        insertRows(added)
        if (changed.length || added.length) {
            reselect()
            if (stayAtTop) grid.showTop()
            // Without a known size it can be sorted out of view.
            if (isHeldCurrent() && grid.shownHeight(currentIndex) < shownBefore) grid.show(currentIndex)
        }
        prioritizeSoon()
        if (first && fresh.length) {
            trace("rows")
            traceFrame("rowsPainted")
        }
    }

    function dropItems(unwanted) {
        const kept = items.filter(item => !unwanted(item))
        if (kept.length === items.length) return
        items = kept
        itemsByPath = Grid.keyed(kept.map(item => [item.path, item]))
        itemCount = kept.length
        if (held && !itemsByPath[held.path]) held = null
        showRows(rows.filter(item => !unwanted(item)))
    }

    function filter() { return {query: query, favoritesOnly: favoritesOnly, orientation: orientation, media: media} }
    function rowFilter() { return Object.assign(filter(), {heldPath: held?.path ?? ""}) }
    function comparator() { return Grid.comparator(prefs.sort, prefs.sort_dir, Grid.monitorAspect(reference)) }

    function toRow(item) {
        return {path: item.path, displayName: item.display_name, pixelWidth: item.width, pixelHeight: item.height,
                mediaKind: item.media_kind || "still", metadataState: item.metadata_state || "ready",
                corrupt: item.corrupt, thumbUrl: item.thumbUrl, thumbRev: item.thumbRev, thumbError: item.thumbError}
    }

    // Puts the new version of an item where it belongs now and keeps its tile. Returns false if it has no row.
    function updateRow(item) {
        const from = rowOf(item.path)
        if (from < 0) return false
        rows.splice(from, 1)
        rowIndex = null
        if (!Grid.matches(item, rowFilter(), favorites)) {
            listModel.remove(from)
            return true
        }
        const to = Grid.insertionIndex(rows, item, comparator())
        rows.splice(to, 0, item)
        if (to !== from) listModel.move(from, to, 1)
        listModel.set(to, toRow(item))
        return true
    }

    function insertRows(added) {
        if (!added.length) return
        const compare = comparator()
        added.sort(compare)
        if (!rows.length || compare(rows[rows.length - 1], added[0]) <= 0) {
            rows = rows.concat(added)
            listModel.append(added.map(toRow))
        } else {
            for (const item of added) {
                const index = Grid.insertionIndex(rows, item, compare)
                rows.splice(index, 0, item)
                listModel.insert(index, toRow(item))
            }
        }
        rowIndex = null
    }

    // Shows exactly these items. Keeps the rows, and with them the scroll position, if some only disappear.
    function showRows(next) {
        const kept = Grid.keyed(next.map(item => [item.path, true]))
        const remaining = rows.filter(item => kept[item.path])
        if (remaining.length === next.length && next.every((item, index) => item === remaining[index])) {
            for (let index = rows.length - 1; index >= 0; index--) if (!kept[rows[index].path]) listModel.remove(index)
        } else {
            listModel.clear()
            listModel.append(next.map(toRow))
        }
        rows = next
        rowIndex = null
        reselect()
        prioritizeSoon()
    }

    function arrange() {
        if (held && held.filter !== JSON.stringify(filter())) held = null
        showRows(Grid.filterItems(items, rowFilter(), favorites).sort(comparator()))
        grid.show(currentIndex)
    }

    // Everything the rows and their order depend on, in one value so that one change arranges them once.
    readonly property string arrangement: JSON.stringify([query, orientation, media, prefs.sort, prefs.sort_dir,
        favoritesOnly ? prefs.favorites : null, prefs.sort === "aspect" ? Grid.monitorAspect(reference) : 0])
    onArrangementChanged: arrange()

    function rowOf(path) {
        if (!rowIndex) rowIndex = Grid.keyed(rows.map((item, index) => [item.path, index]))
        return rowIndex[path] ?? -1
    }

    function select(index) {
        currentIndex = index
        current = rows[index] ?? null
    }

    // The same wallpaper stays current wherever it went. Until the user chose one, it is the first.
    // One that is held keeps the selection even if it was only highlighted in place of a hidden choice.
    function reselect(path = isHeldCurrent() ? held.path : chosenPath) {
        const index = path ? rowOf(path) : 0
        select(rows.length ? Math.max(0, index) : -1)
    }

    function isHeldCurrent() { return held !== null && held.path === current?.path }

    function releaseChecked(item) { if (held?.path === item.path && item.metadata_state !== "pending") held = null }

    function choose(index) {
        select(index)
        chosenPath = current?.path ?? ""
    }

    // A new object instead of a changed one, so that bindings to `current` notice.
    function replaceItem(item, fields) {
        const next = Object.assign({}, item, fields)
        items[items.indexOf(item)] = next
        itemsByPath[item.path] = next
        return next
    }

    function mediaReady(message) {
        const known = itemsByPath[message.path]
        if (!known) return
        const stayAtTop = grid.atTop && !chosenPath
        const shownBefore = grid.shownHeight(currentIndex)
        const fields = Grid.keyed(Grid.MEDIA_FIELDS.filter(key => message[key] !== undefined).map(key => [key, message[key]]))
        const item = replaceItem(known, message.corrupt ? Object.assign(fields, {thumbUrl: "", thumbError: ""}) : fields)
        releaseChecked(item)
        // It can only now match the orientation.
        if (!updateRow(item)) insertRows(Grid.filterItems([item], filter(), favorites))
        // This comes at any time, so unlike a scan it must not put another wallpaper under the user's Enter key.
        reselect(current?.path)
        if (stayAtTop) grid.showTop()
        // Follows the selection only if it left the view by this, not if the user had scrolled away from it.
        if (grid.shownHeight(currentIndex) < shownBefore) grid.show(currentIndex)
        prioritizeSoon()
    }

    function thumbReady(message) {
        let item = itemsByPath[message.path]
        if (!item) return
        const failed = message.error ?? ""
        // The inspector says why a GIF or video has no preview.
        if (Grid.isMotion(item) && failed !== item.thumbError) {
            const row = rowOf(item.path)
            item = replaceItem(item, {})
            if (row >= 0) rows[row] = item
        }
        const again = message.thumb_url !== "" && item.thumbUrl === message.thumb_url
        delete lostThumbs[message.path]
        item.thumbUrl = message.thumb_url
        item.thumbError = failed
        if (again) item.thumbRev += 1
        const row = rowOf(message.path)
        if (row < 0) return
        if (row === currentIndex) current = item
        listModel.setProperty(row, "thumbUrl", item.thumbUrl)
        listModel.setProperty(row, "thumbError", item.thumbError)
        listModel.setProperty(row, "thumbRev", item.thumbRev)
    }

    // The helper renders an evicted thumbnail again when asked. Only once per generation, because one that stays
    // unreadable would otherwise go back and forth forever.
    function thumbLost(path) {
        if (retriedThumbs[path]) return
        lostThumbs[path] = true
        prioritizeSoon()
    }

    function prioritizeSoon() { if (shown && !prioritizer.running) prioritizer.start() }

    function prioritize() {
        // Before scan_start the rows still belong to an earlier generation.
        if (!shown || !helperRunning || !scan.confirmed) return
        const range = grid.visibleRange()
        // While the same folder is read again, the helper does not know the rows that it has not reported yet.
        // Paths already retried once after an eviction/load error stay excluded for the rest of this generation.
        const known = item => item && !item.corrupt && (!seen || seen[item.path])
        const paths = rows.slice(range.first, range.last + 1)
            .filter(item => known(item) && !retriedThumbs[item.path])
            .map(item => item.path)
        // A request replaces the one before it, so the lost thumbnails go along with the visible ones.
        for (const path of Object.keys(lostThumbs)) {
            if (!known(itemsByPath[path])) continue // sent when its chunk arrives
            if (!paths.includes(path)) paths.push(path)
            delete lostThumbs[path]
            retriedThumbs[path] = true
        }
        if (paths.length) send({cmd: "prioritize", generation: generation, paths: paths})
    }

    // Preferences are shown at once and confirmed by prefs_updated.

    function setPrefs(patch) {
        prefs = Object.assign({}, prefs, patch)
        if (!helperRunning) return
        prefsRequest += 1
        send({cmd: "set_prefs", id: prefsRequest, patch: patch})
    }

    function toggleFavorite(index) {
        const path = rows[index]?.path
        if (!path) return
        const others = prefs.favorites.filter(each => each !== path)
        const added = others.length === prefs.favorites.length
        prefs = Object.assign({}, prefs, {favorites: added ? others.concat([path]) : others})
        if (!helperRunning) return
        prefsRequest += 1
        send({cmd: "toggle_favorite", id: prefsRequest, path: path})
    }

    // Each sort starts in the direction one expects: names from A, the newest, largest and best match first.
    function sortBy(sort) { setPrefs({sort: sort, sort_dir: sort === "mtime" || sort === "resolution" ? "desc" : "asc"}) }

    function toggleSubfolders() {
        setPrefs({subfolders: !prefs.subfolders})
        startScan({folder: folder})
    }

    function clearFilters() {
        search.clear()
        favoritesOnly = false
        orientation = "any"
        media = "all"
        grid.focusGrid()
    }

    // Changing the wallpaper

    function change(cmd, fields) {
        if (applying || !shown) return
        if (!helperRunning) { helperRestartRequested(); return }
        applying = true
        applyRequests += 1
        // The generation keeps it unique when App is created again while the helper runs on.
        activeApplyRequestId = cmd + "-" + generation + "-" + applyRequests
        lastApply = {cmd: cmd, fields: fields}
        applyError = ""
        notice = null
        applyTimer.interval = applyTimeout
        applyTimer.restart()
        send(Object.assign({cmd: cmd, request_id: activeApplyRequestId}, fields))
    }

    function applyRow(index) {
        const item = rows[index]
        if (!item || applying) return
        const problem = Grid.motionProblem(item, motion, fitMode)
        // Asking again helps only with a file that may have been replaced, and only if its kind can be played at all.
        if (problem && (!item.corrupt || Grid.playbackProblem(item.media_kind, motion, fitMode))) {
            notice = {text: "Cannot apply " + item.display_name + ": " + problem, tone: "warning"}
            return
        }
        const fields = {target: target, path: item.path, fit_mode: fitMode}
        if (!item.corrupt) { change("apply", fields); return }
        // Retry does ask the helper, because the file may have been replaced since the scan.
        lastApply = {cmd: "apply", fields: fields}
        notice = null
        applyError = "Cannot apply " + item.display_name + ": " + (problem || "image header is unreadable")
    }

    function candidates() {
        return rows.filter(item => Grid.isOfMedia(item, randomMedia) && (Grid.isMotion(item)
            ? !Grid.motionProblem(item, motion, fitMode) : !item.corrupt && !item.thumbError)).map(item => item.path)
    }

    function noCandidates() {
        const text = "No " + ({still: "stills", gif: "GIFs", video: "videos"}[randomMedia] ?? "wallpapers") + " to choose from"
        const matching = rows.filter(item => Grid.isMotion(item) && Grid.isOfMedia(item, randomMedia))
        // The reason that can be dealt with, rather than a file that is unusable anyway.
        const closest = matching.find(item => !Grid.fileProblem(item))
            ?? matching.find(item => item.metadata_state === "unavailable") ?? matching[0]
        if (closest) return text + ": " + Grid.motionProblem(closest, motion, fitMode)
        return randomMedia === "still" && rows.some(Grid.isMotion) ? text + ". The list beside Random adds GIFs and videos" : text
    }

    function randomize(cmd) {
        const paths = candidates()
        if (!paths.length) { notice = {text: noCandidates(), tone: "warning"}; return }
        change(cmd, cmd === "shuffle" ? {candidates: paths, fit_mode: fitMode}
            : {target: target, candidates: paths, fit_mode: fitMode})
    }

    function stopAnimation() { change("stop_animation", {target: target}) }

    function undo() { if (undoDepth > 0) change("undo", {}) }

    function endApply() {
        applying = false
        activeApplyRequestId = ""
        applyTimer.stop()
    }

    function applyDone(message) {
        // What hyprpaper shows is true whoever asked for it and whether it worked.
        activeWallpapers = message.active
        if (message.animations !== undefined) animations = message.animations
        undoDepth = message.undo_depth
        if (!applying || message.request_id !== activeApplyRequestId) return
        endApply()
        if (!message.ok) {
            applyError = message.summary || message.error || "The wallpaper was not changed"
            return
        }
        stateError = ""
        notice = {text: message.summary, tone: message.per_monitor.every(each => each.ok) ? "success" : "warning"}
        // The file was replaced since the scan, so its tile is outdated.
        if (shown && !scanning && itemsByPath[message.chosen_path]?.corrupt) startScan({folder: folder})
        const row = message.action === "random" || message.action === "shuffle" ? rowOf(message.chosen_path) : -1
        if (row < 0) return
        choose(row)
        grid.show(row)
    }

    function retry() {
        if (helperError) helperRestartRequested()
        else if (applyError) change(lastApply.cmd, lastApply.fields)
        else refresh()
    }

    // The keyboard

    function focusSearch() { search.focusAll() }

    function openEditor(path) {
        if (folderBar.editing) { folderBar.focusEditor(); return }
        editorOpener = focusItem
        editError = ""
        folderBar.text = path || folder
        folderBar.editing = true
        folderBar.focusEditor()
    }

    function closeEditor() {
        folderBar.editing = false
        editError = ""
        // Cancels a folder that has not been opened yet. The helper already dropped the scan and the thumbnails of the
        // shown folder for it, so that one is read again under a newer generation.
        if (scanning && scan.chosen) startScan({folder: folder})
        restoreFocus(editorOpener)
    }

    function submitFolder(path) {
        if (scanning && scan.chosen) return // a held Enter key
        if (!path.trim()) { editError = "Enter a folder path"; return }
        startScan({folder: path, chosen: true})
    }

    function restoreFocus(item) {
        if (item && item !== app && item.visible && item.enabled) item.forceActiveFocus(Qt.OtherFocusReason)
        else grid.focusGrid()
    }

    // A button that is disabled or removed while it has the keyboard leaves it to App itself, where Tab and the grid
    // keys do nothing.
    onFocusItemChanged: if (focusItem === app) Qt.callLater(rescueFocus)
    function rescueFocus() { if (shown && !peeking && focusItem === app) grid.focusGrid() }

    function enterPeek() {
        if (peeking || !shown) return
        for (const each of dropdowns) each.popup.close()
        priorFocusItem = focusItem
        peeking = true
        peekCatcher.forceActiveFocus()
    }

    function exitPeek() {
        if (!peeking) return
        peeking = false // first, because a disabled card cannot take the keyboard
        restoreFocus(priorFocusItem)
        priorFocusItem = null
    }

    function stepBack() {
        const open = dropdowns.find(each => each.popup.visible)
        if (peeking) exitPeek()
        else if (open) { open.popup.close(); restoreFocus(open) }
        else if (folderBar.editing) closeEditor()
        else if (search.activeFocus && search.text) search.clear()
        else closeRequested()
    }

    // Swiss-German layouts type "/" with Shift, and the number pad has its own modifier.
    function handleSlash(event) {
        if (event.text !== "/" && event.key !== Qt.Key_Slash) return false
        if (event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier) || peeking || typing) return false
        focusSearch()
        return true
    }

    // Returns whether the key was used.
    function handleKey(event) {
        if (peeking) return true
        if (event.key === Qt.Key_Escape) { if (!event.isAutoRepeat) stepBack(); return true }
        if (handleSlash(event)) return true
        if (event.modifiers === Qt.ControlModifier) {
            switch (event.key) {
            case Qt.Key_F: focusSearch(); return true
            case Qt.Key_L: openEditor(); return true
            case Qt.Key_R: if (!event.isAutoRepeat) refresh(); return true
            case Qt.Key_Z:
                if (typing) return false
                if (!event.isAutoRepeat) undo()
                return true
            }
            return false
        }
        if (event.modifiers !== Qt.NoModifier) return false
        if (event.key === Qt.Key_F5) { if (!event.isAutoRepeat) refresh(); return true }
        if (!grid.gridFocused) return false
        switch (event.key) {
        case Qt.Key_P: case Qt.Key_Space: if (!event.isAutoRepeat) enterPeek(); return true
        case Qt.Key_R: if (!event.isAutoRepeat) randomize("random"); return true
        case Qt.Key_F: if (!event.isAutoRepeat) toggleFavorite(currentIndex); return true
        }
        return false
    }
    Keys.onPressed: event => { event.accepted = handleKey(event) }

    // Reading the state from outside

    function countText(count) { return count + (count === 1 ? " wallpaper" : " wallpapers") }

    function focusName() {
        if (peekCatcher.activeFocus) return "peek"
        if (search.activeFocus) return "search"
        if (folderBar.typing) return "folder"
        if (grid.gridFocused) return "grid"
        return activeFocus ? focusItem?.objectName ?? "" : ""
    }

    function snapshot() {
        return {
            shown: shown, generation: generation, folder: folder, totalItems: itemCount, shownItems: listModel.count,
            currentIndex: currentIndex, target: target, fitMode: fitMode, peeking: peeking, applying: applying,
            undoDepth: undoDepth, status: status, error: error || folderError || editError, dark: theme.dark, focused: focusName()
        }
    }

    property var unpainted: [] // {point, stage} of the points that wait for a frame

    function trace(point) { if (tracing) traced(point, snapshot()) }
    function traceFrame(point) { if (tracing) unpainted = unpainted.concat([{point: point, stage: 0}]) }

    // Rendering has its own thread, so the end of an earlier frame can arrive after a point was set. Only a point that
    // saw a frame begin (1), take over the items (2) and reach the compositor (3) is in that frame.
    function frameReached(stage) {
        if (!unpainted.length) return
        const next = unpainted.map(each => each.stage === stage - 1 ? {point: each.point, stage: stage} : each)
        unpainted = next.filter(each => each.stage < 3)
        for (const each of next) if (each.stage === 3) trace(each.point)
    }
    Connections {
        target: app.tracing ? app.Window.window : null
        function onAfterAnimating() { app.frameReached(1) }
        function onAfterSynchronizing() { app.frameReached(2) }
        function onFrameSwapped() { app.frameReached(3) }
    }

    ListModel { id: listModel }
    Timer { id: patienceTimer; interval: app.patience; onTriggered: app.slow = true }
    Timer { id: prioritizer; interval: 40; onTriggered: app.prioritize() }
    Timer {
        id: applyTimer
        onTriggered: {
            app.endApply()
            app.applyError = "No answer from the wallpaper helper after " + Math.round(interval / 1000) + " s. The wallpaper may have changed."
            if (app.helperRunning) app.send({cmd: "refresh"})
        }
    }

    Rectangle {
        objectName: "scrim"
        anchors.fill: parent
        color: app.theme.scrim
        opacity: app.peeking ? 0 : 1
        Behavior on opacity { enabled: !app.theme.reducedMotion; NumberAnimation { duration: app.theme.motionPeek } }
        MouseArea {
            property bool outside: false // the primary press began beside the card
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            function besideCard(mouse) {
                return !card.contains(mapToItem(card, mouse.x, mouse.y)) && contains(Qt.point(mouse.x, mouse.y))
            }
            onPressed: mouse => { if (mouse.button === Qt.LeftButton) outside = besideCard(mouse) }
            onReleased: mouse => {
                if (mouse.button !== Qt.LeftButton) return
                const dismiss = outside && besideCard(mouse)
                outside = false
                if (dismiss) app.closeRequested()
            }
            onCanceled: outside = false
        }
    }

    Rectangle {
        id: card
        objectName: "card"
        anchors.centerIn: parent
        width: app.cardSize.width
        height: app.cardSize.height
        enabled: !app.peeking
        color: app.theme.surface
        radius: app.theme.radius
        border.width: 1
        border.color: app.theme.primary
        opacity: app.peeking ? 0 : 1
        Behavior on opacity { enabled: !app.theme.reducedMotion; NumberAnimation { duration: app.theme.motionPeek } }

        // Keeps presses between the controls from reaching the scrim.
        MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons; onWheel: wheel => { wheel.accepted = true } }

        component ColumnsChoice: Choice {
            theme: app.theme
            enabled: visible // a hidden button would keep the keyboard
            label: "Columns"
            options: [3, 4, 5].map(count => ({value: count, text: String(count), hint: count + " columns"}))
            value: app.prefs.columns
            onChosen: value => app.setPrefs({columns: value})
        }
        component Divider: Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: app.theme.line
        }

        ColumnLayout {
            anchors { fill: parent; margins: app.theme.inset; bottomMargin: app.theme.unit }
            spacing: app.compact ? app.theme.unit : app.theme.gap

            RowLayout {
                Layout.fillWidth: true
                spacing: app.theme.unit
                LabelText {
                    theme: app.theme
                    visible: card.width >= 600
                    text: "Wallpapers"
                    font.bold: true
                    font.pixelSize: app.theme.heading
                    Layout.rightMargin: app.theme.gap
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: app.theme.field
                }
                FolderBar {
                    id: folderBar
                    theme: app.theme
                    Layout.fillWidth: true
                    displayDir: app.displayDir
                    recent: app.prefs.recent_folders
                    home: app.home
                    subfolders: app.prefs.subfolders
                    error: app.editError
                    shortcut: app.handleSlash
                    onEditRequested: app.openEditor()
                    onSubmitted: path => app.submitFolder(path)
                    onSubfoldersToggled: app.toggleSubfolders()
                }
                ActionButton {
                    objectName: "peek"
                    theme: app.theme
                    text: "Peek"
                    hint: "Peek at the desktop (P)"
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: app.theme.field
                    onClicked: app.enterPeek()
                }
                ActionButton {
                    objectName: "refresh"
                    theme: app.theme
                    symbol: true
                    text: "↻"
                    hint: "Refresh (Ctrl+R / F5)"
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: app.theme.field
                    onClicked: app.refresh()
                }
                ActionButton {
                    objectName: "close"
                    theme: app.theme
                    symbol: true
                    text: "✕"
                    hint: "Close (Esc)"
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: app.theme.field
                    onClicked: app.closeRequested()
                }
            }
            Divider {}
            Flow {
                id: targetRow
                Layout.fillWidth: true
                spacing: app.theme.unit
                // What the search could have.
                readonly property real rest: width - mediaList.width - targetGroup.width - fitList.width - 3 * spacing
                // The columns move up here if that saves the filters a second line and leaves enough for the search.
                readonly property real columnsWidth: 3 * app.theme.control + 3 * spacing
                readonly property bool withColumns: app.compact && rest - columnsWidth >= 130
                    && favoritesChoice.width + orientationList.width + sortList.width + sortDirection.width + columnsWidth
                        + randomButton.width + randomList.width + (shuffleButton.visible ? shuffleButton.width + spacing : 0)
                        + 5 * spacing > width
                Entry {
                    id: search
                    objectName: "search"
                    theme: app.theme
                    // The rest of the line, or a line of its own if that is too little.
                    readonly property real rest: targetRow.rest - (targetRow.withColumns ? targetRow.columnsWidth : 0)
                    width: rest >= (targetRow.withColumns ? 130 : 160) ? rest : targetRow.width
                    placeholderText: "Search wallpapers…"
                    onTextChanged: app.query = text
                    onAccepted: if (listModel.count) grid.focusGrid()
                    Keys.onDownPressed: grid.focusGrid()
                }
                Dropdown {
                    id: mediaList
                    objectName: "media"
                    theme: app.theme
                    width: app.compact ? 108 : 112
                    label: "Media"
                    options: [{value: "all", text: "All media"}, {value: "still", text: "Stills"},
                              {value: "gif", text: "GIFs"}, {value: "video", text: "Videos"}]
                    value: app.media
                    shortcut: app.handleSlash
                    onChosen: value => app.media = value
                }
                Row {
                    id: targetGroup
                    height: app.theme.field
                    spacing: app.theme.unit
                    readonly property var options: [{value: "all", text: "All", hint: "All monitors"}]
                        .concat(app.monitors.map(each => ({value: each.name, text: each.name, hint: each.name})))
                    readonly property bool many: app.monitors.length > 4
                    LabelText {
                        theme: app.theme
                        visible: !app.compact
                        height: app.theme.field
                        text: "Target"
                        color: app.theme.muted
                        font.pixelSize: app.theme.small
                    }
                    Choice {
                        objectName: "target"
                        anchors.verticalCenter: parent.verticalCenter
                        theme: app.theme
                        visible: !targetGroup.many
                        label: "Target monitor"
                        options: targetGroup.many ? [] : targetGroup.options
                        value: app.target
                        onChosen: value => app.target = value
                    }
                    Dropdown {
                        id: targetList
                        objectName: "targetList"
                        theme: app.theme
                        visible: targetGroup.many
                        width: 150
                        label: "Target monitor"
                        options: targetGroup.options
                        value: app.target
                        shortcut: app.handleSlash
                        onChosen: value => app.target = value
                    }
                }
                Dropdown {
                    id: fitList
                    objectName: "fit"
                    theme: app.theme
                    width: app.compact ? 132 : 140
                    label: "Fit mode"
                    prefix: "Fit: "
                    options: [{value: "cover", text: "Cover"}, {value: "contain", text: "Contain"}, {value: "tile", text: "Tile"}]
                    value: app.fitMode
                    shortcut: app.handleSlash
                    onChosen: value => app.setPrefs({fit_mode: value})
                }
                ColumnsChoice {
                    objectName: "columnsAbove"
                    visible: targetRow.withColumns
                }
            }
            Flow {
                Layout.fillWidth: true
                spacing: app.theme.unit
                Choice {
                    id: favoritesChoice
                    objectName: "favorites"
                    theme: app.theme
                    label: "Show"
                    options: [{value: false, text: "All", hint: "All wallpapers"}, {value: true, text: app.compact ? "★" : "★ Favorites", hint: "Only favorites"}]
                    value: app.favoritesOnly
                    onChosen: value => app.favoritesOnly = value
                }
                Choice {
                    objectName: "orientation"
                    theme: app.theme
                    visible: !app.compact
                    label: "Orientation"
                    options: orientationList.options
                    value: app.orientation
                    onChosen: value => app.orientation = value
                }
                Dropdown {
                    id: orientationList
                    objectName: "orientationList"
                    theme: app.theme
                    visible: app.compact
                    height: app.theme.control
                    width: 108
                    label: "Orientation"
                    options: [{value: "any", text: "Any"}, {value: "landscape", text: "Landscape"},
                              {value: "portrait", text: "Portrait"}, {value: "ultrawide", text: "Ultrawide"}]
                    value: app.orientation
                    shortcut: app.handleSlash
                    onChosen: value => app.orientation = value
                }
                Dropdown {
                    id: sortList
                    objectName: "sort"
                    theme: app.theme
                    height: app.theme.control
                    width: app.compact ? 132 : 138
                    label: "Sort by"
                    options: [{value: "name", text: "Name"},
                              {value: "mtime", text: app.prefs.sort === "mtime" && app.prefs.sort_dir === "asc" ? "Oldest" : "Newest"},
                              {value: "resolution", text: "Resolution"}, {value: "aspect", text: "Aspect match"}]
                    value: app.prefs.sort
                    shortcut: app.handleSlash
                    onChosen: value => app.sortBy(value)
                }
                ActionButton {
                    id: sortDirection
                    objectName: "sortDirection"
                    theme: app.theme
                    symbol: true
                    outlined: true
                    text: app.prefs.sort_dir === "asc" ? "↑" : "↓"
                    hint: app.prefs.sort_dir === "asc" ? "Ascending, reverse the order" : "Descending, reverse the order"
                    onClicked: app.setPrefs({sort_dir: app.prefs.sort_dir === "asc" ? "desc" : "asc"})
                }
                ColumnsChoice {
                    objectName: "columns"
                    visible: !targetRow.withColumns
                }
                ActionButton {
                    id: randomButton
                    objectName: "random"
                    theme: app.theme
                    outlined: true
                    text: "Random"
                    hint: "Apply a random wallpaper (R)"
                    onClicked: app.randomize("random")
                }
                Dropdown {
                    id: randomList
                    objectName: "randomMedia"
                    theme: app.theme
                    height: app.theme.control
                    width: 84
                    label: "Random and Shuffle pick from"
                    options: [{value: "still", text: "Stills"}, {value: "gif", text: "GIFs"},
                              {value: "video", text: "Videos"}, {value: "all", text: "Mixed"}]
                    value: app.randomMedia
                    shortcut: app.handleSlash
                    onChosen: value => app.randomMedia = value
                }
                ActionButton {
                    id: shuffleButton
                    objectName: "shuffle"
                    theme: app.theme
                    outlined: true
                    visible: app.monitors.length > 1
                    enabled: app.target === "all"
                    text: "Shuffle All"
                    hint: "A different wallpaper on each monitor"
                    onClicked: app.randomize("shuffle")
                }
            }
            ErrorBanner {
                objectName: "banner"
                theme: app.theme
                visible: app.error !== ""
                Layout.fillWidth: true
                text: app.error
                dismissable: !app.helperError && app.applyError !== ""
                onRetried: app.retry()
                onDismissed: app.applyError = ""
                // Its buttons keep the keyboard when only the banner around them disappears.
                onVisibleChanged: if (!visible && hasKeyboard) grid.focusGrid()
            }
            Divider {}
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                WallpaperGrid {
                    id: grid
                    objectName: "grid"
                    anchors.fill: parent
                    theme: app.theme
                    model: listModel
                    preferredColumns: app.prefs.columns
                    currentIndex: app.currentIndex
                    favorites: app.favorites
                    badges: app.badges
                    onSelected: index => app.choose(index)
                    onApplyRequested: index => { app.choose(index); app.applyRow(index) }
                    onFavoriteRequested: index => app.toggleFavorite(index)
                    onThumbLost: path => app.thumbLost(path)
                    onLeftAtTop: app.focusSearch()
                    onViewMoved: app.prioritizeSoon()
                }
                GridMessage {
                    objectName: "message"
                    anchors.centerIn: parent
                    width: parent.width
                    theme: app.theme
                    visible: title !== ""
                    readonly property var kinds: ({
                        scanning: {title: "Scanning folder…"},
                        folderError: {title: "Folder not found or unreadable", detail: app.folderError, tone: "error",
                            actions: [{name: "folder", text: "Change folder"}, {name: "retry", text: "Retry"}]},
                        empty: {title: "No wallpapers in this folder", detail: app.displayDir,
                            actions: (app.prefs.subfolders ? [] : [{name: "subfolders", text: "Include subfolders"}])
                                .concat([{name: "folder", text: "Change folder"}])},
                        noMatches: {title: "No wallpapers match your filters", actions: [{name: "clear", text: "Clear filters"}]}
                    })
                    readonly property var kind: kinds[app.view] ?? {}
                    title: kind.title ?? ""
                    detail: kind.detail ?? ""
                    tone: kind.tone ?? "info"
                    actions: kind.actions ?? []
                    onChosen: name => {
                        switch (name) {
                        case "folder": app.openEditor(); break
                        case "retry": app.refresh(); break
                        case "subfolders": app.toggleSubfolders(); break
                        case "clear": app.clearFilters(); break
                        }
                    }
                }
            }
            Divider {}
            InspectorBar {
                objectName: "inspector"
                theme: app.theme
                Layout.fillWidth: true
                item: app.current
                monitor: app.reference
                monitors: app.badges[app.current?.path ?? ""] ?? ""
                problem: Grid.motionProblem(app.current, app.motion, app.fitMode)
                canStop: Grid.hasAnimation(app.animations, app.target)
                applying: app.applying
                canUndo: app.undoDepth > 0
                onApplyRequested: app.applyRow(app.currentIndex)
                onUndoRequested: app.undo()
                onStopRequested: app.stopAnimation()
            }
            StatusLine {
                objectName: "strip"
                theme: app.theme
                Layout.fillWidth: true
                text: app.status
                tone: app.tone
            }
        }
    }

    // Over the card and beside it, so that nothing that is hidden during Peek can be clicked or typed into.
    Item {
        id: peekCatcher
        objectName: "peekCatcher"
        anchors.fill: parent
        visible: app.peeking
        enabled: app.peeking
        Accessible.role: Accessible.Pane
        Accessible.name: pillText.text
        Keys.onPressed: event => {
            event.accepted = true
            if (event.isAutoRepeat) return // of the key that started Peek
            const letter = event.modifiers === Qt.NoModifier && (event.key === Qt.Key_P || event.key === Qt.Key_Space)
            if (letter || event.key === Qt.Key_Escape) app.exitPeek()
        }
        Keys.onReleased: event => { event.accepted = true }
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            hoverEnabled: true
            onClicked: app.exitPeek()
            onWheel: wheel => { wheel.accepted = true }
        }
        Rectangle {
            objectName: "peekPill"
            anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: 2 * app.theme.inset }
            width: Math.min(parent.width - 2 * app.theme.inset, pillText.implicitWidth + 2 * app.theme.inset)
            height: app.theme.control
            radius: app.theme.radius
            color: app.theme.badgeBackdrop
            border.width: 1
            border.color: app.theme.primary
            LabelText {
                id: pillText
                theme: app.theme
                anchors { fill: parent; leftMargin: app.theme.inset; rightMargin: app.theme.inset }
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: app.theme.small
                text: "Peek — press P, Space, Esc, or click to return"
            }
        }
    }
}
