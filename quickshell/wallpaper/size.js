.pragma library

const PREFERRED = {width: 1140, height: 740}
const MARGIN = {width: 48, height: 64} // of the screen beside the card, both sides together
const TILE_MIN = 180
const TILE_GAP = 10 // Theme.gap

// The size of the card. Staying inside the screen comes before the preferred and any comfortable size.
function clampOverlay(screenWidth, screenHeight) {
    if (!(screenWidth > 0) || !(screenHeight > 0)) return {width: PREFERRED.width, height: PREFERRED.height}
    return {
        width: Math.max(1, Math.min(PREFERRED.width, Math.floor(screenWidth - MARGIN.width))),
        height: Math.max(1, Math.min(PREFERRED.height, Math.floor(screenHeight - MARGIN.height)))
    }
}

// As many of the wanted columns as fit with tiles of at least TILE_MIN and TILE_GAP between them, and at least one.
function effectiveColumns(preferredCols, availWidth) {
    const wanted = Math.max(1, Math.floor(preferredCols) || 4)
    const fitting = Math.floor((availWidth + TILE_GAP) / (TILE_MIN + TILE_GAP)) || 1
    return Math.max(1, Math.min(wanted, fitting))
}
