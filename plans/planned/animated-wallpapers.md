# Animated wallpapers in Quickshell Wallpaper

**Status** · Council approved the design. Playback and coordinator checks are in progress. Distribution and final reviews remain pending.

## Goal

Browse stills, GIFs, and videos in the existing gallery and apply them to one monitor or all connected monitors. GIFs and videos loop silently. Active badges reflect what each monitor is showing, and Undo works across media types and partial failures.

Keep hyprpaper for stills, including BMP and Tile. Use one optional motion renderer per animated monitor. Keep assignments session-only and preserve the existing login setup. Use gSlapper for both GIFs and videos.

## Renderer decision

The picker skips GIFs and videos today. Selecting either should start gSlapper only on the requested outputs. The user chose gSlapper, superseding the earlier mpvpaper recommendation. Keep the host dependency optional. If it is missing or cannot safely target a monitor, explain the reason and leave the current wallpaper in place.

Target [gSlapper v1.6.0](https://github.com/Nomadcxx/gSlapper/tree/42cbc83f66aa49f6709e74e241606cb900ef0e9d). The [output matcher](https://github.com/Nomadcxx/gSlapper/blob/v1.6.0/src/output_metadata.c) accepts substrings of the selector. For example, eDP-1 also selects DP-1. A preflight check cannot prevent a new output from matching after launch. The user prioritized reliable multi-monitor support. Enforce exact connector matching inside the renderer, including on every hotplug.

Provide a small source patch and reproducible local build recipe for the pinned tag in packaging/gslapper. Build a separate optional gslapper-qsw executable with libsystemd. Do not replace the system player, ship an upstream binary or build at app startup. Verify the source revision and document patch provenance and licensing. Add a capability probe that exits before connecting to Wayland and returns an exact versioned marker. Accept only that capability for motion. Stock 1.6.0 alone gets a setup diagnostic. Keep stills working without either binary.

In the dedicated picker launch mode require a nonempty exact wl_output.name equal to the requested connector. Ignore descriptions and reject wildcard selectors. Preserve upstream behavior outside this mode and keep all upstream tests intact. Bind each launch to one output lifetime. Once it disappears, exit instead of binding a replugged output. Supervise removal independently. Check the actual patched matcher with eDP-1/DP-1, DP-10/DP-1, identical descriptions, absent names and wildcards. In the disposable compositor, add an overlapping connector during playback and record layer events and pixels. Recheck topology and owned layers before commit. Fail individual unsafe targets without changing successful outputs.

The [player](https://github.com/Nomadcxx/gSlapper/blob/v1.6.0/src/main.c) prefixes raw paths with file:// and limits query responses to 512 bytes. Pass a percent-encoded absolute local file URI and verify exact round-trip including the final newline. Reject invalid or oversized requests before launch. Preserve the canonical path separately for gallery identity. Use a private IPC socket, --no-save-state and explicit no-audio loop options. Test the actual fit mappings with pixels.

## 0. Prove the renderer contract

Use a disposable Hyprland 0.57.2 / hyprpaper 0.8.5 session. Record exact renderer, distro package, media libraries, compositor, and GPU versions. Run stays within the session and only uses generated fixtures. First build and test the exact-match renderer. Save trial results before starting the adapter. Repeat the stress test with the integrated app.

- Exercise GIF, single-frame GIF, MP4, WebM, MKV, and MOV. Confirm that multi-frame fixtures visibly advance and loop, and that one-frame GIFs stay visible. Use fixtures with an audio track to verify silence. Check Cover and Contain on normal, rotated, and fractionally scaled outputs. Compare a rotated phone clip and a non-square-pixel video with reference posters. If gSlapper displays either incorrectly, explain the unsupported metadata and exclude affected files from Apply, Random and Shuffle.
- Require a live owned child, a fresh pipeline PLAYING signal from that launch (--systemd with a dedicated private NOTIFY_SOCKET), a complete matching playing/video query and a mapped layer belonging to that PID on exactly the target output. Bound startup and continuously drain any logging. Query derives status from the pause flag. It cannot prove decoding. Reject image fallback for GIFs. Verify gst-libav demux and decode support, video stream presence and visible progress in the trial. Test whether single-frame GIFs satisfy this contract. Record incompatible cases before proceeding.
- Start on the background layer. Verify its ordering against hyprpaper on the target version using layer data and pixels, including an external hyprpaper reapply of the same file. If background ordering cannot reliably identify the visible owner, try the bottom layer and check that panels, desktop widgets, clicks, fullscreen and Peek still behave correctly. Adopt one verified rule. In background mode an external still that covers motion wins. In bottom mode a change behind motion updates the base and is revealed when motion stops.
- Verify bad codecs, failed starts, bad paths, stale sockets, hotplug and replug, renderer crash, session exit, and two different wallpapers at once. Check long filenames, spaces, commas, percent signs, hash signs and Unicode. Any unexpected layer on a second monitor fails the trial. Reject requests involving path encodings the renderer cannot round-trip.
- Run short isolated stress tests on two Hyprland outputs as requested. Bound each run to five minutes. Alternate GIF and video on both outputs for ten replacement cycles, including a failed replacement, independent Stop, disconnect and replug. Sample startup and shutdown latency, process count, RSS, CPU and available GPU counters. Check for growth across cycles, missed deadlines and leftover children, sockets or layers. Record idle and fullscreen behavior. Keep auto-pause off. These tests do not establish long-term stability.
- If the exact-match build fails a required check, record the failing fixture, command and output. Resolve any change to supported behavior or dependencies before implementing the affected path. Do not switch players.

## 1. Share wallpaper state between the picker and CLI

Extract the apply coordinator from [backend/hyprpaper.py](../../backend/hyprpaper.py) in a behavior-preserving step. Keep its cross-process lock, request deadlines, planner and per-monitor reconciliation. Keep hyprpaper IPC and its path validation in the still adapter. Use the shared coordinator from [backend/helper.py](../../backend/helper.py) and [backend/cli.py](../../backend/cli.py). Keep Hyprland as the monitor inventory source.

Track the observed still assignment and app-owned motion assignment separately. Resolve the effective assignment per output using the verified layer rule. Keep unknown state distinct from empty state. Canonical path remains the gallery identity. Internal assignments also carry renderer, media kind and known fit. QML continues to consume the effective path map and receives additive capability and diagnostic fields. A still-renderer failure blocks still operations. A motion operation can proceed through its own checks, with any unknown base reported explicitly.

## 2. Own the renderer and make changes reversible

Use one on-demand, session-scoped supervisor for motion. The picker and CLI share it, so renderer lifetime is independent of the helper and popup. It owns process handles, a distinct private socket for every launch, including overlapping replacements, and the small in-memory record of requested fit and ownership. Keep runtime paths short, private and scoped by Wayland display and Hyprland instance. Use bounded startup and shutdown, version the control protocol, and prevent duplicate supervisors with a startup lock. Bind child lifetime to the supervisor, reap children, and stop on monitor removal or compositor exit. On replug, let hyprpaper supply the still. Never signal a process based on its name, socket filename, or saved PID alone.

Start the supervisor in a new session with closed inherited descriptors and redirected standard streams. Test captured CLI output and helper JSONL for prompt EOF and clean framing. Acquire the apply lock before the supervisor startup lock. Use a short digest of the display and instance in a private runtime directory independent of the install path. Reject socket paths over 107 encoded bytes. Remove only owned sockets.

Subscribe to Hyprland .socket2.sock before launching. Process removal events even across a rapid replug. Recheck outputs and mapped layers on additions. Shut down on event stream loss or compositor exit. Keep the supervisor available until then. Use a parent-death signal with a parent identity recheck for renderer children. Test abrupt supervisor death, unplug without an open picker, and host watch lists matching an active process.

Give each launch a private HOME because gSlapper reads mpvpaper watch lists even without restore. Preserve a stable GStreamer cache. Pass arguments as arrays and isolate audio, scripts and restore state. Require a libsystemd-enabled build. Fail with a readiness diagnostic on missing notification. Avoid buffered verbose logs, auto-pause, auto-stop and restore.

Use one absolute monotonic deadline across the lock, client and supervisor. Account for up to five seconds of preroll per candidate plus validation, teardown and final observation. Trial a 7 s launch and 2 s teardown limit per target, plus validation and final observation. Stage at most two targets concurrently. Budget for every batch and align the lock and QML watchdog. Validate video streams before launch to catch audio-only files. Test delayed preroll and failed candidates for black frames. Cancel uncommitted work on client loss or expiry and prevent late commits after lock release. Wait for child exit and layer removal before reporting Stop. Reconcile after lost replies. Keep status and Stop compatible across supervisor versions and reject incompatible writes with an actionable error.

Start only for an animated assignment. Keep wallpaper running when the picker closes or stops. Provide an explicit **Stop animation** action and a matching CLI command that reveal the current still on the selected output. A renderer crash should also reveal the base. The next observation should update the badges.

| Transition | Required behavior |
| --- | --- |
| Still → motion | Start and verify the candidate on the selected monitor. Clean up a failed candidate and leave the still visible. |
| Motion → still | Apply and confirm the still before stopping motion. Reconcile both renderers after teardown. If the still fails, retain the animation when possible. |
| Motion → motion | Stage and verify a replacement before retiring the old renderer. Keep the old assignment on failure. Verify that transient overlap does not affect visible output. In-place loading remains a later optimization unless it can pass the same rollback contract. |
| Stop animation | Stop only the owned renderer on the requested monitor. Read the current still and reveal it without rewriting it. |

A successful picker Stop records an Undo entry. Undo of motion over an empty or unknown base removes the overlay without writing a still. Confirm removal independently of hyprpaper. Report an unknown base explicitly and never claim a specific restored path without observation. Test Stop → Undo, an external base change under motion, and Stop while hyprpaper is unavailable.

Keep Undo in the helper with its existing 50-entry limit. Record both the underlying still and the motion overlay before and after each change, including known fits and which layers the app wrote. For A → GIF → B → Undo, restore the GIF and its previous base A if B is still the expected app-written base. The second Undo then reveals A. If an external change replaced B, preserve it. Track partial restoration per layer so retries do not overwrite a new assignment. Releasing an overlay should reveal the current base even when an external command changed it while motion was active. For motion transitions skip an output whose effective assignment changed externally. Preserve existing still-only Undo behavior. Skip disconnected outputs or permanently invalid prior files. Retain transient failures for retry. Confirm commands against post-apply observations, including partial failures. A wrong or unavailable observation must never produce an `Assigned` summary.

## 3. Extend discovery, posters and controls

- Keep the still list and fast path. Add `.gif`, `.mp4`, `.webm`, `.mkv`, and `.mov`. Support depends on the actual codec. Limit the first release to local files. Audio, URLs, live tile previews, new transition effects and restoring animations at login are out of scope. Leave animated WebP and APNG expansion for separate work.
- Emit video rows before metadata is available. Use the existing visible-first thumbnail queue for GIF posters and bounded video probes. Use Pillow for GIF first frames and optional host `ffprobe`/`ffmpeg` for video metadata and posters. Ignore embedded cover art, check rotation and aspect, reject audio-only or undecodable video, and bound decoded dimensions, job time, output and worker count. Cancel outdated jobs and reap their subprocesses. Keep the existing still cache keys. Reuse the 480×270 poster cache and add media-specific keys. Show placeholders and a missing-tool message when metadata or posters are unavailable.
- Separate media_kind and metadata_state (pending, ready, unavailable, corrupt) from poster availability. Sort unknown dimensions last in either direction. A missing poster tool alone must never label a valid file unreadable or block playback. When stream validation is unavailable, explain the missing requirement and exclude unverified candidates.
- Add still/GIF/video filtering, media badges and optional duration in the inspector. Pending dimensions must remain distinguishable from corrupt media. Update resolution and aspect sorting when metadata arrives. Keep selection, keyboard navigation, favorites, Peek, and retry behavior. Update [the protocol](../../docs/protocol.md), its fixtures and schema, and the QML watchdog alongside the helper.
- Offer Cover and Contain for motion. Tile stays available for stills. Disable explicit motion Apply with Tile selected and explain which fit modes work. Leave the stored preference intact. Exclude incompatible or unavailable candidates from Random and Shuffle.
- Preserve still-only Random behavior by default, including existing keybinds. Default gallery browsing shows all media. Keep Random and Shuffle still-only until the user explicitly opts into motion. Offer an explicit mixed pool as well as GIF-only and video-only choices. Update both bin/quickshell-wallpaper and backend.cli for random [--media still|gif|video|all] [monitor] and stop-animation [monitor]. Parse flags before forwarding positional arguments after --. Keep existing relative path handling and picker stop semantics. Explicit CLI Apply can take a supported motion file. Resolve All against the connected outputs when the action runs, and support mixed Shuffle assignments using the existing uniqueness and partial-result rules.

## 4. Verify and ship

- First run the existing still tests against the coordinator. Add focused tests with fake sockets and compositor layers for wrong PID, output or path, timeout, crash, launch races, stale sockets, reassignment, disconnect and cleanup. Include same-still and different-still double Undo, an external base change between undos, same-path fit replacement, deadline expiry during preroll, mixed Shuffle with one failed monitor, and CLI Apply while the picker is stopped.
- Test real short generated GIF/video fixtures, malformed input, rotation, audio-only containers, cache reuse and cancellation. Compare still and mixed-library scan latency with the existing baseline. Confirm first chunks arrive without waiting for video probes.
- Run the final Python and QML suites, Qt 6 lint, and AppImage session checks, both with and without optional tools. Check that the AppImage includes every new backend module and restores the host library environment before spawning host tools. Verify the AppImage can use the host renderer after unmount, and that the AppImage and checkout coordinate in the same session. Keep the renderer and its codec/probe requirements as optional host dependencies. Document supported versions, setup and Stop animation in the existing docs.
- Repeat the visual transition and hotplug matrix with the integrated app in a disposable session. Record final trial evidence and compare it with the chosen renderer contract. Roll back by stopping app-owned motion and using the existing still picker. Any live desktop rollout or package installation is a separate action.

## Delivery checklist

All items target `feat/gslapper-wallpapers`. Record each result and any remaining gap here.

| Item | Owner | Evidence required | State |
| --- | --- | --- | --- |
| 1. Confirm scope and review design | Council | Round 2 unanimous at 632ac70 | Approved |
| 2. Build and verify renderer, outputs, paths, audio, fits and ownership (§0) | Renderer worker and orchestrator | See renderer results below. Repeat with integrated app | Trial complete |
| 3. Check resource use (§0) | Orchestrator | Ten cycles with 43826ab. Repeat at integration | Trial complete |
| 4. Share state and supervise gSlapper (§1–2) | Backend worker | 97a3370 integrated supervisor and coordinator. See stress results below | In review |
| 5. Apply, Stop, Random, Shuffle and Undo (§2–3) | Backend worker | 29244d4 and a839810. Real double Undo, Stop and mixed Shuffle passed | In review |
| 6. Discover media and cache posters (§3) | Media worker | 2a98b5e and 53e0604. Named pipe rejection and scan latency verified | Verified |
| 7. Update picker and protocol (§3) | UI worker | f6f2b65 and a839810. Real picker and offscreen checks. Review fixes pending | In progress |
| 8. Verify distribution and documentation (§4) | Packaging worker and orchestrator | AppImage with and without tools, session lifetime, setup and rollback | Pending |
| 9. Review and verify integration (§4) | Orchestrator | Wave reviews, final suites, lint, visual matrix and cleanup | Pending |
| 10. Prepare unmerged PR | Orchestrator | Current base, checks and two fresh reviews | Pending |

## Council round 1

All three requested revisions. Astra (8/10) and Opus (7/10) identified the two-Undo failure. Opus also flagged docking, socket reuse and media orientation. Neon (6.5/10) identified socket truncation, readiness, watch lists, topology changes, timing and missing command and UI contracts. Accept these findings and verify the revised requirements in sections 0–4. The socket overflow depends on the encoded path length. It does not affect every session.

Keep the complete query check because listactive alone omits playback mode. Defer persistent metadata caching until mixed-library measurements show a warm-start problem. Measure two-output replacement latency and memory before raising concurrency.

## Council round 2

Astra (9/10), Opus (8.5/10) and Neon (9/10) agreed to proceed. Check both layer closure and output removal, repeated output events and unplug during preroll. Probe capabilities before any process warnings. Spawn children from a long-lived supervisor thread and keep processing topology events during startup. Keep the upstream cleanup sequence unless the short stress tests demonstrate a deadline problem. Defer speculative optimizations until measured.

## Isolated renderer observations

Stock 1.6.0 reproduced the docking bug in a disposable session. After starting on eDP-1 and adding DP-1, the same player PID appeared on both outputs and both captures showed the test video. Repeat this control with the exact-match build.

A local build of 1.6.0 with libsystemd and gst-libav 1.28.10 ran inside Hyprland 0.57.2 nested under virtual KWin. With hyprpaper 0.8.5 at level 0, two gSlapper children at level 1 displayed a generated GIF and MP4 on separate outputs. Three captures per output showed advancing test patterns. Both children sent READY=1 to separate private notification sockets. IPC returned the exact escaped URIs for spaces, # and %. At 400 ms after SIGTERM the last frame could still be visible. In a repeat run both children exited in about 600 ms, both layers disappeared and captures showed the green still again. This covers only part of §0.

## Implementation contract at c4a093b

- The optional renderer in packaging/gslapper reports qsw-exact-v1. Require --qsw-exact --systemd --no-save-state -r 30 -l bottom and -o "no-audio loop fill" for Cover or "no-audio loop panscan=1.0" for Contain. Check READY, query and layer ownership separately. Background lost visibility on reapply. Bottom survived it and revealed the still on Stop and crash.
- After review, 43826ab suppresses rendering after loss, prevents state writes and watch-list reads, fixes both output-list argument orders and corrects readiness docs. Tests cover same-batch events. The missing-connector trial preserved a sentinel file. Both -d orders listed outputs. Cover and Contain captures passed on a rotated output and 1.25 scale.
- Ten replacement cycles on two outputs passed, including eDP-1 followed by DP-1, malformed replacement, independent Stop and unplug/replug. Startup took 0.835–1.281 s, typical paired stop 0.514 s. GIF and MP4 processes used about 119 and 142 MiB RSS respectively without sustained growth. Normal teardown left no layers, players or IPC sockets. A hard kill leaves a socket for the supervisor to remove.
- GIF, MP4, WebM, MKV and MOV advanced. A one-frame GIF stayed visible. The renderer accepted audio-only MP4 and ignored rotation and non-square pixel metadata. Require media.validate_motion before launch, exclude rotated, mirrored and non-square files and explain why. Validate this with the integrated app. Test actual audio isolation, fullscreen, widgets, Peek and transition visibility there.
- Media scan is opt-in via include_motion. Video rows arrive pending and receive media_ready independently of scan_done. Poster failure alone does not make media unplayable. See docs/protocol.md and backend/media.py.

## Integration contract at 2a98b5e

The combined media and supervisor checks passed, 221 tests. The renderer passed both follow-up reviews. The isolated supervisor started a GIF on eDP-1 and a video on DP-1, stopped DP-1 independently, then recorded the eDP-1 disconnect and cleared all assignments.

- Use backend.motion from the coordinator. Validate files before staging. Hold the apply lock across observation, writes and reconciliation. Pass absolute monotonic deadlines to motion_status, start_motion and stop_motion. Include start_seconds, stop_seconds, validation, capability, lock and reconciliation time. Keep the still deadline fast when no motion is involved. Check MediaUnavailableError before WallpaperValidationError so a missing tool leaves Undo retryable.
- The picker sends include_motion on scan. Return motion (available, error, video_error) and motion_timeout_ms in state. Both state and apply_result include animations (monitor to canonical path, or null for unknown) alongside the effective active map. The picker adds 3 s watchdog slack. stop_animation takes target and request_id. Existing Random and Shuffle requests carry the filtered candidates.
- Media fixes cover missing decoders, nonregular files, poster identity, canonical symlink classification, child cancellation, oversized GIFs, duration fallback and pending-only metadata replies. Update the protocol text to include ready GIFs with a size error. Keep canonical extensions authoritative for motion. Defer speculative decode and worker reuse changes pending measurements.

## Problems

- gSlapper is absent from PATH. Use a disposable local build. Leave the live session and global packages unchanged.
- A long runtime directory broke Hyprland IPC. A short private runtime directory fixed it. One early trial reported a missing Wayland interface. Subsequent trials checked the registry before launch and succeeded. Keep startup failure and cleanup tests.

## Review and integration evidence

- The user approved fixing remaining second-round defects before the PR. The GIF header now uses the same regular-file check as the decoder (53e0604). A named pipe consumed the full 0.75 s validation budget before the fix. Direct validation and both timed entry points rejected it within 30 ms afterwards.
- Supervisor 858e7bb and 6c6c826 address stale file identity per target, expiry before launch and Stop, interrupted teardown, uncertain layer removal across outputs, a lost reply and invalid runtime locks. The worker ran 101 motion tests. Keep an empty runtime directory and released lock after failed startup for reuse. A malformed monitor string is outside the supported client protocol. Defer event-driven readiness and unmap polling changes without measured benefit.
- With 6c6c826 and the patched renderer, ten paired replacements on eDP-1 and DP-1 took 1.765–1.921 s each. The two single starts took 1.307 and 0.956 s. Independent Stop took 0.508 s. RSS ranged from 115 to 120 MiB for GIFs and 137 to 142 MiB for video. Short process CPU samples ranged from 0 to 5.3%. Card-wide GPU activity was 7–26% and includes other applications. The run covered failure, reapply behind motion, unplug, replug and a forced renderer crash. No test renderer, supervisor, layer or launch directory persisted. This was a short trial on small fixtures.
- A one-second MP4 with AAC audio advanced past two loops. GStreamer playsink reported “no audio needed”. Wayland tracing showed an empty input region. A fullscreen Qt window covered the motion layer on the same output. Exiting fullscreen revealed moving frames.
- A temporary assembly of the coordinator, 53e0604 and f6f2b65 passed real picker Apply, Peek, monitor move, reopen and Undo, playback after picker shutdown and CLI Stop in disposable Hyprland. The helper restored a GIF and the prior still with successive Undos, restored stopped motion and kept playing through invalid replacement attempts. Mixed Shuffle showed distinct GIF, video and still assignments across three outputs. Repeat on the final candidate.
- On 500 synthetic hard-linked still entries, median warm scan time over eleven runs was 5.18 ms compared with 4.91 ms on upstream 1dac629. For 250 stills, 125 GIFs and 125 videos, the first 50 entries took 0.70 ms warm and the scan took 5.99 ms. No video probe ran on the scan path. These timings exclude thumbnail generation.
