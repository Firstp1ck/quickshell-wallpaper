# Design Brief: `quickshell-wallpaper`

Produced per `desktop-visual-design` (including `references/quickshell-plugin-styling.md`) and `frontend-design` (including `references/expected-behavior.md`). Revised for `scope r3` after Plan Council Rounds 1–2.

---

## 1. Visual Design System & Token Ownership (`desktop-visual-design`)

### Authoritative design sources (inspected live)

All four requested reference surfaces share one coherent token system on this desktop:
1. **Waybar:** `~/.config/waybar/style.css` (`@primary #96d8ff`, `@text #cdd6f4`, `@muted #a6adc8`, `@warning #f9e2af`, `@critical #ff7b92`, `#a6e3a1` session/success, `#11111b` tooltip/menu surface, `JetBrainsMono Nerd Font`, `border-radius: 10px`).
2. **Music:** `~/Github/quickshell-music/quickshell/music/Player.qml` (`surface #11111b`, `primary #96d8ff`, `ink #cdd6f4`, `muted #a6adc8`, `warning #f9e2af`, `hover #122646`, `selection alpha(primary, 0.12)`, `line alpha(primary, 0.22)`, `radius: 10`, `unit: 6`).
3. **Keybinds:** `~/Github/omarchy-keybindings/Commons/Color.qml`, `Commons/Style.qml`, `Ui/{Button,Dropdown,TextField}.qml`, `Keybindings.qml` (same palette + `scrim: "#99000000"`, `bar: 3`, `control: 32`, `field: 34`, `inset: 16`, `gap: 10`, `cornerRadius: 6`, `frameRadius: 10`).
4. **Calendar:** `~/Github/quickshell-calendar/quickshell/calendar/Theme.qml`, `ActionButton.qml`, `Choice.qml`, `Entry.qml` (same palette + `disabled: Qt.alpha(muted, 0.5)`, `grid: Qt.alpha(primary, 0.1)`, type scale `heading: 17`, `body: 14`, `button: 13`, `small: 12`, `tiny: 11`).

**Fallback profile status:** Not used. All values come directly from the user's first-party desktop surfaces above.

### Token-to-owner table

**Single owner rule:** `quickshell/wallpaper/Theme.qml` is the **only** file allowed to contain color literals (`#...`, `rgba(...)`, `Qt.rgba(...)`). Every other QML component reads semantic properties from `Theme` and must pass the literal-color scan with zero hits outside `Theme.qml`.

| Semantic Token (`Theme.*`) | Dark Value (Default — Matches Desktop) | Light Value (Portal `color-scheme == 2`) | Owner & Source | Role |
| --- | --- | --- | --- | --- |
| `surface` | `#11111b` | `#eff1f5` | `Theme.qml` (Calendar/Music/Keybinds/Waybar) | Primary opaque card/panel background |
| `surfaceRaised` | `#181825` | `#e6e9ef` | `Theme.qml` (derived surface step) | Thumbnail placeholder, inspector strip, dropdown popup |
| `primary` | `#96d8ff` | `#0468a8` | `Theme.qml` (Waybar `@primary` / Calendar/Music/Keybinds) | Outer frame border, active selection, focus ring, progress/active badge |
| `ink` | `#cdd6f4` | `#1e2030` | `Theme.qml` (Waybar `@text` / Calendar/Music/Keybinds) | Primary foreground text & icons |
| `muted` | `#a6adc8` | `#5c6378` | `Theme.qml` (Waybar `@muted` / Calendar/Music/Keybinds) | Secondary metadata, hints, placeholder text |
| `warning` | `#f9e2af` | `#b86b00` | `Theme.qml` (Waybar `@warning` / Calendar/Music/Keybinds) | Favorites star, aspect/resolution advisory, non-fatal warnings |
| `error` | `#ff7b92` | `#c81e3f` | `Theme.qml` (Waybar `@critical` / Calendar/Keybinds) | IPC/folder errors, invalid path, broken image, urgent status |
| `success` | `#a6e3a1` | `#247a37` | `Theme.qml` (Waybar `#custom-chatgpt-wake.session`) | Confirmed assignment / active monitor indicator |
| `hover` | `#122646` | `#d8e8f8` | `Theme.qml` (Calendar/Music/Keybinds) | Interactive pointer hover & keyboard cursor highlight |
| `selection` | `Qt.alpha(primary, 0.12)` | `Qt.alpha(primary, 0.14)` | `Theme.qml` (Calendar/Music/Keybinds) | Selected toggle/tab/tile background |
| `pressed` | `Qt.alpha(primary, 0.22)` | `Qt.alpha(primary, 0.24)` | `Theme.qml` (Calendar `line` / Keybinds `pressedFill`) | Active pointer/key press fill |
| `line` | `Qt.alpha(primary, 0.22)` | `Qt.alpha(primary, 0.28)` | `Theme.qml` (Calendar/Music/Keybinds) | Subtle dividers, outlined button borders, inactive field borders |
| `disabled` | `Qt.alpha(muted, 0.55)` | `Qt.alpha(muted, 0.55)` | `Theme.qml` (Calendar; rendered at `opacity: 1.0`, never stacked with opacity) | Disabled labels, icons, and borders |
| `scrim` | `#73000000` | `#59000000` | `Theme.qml` (drops to transparent in Peek) | Backdrop behind centered overlay card |
| `badgeBackdrop` | `#cc11111b` | `#d9eff1f5` | `Theme.qml` | High-contrast pill behind text badges overlaid on thumbnails & Peek pill |
| `face` | `JetBrainsMono Nerd Font` (fallback `monospace`) | Same | `Theme.qml` (Keybinds `Style.qml` check) | Monospace font family across all text |

### Color scheme switching (live, event-driven, atomic)

- **Detection priority:**
  1. XDG Desktop Portal `org.freedesktop.appearance` `color-scheme` read and monitored via `Gio.DBus` (`org.freedesktop.portal.Settings.SettingChanged` signal, zero polling) in `backend/theme.py` (`1` = dark, `2` = light, `0`/error = no preference -> dark desktop default).
  2. Fallback via `Qt.styleHints.colorScheme` ONLY when portal reports `0` (no preference) and toolkit explicitly reports `Qt.ColorScheme.Light`; never forces light when preference is unknown.
- **Atomic swap:** `Theme.qml` computes a single `readonly property bool dark` boolean and derives all palette roles declaratively from it, switching all tokens in one binding pass with no mixed old/new colors. Failed or malformed portal events retain the last valid theme.

### Geometry, spacing, and typography scale

All dimensions scale from the desktop's base unit (`unit: 6`):
- **Outer overlay frame:** `frameRadius: 10`, `1px` solid `Theme.primary` border, opaque `Theme.surface` fill.
- **Clamped overlay size (`size.js`):** Preferred `1140 × 740`. Clamped strictly so the card NEVER exceeds `(screen.width - 48, screen.height - 64)` (accounts for Waybar `41px` top reserved zone + `5px` Hyprland gaps, portrait displays, and fractional scaling). When the screen permits, enforces a comfortable minimum of `min(720, maxW) × min(520, maxH)`. Safe fallback `(1140, 740)` if `screen` is momentarily null.
- **Spacing:** `inset: 16`, `gap: 10`, `unit: 6`, `bar: 3`.
- **Controls:** `control: 32` (buttons/chips), `field: 34` (search/folder input, dropdown), `strip: 24` (status line).
- **Type scale:** `heading: 17`, `body: 14`, `button: 13`, `small: 12`, `tiny: 11`.
- **Grid density:** User-selectable `3`, `4`, or `5` columns (default `4` on `1140px`), dynamically clamped so tiles remain `>=180px` wide on narrow/portrait windows. `16:9` thumbnail frame with `unit` (`6px`) radius, `1px` reserved border (`border.width: 1` always reserved — focus/selection changes color/contrast only, NEVER width).
- **Motion:** `motionFast: 90` ms, `motionPeek: 140` ms; honors reduced motion (`0` ms when `reducedMotion` prop passed from `shell.qml` reading `QUICKSHELL_REDUCED_MOTION=1` is true — keeping `App.qml` free of `Quickshell` imports for Qt 6 `qmltestrunner`). No hover movement, glow, or gradients.

### State precedence & visual hierarchy

Every interactive control obeys strict precedence:
1. **Disabled:** `Theme.disabled` foreground & subtle `Theme.disabled` border at `opacity: 1.0` (never stacking `opacity: 0.45` on top of `Theme.disabled`), transparent fill, no hover/focus elevation.
2. **Pressed (`down`):** `Theme.pressed` fill, `Theme.primary` border.
3. **Focus (`activeFocus` / `visualFocus`):** `Theme.primary` `1px` border (reserved width) + distinct focus contrast even when hovered.
4. **Hover / Keyboard Cursor (`hovered` or grid `currentIndex`):** `Theme.hover` fill (on tiles: `Theme.primary` highlight ring + crisp surface tint).
5. **Selected / Active (`selected` or active wallpaper on target monitor):** `Theme.selection` fill + `Theme.primary` text/accent (on active tile: `Theme.success` badge pill listing monitor name(s) over `Theme.badgeBackdrop`).
6. **Idle:** `transparent` fill (controls) or `Theme.surfaceRaised` (tile frame), `Theme.line` border when outlined.

Hierarchy uses the outer `1px` primary frame and `1px` `Theme.line` horizontal dividers between header bar, filter bar, thumbnail grid, and inspector/status footer — not nested cards around every control.

### Quickshell `PanelWindow`, `contentItem` & `LazyLoader` plan

- **Single overlay entry point (`shell.qml`):**
  - Persistent `ShellRoot` holds `IpcHandler` (`target: "wallpaper"`), the `helper` `Process` supervisor, `Quickshell.watchFiles = false`, `opened`, `targetScreen`, and `settle()`.
  - `LazyLoader { active: root.opened }` instantiates the `PanelWindow` (`WlrLayershell.layer: WlrLayer.Overlay`, `WlrKeyboardFocus.Exclusive`, `anchors { top: true; bottom: true; left: true; right: true }`, `exclusionMode: ExclusionMode.Ignore`, `color: "transparent"`, `surfaceFormat.opaque: false` so the translucent scrim and rounded `10px` card frame composite cleanly; one scoped `// qmllint disable uncreatable-type` permitted on `LazyLoader { PanelWindow {} }` for Qt 6 `qmllint -W 0`).
  - `screen` is assigned before `active = true` (and reassigned in place on `open(monitor)` while already open so search/filter state is preserved). `onVisibleChanged: if (!visible) Qt.callLater(root.settle)` rechecks `!panel.visible` so `ProxyWindowBase::setScreen`'s synchronous hide/reshow never tears down `LazyLoader`.
  - Root overlay `Item` is explicitly parented to `panel.contentItem` (`parent: panel.contentItem; anchors.fill: parent`).
  - Tile `Image` items set `asynchronous: true`, `cache: false`, and fixed `sourceSize: Qt.size(480, 270)` and bind strictly to the cached thumbnail URL (never to raw full-resolution wallpapers). Closing the picker deactivates `LazyLoader`, releasing `GridView` delegates and tile textures (measured in Stage 8 rather than assumed).

---

## 2. Layout Anatomy

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ Wallpapers   [~/Bilder/02_Bilder/WallPaper ▾] [Subfolders]   [Peek] [↻] [✕] │  Header Bar
├──────────────────────────────────────────────────────────────────────────────┤
│ [🔍 Search wallpapers…        ]  Target: [All|DP-1|DP-2]  Fit: [Cover ▾]     │  Control Row 1
│ [All][★ Fav][Land][Port][Ultra]  Sort: [Name ▾][↑↓]  Cols: [3|4|5] [Rnd][⇄] │  Control Row 2
├──────────────────────────────────────────────────────────────────────────────┤
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐         │
│  │ [DP-1,DP-2] │  │         [★] │  │             │  │             │         │  GridView
│  │  thumbnail  │  │  thumbnail  │  │  thumbnail  │  │  thumbnail  │         │  (16:9 tiles,
│  │ name · 2K   │  │ name · 4K   │  │ name · 1440 │  │ name · 4K   │         │  ListModel)
│  └─────────────┘  └─────────────┘  └─────────────┘  └─────────────┘         │
│  ...                                                                         │
├──────────────────────────────────────────────────────────────────────────────┤
│ wallhaven-gpl8d3.jpg · 2560×1440 (16:9 · Matches DP-1) · 1.8 MB  [Undo][Apply]│ Inspector Strip
│ Ready · 109 wallpapers · Enter apply · Space/P peek · / search · Esc close   │  Status Line
└──────────────────────────────────────────────────────────────────────────────┘
```

- **Fit modes shown:** `Cover`, `Contain`, `Tile` (`stretch` excluded due to verified `hyprpaper 0.8.5` IPC-to-renderer mismatch).
- **No expanding cards:** Inspecting a tile updates the fixed-height Inspector Strip — neighboring tiles never shift.
- **Peek mode visual:** Card & scrim fade to `opacity: 0` with `card.enabled = false`; a small bottom-center `Theme.badgeBackdrop` pill with `1px` `Theme.primary` border displays `Peek — press P, Space, Esc, or click to return`.
- **Narrow window adaptation (`width < 880`):** Control bars wrap cleanly into compact rows, column count clamps so tiles stay `>=180px` wide, and secondary hints yield priority to error/status messages in `StatusLine`.

---

## 3. Interaction Contract & Expected Behavior (`frontend-design`)

### Click & pointer model
- **Single-click on tile:** Highlights the tile (`currentIndex`) and updates Inspector Strip.
- **Double-click on tile, `Enter` on tile, or clicking `Apply`:** Applies wallpaper to target monitor(s) with selected fit mode.
- **Favorite star button on tile:** Distinct hit area (`onClicked` does not trigger apply), toggles favorite immediately.
- **Peek click & key catcher (`peekCatcher`):** Entering Peek saves `priorFocusItem = Window.activeFocusItem`, sets `peeking = true` (`card.enabled = false`), and calls `peekCatcher.forceActiveFocus()` (a top-level item + `MouseArea` outside `card` and above both scrim and card). While `peeking` is true, `peekCatcher` intercepts ALL pointer clicks and handles `P`, `Space`, and `Esc` to exit Peek (swallowing all other keys like `/`, `Tab`, `R`). Exiting Peek sets `peeking = false` BEFORE calling `priorFocusItem.forceActiveFocus()` (fallback to `grid`), so clicking or pressing keys while peeking NEVER closes the picker and NEVER activates invisible controls.
- **Backdrop scrim click (when NOT peeking):** Dismisses overlay ONLY when a primary press starts AND releases outside the card border box (a drag starting inside the card and releasing on the scrim does NOT dismiss). Consumes the click so it cannot leak beneath.
- **Dropdowns (`Fit`, `Sort`, `Recent Folders`):** Fully styled trigger + open popup + highlighted/focused/disabled states matching `omarchy-keybindings/Ui/Dropdown.qml`, keyboard arrow/Enter/Escape navigable, clamped inside window bounds.

### Global keyboard map (strict modifier & focus scoping)

All single-letter shortcuts (`P`, `R`, `F`, `h`, `j`, `k`, `l`, `Space`) MUST check `event.modifiers === Qt.NoModifier` AND MUST NOT fire while a `TextField` (search or folder editor) has active focus. **Exception for `/`:** on layouts like `ch` (`de_nodeadkeys`), `/` is typed via `Shift+7` (`ShiftModifier`) or numpad `/` (`KeypadModifier`), so `/` matches `(event.text === "/" || event.key === Qt.Key_Slash)` whenever `!(event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))`, `!peeking`, and no `TextField` has active focus.

| Key | Context | Action |
| --- | --- | --- |
| `Esc` | Peek mode active (`peekCatcher` focused) | Exits Peek and restores prior focus (does not close picker) |
| `Esc` | Dropdown or folder editor open | Closes dropdown / cancels folder edit and returns focus to opener |
| `Esc` | Search field focused & non-empty | Clears search text (keeps picker open) |
| `Esc` | Otherwise | Closes picker overlay |
| `P` or `Space` | Peek mode active (`peekCatcher` focused, `NoModifier`) | Exits Peek and restores prior focus |
| `P` or `Space` | Grid focused (`NoModifier`, not in text input) | Enters Peek mode (saves prior focus, focuses `peekCatcher`) |
| `/` | Anywhere outside text fields and not peeking (allows `Shift`/`Keypad`, rejects `Ctrl`/`Alt`/`Meta`) | Focuses search field and selects existing text (never intercepts `/` while typing paths in folder editor!) |
| `Ctrl+F` | Anywhere (not peeking) | Focuses search field and selects existing text |
| `Ctrl+L` | Anywhere (not peeking) | Opens/focuses folder path editor |
| `Arrow keys` | Grid focused (or `Down` from search) | Moves 2D grid cursor; `Up` from top row focuses search |
| `h / j / k / l` | Grid focused (`NoModifier`, not in text input) | Vim-style 2D grid navigation |
| `Home / End / PgUp / PgDn` | Grid focused | Jump to first/last/page of tiles |
| `Enter` | Grid focused | Apply highlighted wallpaper to target monitor(s) |
| `Enter` | Search focused | Moves focus to grid's current tile if results exist (avoids accidental apply on IME commit or quick search) |
| `F` | Grid focused (`NoModifier`) | Toggle favorite on highlighted wallpaper |
| `R` | Grid focused (`NoModifier`) | Apply random wallpaper to target monitor(s) |
| `Ctrl+Z` | Anywhere outside text fields (not peeking) | Session Undo (preserves native text undo inside inputs!) |
| `F5` or `Ctrl+R` | Anywhere (not peeking) | Refresh monitors, `hyprpaper listactive`, and current folder scan |
| `Tab` / `Shift+Tab` | Anywhere (not peeking) | Cycles keyboard focus cleanly across header -> filters -> grid -> inspector actions |

### Truthful states, freshness & error recovery
- **Distinguished empty/loading/error states:**
  1. `Scanning folder…` (shown only after 120ms patience delay)
  2. `Folder not found or unreadable` (with `Change folder` and `Retry`)
  3. `No wallpapers in this folder` (with `Include subfolders` toggle if off, or `Change folder`)
  4. `No wallpapers match your filters` (with `Clear filters`)
  5. `hyprpaper IPC error: <detail>` (persistent non-blocking error banner with `Retry`; never hides the grid or clears filters)
- **Stale response protection:** Scan chunks and thumbnail ready events carry incrementing `generation` IDs; older generations are dropped. Apply/random/shuffle/undo carry `request_id` and are NEVER dropped by scan `generation`.
- **In-flight apply deduplication:** While `applying === true` (tracked by `activeApplyRequestId`), `Apply`, `Random`, `Shuffle All`, and `Undo` show a busy indicator and ignore duplicate activations; bounded timeouts (`1.5s`/call, `max(5.0s, 1.5s * monitor_count + 2.5s)` helper deadline reserving `1.5s` for final `listactive`, `helper_deadline + 3.0s` UI safety timeout) prevent lockup. On helper crash/restart, `applying` and `canUndo` reset cleanly.
- **Observed state vs command confirmation:** Active badges are ALWAYS reconciled from `hyprctl hyprpaper listactive` after any apply, partial failure, or timeout (so badges always reflect `hyprpaper`'s real state). Confirmation wording (`Assigned …`) is shown ONLY when BOTH `hyprctl hyprpaper wallpaper` exited 0 AND `listactive` confirmed the canonical path match; timeouts or partial failures report the failure honestly while allowing Undo for any monitor whose observed `listactive` assignment actually changed.
- **Copy style:** Plain sentence-case labels (`Apply`, `Undo`, `Random`, `Shuffle All`, `Clear filters`, `Retry`). Icon-only buttons (`Peek`, `Refresh`, `Close`, `Favorite`) have explicit `Accessible.name` and concise tooltips.

---

## 4. Workflow Acceptance Checks (`frontend-design`)

1. **Open, screen move & dismiss:** Given the daemon is running and closed, when `toggle` runs, then the overlay opens on the target monitor with active badges matched via canonical path from `listactive`. Calling `open` for another monitor moves `screen` in place without losing search text. Pressing `Esc` or clicking+releasing on the outer scrim closes it and deactivates `LazyLoader`; dragging from inside the card onto the scrim does not close it.
2. **Search, filter & stale guard:** Given 100+ wallpapers in the folder, when a query matches 0 files, then `No wallpapers match your filters` appears with `Clear filters` (distinct from an empty folder). If a slower scan from an earlier folder finishes after switching folders, the older `generation` does not replace the newer `ListModel`.
3. **Apply wallpaper, validation & partial failure:** Given `DP-1` and `Contain` are selected, when the user highlights a valid wallpaper (including behind a symlinked directory) and presses `Enter`, then duplicate presses are ignored while pending, the helper decodes the raster image, calls `hyprctl hyprpaper wallpaper "DP-1, <canonical_path>, contain"`, confirms exit 0 + `listactive` canonical match, updates the `DP-1` badge, and enables `Undo`. If the path contains `,`/`\n`/`/instances`, the image is corrupt, or `hyprctl` fails/times out, no false `Assigned` message appears, selection stays intact, and an actionable error with `Retry` is shown.
4. **Random, Shuffle All & CLI:** Given monitors `DP-1` and `DP-2`, when `Shuffle All` runs, each monitor receives a distinct random wallpaper (or explicit repeat notice if `<2` candidates), both badges update after `listactive`, and one `Undo` reverts both monitors. Running `bin/quickshell-wallpaper random` with the picker closed succeeds with exit 0 and applies via `hyprpaper`.
5. **Peek & Session Undo across reopen:** Given the user applied a wallpaper in the session, closing and reopening the picker preserves the in-memory `Undo` stack. Triggering `Peek` (via header button, `P`, or `Space`) disables hidden card controls, shows the minimal Peek pill, and any click or `P`/`Space`/`Esc` exits Peek cleanly without closing the picker or clicking hidden controls. Triggering `Undo` reverts still-connected monitors, skips disconnected monitors/deleted files with a note, and leaves failed connected monitors recoverable.
6. **Folder change, typing `/` & favorites:** Given the folder editor is focused, typing `/mnt/...` inserts `/` normally without jumping to search. Submitting an invalid folder keeps the typed text editable with an inline error and leaves the valid grid intact. Toggling favorite (`F` or star icon) does not trigger apply and persists canonical path to `prefs.json`.
7. **Keyboard-only, Swiss-German `/`, rotated monitors, narrow clamp & live theme:** Given only the keyboard, every control is reachable, `/` works with `ShiftModifier` (`Shift+7`) and `KeypadModifier` (and never fires while peeking or typing in the folder editor), and `Ctrl+R`/`Ctrl+F`/`Ctrl+L` never trigger single-letter `R`/`F`/`l` actions. On a rotated monitor (`transform = 1`), `Aspect Match` and fit hints use swapped dimensions. On a scaled narrow screen (`853×480` logical), the card clamps strictly inside screen margins. Changing XDG portal `color-scheme` between `1` (dark) and `2` (light) while open updates all semantic surfaces atomically with zero hardcoded literals outside `Theme.qml`.
