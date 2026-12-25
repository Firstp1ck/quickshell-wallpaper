# quickshell-wallpaper

A keyboard-first wallpaper picker for Hyprland built with Quickshell and hyprpaper, designed to replace Waypaper with fast browsing, per-monitor targeting, Peek mode and session undo.

> **Session-only wallpaper state**: `quickshell-wallpaper` applies wallpapers through `hyprpaper` IPC and never writes `~/.config/hypr/hyprpaper.conf` or restores wallpapers after a reboot. Because `hyprpaper 0.8.5` maps IPC `stretch` requests back to `cover`, only `Cover`, `Contain` and `Tile` are offered.

**[Quick start](#quick-start)** · [General usage](#general-usage) · [Technical reference](TECHNICAL.md) · [Development guide](DEVELOPMENT.md)

## Supported platforms

| Environment | Compatibility |
| --- | --- |
| Compositor | Hyprland 0.57.x (tested on 0.57.2) |
| Shell runtime | Quickshell 0.3.x (tested on 0.3.2) |
| Wallpaper daemon | hyprpaper 0.8.x with `ipc = true` (tested on 0.8.5) |
| Helper runtime | Python 3.10+ with Pillow and PyGObject (`gi`), plus `bash` and `flock` |

## Quick start

### Run from the repository

Make sure `hyprpaper` is running with `ipc = true` in `~/.config/hypr/hyprpaper.conf`, and that `quickshell`, `hyprctl`, `python3`, `python-pillow` and `python-gobject` are installed. Nothing in `~/.config/hypr` is modified automatically.

Start the background daemon and open the picker on the active monitor:

```bash
~/Github/quickshell-wallpaper/bin/quickshell-wallpaper start
~/Github/quickshell-wallpaper/bin/quickshell-wallpaper toggle
```

To make the command available on your `PATH`, add a symlink:

```bash
ln -s ~/Github/quickshell-wallpaper/bin/quickshell-wallpaper ~/.local/bin/quickshell-wallpaper
```

### Add a Hyprland 0.57 Lua keybind

An optional snippet lives at [hypr/wallpaper.lua](hypr/wallpaper.lua). It binds `SUPER + SHIFT + ALT + W` by default so it does not collide with an existing Waypaper shortcut, and starts the background daemon on Hyprland login.

Back up your Hyprland config before editing it, then load the snippet from `~/.config/hypr/hyprland.lua`:

```lua
_G.QUICKSHELL_WALLPAPER = { keys = "SUPER + SHIFT + ALT + W" }
dofile(os.getenv("HOME") .. "/Github/quickshell-wallpaper/hypr/wallpaper.lua")
```

Set `keys` to your Waypaper binding only after removing the old Waypaper rule, because Hyprland executes every binding registered on the same key combination.

### Try your first wallpaper change

By default, the picker checks `QUICKSHELL_WALLPAPER_DIR`, then your saved folder, then `~/Bilder/02_Bilder/WallPaper`, `~/Pictures/Wallpapers` and `~/Pictures`. Supported formats are `.png`, `.jpg`, `.jpeg`, `.webp` and `.bmp`.

1. Run `bin/quickshell-wallpaper toggle`. The overlay opens centered on the current monitor, showing thumbnails and a green monitor badge on each currently active wallpaper.
2. Press `/` or `Ctrl+F` and type part of a file name to filter the grid, then press `Enter` to move focus to the grid.
3. Move with the arrow keys or `h`, `j`, `k` and `l`. The bottom inspector bar updates with resolution, aspect match against the target monitor and file size without changing your wallpaper.
4. Pick a target monitor (`All` or a specific output) and fit mode (`Cover`, `Contain` or `Tile`), then press `Enter` or double-click a tile. The status line confirms the assignment after `hyprctl hyprpaper listactive` verifies it.
5. Press `P` or `Space` to peek at the live desktop behind the picker, then press `P`, `Space`, `Esc` or click anywhere to return.
6. Press `Ctrl+Z` to undo the change back to the previous wallpaper, or press `Esc` or click the outer backdrop to close the picker.

### Stop and remove

Stop the background daemon and helper process:

```bash
~/Github/quickshell-wallpaper/bin/quickshell-wallpaper stop
```

Stopping the picker does not remove your current desktop wallpaper. To remove optional user data and cached thumbnails:

```bash
rm -f ~/.local/bin/quickshell-wallpaper
rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/quickshell-wallpaper" "${XDG_CONFIG_HOME:-$HOME/.config}/quickshell-wallpaper"
```

## General usage

### Switch folders and manage favorites

Press `Ctrl+L` or click the folder bar to enter a new directory path. When you switch away from a folder, the previous folder is added to the **Recent** dropdown so you can switch back in two clicks. Toggle **Subfolders** to include nested directories.

Press `F` or click the star icon on a tile to mark a wallpaper as a favorite without applying it. Click **Favorites** in the filter bar to view only favorited wallpapers.

### Random wallpapers and multi-monitor shuffle

Press `R` or click **Random** to apply a random wallpaper from the currently filtered grid, avoiding the wallpaper already active on the target monitor when another choice exists. When two or more monitors are connected and **Target** is `All`, click **Shuffle All** to assign a different wallpaper to each monitor, then press `Ctrl+Z` if you want to revert all of them at once.

You can also trigger changes from scripts or keybinds even when the picker is closed:

```bash
quickshell-wallpaper random
quickshell-wallpaper apply DP-1 ~/Pictures/Wallpapers/night.png contain
```

### Filter, sort and refresh

Use the filter bar to switch between **Any**, **Landscape**, **Portrait** and **Ultrawide** aspect ratios, and sort by **Name**, **Newest**, **Resolution** or **Aspect Match**. Press `Ctrl+R` or click the refresh button to reload connected monitors, active wallpapers and the current folder after plugging in a display or adding files.

### Dark and light appearance

The picker matches Waybar and the Quickshell desktop theme in dark mode by default, and follows live XDG Desktop Portal `org.freedesktop.appearance` `color-scheme` changes automatically.

## Next steps

- Read [TECHNICAL.md](TECHNICAL.md) for all CLI commands, environment variables, preference keys, storage paths and troubleshooting.
- Read [DEVELOPMENT.md](DEVELOPMENT.md) for architecture, the helper wire protocol, local checks and test suites.
