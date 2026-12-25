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

## Potential workflows

- Rapid scroll and viewport thumbnail reprioritization across 100+ wallpapers after disk cache eviction.
- Three consecutive helper crashes before `ready` triggering the manual-only `helperGivenUp` state.
