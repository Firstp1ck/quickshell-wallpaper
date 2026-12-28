# Helper wire protocol (version 1)

The picker (`shell.qml` / `App.qml`) starts one resident helper from the repository root and talks to it over stdin and stdout:

```
python3 -u -B -m backend.helper
```

- One JSON object per line in each direction. The helper writes ASCII only: other characters are `\u` escaped, and undecodable bytes in file names appear as lone surrogates (`\udcXX`). Send paths back exactly as received.
- Requests carry `cmd`, events carry `event`. Ignore unknown event names and unknown fields.
- stdout contains only events. Diagnostics go to stderr.
- Closing stdin stops the helper. It cancels scans, drops queued work, lets an apply that already started finish within its deadline, and exits 0.
- The shared examples in `tests/fixtures/protocol/` are validated by `pytest` and loaded by the QML tests.

## Correlation

| Key | Used by | Rule |
| --- | --- | --- |
| `generation` | `scan`, `prioritize`, `scan_*`, `media_ready`, `thumb_ready` | Integer chosen by the picker. Each `scan` needs a value greater than the previous one, starting at 0 or higher. A new scan cancels the old one. Drop events from any other generation, because one may already be in the pipe. |
| `request_id` | `apply`, `random`, `shuffle`, `stop_animation`, `undo`, `apply_result` | String or integer, echoed back. These requests run one after another and are never cancelled by a scan. |
| `id` | `init`, `open`, `refresh`, `set_prefs`, `toggle_favorite` | Optional string or integer, echoed in the answering `state`, `prefs_updated` or `error`. |

## Paths

`path` is always the canonical path (`realpath`) and the only identity of a wallpaper, in scan items, `active`, `favorites` and thumbnails. `display_name` and `rel_path` are for display and describe the entry as found, for example through a symlink.

## Requests

| `cmd` | Fields | Answer |
| --- | --- | --- |
| `init`, `open`, `refresh` | `id?` | `state`. The three are equivalent and re-query monitors, wallpapers and animations. None starts a scan. |
| `scan` | `generation`, `folder?`, `subfolders?`, `include_motion?` | `scan_start`, any number of `scan_chunk`, then `scan_done`; or `scan_error`. Without `folder` the default folder chain is used, without `subfolders` the preference. GIFs and videos are listed only with `include_motion: true`; the default is `false`. |
| `prioritize` | `generation`, `paths` | None. Renders these thumbnails and probes these videos next, in this order. Replaces the previous list. Send only paths that already arrived in a `scan_chunk`. A finished thumbnail whose cache file was evicted is rendered again and answered with another `thumb_ready`; one whose file still exists is not. |
| `apply` | `request_id`, `target`, `path`, `fit_mode` | `apply_result`. `path` can be a still, a GIF or a video |
| `random` | `request_id`, `target`, `candidates`, `fit_mode` | `apply_result`. One wallpaper for the whole target, avoiding what is already shown when possible. Undecodable candidates are skipped until a usable one is found or the time limit is reached; `error` says which of the two ended an unsuccessful search. Send GIFs and videos only if they may be picked; see [Animations](#animations). |
| `shuffle` | `request_id`, `candidates`, `fit_mode` | `apply_result`. A different wallpaper per connected monitor while there are enough. Skips undecodable candidates like `random`. If time runs out after at least one was found, those are applied and `summary` says so. |
| `stop_animation` | `request_id`, `target` | `apply_result`. Ends the animation, which reveals the still below. Succeeds if none was playing, and works without hyprpaper. `all` also ends what is left on a monitor that was disconnected, so `per_monitor` can name one that is not in `monitors`. If the animations could not be queried before, `all` ends every one there is, and `ok` is false unless that was confirmed |
| `undo` | `request_id` | `apply_result` |
| `set_prefs` | `patch`, `id?` | `prefs_updated`, or `error` if any entry is invalid. A patch is applied completely or not at all. |
| `toggle_favorite` | `path`, `id?` | `prefs_updated` |
| `close` | none | None. Cancels the current scan and its thumbnails. Once the helper has processed it, no further event of that generation is written, though some may still be in the pipe. State and Undo stay. Start a new scan on the next open. |

- `target` is `"all"` or the exact name of a connected monitor. `"all"` means the monitors connected when the apply runs.
- `fit_mode` is `"cover"`, `"contain"` or `"tile"`. `"stretch"`, `"fit"` and `"fill"` are rejected because hyprpaper 0.8.5 shows `cover` for them. GIFs and videos do not support `"tile"`.
- Default folder chain: `QUICKSHELL_WALLPAPER_DIR`, the `folder` preference, `~/Bilder/02_Bilder/WallPaper`, `~/Pictures/Wallpapers`, `~/Pictures`. The first existing folder wins.
- After `scan_start` confirms a folder the user chose, store it with `set_prefs {"folder": …}`. This also moves it to the front of `recent_folders`. `scan` itself never changes preferences.

## Events

### `ready`

`protocol_version` (integer). Sent once at startup, before any other event.

### `state`

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string, integer or null | From the request |
| `monitors` | array | See below. If the query failed, the last known list, with `error` set |
| `active` | object or null | Monitor name to the canonical path of what is visible, which is the animation where one plays and otherwise the still; `""` means no wallpaper. A connected monitor that is missing here is unknown, or has no wallpaper as far as hyprpaper reports. Null means nothing is known |
| `animations` | object or null | Monitor name to the canonical path of the GIF or video that plays there; `{}` if none does. A monitor that is missing here has none. A null path means it is unknown whether one is still visible there, so keep offering `stop_animation`. Null instead of the object means the animations could not be queried at all, and then `active` is null too |
| `motion` | object | Whether GIFs and videos can be played, checked anew for each `state`: `available` (boolean), `error` (why not, or `""`) and `video_error` (why videos cannot be played although GIFs can, or `""`), both ready to display |
| `motion_timeout_ms` | integer | Upper limit of any request that involves an animation, for the monitors in this `state`. See [Time limits](#time-limits) |
| `prefs` | object | See Preferences |
| `folder` | string | Folder a `scan` without `folder` would use |
| `undo_depth` | integer | Undo is available when greater than 0 |
| `theme` | object | `scheme`, `source` as in the `theme` event |
| `warning` | string or null | Non-blocking preferences problem |
| `error` | string or null | Failed monitor, hyprpaper or animation query, for the banner with `Retry`. Animation problems start with `Animations: ` |

A monitor has `name`, `focused`, `width`, `height`, `scale`, `transform`, `eff_width`, `eff_height` and `aspect`. The `eff_*` values and `aspect` are swapped for odd `transform` values; use them for fit hints. Sizes are physical pixels.

### `scan_start`, `scan_chunk`, `scan_done`, `scan_error`

All carry `generation`.

- `scan_start`: `folder` (absolute), `display_dir` (home shortened to `~`), `subfolders`.
- `scan_chunk`: `items`, at most 50.
- `scan_done`: `folder`, `total`, `corrupt` (as known so far, so it leaves out videos whose `media_ready` is still to come), `duplicates` (skipped files with an already listed canonical path), `unreadable_dirs`.
- `scan_error`: `folder`, `error`. It normally replaces `scan_start`. If the folder disappears while it is being read, it can follow `scan_start` instead of `scan_done`.

| Item field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Canonical path, unique within a generation |
| `display_name`, `rel_path` | string | File name, and path relative to `folder` |
| `width`, `height` | integer | Displayed size with EXIF rotation applied, for videos also stream rotation and pixel aspect; 0 unless `metadata_state` is `"ready"` |
| `size_bytes` | integer | |
| `mtime_ns` | integer | Exceeds JavaScript's exact integer range. Use it for sorting only |
| `aspect` | number | `width / height`, 4 decimals; 0 if the size is 0 |
| `orientation` | string | `"ultrawide"` (aspect ≥ 2.1), `"landscape"` (≥ 1, so square images count as landscape), `"portrait"`, or `"unknown"` if the size is 0 |
| `corrupt` | boolean | Same as `metadata_state` being `"corrupt"`. No `thumb_ready` follows |
| `thumb_url` | string | Always `""` in version 1. `thumb_ready` supplies it. A string, so the `ListModel` role keeps its type |
| `media_kind` | string | `"still"`, `"gif"` or `"video"` (`.mp4`, `.webm`, `.mkv`, `.mov`), from the file name |
| `metadata_state` | string | `"pending"`: a video that was not probed yet, `media_ready` follows. `"ready"`. `"unavailable"`: the file could not be checked, which says nothing about it. `"corrupt"`: unusable, also for a video file without a video stream |
| `media_error` | string | Why a GIF or video must not be played, ready to display; `""` if nothing is known against it. Always `""` for stills. Can be set when `"ready"`, for a GIF above 100 megapixels or a video above 36 |
| `duration_ms` | integer | 0 if unknown, and always for stills and GIFs |
| `rotation` | integer | Clockwise degrees a player must turn the video; `width` and `height` already include it. 0 for GIFs, and for stills, where EXIF rotation is not reported |
| `mirrored` | boolean | The video's display matrix also flips the picture |
| `sample_aspect` | string | Pixel aspect of a GIF or video, `"1:1"` for square or unknown. For a GIF `width` and `height` are as stored, because image viewers ignore this hint |

Only headers are read here. A still or GIF with damaged pixel data is not marked `corrupt`; its `thumb_ready` carries an `error`.

A GIF or video is a candidate for playback when `metadata_state` is `"ready"` and `media_error` is `""`. Whether the renderer supports its `rotation`, `mirrored` and `sample_aspect` is a separate decision. A missing thumbnail does not matter for playback.

### `media_ready`

`generation`, `path`, and the item fields `width`, `height`, `aspect`, `orientation`, `corrupt`, `metadata_state`, `media_error`, `duration_ms`, `rotation`, `mirrored` and `sample_aspect` with their final values. Sent once for each item that was `"pending"`, unless the generation ends first. It may arrive after `scan_done`.

Videos are probed with the optional host tool `ffprobe`, which also decodes the start of the video stream; damage further in stays unnoticed. Cover art does not count as a video stream. Videos above 36 megapixels are refused. Two videos are handled at a time, with limits of 8 s for the probe and 10 s for the poster. Without `ffprobe`, or when the probe takes too long, the state is `"unavailable"`; a new scan tries again. The helper remembers `"ready"` and `"corrupt"` results while it runs, so a later scan delivers them in the item and sends no `media_ready`.

### `thumb_ready`

`generation`, `path`, `thumb_url` (percent-encoded `file://` URL, `""` on failure), `error` (string or null). Follows the chunk that contains the item and may arrive after `scan_done`. Thumbnails are 480×270 and cropped to fill. For GIFs and videos they show the first frame; video posters need `ffprobe` and `ffmpeg`. A cached poster may be announced before the `media_ready` of its video; otherwise `media_ready` comes first. An evicted thumbnail that was rendered again arrives with the same `thumb_url` as before, so the picker has to reload it explicitly.

### `apply_result`

| Field | Type | Meaning |
| --- | --- | --- |
| `request_id`, `action` | | From the request |
| `ok` | boolean | Every attempted monitor is confirmed, and there was at least one |
| `summary` | string | Ready to display. Says `Assigned` (`Restored` for undo) only for confirmed monitors, and `Stopped the animation on …` where one ended |
| `per_monitor` | array | Empty if the request failed before anything was sent |
| `active` | object or null | As in `state`, read after the action. Always update the badges from it, also when `ok` is false |
| `animations` | object or null | As in `state`, read after the action |
| `undo_depth` | integer | |
| `error` | string or null | Null exactly when `ok` is true |
| `chosen_path` | string or null | The wallpaper to highlight. For `shuffle` the one on the focused monitor, for `stop_animation` and `undo` null |

`per_monitor` entries have `monitor`, `ok`, `status`, `requested_path`, `observed_path`, `fit_mode`, `changed` and `error`. `observed_path` is what is visible afterwards, null if unknown. Where an animation was only ended, `requested_path` and `fit_mode` are null. `status` is one of:

- `confirmed`: the command succeeded, and the request is visible afterwards. For a still, `listactive` shows its path and no animation is on the monitor, not even one that was started for another. For a GIF or video, the compositor lists its layer on this monitor. The only status with `ok: true`.
- `unconfirmed`: the wallpaper changed as requested, but the command failed or timed out, or a part of the request is missing or could not be observed. For a GIF or video this includes a started one whose layer could not be checked.
- `failed`: anything else, such as a GIF or video that runs but is not shown on this monitor.
- `skipped`: only for undo. The monitor is disconnected, the earlier file is missing, corrupt or too large, or the monitor was changed since; paths are null.

#### Time limits

Without animations: 1.5 s per hyprctl call and `max(5.0, 1.5 × monitors + 2.5)` seconds overall, with the last 1.5 s kept for the final query. The monitors are counted before images are decoded and before waiting for the apply lock, so both get the scaled limit; monitors that appear during the wait extend it. Decoding runs in a separate process that is killed when only the last 1.5 s are left. The request then fails with an `error` that names the time limit or the slow file, and nothing is changed. Use the overall limit plus 3 s as the picker's safety timeout.

With animations: `motion_timeout_ms`, which includes checking the files, the wait for the apply lock and all monitors. Use it plus 3 s as the safety timeout for a request that sends a GIF or video, for `stop_animation`, for `undo`, and for every request while `animations` is null or not empty. The helper picks the limit by what it finds, so a longer safety timeout never slows an ordinary request down.

The apply lock is a file in `XDG_RUNTIME_DIR`. If that is unset or not a directory owned by the user, every apply fails with an `error` saying so.

#### Animations

GIFs and videos are played by the optional `gslapper-qsw` above the still, which hyprpaper keeps showing below. They outlive the picker and the helper.

- A still replaces an animation: it is set first, and the animation ends once hyprpaper reports the new still. If setting it fails, the animation stays. If the animation does not end, the monitor is `failed` although the still was set below it.
- A GIF or video leaves the still alone. If it cannot be started, what was visible stays.
- `random` and `shuffle` leave out candidates that cannot be shown now: GIFs and videos with `fit_mode` `"tile"` or without the renderer, videos without `ffprobe`, and stills while hyprpaper cannot be queried. They fail with the reason if nothing is left. A `shuffle` may mix all kinds.
- Results are per monitor. One that fails does not affect the others.
- While it is unknown whether an ending animation is still visible, its monitor is null in `animations` and missing in `active`, `error` of `state` says why, and nothing on it is `confirmed`.

#### Undo

The stack lives in the helper's memory, holds 50 entries and survives closing the picker. An entry contains each targeted monitor whose `listactive` path changed, also after a partial failure or timeout. Therefore:

- Applying the same wallpaper with another fit mode adds no entry, because `listactive` does not report fit modes.
- A monitor that ends up without any wallpaper counts as changed, so its earlier one can be restored.
- A monitor that had no wallpaper before is not recorded, because there is nothing to restore.
- Wallpapers from before the session are restored with their [saved](../TECHNICAL.md#restore) fit mode, or with `cover` if this still was not saved.
- After an undo only connected monitors that still show the wrong wallpaper stay on the stack for a retry. Skipped monitors are dropped, also when no monitor is connected at all. If time runs out while the earlier files are checked, the whole entry stays.

With animations an entry holds both layers of a monitor, the still and the animation, and also records a change of the animation's fit mode. Such a monitor follows these rules instead, also if a still replaced an animation that had failed or whose state was unknown:

- Undo restores the earlier animation, the earlier still below it, or both. It touches the still only if this helper changed it and nobody else has since, so a wallpaper set by another program stays, also one that appears while the earlier animation starts or right after this helper changed the still.
- If the visible wallpaper was changed since, or the animation that Undo would end has already ended, the monitor is `skipped` and dropped.
- It is `failed` and stays for a retry if the renderer or `ffprobe` is missing, a check takes too long, or the state is unknown. If only one layer could be restored, the retry covers the other one. An animation counts as restored only once its layer is seen on the monitor. The retry starts one again that runs without being shown, unless the still was changed since.
- If the earlier GIF or video can never be shown again, or an unusable still is all that is left to restore, the monitor is `skipped`, and the next Undo goes back to the wallpaper before that.

### `prefs_updated`

`id`, `prefs`, `warning` (string or null, for example when the config directory is not writable and preferences only live in memory, or when damaged stored values were reset to their defaults). The damaged file is kept as `prefs.json.damaged` at the next save.

### `theme`

`scheme` (`"dark"` or `"light"`) and `source`. `"portal"` means an explicit system preference. `"fallback"` means no preference or no portal; only then may the picker consult `Qt.styleHints`. Sent once at startup and again on portal changes. An unreadable portal value repeats the last valid theme.

### `error`

`code`, `message`, and `cmd`, `id`, `generation`, `request_id` from the request (null if absent or of the wrong type). Codes: `bad_request`, `unknown_command`, `internal`. An apply request with a valid `request_id` always gets an `apply_result` instead, so the applying state can end.

## Preferences

| Key | Values | Default |
| --- | --- | --- |
| `folder` | string or null | null |
| `recent_folders` | up to 8 strings, newest first | `[]` |
| `subfolders` | boolean | false |
| `sort` | `name`, `mtime`, `resolution`, `aspect` | `name` |
| `sort_dir` | `asc`, `desc` | `asc` |
| `fit_mode` | `cover`, `contain`, `tile` | `cover` |
| `columns` | 3, 4, 5 | 4 |
| `favorites` | canonical paths | `[]` |

Active wallpapers are never stored.
