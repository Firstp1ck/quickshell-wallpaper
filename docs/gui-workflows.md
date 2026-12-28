# GUI Workflows — `quickshell-wallpaper`

## Workflows found

- Open picker via `quickshell-wallpaper toggle`, browse thumbnails, and close via `Esc` or outside-scrim click (while drag-out from card keeps it open).
- Open picker on a second monitor via `quickshell-wallpaper open <monitor>` while already open, keeping entered search text and moving the overlay in place.
- Search wallpapers with `/` (including `Shift+7` on `ch` layout) or `Ctrl+F`, filter by Favorites / Orientation / Subfolders, sort by Name / Newest / Resolution / Aspect Match, and clear filters from the no-match state.
- Highlight a wallpaper with single-click or keyboard arrows / `h/j/k/l` to inspect resolution, aspect fit hint, size, and active badges in the Inspector Strip, then apply via `Enter` / double-click / `Apply` with chosen target monitor (`All`, `Virtual-1`/`DP-1`, `HEADLESS-2`/`DP-2`) and fit mode (`Cover`, `Contain`, `Tile`).
- Recover from invalid wallpaper apply attempts (corrupt image, comma in filename, or `hyprpaper` stopped) without false `Assigned` confirmation and retry cleanly once recovered.
- Apply a random wallpaper (`R` / `Random`) avoiding the currently active wallpaper, or assign distinct wallpapers per monitor (`Shuffle All`), and run headless CLI `quickshell-wallpaper random` and `apply`.
- Enter Peek mode (`P`, `Space`, or `Peek` button) to inspect the live wallpaper behind the overlay with hidden controls disabled and return cleanly via click, `P`, `Space`, or `Esc` with prior focus and scroll preserved.
- Undo a session wallpaper change (`Ctrl+Z` or `Undo` button), including after closing and reopening the picker, and handle disconnected monitors or missing prior files cleanly.
- Switch wallpaper folders via the folder bar / `Ctrl+L` / Recent dropdown, recover from an invalid folder path or `Esc`-cancelled folder change, and toggle Favorites (`F` or star icon) without applying.
- Switch system color scheme via XDG portal between dark (`1`) and light (`2`) while the picker is open, updating all semantic surfaces atomically.
- Adapt layout cleanly on narrow / fractionally scaled monitors (`960×540` and `800×450` logical) with clamped bounds, wrapped controls, and compact orientation dropdown.
- Recover from a backend helper crash via 3-second automatic reconnect or immediate `Retry` without losing keyboard usability.

## Workflows tested

| Workflow | Evaluation |
| --- | --- |
| Open picker, verify thumbnails/active badge/dedup, drag-out non-dismiss, scrim click and Esc dismiss | PASS |
| Search (`/` and `Ctrl+F`), no-match Clear filters, Esc clear-search precedence, Subfolders, Orientation filters and Sort | PASS |
| Single-click inspect, Apply with Cover/Contain/Tile, corrupt/comma rejection, and `hyprpaper` outage recovery | FIXED |
| Peek mode entry (`P`/Space/button), key swallowing, hidden-control click isolation and focus restore | PASS |
| Session Undo across close/reopen (`Ctrl+Z` / button) and empty-stack disable | PASS |
| Multi-monitor Refresh, `open <otherMonitor>` search preservation, Random, Shuffle All, disconnect Undo and CLI `random`/`apply` | FIXED |
| Folder switching (`Ctrl+L`), invalid-folder recovery, Recent folder return and Favorites persistence | FIXED |
| Live XDG portal dark/light color-scheme switch while picker is open | PASS |
| Narrow / fractionally scaled monitor layout (`960×540` and `800×450` logical) with compact controls and clamped dropdowns | PASS |
| Backend helper crash recovery (`pkill -9` -> auto-reconnect and immediate manual `Retry`) | PASS |

## Animated wallpapers

These passed with the real picker in an isolated session with Hyprland 0.57.2, hyprpaper 0.8.5 and the patched gSlapper 1.6.0:

- Open the picker, change from a GIF to a video, use Peek, move the picker to the other monitor, reopen it and press Undo.
- Stop the picker, then end the animation with `quickshell-wallpaper stop-animation`.
- Play an animation with a panel and a widget on the `top` layer. Both stayed visible. A widget that was already on the `bottom` layer was covered and came back after the stop.
- Use a fullscreen window while an animation plays.

A Wayland trace showed that the player has an empty pointer region, so it should not take clicks. Physical clicks on the desktop were not tested.

The table lists the full set of checks. A row has not passed as a whole unless everything in it is named above. Use a disposable Hyprland session with two outputs, hyprpaper, `gslapper-qsw`, FFmpeg and generated test clips, and add the result here after a run.

| Workflow | Expected result |
| --- | --- |
| Browse a folder with stills, GIFs and videos, then switch **Media** between its four choices | Tiles appear before videos are checked. Previews, sizes and durations follow |
| Apply a GIF to one output and a video to the other, with Cover and Contain | Each plays only on its output, without sound. Badges match |
| Select a GIF while the fit mode is Tile, a rotated video and an audio-only file | Apply is refused with a reason. The wallpaper stays |
| Replace still, GIF and video with each other, including a file that fails to start | The earlier wallpaper stays until the new one is visible, also after a failure |
| **Stop animation** on one output, then Undo | The still appears on that output only. Undo starts the animation again |
| Apply a GIF over still A, then still B, and press Undo twice | The GIF returns first, then A |
| Change the still with `hyprctl hyprpaper wallpaper` while a GIF covers it, then stop the GIF | The changed still appears |
| **Random** and **Shuffle All** with the default list, then with GIFs, Videos and Mixed | Only stills by default, then only the chosen kinds |
| Close the picker, run `quickshell-wallpaper stop`, then `stop-animation` | The animation plays on until `stop-animation` |
| Play on `eDP-1`, connect `DP-1`, then unplug and replug `eDP-1` | Nothing plays on `DP-1`. The animation ends with the unplug and doesn't return |
| End a player with `kill` | The still appears. Badges are correct after a refresh |
| Start a GIF with the AppImage and stop it from a checkout | Both control the same animation |
| Set a still on one output and a GIF over a still on the other, log out and in with `restore` in the autostart | Both return with their fit modes. Without `gslapper-qsw` the still of the second output appears |
| Remove `gslapper-qsw`, `ffprobe` and `ffmpeg` from `PATH` one at a time | Stills keep working, and the picker names the missing tool |
| Use panels, desktop clicks, a fullscreen window and Peek while a video plays | Panels and clicks work as before, and Peek shows the video |

## Potential workflows

- Rapid scroll and viewport thumbnail reprioritization across 100+ wallpapers after disk cache eviction.
- Three consecutive helper crashes before `ready` triggering the manual-only `helperGivenUp` state.
