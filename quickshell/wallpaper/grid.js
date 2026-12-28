.pragma library

// Filtering, sorting and wording for the items and monitors of docs/protocol.md. Nothing here keeps state.

const RATIOS = [["1:1", 1], ["5:4", 5 / 4], ["4:3", 4 / 3], ["3:2", 3 / 2], ["16:10", 16 / 10], ["16:9", 16 / 9],
                ["21:9", 21 / 9], ["21:9", 43 / 18], ["32:9", 32 / 9]]
const SAME_ASPECT = 0.02 // relative difference that nobody sees as a crop

// What media_ready reports about an item.
const MEDIA_FIELDS = ["width", "height", "aspect", "orientation", "corrupt", "metadata_state", "media_error", "duration_ms",
                      "rotation", "mirrored", "sample_aspect"]

// media: "all" or a media_kind.
function isOfMedia(item, media) { return !media || media === "all" || (item.media_kind || "still") === media }

function isMotion(item) { return !isOfMedia(item, "still") }

// filter: {query, favoritesOnly, orientation, media, heldPath}; favorites: an object with the favorite paths as keys.
// The item at heldPath matches any orientation while its own is still being checked.
function matches(item, filter, favorites) {
    if (!isOfMedia(item, filter.media)) return false
    if (filter.favoritesOnly && !favorites[item.path]) return false
    const held = item.path === filter.heldPath && item.metadata_state === "pending"
    if (!held && filter.orientation && filter.orientation !== "any" && item.orientation !== filter.orientation) return false
    const query = (filter.query ?? "").trim().toLowerCase()
    return !query || item.display_name.toLowerCase().includes(query) || item.rel_path.toLowerCase().includes(query)
}

function filterItems(items, filter, favorites) {
    return items.filter(item => matches(item, filter, favorites ?? {}))
}

function byName(a, b) {
    const order = a.display_name.localeCompare(b.display_name)
    if (order) return order
    return a.path < b.path ? -1 : a.path > b.path ? 1 : 0
}

// How far an image is from the wanted shape. The logarithm makes twice as wide and half as wide equally far.
function aspectDistance(aspect, wanted) { return Math.abs(Math.log(aspect / wanted)) }

// A total order, so that sorted insertion and sorting agree. `asc` for "aspect" puts the best match first.
// Items without a size, unreadable or not checked yet, stay last in either direction.
function comparator(sort, direction, targetAspect) {
    const sign = direction === "desc" ? -1 : 1
    if (sort !== "mtime" && sort !== "resolution" && sort !== "aspect") return (a, b) => sign * byName(a, b)
    const wanted = targetAspect > 0 ? targetAspect : 16 / 9
    const key = sort === "mtime" ? item => item.mtime_ns
        : sort === "resolution" ? item => item.width * item.height
        : item => aspectDistance(item.aspect, wanted)
    const unsized = item => item.corrupt || !((sort === "aspect" ? item.aspect : item.width * item.height) > 0)
    return (a, b) => {
        if (sort !== "mtime") {
            const last = unsized(a)
            if (last !== unsized(b)) return last ? 1 : -1
            if (last) return byName(a, b)
        }
        return sign * (key(a) - key(b)) || byName(a, b)
    }
}

function sortItems(items, sort, direction, targetAspect) {
    return items.slice().sort(comparator(sort, direction, targetAspect))
}

// Where `item` belongs in the sorted `items`.
function insertionIndex(items, item, compare) {
    let low = 0, high = items.length
    while (low < high) {
        const middle = (low + high) >> 1
        if (compare(items[middle], item) <= 0) low = middle + 1
        else high = middle
    }
    return low
}

// The monitor that hints and the aspect sort compare with: the target, or the focused one for "all".
function referenceMonitor(monitors, target) {
    return monitors.find(each => each.name === target) ?? monitors.find(each => each.focused) ?? monitors[0] ?? null
}

// `eff_width`, `eff_height` and `aspect` already account for a rotated monitor.
function monitorAspect(monitor) {
    if (!monitor) return 0
    return monitor.aspect || monitor.eff_width / monitor.eff_height || 0
}

function fitHint(item, monitor) {
    const wanted = monitorAspect(monitor)
    if (!item || item.corrupt || !(item.aspect > 0) || !(wanted > 0)) return ""
    const ratio = item.aspect / wanted
    if (ratio > 1 + SAME_ASPECT) return "Wider than " + monitor.name
    if (ratio < 1 - SAME_ASPECT) return "Taller than " + monitor.name
    if (item.width < monitor.eff_width || item.height < monitor.eff_height) return "Lower res than " + monitor.name
    return "Matches " + monitor.name
}

function formatResolution(width, height) { return width > 0 && height > 0 ? width + "×" + height : "" }

function formatAspect(aspect) {
    if (!(aspect > 0)) return ""
    const wide = Math.max(aspect, 1 / aspect)
    const known = RATIOS.find(each => Math.abs(wide / each[1] - 1) <= 0.01)
    if (!known) return aspect.toFixed(2) + ":1"
    return aspect >= 1 ? known[0] : known[0].split(":").reverse().join(":")
}

function formatSize(bytes) {
    if (!(bytes >= 0)) return ""
    if (bytes < 1024) return bytes + " B"
    const units = ["KB", "MB", "GB", "TB"]
    let value = bytes / 1024, unit = 0
    // 1023.95 would round up to "1024.0".
    while (value >= 1023.95 && unit < units.length - 1) { value /= 1024; unit += 1 }
    return value.toFixed(1) + " " + units[unit]
}

function formatDuration(ms) {
    if (!(ms > 0)) return ""
    const seconds = Math.max(1, Math.round(ms / 1000)), minutes = Math.floor(seconds / 60), hours = Math.floor(minutes / 60)
    const two = value => String(value).padStart(2, "0")
    return (hours ? hours + ":" + two(minutes % 60) : minutes) + ":" + two(seconds % 60)
}

function unreadable(kind) { return "unreadable " + (kind === "gif" ? "GIF" : kind === "video" ? "video" : "image") }

// The size, or why there is none.
function sizeText(state, width, height) {
    return state === "pending" ? "checking…" : state === "unavailable" ? "not checked" : formatResolution(width, height)
}

// Why this GIF or video itself cannot be played, "" if nothing is known against it. The renderer ignores rotation,
// mirroring and the shape of the pixels, so it would show such files wrongly.
function fileProblem(item) {
    const file = item.media_kind === "gif" ? "GIF" : "video"
    if (item.media_error) return item.media_error
    if (item.corrupt) return "The " + file + " is unreadable"
    if (item.metadata_state === "unavailable") return "The " + file + " could not be checked"
    if (item.rotation) return "Rotated videos cannot be played"
    if (item.mirrored) return "Mirrored videos cannot be played"
    if ((item.sample_aspect || "1:1") !== "1:1") return "A " + file + " with non-square pixels cannot be played"
    return ""
}

// Why no file of this kind can be played now. motion: {available, error, video_error} of the state.
function playbackProblem(kind, motion, fitMode) {
    if (!motion?.available) return motion?.error || "Playing GIFs and videos is not available"
    if (kind === "video" && motion.video_error) return motion.video_error
    return fitMode === "tile" ? "Tile works only with stills, choose Cover or Contain" : ""
}

// Why this GIF or video cannot be applied, "" for one that can and for every still.
function motionProblem(item, motion, fitMode) {
    if (!item || !isMotion(item)) return ""
    return fileProblem(item) || playbackProblem(item.media_kind, motion, fitMode)
        || (item.metadata_state === "ready" ? "" : "The video is still being checked")
}

// Whether an animation may play on the target. animations: monitor -> path, null where it is not known. One can still
// play after the player was uninstalled, so this does not depend on whether another could be started.
function hasAnimation(animations, target) {
    if (animations === null) return true
    const names = target === "all" ? Object.keys(animations) : [target]
    return names.some(name => animations[name] === null || Boolean(animations[name]))
}

// The folder of an item below the scanned one, "" at its top.
function subfolder(item) { return item.rel_path.includes("/") ? item.rel_path.slice(0, item.rel_path.lastIndexOf("/")) : "" }

function describe(item, monitor) {
    if (!item) return ""
    const shape = [formatAspect(item.aspect), fitHint(item, monitor)].filter(Boolean).join(" · ")
    const size = item.corrupt ? unreadable(item.media_kind)
        : sizeText(item.metadata_state, item.width, item.height) + (shape ? " (" + shape + ")" : "")
    const preview = isMotion(item) && item.metadata_state === "ready" && item.thumbError ? "no preview: " + item.thumbError : ""
    return [size, formatDuration(item.duration_ms), formatSize(item.size_bytes), subfolder(item), preview].filter(Boolean).join(" · ")
}

// An object from [key, value] pairs. The QML engine has no Object.fromEntries.
function keyed(pairs) {
    const result = {}
    for (const pair of pairs) result[pair[0]] = pair[1]
    return result
}

// {path: "DP-1, DP-2"} from {monitor: path}.
function badges(active) {
    const result = {}
    for (const name of Object.keys(active ?? {})) {
        const path = active[name]
        if (path) result[path] = result[path] ? result[path] + ", " + name : name
    }
    return result
}
