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
| Still formats | `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp` (raster images up to 100 megapixels) |
| GIFs and videos | Optional. `.gif`, `.mp4`, `.webm`, `.mkv` and `.mov` with `gslapper-qsw`. See [GIFs and videos](#gifs-and-videos). |
| Unsupported | `.svg` vectors, animated WebP and APNG, sound, video URLs, an unmodified `gslapper`, `swww`/`swaybg`/`mpvpaper`, `stretch` fit mode on `hyprpaper 0.8.5` |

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

### GIFs and videos

Everything here is optional and is found on the host through `PATH`, also when you run the AppImage.

| Component | Needed for | Without it |
| --- | --- | --- |
| `gslapper-qsw` from [packaging/gslapper](packaging/gslapper/README.md) | Playing GIFs and videos | They are listed but can't be applied |
| GStreamer 1.0 with its base, good, bad and `gst-libav` plugins | Decoding | The player fails to start, and the previous wallpaper stays |
| `ffprobe` | Checking a video before it plays | GIFs play, videos can't be applied |
| `ffmpeg` | Video previews | Videos play without a preview |

`gslapper-qsw` is gSlapper 1.6.0 at commit `42cbc83f66aa49f6709e74e241606cb900ef0e9d` with one patch. Other versions are not supported. The picker accepts the program only if this prints `qsw-exact-v1`:

```bash
gslapper-qsw --qsw-capabilities
```

The patch makes the player compare the whole connector name and exit when its monitor goes away. Upstream gSlapper accepts part of a name, so a player for `eDP-1` also appears on `DP-1` when you dock.

The file extension decides whether a file is listed. Whether it plays depends on the codecs that both FFmpeg and GStreamer have installed. These files are refused before the current wallpaper changes:

- videos that are rotated or mirrored by their metadata, and files with non-square pixels
- videos without a video stream or with a start that can't be decoded
- GIFs above 100 megapixels and videos above 36 megapixels
- paths that are not valid UTF-8, or that take more than 488 bytes as a percent-encoded `file://` URL

Commas are allowed in the path of a GIF or video, unlike in the path of a still. The fit mode must be `cover` or `contain`.

#### What runs, and for how long

hyprpaper keeps showing the still on the `background` layer. Each animated monitor has its own player on the `bottom` layer above it. One supervisor process per Hyprland session owns these players. The picker, the CLI, a checkout and the AppImage all use the same supervisor in a session.

- Closing the picker or running `quickshell-wallpaper stop` ends neither the supervisor nor the animations.
- A new still is set first. The animation above it ends after hyprpaper reports the still.
- A new GIF or video must be playing on the right monitor before the old one ends. If it fails, the previous wallpaper stays.
- `stop-animation` and **Stop animation** show the current still. If another program changed it while the animation covered it, you see the changed one.
- If a player crashes, the still appears. The picker reads the new state on the next refresh or change.
- Unplugging a monitor ends its animation, and plugging it back in does not restart it. Logging out ends everything. [`restore`](#restore) starts the saved animations again.
- The players keep running behind a fullscreen window. There is no automatic pause.
- Widgets on the `bottom` layer share it with the player, so an animation can cover them until you stop it. Use the `top` layer for widgets that must stay visible.

#### Update or go back to stills

Run `quickshell-wallpaper stop-animation` before you update, or before you return to a release without GIF support, which has no command for it. If you update first and see `The running animations belong to another version of Quickshell Wallpaper`, stop all animations with the new version and try again.

To go back to stills only, stop the animations and remove the player. With the install path from the build guide:

```bash
quickshell-wallpaper stop-animation
rm ~/.local/bin/gslapper-qsw
```

No other setting has to be reverted. `hyprpaper.conf`, your login setup and an installed `gslapper` were never changed.

### Restore

`quickshell-wallpaper restore` shows the last saved wallpaper of each connected monitor again. It runs only when you call it. The [README](README.md#restore-wallpapers-at-login) shows how to do that at login. `start`, `open` and a reload of Hyprland or the picker never restore anything.

What is saved:

- Apply, Random, Shuffle All, Undo, Stop animation and the matching commands save each monitor that they confirmed. A failed or unconfirmed change keeps what was saved before.
- A monitor has up to two saved layers, the still and the GIF or video above it, each with its fit mode.
- hyprpaper doesn't report fit modes. A still that another program had set is therefore saved with `cover`.
- Monitors are saved by their exact connector name. An unplugged one stays saved, up to 64 monitors in total.

What `restore` does:

1. It waits up to 15 seconds for hyprpaper, and 2 seconds for saved monitors that are missing.
2. It checks and sets the stills. If hyprpaper refuses one, it tries again within the 15 seconds.
3. It checks and starts the GIFs and videos. If one can't play, the still stays visible.

It exits with status `1` and names each problem if anything could not be restored. It doesn't change the saved wallpapers or the Undo history, so you can fix the problem and run it again. A monitor that you plug in later needs another `restore`.

## Usage reference

### CLI commands (`bin/quickshell-wallpaper`)

| Command | Arguments | Result and limits |
| --- | --- | --- |
| `toggle` | `[monitor]` | Opens the picker on `monitor` (or the compositor default if omitted), or closes it if already open. Starts the daemon automatically when stopped. |
| `open` | `[monitor]` | Opens the picker on `monitor`, or moves an already open picker to `monitor` in place without clearing search text or filters. |
| `close` | none | Hides the picker and unloads grid textures while keeping the background daemon and session Undo stack alive. |
| `refresh` | none | Reloads connected monitors, active wallpapers and the current folder in an open picker. No-op when closed. |
| `start` | none | Starts the background daemon without opening the overlay and waits until both Quickshell IPC and the helper are ready. |
| `stop` | none | Stops the daemon and helper for the current `XDG_RUNTIME_DIR` and `WAYLAND_DISPLAY`. Does not touch instances on other Wayland displays. Animations keep playing. |
| `status` | none | Prints `running` (exit `0`) or `stopped` (exit `1`). |
| `random` | `[--media still\|gif\|video\|all] [monitor]` | Applies a random decodable wallpaper from the configured folder (no GUI filters) to `monitor` or `all`, with the saved fit mode. Picks only stills without `--media`, which must come before the monitor. Works with the daemon stopped or running; refreshes an open picker on success. Not added to the GUI Undo stack. |
| `stop-animation` | `[monitor]` | Ends the GIF or video on `monitor` or `all` and shows the still behind it. Succeeds if none was playing. Works with the daemon stopped and without hyprpaper. Not added to the GUI Undo stack. |
| `restore` | none | Shows the saved wallpapers of the connected monitors again. See [Restore](#restore). Succeeds if nothing was saved. Refreshes an open picker on success. Not added to the GUI Undo stack. |
| `apply` | `<monitor\|all> <path> [cover\|contain\|tile]` | Validates and applies the still, GIF or video at `path` (relative paths resolve from the caller's working directory) to `monitor` or all connected monitors. Uses the saved fit mode when omitted. Rejects an explicit empty fit mode `""` or `stretch`, and `tile` for a GIF or video, also when it is the saved mode. Refreshes an open picker on success. Not added to the GUI Undo stack. |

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
| `HYPRLAND_INSTANCE_SIGNATURE`, `WAYLAND_DISPLAY` | Session default | For GIFs and videos | Identify the session whose animations are controlled. A script or timer started outside the session has to set both |
| `PATH` | Session default | Yes | Where the picker finds `hyprctl` and the optional `gslapper-qsw`, `ffprobe` and `ffmpeg` |
| `QS_BIN` | `qs` | No | Quickshell executable used by the controller |
| `QUICKSHELL_WALLPAPER_DIR` | Unset | No | Overrides the initial wallpaper folder ahead of saved preferences and default folders |
| `QUICKSHELL_REDUCED_MOTION` | Unset | No | Set to `1` to disable fade animations in the overlay and Peek mode |
| `XDG_CONFIG_HOME` | `~/.config` | No | Base directory for `quickshell-wallpaper/prefs.json` |
| `XDG_STATE_HOME` | `~/.local/state` | No | Base directory for `quickshell-wallpaper/wallpapers.json` |
| `XDG_CACHE_HOME` | `~/.cache` | No | Base directory for `quickshell-wallpaper/thumbs/` |
| `WALLPAPER_TRACE` | Unset | No | Set to `1` to enable open-timing logs on stderr and the `snapshot` IPC readout |

### Default folder resolution order

1. `QUICKSHELL_WALLPAPER_DIR`
2. `folder` in `prefs.json`
3. `~/Bilder/02_Bilder/WallPaper`
4. `~/Pictures/Wallpapers`
5. `~/Pictures`

### User preferences (`prefs.json`)

Preferences live at `${XDG_CONFIG_HOME:-~/.config}/quickshell-wallpaper/prefs.json`. They store only browsing settings. The wallpapers for [`restore`](#restore) are in a separate file.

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
- Saved wallpapers: `${XDG_STATE_HOME:-~/.local/state}/quickshell-wallpaper/wallpapers.json`. Delete it to forget them. A damaged file is reported by `restore`, and the next wallpaper change keeps it as `wallpapers.json.damaged` and starts a new one.
- Thumbnail cache: `${XDG_CACHE_HOME:-~/.cache}/quickshell-wallpaper/thumbs/`. Contains generated `480x270` JPEG thumbnails, for GIFs and videos of the first frame, capped at 256 MiB and pruned least-recently-used. Safe to delete at any time; thumbnails regenerate on the next open.
- Runtime locks: `${XDG_RUNTIME_DIR}/quickshell-wallpaper.lock` and `${XDG_RUNTIME_DIR}/quickshell-wallpaper-apply.lock`.
- Animation state: `${XDG_RUNTIME_DIR}/qsw-motion-<id>/`, one private directory per session with the sockets of the supervisor and players. It exists only while the supervisor runs. Don't delete it by hand, because the supervisor could then no longer be reached.
- Wallpaper directories: opened strictly read-only. The app never renames, crops, moves or deletes wallpaper files.
- Undo history: session-only in memory while the daemon runs. Closing and reopening the picker preserves the in-memory Undo stack (up to 50 entries); stopping the daemon or logging out clears it.

## Security and privacy

- Fully local operation: no network connections, telemetry or external services are used.
- Animations: the player gets a private home directory for each launch, so it neither reads mpvpaper settings nor writes gSlapper's saved state. Only processes that the supervisor started are ever ended.
- No shell command interpolation: all `hyprctl`, `python3`, `gslapper-qsw`, `ffprobe` and `ffmpeg` invocations use argument arrays, and paths of stills containing `,`, newlines, NUL bytes, leading/trailing whitespace or `/instances` are rejected before reaching `hyprctl`.
- No live desktop config writes: `~/.config/hypr/`, `~/.config/waybar/`, `~/.config/quickshell/` and `~/.config/waypaper/` are never edited.
- Runtime lock protection: both the controller and backend reject unset, relative, symlinked or group/world-writable `XDG_RUNTIME_DIR` directories and create lock files with mode `0600`.

## Limits and troubleshooting

| Symptom or limitation | Explanation | Safe next step |
| --- | --- | --- |
| `hyprpaper IPC error: cannot connect to hyprpaper (is it running?)` | hyprpaper is stopped or its IPC is disabled. | Start hyprpaper with IPC enabled, then click **Retry** in the error banner. |
| `stretch` fit mode is rejected | `hyprpaper 0.8.5` translates `hyprctl`'s `STRETCH` enum to `"fit"`, which its renderer falls back to `cover`. | Use `cover`, `contain` or `tile`. |
| Wallpaper path rejected for comma, whitespace or `/instances` | `hyprctl hyprpaper wallpaper` splits its argument on `,`, trims whitespace and misroutes `/instances`. | Rename the file or directory without commas, leading/trailing spaces or `/instances`, or pick another file. |
| `Cannot apply <file>: image header is unreadable` or image exceeds 100 megapixels | Raster files are checked for a 100 MP cap and fully decoded before `hyprpaper` is called so corrupt files do not produce a black screen. | Repair or replace the image, then click **Retry** in the banner. |
| `Animated wallpapers need gslapper-qsw, which was not found` although it is installed | The picker has the `PATH` of whatever started it. A picker started at login may not have `~/.local/bin` on it. | Run `quickshell-wallpaper stop`, then `open` from a terminal where `command -v gslapper-qsw` works. For a permanent fix, add the directory to the `PATH` of your Hyprland session. |
| `gslapper-qsw is not a compatible build` | It doesn't report `qsw-exact-v1`, for example because it is a renamed upstream `gslapper`. | [Build it again](packaging/gslapper/README.md) and check `gslapper-qsw --qsw-capabilities`. |
| `gSlapper shows a still picture, because GStreamer has no GIF decoder` | The FFmpeg plugins of GStreamer are missing. | Install `gst-libav`. |
| A video says `not checked` | `ffprobe` is missing, can't decode the codec or took longer than 8 seconds. This says nothing about the file. | Install FFmpeg with that codec, then press `Ctrl+R`. |
| An animation ended by itself | The player crashed or its monitor was disconnected. | Press `Ctrl+R` to update the badges, then apply the file again. |
| `F5` switches workspace instead of refreshing | Your Hyprland config binds unmodified `F5` globally before Wayland clients see it. | Use `Ctrl+R` or click the refresh button in the header. |
| Undo restores a wallpaper from another program with `Cover` instead of its original fit mode | `hyprctl hyprpaper listactive` returns only monitor-to-path pairs and does not expose fit mode or fallback rules. | Reapply the preferred fit mode manually if it used `Contain` or `Tile`. |
| `Not saved for the next login` | The wallpaper changed, but `wallpapers.json` could not be written. | Check the free space and the permissions of the directory in the message, then apply the wallpaper again. |
| `XDG_RUNTIME_DIR` error on start or apply | `XDG_RUNTIME_DIR` is unset, a symlink or writable by group/others. | Run inside a normal Wayland login session where `XDG_RUNTIME_DIR` is a private `0700` directory owned by your user. |

Health check from a terminal inside Hyprland:

```bash
quickshell-wallpaper status
hyprctl hyprpaper listactive
```

`listactive` reports only the stills. If you use GIFs or videos, check the player and tools, and look for the `slapper` layer on each monitor that should play:

```bash
gslapper-qsw --qsw-capabilities
command -v ffprobe ffmpeg
hyprctl layers
```

## Further reading

- [README.md](README.md)
- [Development guide](DEVELOPMENT.md)
