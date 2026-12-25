import QtQuick
import QtTest
import "../../quickshell/wallpaper/size.js" as Size
import "../../quickshell/wallpaper/grid.js" as Grid

TestCase {
    id: suite
    name: "Helpers"
    property var items: []
    property var monitors: []

    TextEdit { id: reader; visible: false; textFormat: TextEdit.PlainText }
    function fixture(name) {
        reader.textDocument.source = Qt.resolvedUrl("../fixtures/protocol/" + name + ".json")
        tryVerify(() => reader.text.length > 0, 2000)
        return JSON.parse(reader.text)
    }
    function initTestCase() {
        items = fixture("scan_chunks").filter(each => each.event === "scan_chunk").reduce((all, each) => all.concat(each.items), [])
        monitors = fixture("state_initial").monitors
        compare(items.length, 6)
    }
    function names(list) { return list.map(each => each.display_name) }
    function named(name) { return items.find(each => each.display_name === name) }

    // size.js

    function test_overlay_data() {
        return [{tag: "large", screen: [2560, 1440], card: [1140, 740]},
                {tag: "scaled", screen: [853, 480], card: [805, 416]},
                {tag: "portrait", screen: [1080, 1920], card: [1032, 740]},
                {tag: "smaller than the comfortable minimum", screen: [600, 400], card: [552, 336]},
                {tag: "fractional", screen: [853.33, 480.5], card: [805, 416]},
                {tag: "tiny", screen: [40, 40], card: [1, 1]},
                {tag: "missing", screen: [undefined, null], card: [1140, 740]},
                {tag: "zero", screen: [0, 0], card: [1140, 740]},
                {tag: "negative", screen: [-1, 900], card: [1140, 740]}]
    }
    function test_overlay(data) {
        compare(Size.clampOverlay(data.screen[0], data.screen[1]), {width: data.card[0], height: data.card[1]})
    }
    function test_columns_data() {
        return [{wanted: 4, room: 1098, columns: 4}, {wanted: 5, room: 1098, columns: 5}, {wanted: 5, room: 939, columns: 4},
                {wanted: 5, room: 940, columns: 5}, {wanted: 3, room: 1098, columns: 3}, {wanted: 4, room: 370, columns: 2},
                {wanted: 4, room: 369, columns: 1}, {wanted: 4, room: 50, columns: 1}, {wanted: 4, room: 0, columns: 1},
                {wanted: undefined, room: 1098, columns: 4}].map(each => Object.assign(each, {tag: each.wanted + " in " + each.room}))
    }
    function test_columns(data) {
        const columns = Size.effectiveColumns(data.wanted, data.room)
        compare(columns, data.columns)
        if (columns > 1) verify((data.room - 10 * (columns - 1)) / columns >= 180)
    }

    // grid.js

    function test_filter_data() {
        const all = ["city lights.png", "forest.jpg", "größe #1.webp", "broken.jpg", "tower.jpg", "square.bmp"]
        return [{tag: "nothing", filter: {}, names: all},
                {tag: "name in other case", filter: {query: " FOREST "}, names: ["forest.jpg"]},
                {tag: "umlaut", filter: {query: "GRÖSSE".replace("SS", "ß")}, names: ["größe #1.webp"]},
                {tag: "folder", filter: {query: "linked/"}, names: ["tower.jpg"]},
                {tag: "no match", filter: {query: "zzz"}, names: []},
                {tag: "favorites", filter: {favoritesOnly: true}, names: ["forest.jpg"]},
                {tag: "any", filter: {orientation: "any"}, names: all},
                {tag: "landscape", filter: {orientation: "landscape"}, names: ["city lights.png", "forest.jpg", "square.bmp"]},
                {tag: "portrait", filter: {orientation: "portrait"}, names: ["tower.jpg"]},
                {tag: "ultrawide", filter: {orientation: "ultrawide"}, names: ["größe #1.webp"]},
                {tag: "together", filter: {orientation: "portrait", favoritesOnly: true}, names: []}]
    }
    function test_filter(data) {
        compare(names(Grid.filterItems(items, data.filter, {[named("forest.jpg").path]: true})), data.names)
    }

    function test_sort_data() {
        const byAge = ["city lights.png", "forest.jpg", "größe #1.webp", "broken.jpg", "tower.jpg", "square.bmp"]
        return [{sort: "name", dir: "asc", names: ["broken.jpg", "city lights.png", "forest.jpg", "größe #1.webp", "square.bmp", "tower.jpg"]},
                {sort: "name", dir: "desc", names: ["tower.jpg", "square.bmp", "größe #1.webp", "forest.jpg", "city lights.png", "broken.jpg"]},
                {sort: "mtime", dir: "desc", names: byAge},
                {sort: "mtime", dir: "asc", names: byAge.slice().reverse()},
                {sort: "resolution", dir: "desc", names: ["city lights.png", "größe #1.webp", "forest.jpg", "tower.jpg", "square.bmp", "broken.jpg"]},
                {sort: "resolution", dir: "asc", names: ["square.bmp", "forest.jpg", "tower.jpg", "größe #1.webp", "city lights.png", "broken.jpg"]}]
            .map(each => Object.assign(each, {tag: each.sort + " " + each.dir}))
    }
    function test_sort(data) { compare(names(Grid.sortItems(items, data.sort, data.dir, 0)), data.names) }

    function test_aspect_match_data() {
        // DP-1 is 2560×1440 and focused; DP-2 is 1920×1080 with transform 1, so 1080×1920 on the desk.
        return [{tag: "DP-1", target: "DP-1", first: "city lights.png", last: "tower.jpg"},
                {tag: "rotated DP-2", target: "DP-2", first: "tower.jpg", last: "größe #1.webp"},
                {tag: "all means the focused one", target: "all", first: "city lights.png", last: "tower.jpg"}]
    }
    function test_aspect_match(data) {
        const monitor = Grid.referenceMonitor(monitors, data.target)
        const sorted = names(Grid.sortItems(items, "aspect", "asc", Grid.monitorAspect(monitor)))
        compare(sorted[0], data.first)
        compare(sorted[4], data.last)
        compare(sorted[5], "broken.jpg")
    }
    function test_all_follows_the_focus() {
        const swapped = monitors.map(each => Object.assign({}, each, {focused: each.name === "DP-2"}))
        compare(Grid.referenceMonitor(swapped, "all").name, "DP-2")
        compare(Grid.referenceMonitor([], "all"), null)
    }
    function test_insertion_agrees_with_sorting() {
        for (const sort of ["name", "mtime", "resolution", "aspect"]) for (const direction of ["asc", "desc"]) {
            const compareItems = Grid.comparator(sort, direction, 1.7778)
            const inserted = []
            for (const item of items) inserted.splice(Grid.insertionIndex(inserted, item, compareItems), 0, item)
            compare(names(inserted), names(Grid.sortItems(items, sort, direction, 1.7778)), sort + " " + direction)
        }
    }

    function test_fit_hint_data() {
        return [{name: "city lights.png", target: "DP-1", hint: "Matches DP-1"},
                {name: "größe #1.webp", target: "DP-1", hint: "Wider than DP-1"},
                {name: "tower.jpg", target: "DP-1", hint: "Taller than DP-1"},
                {name: "tower.jpg", target: "DP-2", hint: "Matches DP-2"},
                {name: "forest.jpg", target: "DP-2", hint: "Wider than DP-2"},
                {name: "broken.jpg", target: "DP-1", hint: ""}].map(each => Object.assign(each, {tag: each.name + " on " + each.target}))
    }
    function test_fit_hint(data) {
        compare(Grid.fitHint(named(data.name), Grid.referenceMonitor(monitors, data.target)), data.hint)
    }
    function test_lower_resolution() {
        const small = {width: 1920, height: 1080, aspect: 1.7778, corrupt: false}
        compare(Grid.fitHint(small, monitors[0]), "Lower res than DP-1")
        compare(Grid.fitHint(small, null), "")
    }
    function test_wording() {
        compare(Grid.formatResolution(2560, 1440), "2560×1440")
        compare(Grid.formatResolution(0, 0), "")
        compare([0, 1023, 1024, 1887436, 1048575, 5368709120].map(Grid.formatSize), ["0 B", "1023 B", "1.0 KB", "1.8 MB", "1.0 MB", "5.0 GB"])
        compare([1.7778, 0.5625, 1.6, 2.3889, 1, 1.9, 0].map(Grid.formatAspect), ["16:9", "9:16", "16:10", "21:9", "1:1", "1.90:1", ""])
        compare(Grid.describe(named("forest.jpg"), monitors[0]), "2560×1440 (16:9 · Matches DP-1) · 1.8 MB")
        compare(Grid.describe(named("tower.jpg"), null), "1440×2560 (9:16) · 1.1 MB · linked")
        compare(Grid.describe(named("broken.jpg"), monitors[0]), "unreadable image · 17 B")
    }
    function test_badges() {
        compare(Grid.badges({"DP-1": "/a", "DP-2": "/a", "DP-3": ""}), {"/a": "DP-1, DP-2"})
        compare(Grid.badges(null), {})
    }
}
