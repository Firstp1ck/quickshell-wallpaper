# Development guide: quickshell-wallpaper

Contributor guide covering architecture, source layout, wire protocol contracts, failure handling, validation checks and performance benchmarks.

[Back to README](README.md) · [Technical reference](TECHNICAL.md)

## Local development

### Prerequisites

- Linux with Python 3.10+, pytest and Pillow. The portal integration tests also need PyGObject (`gi`) and `dbus-daemon`.
- Qt 6 Declarative with `/usr/lib/qt6/bin/qmllint` and `/usr/lib/qt6/bin/qmltestrunner` on Arch Linux. Use Qt 6 tools if your distribution also provides Qt 5.
- `shellcheck`, `rg` and `lua` for static checks and Lua snippet tests.
- Quickshell 0.3.x for linting `shell.qml` with the real Quickshell modules. Hyprland 0.57.x and hyprpaper 0.8.x are needed for [live desktop verification](docs/gui-workflows.md).
- `ffmpeg` and `ffprobe` for the video tests. Playing GIFs and videos in a real session also needs [`gslapper-qsw`](packaging/gslapper/README.md). The automated tests use a fake player.

Run the checks from the repository root. They use the checkout directly and need no changes to `~/.local/bin` or `~/.config`.

## Source layout

| Path | Responsibility |
| --- | --- |
| `backend/hyprpaper.py` | Argument-array `hyprctl` adapter for stills, monitor `transform` swap, `listactive` parser, `flock` apply lock and scaled deadlines |
| `backend/coordinator.py` | Applies stills and animations for the picker and the CLI under one lock, and judges each monitor by what is observed afterwards |
| `backend/layers.py` | Combines the still and the animation of each monitor into what is visible, and holds the time limits of actions with animations |
| `backend/picks.py` | File checks before a change, target resolution, Random/Shuffle planners |
| `backend/undo.py` | Session Undo stack over both layers |
| `backend/media.py` | Media kinds, and bounded `ffprobe`/`ffmpeg` jobs for video checks and posters |
| `backend/motion.py`, `backend/motion_protocol.py` | Client of the motion supervisor, renderer capability check, and the command lines, socket paths and messages both sides share |
| `backend/motion_supervisor.py` | Detached process per Hyprland session that starts, verifies and ends one `gslapper-qsw` per animated monitor |
| `backend/image_header.py` | Pure-Python PNG/JPEG/WebP/BMP header dimension reader and TIFF EXIF orientation parser (runs before Pillow opens a file) |
| `backend/raster.py` | Explicit 100 MP pixel cap, full raster decode and killable decoder subprocess (`python3 -m backend.raster`) |
| `backend/scanner.py` | Directory traversal with `(st_dev, st_ino)` symlink-cycle protection, canonical-path deduplication, chunked streaming and stat-keyed metadata cache |
| `backend/thumbs.py` | Disk thumbnail cache (`480x270` JPEG, `reducing_gap=3.0`, post-resize EXIF transpose, LRU pruning) and `--worker` subprocess server |
| `backend/prefs.py` | Atomic UI preferences store (`prefs.json`), `os.fsencode` path checks, non-clobbering `.damaged` backups and unwritable fallback |
| `backend/saved_wallpapers.py` | Validated `wallpapers.json` with the last confirmed still and animation of each monitor |
| `backend/restore.py` | `restore` command: waits for hyprpaper, then applies the saved stills and after them the animations |
| `backend/theme.py` | Event-driven `Gio.DBus` watcher for `org.freedesktop.portal.Settings.SettingChanged` (`org.freedesktop.appearance` `color-scheme`) |
| `backend/helper.py` | Resident JSONL RPC server, generation gate, short-lived multi-process thumbnail pool, scan worker and serial apply worker |
| `backend/cli.py` | Headless `random`, `apply`, `stop-animation` and `restore` entry point sharing `backend/coordinator.py` and the cross-process apply lock |
| `quickshell/wallpaper/Theme.qml` | Sole color, spacing, geometry, typography and motion token owner (atomic dark and light palettes) |
| `quickshell/wallpaper/App.qml` | Main picker UI, `ListModel` ingestion, keyboard/Peek/scrim state machine, Inspector Strip, ErrorBanner and StatusLine (zero `Quickshell` imports) |
| `quickshell/wallpaper/shell.qml` | Persistent `ShellRoot`, `IpcHandler`, `Process` helper supervisor and `LazyLoader`-backed `PanelWindow` overlay |
| `quickshell/wallpaper/size.js`, `grid.js` | Pure screen clamping, column clamping, filtering, sorting and rotated-monitor aspect fit hints |
| `bin/quickshell-wallpaper` | `flock`-serialized Bash controller (`qs ipc -p <config> call -- wallpaper ...`) |
| `packaging/appimage/`, `packaging/gslapper/` | AppImage build, and the patch and local build of the optional motion renderer |
| `hypr/wallpaper.lua` | Opt-in Hyprland 0.57 Lua keybind and login-start snippet |
| `docs/protocol.md`, `docs/design-brief.md`, `docs/gui-workflows.md` | Wire protocol contract, UI design brief and manual verification checklist |
| `tests/fakes/hyprctl`, `tests/fixtures/protocol/` | Isolated fake `hyprctl` binary and shared JSONL protocol fixtures consumed by both Python and QML tests |
| `tests/python/`, `tests/qml/`, `tests/integration/` | Backend pytest suite, Qt 6 offscreen QML tests and controller/shell/Lua integration tests |

## Architecture and control flow

1. **Single sources of truth:**
   - `hyprpaper` IPC (`hyprctl hyprpaper listactive` and `wallpaper`) owns the current still assignments.
   - The motion supervisor owns animations in memory. A visible animation covers the still, and `backend/layers.py` derives the effective wallpaper from both.
   - `wallpapers.json` holds what `restore` shows later, and never says what is visible now. `coordinator.apply_plan()` writes it for confirmed monitors while it still holds the apply lock, so the picker, the CLI and Undo share one place. `restore` passes `remember=False`.
   - Hyprland (`hyprctl -j monitors`) owns connected monitors, dimensions and `transform`.
   - `Theme.qml` owns all palette, spacing and typography literals (verified by a zero-match literal-color scan outside `Theme.qml`).
2. **Overlay memory lifecycle (`shell.qml`):**
   - `ShellRoot` stays resident holding `IpcHandler`, the `helper` `Process`, `lastGeneration`, `lastThemeEvent` and `settle()`.
   - `PanelWindow` and `App.qml` live inside `LazyLoader { active: root.opened }`, explicitly parented to `panel.contentItem` with `surfaceFormat.opaque: false`. Closing unloads delegates and textures while `lastGeneration` increments across reopens and the in-memory Undo stack stays alive inside `backend/helper.py`.
   - Moving an already open overlay via `open(monitor)` updates `screen` in place; `onVisibleChanged` defers `settle()` with `Qt.callLater` so `ProxyWindowBase::setScreen`'s synchronous hide/reshow does not unload `LazyLoader`.
3. **Helper concurrency (`backend/helper.py`):**
   - Main stdin reader thread parses commands immediately, updates `GenerationGate` and routes requests without blocking.
   - Single `ScanWorker` thread checks cancellation between files and streams 50-item `scan_chunk` batches.
   - `ThumbnailPool` resolves warm cache hits inline from a directory snapshot (verified with `os.stat` before emitting `thumb_ready`) and dispatches cache misses to up to `min(8, max(2, cpu_count // 2))` short-lived `backend.thumbs --worker` subprocesses reaped after 1.5 s idle or immediately on `close`.
   - Single serial apply worker executes `apply`, `random`, `shuffle`, `stop_animation` and `undo` keyed by `request_id` (never cancelled by scan generations).
   - `ThemeWatcher` thread runs a `GLib.MainLoop` subscribed to portal `SettingChanged` and exits cleanly via `MainLoop.quit()` on stdin EOF.
4. **Animation lifetime (`backend/motion_supervisor.py`):**
   - The first animation starts the supervisor in its own process session, without the picker's start mark, so `quickshell-wallpaper stop` doesn't end it. It exits with the compositor or when it loses Hyprland's event stream.
   - Its runtime directory depends on the Wayland display and Hyprland instance, not on the install path. A checkout and an AppImage therefore reach the same supervisor. It accepts status and stop requests from any version, but start requests only for its own protocol number.
   - A player counts as started after its own `READY=1`, a `query` reply with the exact file and a mapped `bottom` layer on only the requested monitor. At most two players start at once. The old one ends after that.
   - Players die with the supervisor through a parent-death signal, and the supervisor ends them when their monitor is removed.
5. **Decoupled UI testability:**
   - Only `shell.qml` imports `Quickshell`. `App.qml` and all controls import only standard Qt 6 QML modules so `/usr/lib/qt6/bin/qmltestrunner` tests the real UI offscreen against `tests/fixtures/protocol/*.json`.

## Interfaces and contracts

The complete newline-delimited JSON protocol between `shell.qml`/`App.qml` and `backend/helper.py` is documented in [docs/protocol.md](docs/protocol.md) and pinned by the shared fixtures in `tests/fixtures/protocol/` validated by `tests/python/protocol_schema.py` and loaded by `tests/qml/tst_app.qml`.

`IpcHandler` (`target: "wallpaper"` in `quickshell/wallpaper/shell.qml`) exposes explicitly typed methods required by Quickshell 0.3.x:

```qml
function toggle(monitor: string): void
function open(monitor: string): void
function close(): void
function refresh(): void
function state(): string
function ready(): bool
function snapshot(): string
```

## State and failure handling

- **Canonical identity:** Every scanned file, duplicate check, `listactive` lookup, favorite entry, thumbnail cache key and Undo record is keyed by `os.path.realpath(path)` while UI labels preserve the discovered symlink/display path.
- **Apply deadlines and reconciliation:** Per-call `hyprctl` timeout is `1.5 s`; overall helper budget is `max(5.0, 1.5 * monitor_count + 2.5)` seconds reserving `1.5 s` for final `listactive` reconciliation; UI safety timer is `helper_budget + 3.0 s`. Raster decoding runs in a killable subprocess (`backend/raster.py`) with a kill margin inside the budget. Observed badges always reconcile from final `listactive` (even after timeout or partial failure), while `ok: true` and `Assigned` wording require both exit status 0 and canonical `listactive` match.
- **Animation deadlines:** Requests that involve GIFs or videos use the longer limit sent as `motion_timeout_ms`, which covers file checks, the lock and every monitor. Still-only requests keep the short one.
- **Session Undo:** Stores up to 50 entries in helper memory. For stills an entry covers only monitors whose observed `listactive` path changed (including `path -> ""`). With an animation it holds the still and the animation, and leaves a still alone that another program changed meanwhile. See [docs/protocol.md](docs/protocol.md#undo). On `undo`, prior files undergo full path and raster validation; disconnected monitors and unreadable files are reported as `skipped` and dropped, while only still-failed connected monitors remain on top of the stack for retry.
- **Cache invalidation:** Three caches have different keys.
  - Thumbnails of stills on disk hash `v1|<canonical_path>|<mtime_ns>|<size>|480x270`.
  - Posters of GIFs and videos on disk hash `<kind>-v2|<canonical_path>|<inode>|<mtime_ns>|<ctime_ns>|<size>|480x270`, with `gif` or `video` as the kind. The device number is left out, because it may differ after a reboot.
  - In memory, the metadata cache of stills (cap 4096) and `MediaCache` for GIF and video details (cap 16384) key on `(canonical_path, st_dev, st_ino, st_mtime_ns, st_ctime_ns, st_size)` so atomic replacements with identical size and mtime still invalidate. `MediaCache` keeps only results that stay true until the file changes, not timeouts or a missing `ffprobe`.
- **Stale responses and Peek safety:** `GenerationGate` serializes generation cancellation (`close` / new `scan`) with stdout publication under one lock so closed generations emit zero trailing events. `App.qml` tracks `activeApplyRequestId`, resets `applying` and `undoDepth` on `helperStopped`, and transfers focus to top-level `peekCatcher` above the disabled card during Peek.

## Security implementation

- **Pre-Pillow header validation:** `backend/image_header.py` parses PNG/JPEG/WebP/BMP dimensions (including `VP8X` declared chunk length validation) before `Image.open()`, preventing Pillow's WebP plugin from allocating huge canvases on crafted headers; `Image.MAX_IMAGE_PIXELS` remains enabled at `100_000_000` inside `backend/raster.py`.
- **Path and IPC validation:** `backend/hyprpaper.py` rejects `,`, `\n`, `\r`, `\0`, leading/trailing whitespace and `/instances` before calling `hyprctl` via argument arrays with `stdin=subprocess.DEVNULL`.
- **Lock isolation:** Both `bin/quickshell-wallpaper` and `backend/hyprpaper.py` require an absolute, non-symlink, user-owned `XDG_RUNTIME_DIR` with no group/other write bits (`mode & 0o022 == 0`), create locks with `0600` (`umask 077` / `O_NOFOLLOW`), close fd 9 in spawned children and scope process stop markers by `XDG_RUNTIME_DIR`, `WAYLAND_DISPLAY` and canonical `shell.qml` path.

## Validation

All Python and integration tests isolate `HOME`, `XDG_*` and `PATH` using `tests/fakes/hyprctl` and abort if system `hyprctl` would be resolved. On hosts with `t3-build`, prefix build/test commands with `t3-build`.

```bash
# Static checks
shellcheck bin/quickshell-wallpaper
/usr/lib/qt6/bin/qmllint -I /usr/lib/qt6/qml -I quickshell/wallpaper -W 0 quickshell/wallpaper/*.qml
! rg -n '#[0-9a-fA-F]{3,8}\b|(rgb|hsl)a?\(|Qt\.(rgba|hsla)\(' quickshell/wallpaper/ --glob '!Theme.qml'

# Qt 6 offscreen QML suite
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software /usr/lib/qt6/bin/qmltestrunner -input tests/qml -import quickshell/wallpaper

# Python backend and CLI, shell and Lua integration suite
pytest -q tests/python tests/integration
```

Static and offscreen checks do not prove `wlr-layer-shell` placement, compositor monitor moves, real `hyprpaper` rendering or live portal theme transitions. Those workflows are tracked in [docs/gui-workflows.md](docs/gui-workflows.md) and verified in a disposable Hyprland VM.

### Thumbnail and memory benchmarks

Measured on a 32-thread host with a real 109-wallpaper collection (537 MB, PNG/JPG/WebP up to 33 MP, isolated temp XDG cache and fake `hyprctl`) and a disposable Hyprland 0.57.2 / Quickshell 0.3.2 / hyprpaper 0.8.5 VM (`1920x1080`):

| Metric | Baseline (`bdfff3d`) | Final (`0709e9d`) | Improvement |
| --- | --- | --- | --- |
| Helper PSS after cold 109 real wallpapers + close | 240.3 MiB (246,027 KB) | 19.3 MiB (19,773 KB) | 12.4x less memory |
| Real 109 wallpapers, cold all thumbnails | 2,519.8 ms | 1,299.9 ms | 1.94x faster |
| Real 109 wallpapers, cold first 16 thumbnails | 260.0 ms | 160.0 ms | 1.63x faster |
| Real 109 wallpapers, warm scan + all thumbs (median of 5) | 5.92 ms | 2.56 ms | 2.31x faster |
| Real 109 wallpapers, warm first 16 thumbs (median of 5) | 2.17 ms | 1.13 ms | 1.92x faster |
| Synthetic 500 wallpapers, cold all thumbnails | 2,777.1 ms | 1,420.7 ms | 1.95x faster |
| Live VM helper PSS after close (13 synthetic wallpapers) | 77.9 MiB (79,722 KB) | 22.7 MiB (23,227 KB) | 3.43x less memory |
| Live VM warm `toggle` to rows (median of 5) | 59.9 ms | 56.3 ms | 1.06x faster |
| Live VM idle CPU ticks over 3 s (closed) | 0 qs / 0 helper | 0 qs / 0 helper | Unchanged (zero) |

## Maintenance

- Update [docs/protocol.md](docs/protocol.md), `tests/fixtures/protocol/*.json`, `tests/python/protocol_schema.py` and `tests/qml/tst_app.qml` together whenever changing helper commands or events.
- Keep `quickshell/wallpaper/App.qml` and its child components free of `Quickshell` imports and color literals so offscreen Qt 6 tests and theme-token isolation keep passing.
- If a future `hyprpaper` release fixes the upstream `STRETCH -> "fit" -> cover` IPC bug, verify it visually on an asymmetric image before re-enabling `stretch` in `backend/hyprpaper.py` and `quickshell/wallpaper/App.qml`.

- To move to another gSlapper release, update the pinned commit and patch in `packaging/gslapper`, run its `test.sh` and repeat the [animation workflows](docs/gui-workflows.md#animated-wallpapers). Change the capability marker if the command line contract changes.
- Raise `PROTOCOL` in `backend/motion_protocol.py` when a start request changes its meaning. Status and stop must stay compatible, because an older supervisor can still be running after an update. Only add optional fields to replies, such as `previous`, and treat a missing one as unknown.

## AppImage releases

The [AppImage release workflow](.github/workflows/release.yml) runs on x86_64 Linux. A manual run gives you an Actions artifact for testing. Pushing a new `vMAJOR.MINOR.PATCH` tag starts the same build and publishes a GitHub release with the AppImage and its SHA-256 checksum after the packaged session test passes.

To build locally on x86_64 Linux, install `curl`, `desktop-file-validate`, `file` and `mksquashfs`. The builder verifies the pinned packaging tool and [AppImage runtime](https://github.com/AppImage/type2-runtime/tree/dd6cebedcbddde9c82f89b011e8e1d40b6e43868) before using them.

```bash
bash packaging/appimage/build.sh v0.1.0 dist
(cd dist && sha256sum --check quickshell-wallpaper-v0.1.0-x86_64.AppImage.sha256)
TEST_WALLPAPER_APPIMAGE="$PWD/dist/quickshell-wallpaper-v0.1.0-x86_64.AppImage" \
    pytest -q tests/integration/test_controller.py::test_appimage_session \
    tests/integration/test_motion_packaging.py
```

The session test uses fake Quickshell and hyprpaper commands. It checks that the AppImage can reach the same daemon across invocations and use the packaged Python backend.

The packaging test checks that the payload has every source file. It also checks that the installed copy finds a renderer on the host after the image is gone, with the caller's `PATH` and `LD_LIBRARY_PATH` unchanged. Without `TEST_WALLPAPER_APPIMAGE` it runs `build.sh` with replaced downloads and covers `AppRun` only, not the AppImage runtime.

`AppRun` copies the payload to the user's data directory and runs it there, so the picker, the motion supervisor and the players don't depend on the mounted image. The AppImage contains no libraries, renderer or codecs. `AppRun` removes `APPDIR`, `APPIMAGE` and `OWD` and passes everything else on, so host tools load host libraries.
