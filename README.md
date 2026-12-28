# quickshell-wallpaper

A keyboard-first wallpaper picker for Hyprland. Browse and filter thumbnails in Quickshell, apply wallpapers per monitor through hyprpaper, and use Peek to see the desktop or Undo to revert a change. GIFs and videos work too if you build the optional [motion renderer](#gifs-and-videos).

The picker remembers the last wallpaper of each monitor. To see it again after a login, [add `restore` to your Hyprland autostart](#restore-wallpapers-at-login). The picker never changes `hyprpaper.conf` or your Hyprland configuration.

**[Quick start](#quick-start)** · [General usage](#general-usage) · [Technical reference](TECHNICAL.md) · [Development guide](DEVELOPMENT.md) · [MIT license](LICENSE)

![Quickshell wallpaper picker in dark mode with eight illustrated wallpapers and badges for two monitors](docs/images/wallpaper-picker.png)

## Supported platforms

| Environment | Compatibility |
| --- | --- |
| Compositor | Hyprland 0.57.x (tested on 0.57.2) |
| Shell runtime | Quickshell 0.3.x (tested on 0.3.2) |
| Wallpaper daemon | hyprpaper 0.8.x with `ipc = true` (tested on 0.8.5) |
| Helper runtime | Python 3.10+ with Pillow, plus Bash, GNU coreutils, `grep` and `flock` |
| GIFs and videos | Optional `gslapper-qsw`, a patched gSlapper 1.6.0 that you build yourself, with GStreamer 1.0 and `gst-libav`. Videos also need `ffprobe`, and `ffmpeg` for previews |
| Live theme switching | Optional PyGObject (`gi`) and an XDG Desktop Portal that provides the system color scheme |

## Quick start

### Run the AppImage

On x86_64 Linux, download the `.AppImage` and its `.sha256` file from the repository's GitHub Releases page. The AppImage includes the picker and its helper. Install the runtime dependencies listed above on your Hyprland system. The motion renderer, its codecs and FFmpeg are not in the AppImage either, so GIFs and videos need the same [setup](#gifs-and-videos).

From the download directory, substitute the filename of your release for this example.

```bash
appimage=quickshell-wallpaper-v0.1.0-x86_64.AppImage
sha256sum --check "$appimage.sha256" && chmod +x "$appimage" && "./$appimage"
```

If FUSE is unavailable, launch with `"./$appimage" --appimage-extract-and-run`. The same CLI commands work with the AppImage, including `toggle` for a keybind. Before you replace an older build, run its `stop-animation` if a GIF or video is playing, then `stop`.

On first run the AppImage copies its files to `${XDG_DATA_HOME:-$HOME/.local/share}/quickshell-wallpaper/appimages/` so the daemon can keep running after it exits. After stopping the daemon, you can remove these copies separately from your [preferences and thumbnail cache](TECHNICAL.md#data-and-storage).

### Run from the repository

On Arch Linux, the runtime packages are `hyprland` (for `hyprctl`), `quickshell` (for `qs`), `hyprpaper` and `python-pillow`. Install `python-gobject` if you want the picker to follow your system theme.

From a terminal in Hyprland, check that [hyprpaper IPC](https://wiki.hypr.land/0.56.0/hypr-ecosystem/hyprpaper/#ipc) answers. If it cannot connect, make sure hyprpaper is running and IPC is enabled in `~/.config/hypr/hyprpaper.conf`.

```bash
hyprctl hyprpaper listactive
```

Download or clone the repository, open a terminal at its root, then run the picker. The checkout contains the launcher, QML files and Python helper, so keep them together.

```bash
./bin/quickshell-wallpaper open
```

`open` starts the background process if needed. Hyprland chooses the monitor. To run `quickshell-wallpaper` from any directory, make sure `~/.local/bin` is on your `PATH` and add a symlink from the repository root.

```bash
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/bin/quickshell-wallpaper" "$HOME/.local/bin/quickshell-wallpaper"
```

### Add a Hyprland 0.57 Lua keybind

The optional [hypr/wallpaper.lua](hypr/wallpaper.lua) snippet starts the daemon at login and binds `SUPER + SHIFT + ALT + W` to toggle the picker on the monitor under the pointer.

Back up `~/.config/hypr/hyprland.lua` before editing it. Set `checkout` to your repository's absolute path and add this to the config.

```lua
local checkout = os.getenv("HOME") .. "/src/quickshell-wallpaper"
dofile(checkout .. "/hypr/wallpaper.lua")
```

See the [Lua setup reference](TECHNICAL.md#hyprland-057-lua-integration) to choose a different key combination. Remove an existing binding before reusing its shortcut.

### Restore wallpapers at login

Every wallpaper you set with the picker or its commands is saved for its monitor, including the fit mode, a GIF or video and the still below it. Nothing is restored by itself, also not when the picker starts. Add the command to your `hyprland.lua` if you want that, with the absolute path of your checkout. hyprpaper has to be started at login too.

```lua
local checkout = os.getenv("HOME") .. "/src/quickshell-wallpaper"
hl.on("hyprland.start", function()
    hl.exec_cmd("'" .. checkout .. "/bin/quickshell-wallpaper' restore")
end)
```

With the AppImage, use its absolute path followed by `restore`. Remove other commands that set a wallpaper at login, because the last one wins. If a file or the motion renderer is missing, the other wallpapers are still restored, and your saved choice stays for the next try. See the [details](TECHNICAL.md#restore).

### Try your first wallpaper change

The picker looks for wallpapers in [your configured or default folders](TECHNICAL.md#default-folder-resolution-order). Press `Ctrl+L` to choose a folder if the grid is empty. Supported still formats are `.png`, `.jpg`, `.jpeg`, `.webp` and `.bmp`. The grid also lists `.gif`, `.mp4`, `.webm`, `.mkv` and `.mov`, which need the [motion renderer](#gifs-and-videos) to play.

1. Open the picker. A green monitor badge marks each active wallpaper.
2. Press `/` or `Ctrl+F` and type part of a file name to filter the grid, then press `Enter` to move focus to the grid.
3. Move with the arrow keys or `h`, `j`, `k` and `l`. The bottom inspector bar updates with resolution, aspect match against the target monitor and file size without changing your wallpaper.
4. Pick a target monitor (`All` or a specific output) and fit mode (`Cover`, `Contain` or `Tile`), then press `Enter` or double-click a tile. The status line confirms the assignment after hyprpaper reports the new wallpaper.
5. Press `P` or `Space` to peek at the live desktop behind the picker, then press `P`, `Space`, `Esc` or click anywhere to return.
6. Press `Ctrl+Z` to undo the change back to the previous wallpaper, or press `Esc` or click the outer backdrop to close the picker.

### Stop and remove

From the repository root, stop the background daemon and helper. Stills stay in place, and a GIF or video also keeps playing after `stop`. Run `stop-animation` as well if you want to end it.

```bash
./bin/quickshell-wallpaper stop-animation
./bin/quickshell-wallpaper stop
```

If you enabled the Lua snippet, remove its `dofile(...)` line from `hyprland.lua`. If you created the command symlink, remove it before deleting the checkout.

```bash
rm "$HOME/.local/bin/quickshell-wallpaper"
```

To remove the thumbnail cache, the saved wallpapers and preferences, see [where the picker stores its data](TECHNICAL.md#data-and-storage). Deleting the preferences also removes your favorites and recent folder list.

## General usage

### Switch folders and manage favorites

Press `Ctrl+L` or click the folder bar to enter a new directory path. When you switch away from a folder, the previous folder is added to the **Recent** dropdown so you can switch back in two clicks. Toggle **Subfolders** to include nested directories.

Press `F` or click the star icon on a tile to mark a wallpaper as a favorite without applying it. Click **Favorites** in the filter bar to view only favorited wallpapers.

### GIFs and videos

GIFs and videos loop without sound on the monitors you choose. A separate player, `gslapper-qsw`, shows them above your still wallpaper. Stills work without it.

1. Clone the repository if you use the AppImage, because the build files are only there. [Build `gslapper-qsw`](packaging/gslapper/README.md) and put it on your `PATH`. If you had to change `PATH` for this, restart the picker from a terminal that has the new value: run `quickshell-wallpaper stop`, then `quickshell-wallpaper open`. A running picker keeps the old one. An unmodified `gslapper` is not accepted, because it can also draw on another monitor with a similar name. For example, `eDP-1` also matches `DP-1`.
2. Install FFmpeg if you want videos. The picker uses `ffprobe` to check a video before it plays and `ffmpeg` to draw its preview. On Arch Linux both are in the `ffmpeg` package.
3. Press `Ctrl+R` in the picker. Select a GIF or video, choose `Cover` or `Contain` and press `Enter`. If the file can't be played, the bar at the bottom says why.

Use the **Media** list to show only stills, GIFs or videos. Each monitor can play its own file, and Undo also works between stills, GIFs and videos.

Click **Stop animation** to end what plays on the target monitor and show the still behind it. An animation keeps playing when you close or stop the picker. It ends when you log out or unplug the monitor, and it doesn't start again by itself. Run `quickshell-wallpaper restore` to bring it back, or [run that at login](#restore-wallpapers-at-login).

A GIF or video can cover desktop widgets that use the `bottom` layer, because the player uses it too. They are visible again after you stop the animation. Put widgets that must stay visible on the `top` layer.

`Tile` works only with stills. Rotated or mirrored videos, files with non-square pixels and videos without a picture are refused, because the player would show them wrongly. See the [full list of limits](TECHNICAL.md#gifs-and-videos).

### Random wallpapers and multi-monitor shuffle

Press `R` or click **Random** to apply a random wallpaper from the currently filtered grid, avoiding the wallpaper already active on the target monitor when another choice exists. When two or more monitors are connected and **Target** is `All`, click **Shuffle All** to assign a different wallpaper to each monitor, then press `Ctrl+Z` if you want to revert all of them at once.

Both pick only stills at first. Choose **GIFs**, **Videos** or **Mixed** in the list beside **Random** to change that until you close the picker.

From the repository root, you can also change wallpapers when the picker is closed. Use `quickshell-wallpaper` in scripts or keybinds if you added the symlink.

```bash
./bin/quickshell-wallpaper random
./bin/quickshell-wallpaper random --media gif DP-1
./bin/quickshell-wallpaper apply DP-1 ~/Pictures/Wallpapers/night.png contain
./bin/quickshell-wallpaper apply DP-1 ~/Pictures/Wallpapers/rain.mp4 cover
./bin/quickshell-wallpaper stop-animation DP-1
./bin/quickshell-wallpaper restore
```

Without `--media`, `random` picks only stills, so existing keybinds behave as before.

### Filter, sort and refresh

Use the filter bar to switch between **Any**, **Landscape**, **Portrait** and **Ultrawide** aspect ratios, and sort by **Name**, **Newest**, **Resolution** or **Aspect Match**. Press `Ctrl+R` or click the refresh button to reload connected monitors, active wallpapers and the current folder after plugging in a display or adding files.

### Dark and light appearance

The picker follows the color scheme reported by the XDG Desktop Portal when PyGObject is available. Otherwise it uses the Qt color scheme, with dark as the default.

## Next steps

- Read [TECHNICAL.md](TECHNICAL.md) for all CLI commands, environment variables, preference keys, storage paths and troubleshooting.
- Read [DEVELOPMENT.md](DEVELOPMENT.md) for architecture, the helper wire protocol, local checks and test suites.

## License

[MIT](LICENSE)
