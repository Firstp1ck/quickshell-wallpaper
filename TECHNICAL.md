# Technical reference: quickshell-wallpaper

Advanced user setup, command reference, configuration, storage, privacy and troubleshooting for `quickshell-wallpaper`.

[Back to README](README.md) · [Development guide](DEVELOPMENT.md)

This reference covers day-to-day CLI automation, environment variables, preference storage, desktop integration rules and operational recovery. For source layout, wire protocol schemas and contributor test suites, see [DEVELOPMENT.md](DEVELOPMENT.md).

## Requirements and compatibility

| Area | Requirement or supported behavior |
| --- | --- |
| Hyprland | 0.57.x (verified on 0.57.2 with Lua config) |
| Quickshell | 0.3.x (verified on 0.3.2 using `wlr-layer-shell` overlay) |
| hyprpaper | 0.8.x with `ipc = true` (verified on 0.8.5) |
| Python runtime | Python 3.10+ with Pillow. PyGObject (`gi`) is optional for live theme switching. |
| Shell utilities | `bash`, `flock`, `readlink`, `stat`, `timeout`, `grep` |
| Image formats | `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp` (raster images up to 100 megapixels) |
| Unsupported | `.svg` vectors, animated GIF/video wallpapers, `swww`/`swaybg`/`mpvpaper`, persistent wallpaper restore across reboots, `stretch` fit mode on `hyprpaper 0.8.5` |

## Advanced setup

### Hyprland 0.57 Lua integration

[hypr/wallpaper.lua](hypr/wallpaper.lua) reads an optional global table `_G.QUICKSHELL_WALLPAPER` before registering the toggle keybind and login start hook:

```lua
local checkout = os.getenv("HOME") .. "/src/quickshell-wallpaper"
_G.QUICKSHELL_WALLPAPER = {
    keys = "SUPER + ALT + W",
    repository = checkout,
}
dofile(checkout .. "/hypr/wallpaper.lua")
```

Set `checkout` to the absolute path of your copy. `keys` defaults to `"SUPER + SHIFT + ALT + W"`. Remove any other binding on the same combination before reusing it, because Hyprland triggers every matching binding. The optional `repository` field overrides the checkout inferred from the location of `hypr/wallpaper.lua`.

The snippet queries `hl.get_monitor_at_cursor()` on each keypress so the picker opens on the display under the pointer. The picker draws its own backdrop so it can fade out during Peek mode.

Confirm the setup by checking daemon status after login or running `quickshell-wallpaper status` (prints `running` with exit code `0`, or `stopped` with exit code `1`).

## Usage reference

### CLI commands (`bin/quickshell-wallpaper`)

| Command | Arguments | Result and limits |
| --- | --- | --- |
| `toggle` | `[monitor]` | Opens the picker on `monitor` (or the compositor default if omitted), or closes it if already open. Starts the daemon automatically when stopped. |
| `open` | `[monitor]` | Opens the picker on `monitor`, or moves an already open picker to `monitor` in place without clearing search text or filters. |
| `close` | none | Hides the picker and unloads grid textures while keeping the background daemon and session Undo stack alive. |
| `refresh` | none | Reloads connected monitors, active wallpapers and the current folder in an open picker. No-op when closed. |
| `start` | none | Starts the background daemon without opening the overlay and waits until both Quickshell IPC and the helper are ready. |
| `stop` | none | Stops the daemon and helper for the current `XDG_RUNTIME_DIR` and `WAYLAND_DISPLAY`. Does not touch instances on other Wayland displays. |
| `status` | none | Prints `running` (exit `0`) or `stopped` (exit `1`). |
| `random` | `[monitor]` | Applies a random decodable wallpaper from the configured folder (no GUI filters) to `monitor` or `all`. Works with the daemon stopped or running; refreshes an open picker on success. Not added to the GUI Undo stack. |
| `apply` | `<monitor\|all> <path> [cover\|contain\|tile]` | Validates and applies `path` (relative paths resolve from the caller's working directory) to `monitor` or all connected monitors. Uses the saved fit mode when omitted. Rejects an explicit empty fit mode `""` or `stretch`. Refreshes an open picker on success. Not added to the GUI Undo stack. |

### Keyboard shortcuts in the picker

Single-letter grid shortcuts require no modifier keys and never fire while a text input has focus. The `/` shortcut allows `Shift` and `Keypad` modifiers so layouts such as Swiss-German (`Shift+7`) and numpad `/` work outside text inputs, while still rejecting `Ctrl`, `Alt` and `Meta`.

| Shortcut | Context | Action |
| --- | --- | --- |
| `/` | Outside text inputs, not peeking | Focus search field and select text |
| `Ctrl+F` | Anywhere, not peeking | Focus search field and select text |
| `Ctrl+L` | Anywhere, not peeking | Open and focus folder path editor |
| Arrow keys or `h`/`j`/`k`/`l` | Grid focused | Move 2D selection cursor (`Up` from top row focuses search) |
| `Home` / `End` / `PgUp` / `PgDn` | Grid focused | Jump to start, end or page of tiles |
| `Enter` | Search focused | Move focus to the grid without applying |
| `Enter` or double-click | Grid focused | Apply highlighted wallpaper to target monitor(s) |
| `F` | Grid focused | Toggle favorite on highlighted wallpaper without applying |
| `R` | Grid focused | Apply random wallpaper from current filtered grid |
| `P` or `Space` | Grid focused | Enter Peek mode to view the live desktop wallpaper |
| `P`, `Space`, `Esc` or any click | Peek mode active | Exit Peek mode and return focus to the prior control |
| `Ctrl+Z` | Outside text inputs, not peeking | Undo last GUI wallpaper change in the current session |
| `Ctrl+R` or `F5` | Anywhere, not peeking | Refresh monitors, active wallpapers and current folder (`Ctrl+R` works even if Hyprland binds `F5` globally) |
| `Esc` | Layered precedence | Exit Peek -> close open dropdown or cancel folder edit -> clear non-empty focused search -> close picker |

## Configuration

### Environment variables

| Variable | Default | Required | Purpose |
| --- | --- | --- | --- |
| `XDG_RUNTIME_DIR` | Session default | Yes | User-owned private directory (`0700`, non-symlink) holding the controller and apply lock files |
| `QS_BIN` | `qs` | No | Quickshell executable used by the controller |
| `QUICKSHELL_WALLPAPER_DIR` | Unset | No | Overrides the initial wallpaper folder ahead of saved preferences and default folders |
| `QUICKSHELL_REDUCED_MOTION` | Unset | No | Set to `1` to disable fade animations in the overlay and Peek mode |
| `XDG_CONFIG_HOME` | `~/.config` | No | Base directory for `quickshell-wallpaper/prefs.json` |
| `XDG_CACHE_HOME` | `~/.cache` | No | Base directory for `quickshell-wallpaper/thumbs/` |
| `WALLPAPER_TRACE` | Unset | No | Set to `1` to enable open-timing logs on stderr and the `snapshot` IPC readout |

### Default folder resolution order

1. `QUICKSHELL_WALLPAPER_DIR`
2. `folder` in `prefs.json`
3. `~/Bilder/02_Bilder/WallPaper`
4. `~/Pictures/Wallpapers`
5. `~/Pictures`

### User preferences (`prefs.json`)

Preferences live at `${XDG_CONFIG_HOME:-~/.config}/quickshell-wallpaper/prefs.json`. They store only browsing settings and never store or restore active wallpapers.

| Key | Allowed values | Default | Purpose |
| --- | --- | --- | --- |
| `folder` | Absolute path string or `null` | `null` | Last confirmed wallpaper directory |
| `recent_folders` | Up to 8 paths, newest first | `[]` | Entries shown in the **Recent** dropdown |
| `subfolders` | `true` or `false` | `false` | Recursive subfolder scanning toggle |
| `sort` | `name`, `mtime`, `resolution`, `aspect` | `name` | Active grid sort order |
| `sort_dir` | `asc` or `desc` | `asc` | Sort direction |
| `fit_mode` | `cover`, `contain`, `tile` | `cover` | Default fit mode for GUI and CLI `apply` |
| `columns` | `3`, `4`, `5` | `4` | Preferred grid column count (clamped on narrow screens) |
| `favorites` | List of canonical file paths | `[]` | Favorited wallpapers |

If `prefs.json` is damaged on disk, the picker falls back to defaults with a status warning and preserves the unreadable file as `prefs.json.damaged` (or `.damaged.1`, `.damaged.2` without overwriting earlier backups) on the next save. If the config directory is unwritable, preferences continue working in memory with a non-blocking warning.

## Data and storage

- Preferences: `${XDG_CONFIG_HOME:-~/.config}/quickshell-wallpaper/prefs.json`. Back up this file if you want to keep your favorites and recent folders.
- Thumbnail cache: `${XDG_CACHE_HOME:-~/.cache}/quickshell-wallpaper/thumbs/`. Contains generated `480x270` JPEG thumbnails capped at 256 MiB and pruned least-recently-used. Safe to delete at any time; thumbnails regenerate on the next open.
- Runtime locks: `${XDG_RUNTIME_DIR}/quickshell-wallpaper.lock` and `${XDG_RUNTIME_DIR}/quickshell-wallpaper-apply.lock`.
- Wallpaper directories: opened strictly read-only. The app never renames, crops, moves or deletes wallpaper files.
- Active wallpapers and Undo history: session-only in memory while the daemon runs. Closing and reopening the picker preserves the in-memory Undo stack (up to 50 entries); stopping the daemon or logging out clears it.

## Security and privacy

- Fully local operation: no network connections, telemetry or external services are used.
- No shell command interpolation: all `hyprctl` and `python3` invocations use argument arrays, and file paths containing `,`, newlines, NUL bytes, leading/trailing whitespace or `/instances` are rejected before reaching `hyprctl`.
- No live desktop config writes: `~/.config/hypr/`, `~/.config/waybar/`, `~/.config/quickshell/` and `~/.config/waypaper/` are never edited.
- Runtime lock protection: both the controller and backend reject unset, relative, symlinked or group/world-writable `XDG_RUNTIME_DIR` directories and create lock files with mode `0600`.

## Limits and troubleshooting

| Symptom or limitation | Explanation | Safe next step |
| --- | --- | --- |
| `hyprpaper IPC error: cannot connect to hyprpaper (is it running?)` | hyprpaper is stopped or its IPC is disabled. | Start hyprpaper with IPC enabled, then click **Retry** in the error banner. |
| `stretch` fit mode is rejected | `hyprpaper 0.8.5` translates `hyprctl`'s `STRETCH` enum to `"fit"`, which its renderer falls back to `cover`. | Use `cover`, `contain` or `tile`. |
| Wallpaper path rejected for comma, whitespace or `/instances` | `hyprctl hyprpaper wallpaper` splits its argument on `,`, trims whitespace and misroutes `/instances`. | Rename the file or directory without commas, leading/trailing spaces or `/instances`, or pick another file. |
| `Cannot apply <file>: image header is unreadable` or image exceeds 100 megapixels | Raster files are checked for a 100 MP cap and fully decoded before `hyprpaper` is called so corrupt files do not produce a black screen. | Repair or replace the image, then click **Retry** in the banner. |
| `F5` switches workspace instead of refreshing | Your Hyprland config binds unmodified `F5` globally before Wayland clients see it. | Use `Ctrl+R` or click the refresh button in the header. |
| Undo restores a pre-session wallpaper with `Cover` instead of its original fit mode | `hyprctl hyprpaper listactive` returns only monitor-to-path pairs and does not expose fit mode or fallback rules. | Reapply the preferred fit mode manually if the pre-session wallpaper used `Contain` or `Tile`. |
| `XDG_RUNTIME_DIR` error on start or apply | `XDG_RUNTIME_DIR` is unset, a symlink or writable by group/others. | Run inside a normal Wayland login session where `XDG_RUNTIME_DIR` is a private `0700` directory owned by your user. |

Health check from a terminal inside Hyprland:

```bash
quickshell-wallpaper status
hyprctl hyprpaper listactive
```

## Further reading

- [README.md](README.md)
- [Development guide](DEVELOPMENT.md)
