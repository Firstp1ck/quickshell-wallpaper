# Plan: `quickshell-wallpaper` — Hyprland Quickshell + hyprpaper Wallpaper Picker

---

## Approved scope (`scope r3`)

> Changes to this section require explicit user approval. Revised across Plan Council Rounds 1–2 (removed broken `stretch` fit mode on `hyprpaper 0.8.5`, removed `All` wildcard fallback write, locked canonical path identity + file deduplication, defined explicit `width * height <= 100_000_000` raster cap + observed `listactive` reconciliation, defined helper concurrency + `docs/protocol.md` + `LazyLoader`/`settle()` ownership, tightened Peek focus transfer + Swiss-German `/` shortcut + Qt6 test contracts, and dropped unused `window.qml` and `.svg` support for v1).

### 1. Goal and workflows

Replace Waypaper on Hyprland `0.57.2` with a fast, keyboard-first Quickshell (`0.3.2`) overlay backed by `hyprpaper` (`0.8.5`), visually unified with the user's Waybar, `quickshell-music`, `omarchy-keybindings`, and `quickshell-calendar` surfaces.

#### Main workflows

1. **Open / toggle picker (`toggle`, `open`, `close`)**
   - **Start state:** Background Quickshell instance running (`LazyLoader` inactive, helper resident) or stopped.
   - **Action:** Run `bin/quickshell-wallpaper toggle [monitor]` (or `qs ipc -p <shell.qml> call -- wallpaper toggle <monitor>`). Calling `open(monitor)` while already open moves `screen` in place without destroying `LazyLoader` or losing search/filter state.
   - **Visible success:** Overlay opens centered on the requested/focused monitor (target `<150ms` warm open-to-first-paint when resident, measured via opt-in `WALLPAPER_TRACE`/`snapshot()` hook); refreshes connected monitors (`hyprctl -j monitors`) and current active wallpapers (`hyprctl hyprpaper listactive`); streams wallpaper scan batches into `ListModel`; focuses cleanly; `Esc` or outside-scrim primary click+release closes it and unloads the `PanelWindow`/`GridView` via `LazyLoader` (releasing delegates and tile textures). Compositor-driven surface close (e.g., monitor removal) defers via `onVisibleChanged: if (!visible) Qt.callLater(root.settle)`, where `settle()` rechecks `!panel.visible` before setting `opened = false` so `ProxyWindowBase::setScreen`'s synchronous hide/reshow during `open(otherMonitor)` does not close the overlay or lose search state.
   - **Visible failure:** If `hyprpaper` is stopped or IPC fails, the picker still opens and shows an inline error banner naming the failure with a `Retry` action; if the backend helper crashes, shows a reconnect/error banner and stops auto-restarting after 3 consecutive failures (retried immediately on next open).

2. **Browse, search, filter, and sort wallpapers**
   - **Start state:** Picker open on a valid wallpaper folder (default resolution: `QUICKSHELL_WALLPAPER_DIR` -> saved `prefs.json` folder -> `~/Bilder/02_Bilder/WallPaper` -> `~/Pictures/Wallpapers` -> `~/Pictures`).
   - **Action:** Type in search (`/` when not peeking and no text field is focused — allowing `Shift`/`Keypad` modifiers so Swiss-German `Shift+7` and numpad `/` work while rejecting `Ctrl`/`Alt`/`Meta` — or `Ctrl+F` anywhere), switch filter chips (`All`, `Favorites`, orientation `Any`/`Landscape`/`Portrait`/`Ultrawide`), toggle `Subfolders`, change sort (`Name`, `Newest`, `Resolution`, `Aspect Match`), or navigate the 2D grid via Arrow keys / `h/j/k/l` (grid-focused with `Qt.NoModifier` only) / pointer / wheel.
   - **Visible success:** Every scanned item is keyed by `canonical_path = os.path.realpath(path)` and deduplicated by `canonical_path` within each scan generation (deterministic first-hit wins so symlinked duplicate entries never shadow `ListModel` rows, favorites, or Shuffle distinctness), while showing tilde-shortened `display_dir` and relative path. Scan streams in chunks (50 items/batch) into QML `ListModel` without replacing the model or jumping scroll; thumbnails arrive asynchronously keyed by canonical path and patch rows in place via `setProperty`. Stale scan/thumbnail deliveries from older `generation` IDs are ignored. Inspector strip shows filename, pixel dimensions, aspect ratio + monitor fit hint (swapping width/height on monitors with odd `transform`; when `Target == All`, `Aspect Match` and fit hints compare against the focused monitor), file size, relative subfolder, and active-monitor badges. Distinct states for `Scanning folder…` (120ms patience delay), `Folder is empty`, and `No wallpapers match filters` (with `Clear filters`).
   - **Visible failure:** Unreadable or missing folder shows an actionable error state with `Change folder` and `Retry`, keeping the last valid folder input recoverable. Corrupt/truncated images are isolated per file and shown with a distinct broken-image tile fallback without crashing the scan or thumbnail pool.

3. **Apply wallpaper to target monitor(s) with fit mode**
   - **Start state:** One or more wallpapers visible; target monitor selector set to `All` or a specific connected monitor (`DP-1`, `DP-2`, …); fit mode set to `Cover`, `Contain`, or `Tile` (`cover`, `contain`, `tile` — note `stretch` is intentionally excluded on `hyprpaper 0.8.5`, see Verified Host Binary Facts below).
   - **Action:** Double-click a tile, press `Enter` on a highlighted tile, or click `Apply` (single-click highlights and previews metadata without mutating `hyprpaper`).
   - **Visible success:** Prevents duplicate activation while an apply request is in flight (`applying === true`, tracked by `activeApplyRequestId`; reset alongside `canUndo = false` on helper restart). Before calling `hyprctl`, the helper validates the canonical path (rejects `,`, `\n`, `\r`, `\0`, leading/trailing whitespace, and `/instances`), checks an explicit pixel cap `width * height <= 100_000_000` (since Pillow's `MAX_IMAGE_PIXELS` only warns at 1× and raises at 2×), and fully decodes the raster image (`PIL.Image.open(...).load()`) so corrupt or oversized files fail cleanly before mutation. Acquires the cross-process apply `flock` using non-blocking polling (`LOCK_EX | LOCK_NB`) bounded by the helper deadline. Re-reads connected monitors and `listactive` right before applying. For `All`, applies to the snapshot of currently connected monitors explicitly (**no wildcard fallback write**). Calls `hyprctl hyprpaper wallpaper "<monitor>, <canonical_path>, <fit_mode>"` via argument array (`1.5s` per `hyprctl` call; helper deadline `max(5.0s, 1.5s * monitor_count + 2.5s)` reserving `1.5s` for final `listactive` reconciliation; UI safety timeout `helper_deadline + 3.0s`), then re-queries `hyprctl hyprpaper listactive`. Separates **observed active state** (always reconciled into badges from `listactive`) from **command confirmation** (reports `Assigned <name> to DP-1 (Cover)` ONLY when BOTH exit status is 0 AND `listactive` confirms the canonical path match). Pushes an in-memory session Undo snapshot covering every monitor whose observed `listactive` assignment actually changed from its pre-apply snapshot.
   - **Visible failure:** Invalid paths, corrupt/oversized images, lock timeout, or `hyprctl` errors/timeouts report the named failure with a `Retry` action and NEVER claim `Assigned`. Because a timed-out or partial multi-monitor command may still have mutated `hyprpaper`, the helper always reconciles observed badges from `listactive` afterward and pushes an Undo entry for any monitor whose observed assignment actually changed, reporting exactly which monitor(s) succeeded, changed without acknowledgement, or failed.

4. **Random wallpaper, Shuffle All & CLI commands**
   - **Start state:** Picker open with >=1 matching wallpaper (or via CLI `bin/quickshell-wallpaper random [monitor]` / `bin/quickshell-wallpaper apply <monitor|all> <path> [fit_mode]`).
   - **Action:**
     - GUI `Random` (`R` when grid focused with `NoModifier`, or button): picks a random wallpaper from the current filtered list. When `Target == All` and monitors show different wallpapers, avoids all currently active target wallpapers when candidates remain, falling back to avoiding the focused monitor's active wallpaper, then allowing any candidate if `count == 1`.
     - GUI `Shuffle All` (when `Target == All` and >=2 monitors connected): assigns distinct random wallpapers to each connected monitor; if fewer distinct candidates than monitors exist, assigns distinct wallpapers up to candidate count and reuses from candidates for remaining monitors with a clear status note.
     - CLI `random [monitor]` and `apply <monitor|all> <path> [fit_mode]`: executed directly via `python3 -B -m backend.cli ...` (works whether or not the Quickshell daemon is running; `random` uses the same folder resolution chain as Workflow 2 when `prefs.json` does not exist yet and applies no GUI filters; `apply` validates explicit non-`all` `<monitor>` arguments as non-empty exact matches in `hyprctl -j monitors`; returns real exit codes; serializes with GUI applies via deadline-bounded `LOCK_EX | LOCK_NB` on `$XDG_RUNTIME_DIR/quickshell-wallpaper-apply.lock`, and sends a non-blocking IPC `refresh` if the daemon is running so an open picker updates badges). CLI mutations are explicitly **not** pushed onto the GUI's session Undo stack.
   - **Visible success:** Applies via the same validated `hyprpaper` adapter, confirms via `listactive`, highlights the chosen wallpaper in GUI, pushes prior state to session Undo (for GUI actions), and reports result.
   - **Visible failure:** Empty candidate list, invalid path/mode, or `hyprpaper` IPC failure returns clear error text (and non-zero CLI exit code) without faking state.

5. **Session Undo & Peek live desktop**
   - **Start state:** At least one GUI apply/random/shuffle has succeeded during the current daemon session (for Undo — persists across picker close/reopen while the daemon lives, zero disk persistence), or picker is open (for Peek).
   - **Action:**
     - **Undo (`Ctrl+Z` when no text field is focused, or `Undo` button):** Reverts the top in-memory Undo snapshot via `hyprpaper` IPC (using each monitor's remembered fit mode when applied in this session, or `cover` for pre-session assignments because `listactive` does not expose fit mode). Never promises restoration of unknown fit modes or fallback inheritance.
     - **Peek (`P` or `Space` when grid focused with `NoModifier`, or `Peek` header button):** Enters top-level `peeking` mode in strict order: (1) saves `priorFocusItem = Window.activeFocusItem`, (2) sets `peeking = true` (`card.enabled = false`), (3) calls `peekCatcher.forceActiveFocus()` on a top-level item outside `card` so keyboard events stay captured. Fades card + scrim cleanly (0ms under reduced motion), displays a subtle minimal pill (`Peek — press P, Space, Esc, or click to return`), and `peekCatcher` consumes all pointer clicks and `P`/`Space`/`Esc` to exit Peek (swallowing all other keys like `/`, `Tab`, `R` while peeking). On exit, sets `peeking = false` BEFORE restoring `priorFocusItem.forceActiveFocus()` (fallback to `grid`), keeping scroll/search/selection intact.
   - **Visible success:** Undo restores observable assignments for still-connected monitors whose prior files still exist, skips disconnected monitors or deleted files with an explicit status note, confirms via `listactive`, and updates badges. Peek reveals the live desktop and returns cleanly with scroll/search/selection intact.
   - **Visible failure:** `Undo` is disabled when stack is empty. If restore fails on a connected monitor, updates `listactive` for any monitors that did restore and retains ONLY the still-failed connected monitor(s) on the top Undo entry so retry is safe and never permanently stuck on a disconnected monitor.

6. **Switch wallpaper folder & manage favorites**
   - **Start state:** Picker open.
   - **Action:** Click folder selector / press `Ctrl+L` to edit folder path or pick from recent folders; press `F` (grid focused, `NoModifier`) or click the star icon on a tile (distinct click target from tile body) to toggle favorite.
   - **Visible success:** Valid folder triggers an incremental scan with a new `generation` ID (cancelling any in-flight scan); invalid path shows an inline validation error without clearing the typed path or replacing the current valid grid; favorite toggle updates badge/filter immediately and persists canonical path to `prefs.json`.
   - **Visible failure:** Unwritable config directory degrades gracefully to in-memory preferences and shows a non-blocking warning in `StatusLine`.

7. **Multi-monitor hotplug / external `hyprpaper` change**
   - **Start state:** Picker reopened after a monitor was added/removed or another tool changed the wallpaper.
   - **Action:** Re-open picker or press `F5` / `Ctrl+R` / click `Refresh`.
   - **Visible success:** Re-queries `hyprctl -j monitors` and `hyprctl hyprpaper listactive`; resets target to `All` if a previously selected monitor disconnected; refreshes active badges accurately.
   - **Visible failure:** If `hyprctl` fails, keeps last valid monitor list only for display alongside an explicit error banner and `Retry`.

---

### 2. Ownership boundary & process model

| Concern | Owner | Notes / Source of truth |
| --- | --- | --- |
| Active wallpapers per monitor | **`hyprpaper` (`0.8.5`) via `hyprctl hyprpaper`** | **Sole source of truth.** Strictly **session-only**: zero disk persistence of applied wallpapers, zero writes to `~/.config/hypr/hyprpaper.conf`. |
| Connected monitors, geometry, `transform` | **Hyprland (`0.57.2`) via `hyprctl -j monitors`** | **Sole source of truth.** Queried on open, pre-apply, and manual refresh; no polling timer. |
| Directory scan, raster validation, metadata, sorting, XDG thumbnail cache, session Undo stack, apply serialization | **Python helper (`backend/helper.py`) + CLI (`backend/cli.py`)** | Persistent RPC helper outside `LazyLoader`; owns the in-memory session Undo stack so it survives picker close/reopen (zero disk persistence). Cross-process apply lock at `$XDG_RUNTIME_DIR/quickshell-wallpaper-apply.lock`. |
| Picker UI browsing preferences (folder, recent folders, subfolders, sort, fit_mode default, grid columns, favorites by canonical path) | **`backend/prefs.py`** | Optional JSON at `$XDG_CONFIG_HOME/quickshell-wallpaper/prefs.json`. **Never** stores or restores active wallpapers. |
| System dark/light color-scheme preference | **XDG Portal (`org.freedesktop.appearance` `color-scheme`) via `Gio.DBus` (`backend/theme.py`) + `Qt.styleHints.colorScheme` fallback** | Event-driven D-Bus `SettingChanged` subscription (zero polling) pushing live updates to `Theme.qml`. |
| Visual UI, tokens, keyboard navigation, focus, Peek mode, overlay lifecycle, IPC endpoint | **Quickshell (`quickshell/wallpaper/`)** | `shell.qml` (persistent `IpcHandler`, `Process`, `opened`, `screen`, `settle()`) + `LazyLoader`-backed `PanelWindow` (`App.qml` + controls). All color/geometry/type literals live solely in `Theme.qml`. |
| CLI process control & optional Hyprland keybind | **`bin/quickshell-wallpaper` & `hypr/wallpaper.lua`** | `flock`-serialized controller (`qs ipc -p <config> call -- wallpaper ...`, closes lock fd in children, handles `Target not found` exit 0, quotes monitor names). `hypr/wallpaper.lua` is opt-in, never auto-wired. |

#### Helper threading & wire protocol (`docs/protocol.md`)
- **Threads in `backend/helper.py`:**
  1. **Stdin reader thread:** parses newline-delimited JSON commands immediately, updates `current_generation` for scans/thumbnails so cancellation is instant, dispatches work.
  2. **Scan worker thread:** single active scan checking `generation` between files; tracks visited `(st_dev, st_ino)` for directory symlink loop protection and deduplicates files by `canonical_path` per generation (deterministic first-hit wins); emits `scan_chunk` batches (50 items) + `scan_done`.
  3. **Thumbnail worker pool:** `ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2))` fed by a viewport-first priority queue (`prioritize` RPC from QML). Enforces explicit `width * height <= 100_000_000` check before `.load()`, composites RGBA/palette cleanly onto opaque RGB, and encodes `480×270` JPEG (`quality=82`, Pillow `draft()` + EXIF transpose) via atomic temp-file + `os.replace` into `$XDG_CACHE_HOME/quickshell-wallpaper/thumbs/`. Cache key: `(sha256(canonical_path), mtime_ns, size, thumb_ver=1)`. Async LRU pruning (256 MB cap) runs outside the open critical path.
  4. **Serial apply worker thread:** executes `apply`, `random`, `shuffle`, and `undo` keyed by `request_id` (NEVER dropped by scan `generation`), holding the cross-process apply `flock` acquired via deadline-bounded `LOCK_EX | LOCK_NB` polling.
  5. **Portal theme watcher thread:** subscribes to `org.freedesktop.portal.Settings.SettingChanged` via `Gio.DBus` (zero polling); emits `theme` event on startup and live changes; helper stdin EOF calls `GLib.MainLoop.quit()` so shutdown is clean with no stray threads.
  6. **One locked stdout JSONL writer**; all subprocesses run with `stdin=subprocess.DEVNULL` and explicit argument arrays.
- **Wire contract:** Documented in `docs/protocol.md` with shared JSON fixtures in `tests/fixtures/protocol/` validated by BOTH `pytest` (Slice 1) and Qt6 `qmltestrunner` (Slice 2).

#### Verified host binary facts (intake + council evidence)
- **Hyprland:** `0.57.2` (Lua config at `~/.config/hypr/hyprland.lua`).
- **Quickshell:** `0.3.2`. Qt 6 tools are at `/usr/lib/qt6/bin/qmllint` (`6.12.1`, run with `-I /usr/lib/qt6/qml -W 0`, allowing one scoped `// qmllint disable uncreatable-type` on `LazyLoader { PanelWindow {} }`) and `/usr/lib/qt6/bin/qmltestrunner` (note: both `/usr/bin/qmllint` and `/usr/bin/qmltestrunner` on `PATH` are Qt 5 and must NOT be used!). `shell.qml` reads `QUICKSHELL_REDUCED_MOTION` and passes it into `App.qml` so `App.qml` has zero `Quickshell` imports and runs directly under `/usr/lib/qt6/bin/qmltestrunner`.
- **`hyprpaper`:** `v0.8.5` (running, `ipc = true`). Supported raster formats for v1: `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`.
- **`hyprctl hyprpaper` IPC syntax (verified directly against installed binaries & upstream v0.57.2/v0.8.5 sources):**
  - Read active: `hyprctl hyprpaper listactive` -> lines of `<monitor>: <canonical_path>` (split on first `": "` only). Does **not** report `fit_mode` or fallback rules.
  - Apply: `hyprctl hyprpaper wallpaper "<monitor>, <canonical_path>, <fit_mode>"` with `<fit_mode>` in **`cover`**, **`contain`**, **`tile`**.
  - **Upstream `hyprpaper 0.8.5` bug (`stretch` excluded):** `hyprctl` parses `stretch` -> enum `STRETCH`, `hyprpaper` `IPC.cpp` converts `STRETCH` -> `"fit"`, while `UI.cpp` recognizes only `contain`/`cover`/`tile`/`fill` and falls back `"fit"` -> `cover`. Therefore `stretch` is excluded and rejected in `backend/hyprpaper.py` with an explanation.
  - `listloaded` is NOT supported in `0.8.5`. `hyprctl` exits 0 without applying if the request contains `/instances`, and canonicalizes paths while splitting on `,` and trimming whitespace.
  - Never uses shell strings: all commands run via argument arrays (`subprocess.run(["hyprctl", ...], stdin=subprocess.DEVNULL)` and `Process { command: [...] }`).

---

### 3. Config and lifecycle

- **Files created/modified:** Only inside `~/Github/quickshell-wallpaper/` (plus runtime thumbnail cache in `$XDG_CACHE_HOME/quickshell-wallpaper/thumbs/`, apply lock in `$XDG_RUNTIME_DIR/quickshell-wallpaper-apply.lock`, and optional UI prefs in `$XDG_CONFIG_HOME/quickshell-wallpaper/prefs.json` when run).
- **Live desktop files touched:** **None.** `~/.config/hypr/`, `~/.config/waybar/`, `~/.config/quickshell/`, and `~/.config/waypaper/` are NOT edited without explicit user approval.
- **Run / start (from repo, no system install required):**
  - Start background daemon: `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper start`
  - Toggle picker on current monitor: `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper toggle`
  - Open on specific monitor: `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper open DP-1`
  - Random wallpaper via CLI: `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper random [monitor]`
  - Apply wallpaper via CLI: `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper apply <monitor|all> <path> [cover|contain|tile]`
  - Direct isolated test launch (consented): `quickshell -p ~/Github/quickshell-wallpaper/quickshell/wallpaper/shell.qml`
- **Stop:**
  - `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper stop` (or `quickshell kill --pid <pid>` for an isolated test instance).
- **Optional install (user-initiated, never run automatically):**
  - Symlink CLI: `ln -s ~/Github/quickshell-wallpaper/bin/quickshell-wallpaper ~/.local/bin/quickshell-wallpaper`
  - Optional Hyprland 0.57 Lua keybind snippet: `dofile(os.getenv("HOME") .. "/Github/quickshell-wallpaper/hypr/wallpaper.lua")` (user backs up and edits `~/.config/hypr/sources_lua/keybindings.lua` themselves if desired).
- **Undo:**
  - `~/Github/quickshell-wallpaper/bin/quickshell-wallpaper stop`
  - `rm -f ~/.local/bin/quickshell-wallpaper` (if symlinked)
  - `rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/quickshell-wallpaper" "${XDG_CONFIG_HOME:-$HOME/.config}/quickshell-wallpaper"`
  - `rm -rf ~/Github/quickshell-wallpaper` (if desired)

---

### 4. Out of scope

- Persisting or restoring applied wallpapers across reboots (explicitly excluded by user intake choice: session-only via `hyprpaper` IPC).
- `stretch` fit mode (broken upstream in `hyprpaper 0.8.5` IPC-to-renderer conversion).
- `.svg` vector wallpapers and animated GIF/video wallpapers in v1 (v1 supports raster formats `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`).
- Standalone `FloatingWindow` (`window.qml`) entry point (single lazy overlay `PanelWindow` only).
- Writing or modifying `~/.config/hypr/hyprpaper.conf`, `~/.config/hypr/hyprland.lua`, `~/.config/waypaper/config.ini`, Waybar config, or autostart entries.
- Non-`hyprpaper` wallpaper backends (`swww`, `swaybg`, `mpvpaper`, `wallutils`).
- Built-in color-scheme generators (`pywal`/`wallust`/`matugen`) or arbitrary shell `post_command` execution.
- Editing, cropping, deleting, or moving image files on disk (strictly read-only on wallpaper directories).
- Packaging (AUR/AppImage/systemd units) in this initial implementation.

---

### 5. Design

- **Chosen design sources (verified during intake):**
  1. `~/.config/waybar/style.css`
  2. `~/Github/quickshell-music/quickshell/music/Player.qml` & `shell.qml`
  3. `~/Github/omarchy-keybindings/Commons/Color.qml`, `Commons/Style.qml`, `Ui/{Button,Dropdown,TextField}.qml`, `Keybindings.qml`
  4. `~/Github/quickshell-calendar/quickshell/calendar/Theme.qml`, `ActionButton.qml`, `Choice.qml`, `Entry.qml`, `App.qml`
  5. *(Also inspected `~/Github/quickshell-launcher/quickshell/launcher/{shell,Theme,App}.qml` & `bin/quickshell-launcher` for IPC/layer-shell/CLI idioms.)*
- **Design brief file:** [docs/design-brief.md](../../docs/design-brief.md)

---

### 6. Council choice

- **Choice:** `plan only` (recorded from user intake; do not run an integrated-code council and do not re-ask mid-run).
- **Approved panel (3 distinct inference providers, read-only, high effort — per personal `council` override):**
  1. **OpenAI (`codex`):** `gpt-6.3-astra` (reasoningEffort: `high`) — architecture view.
  2. **Anthropic (`claudeAgent`):** `claude-opus-5-6` (effort: `high`) — implementation view.
  3. **Google (`antigravity`):** `gemini-4-neon` (thought_level: `high`) — independent third view & performance lens.

---

## Run records

### Approvals

- **Scope revision:** `scope r3` — **approved** (exact desktop dark palette + live portal light/dark support)
- **Approval date:** `2026-12-25`
- **Create `TECHNICAL.md`:** **approved**
- **Create `DEVELOPMENT.md`:** **approved**
- **Performance tuning mode & model:** **approved** — Ambitious speedup with Gemini Neon (`gemini-4-neon`), with baseline, recheck, and independent review
- **Live-testing environment:** **approved — dedicated VM** (user requested VM for `review-extended` GUI testing; follows Option 1 in `references/live-testing.md` and `host-resources.md` VM storage/budget rules under `/mnt/SSD_NVME_4TB/Development/VMs/`, zero live desktop windows or `~/.config` edits)
- **One-agent fallback:** *not needed (delegation available across 3 providers)*

### Council records

#### Plan Council — Round 1 (`scope r1`)

| Delegate | Provider / Model | Round 1 |
| --- | --- | --- |
| Architecture | Codex (`gpt-6.3-astra`, high) | 6/10 |
| Implementation | Claude (`claude-opus-5-6`, high) | 6/10 |
| Independent & Perf | Antigravity (`gemini-4-neon`, high) | 6/10 |

- **Accepted findings (incorporated into `scope r2` & revised `docs/design-brief.md`):**
  1. Removed `stretch` fit mode due to verified `hyprpaper 0.8.5` IPC-to-renderer mismatch (`STRETCH` -> `"fit"` -> fallback `cover`); only `Cover`, `Contain`, `Tile` offered (Astra #1, Opus B1).
  2. Defined `canonical_path = os.path.realpath(...)` as sole identity key across scanner, `listactive` (split on first `": "` only), apply/confirm, Random exclusion, Undo, thumbnail cache, and Favorites; added symlink-cycle `(st_dev, st_ino)` guard, comma/whitespace/newline/`/instances` validation, and `file://` segment percent-encoding (Astra #3, Opus B2, Neon #1 & #4).
  3. Omitted wildcard fallback write on `All`, defined `All` as connected-monitor snapshot, documented truthful Undo limits, and specified per-monitor partial-failure handling & recovery (Astra #2, Neon #6, Opus R1–R2).
  4. Added raster full-decode validation (`Image.open().load()`, bounded `MAX_IMAGE_PIXELS = 100_000_000`) before apply, required both exit 0 and `listactive` match, and scoped v1 to raster formats `.png`/`.jpg`/`.jpeg`/`.webp`/`.bmp` (Opus B3 & R7, Neon #4).
  5. Fixed Peek mode input gating (`enabled: !peeking`, top-level `MouseArea`, root-level `P`/`Space`/`Esc` exit, minimal Peek pill), modifier guards (`Qt.NoModifier`) on single-letter shortcuts, `/` non-editing restriction, `Space` reconciliation, and removed stacked disabled opacity (Astra #4, Neon #2 & rec #1, Opus R4).
  6. Moved persistent `helper` `Process`, `IpcHandler`, and `settle()` outside `LazyLoader`; put in-memory session Undo stack in `backend/helper.py`; specified helper threading model, chunked `ListModel` updates, path-keyed bounded thumbnail queue, `docs/protocol.md` + shared JSON fixtures, and `backend.cli` for headless CLI `random`/`apply` with `flock` serialization (Astra rec, Opus B4 & R3/R5/R6/R8, Neon #3 & #7).
  7. Pinned Qt 6 `/usr/lib/qt6/bin/qmltestrunner` (`QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software`) and `/usr/lib/qt6/bin/qmllint -I /usr/lib/qt6/qml -W 0`, added fake `hyprctl` guard (`tests/fakes/hyprctl`) + temp XDG dirs, rotated-monitor `transform` dimension swap, narrow-screen clamp precedence, live D-Bus `SettingChanged` watcher via `Gio.DBus`, opt-in `WALLPAPER_TRACE`/`snapshot()`, and dropped unused `window.qml` (Opus B5, Neon #5 & rec #3, Astra rec).
- **Disagreement resolved:** Opus suggested dropping the light palette & portal lookup since the user's desktop is dark-only; Neon flagged that keeping light mode requires live `SettingChanged` subscription to satisfy `desktop-visual-design`. Resolution: kept event-driven `Gio.DBus` `SettingChanged` subscription (~35 lines, zero polling) so dark desktop unity is exact while honoring `desktop-visual-design`'s live color-scheme contract, and will explicitly note this trade-off for user sign-off at the Plan Gate.
#### Plan Council — Round 2 (`scope r2` -> `scope r3`)

| Delegate | Provider / Model | Round 1 | Round 2 |
| --- | --- | --- | --- |
| Architecture | Codex (`gpt-6.3-astra`, high) | 6/10 | 8/10 |
| Implementation | Claude (`claude-opus-5-6`, high) | 6/10 | 8/10 |
| Independent & Perf | Antigravity (`gemini-4-neon`, high) | 6/10 | 8/10 |

- **Accepted Round 2 patches (incorporated into `scope r3` & `docs/design-brief.md`; no Round 3 needed):**
  1. Enforced explicit `width * height <= 100_000_000` check before `.load()` in both pre-apply validation and `thumbs.py`, plus RGBA/palette RGB compositing for JPEG thumbs (Astra #1, Opus note #1, Neon non-blocking #1).
  2. Separated observed `listactive` badge state from command exit-0 confirmation; always reconcile badges from `listactive` after failure/timeout and push Undo for any monitor whose observed assignment actually changed (Astra #2).
  3. Exempted `/` from `Qt.NoModifier` so Swiss-German `Shift+7` and numpad `/` work while still rejecting `Ctrl`/`Alt`/`Meta`, and excluded `/` while peeking or typing in a text field (Opus #1, Neon #1).
  4. Specified strict Peek focus handoff (`priorFocusItem` -> `peeking = true` -> `peekCatcher.forceActiveFocus()`, swallowing all other keys; `peeking = false` before restoring focus) and deferred `onVisibleChanged: if (!visible) Qt.callLater(root.settle)` so in-place monitor moves (`ProxyWindowBase::setScreen`) never tear down `LazyLoader` (Opus #2, Neon #2).
  5. Added scanner file-level `canonical_path` deduplication per generation, deadline-bounded `LOCK_EX | LOCK_NB` apply lock, scaled helper/UI timeouts reserving `1.5s` for final `listactive`, `GLib.MainLoop.quit()` on EOF, CLI `random` fallback folder chain + explicit `apply` monitor validation, `QUICKSHELL_REDUCED_MOTION` prop passed from `shell.qml`, and one scoped `// qmllint disable uncreatable-type` for `LazyLoader { PanelWindow {} }` (Neon #3 & non-blocking #2–4, Opus notes #2–4).
- **Performance hypotheses noted for Stage 8 benchmarking (not pre-optimized before baseline):** inline warm cache-hit `thumb_url` resolution during scan, session-resident header metadata cache in `helper.py`, and Pillow `reducing_gap=3.0` + throttled 24h LRU `mtime` touch.

### Status ledger

- **Current stage:** Stage 8 (Performance tuning — `performance-boost`, Ambitious speedup with Gemini Neon)
- **Completed stages:**
  - Stage 1: Intake (read-only inspection + 1-round user intake) — `DONE`
  - Stage 2: Plan and resume file — `DONE`
  - Stage 3: Design brief (`desktop-visual-design` + `frontend-design`) — `DONE`
  - Stage 4: Plan gate (Plan Council Rounds 1–2 + user approval of `scope r3`) — `DONE`
  - Stage 5: Sliced implementation (Slices 1–3) — `DONE`
  - Stage 6: Independent slice reviews (Slices 1–3, 2 rounds each) — `DONE`
  - Stage 7: Live GUI review (`review-extended` in dedicated VM: Round 1 4 findings fixed & rechecked 4/4 PASS by GPT Sol; Round 2 fresh pass 0 defects PASS by Gemini Neon) — `DONE`
- **Pending stages:**
  - Stage 8: Performance tuning (`performance-boost` — Ambitious speedup with Gemini Neon) — `IN PROGRESS`
  - Stage 9: Documentation (`project-readme`) — `PENDING`
  - Stage 10: Final report — `PENDING`

#### Implementation slices

| Slice | Scope | Worker | Reviewer | Round | Focused checks | Status |
| --- | --- | --- | --- | --- | --- | --- |
| Slice 1 | `docs/protocol.md`, `tests/fixtures/protocol/`, `tests/fakes/hyprctl`, `backend/` (`hyprpaper.py`, `image_header.py`, `raster.py`, `scanner.py`, `thumbs.py`, `prefs.py`, `theme.py`, `helper.py`, `cli.py`) + `tests/python/` | Claude Opus | GPT Sol | 2 | `t3-build pytest -q tests/python` (215 passed across R1+R2 fixes) | `DONE` |
| Slice 2 | `quickshell/wallpaper/` (`Theme.qml`, shared controls, `App.qml`, grid/inspector/bars/Peek/Undo, `size.js`, `grid.js`) + `tests/qml/` | Claude Opus | GPT Sol | 2 | `qmllint -W 0` clean, 0 color literals, `qmltestrunner` 140 passed | `DONE` |
| Slice 3 | `quickshell/wallpaper/shell.qml`, `bin/quickshell-wallpaper`, `hypr/wallpaper.lua` + CLI/IPC integration tests | Claude Opus | Gemini Neon | 2 | `qmllint -W 0` clean, 0 color literals, `shellcheck` clean, 40 integration tests passed | `DONE` |

#### Open findings

- All Plan Council Rounds 1–2 blocking findings resolved in `scope r3`. Awaiting Stage 4 user approval.
