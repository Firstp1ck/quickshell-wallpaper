# Build the optional motion renderer

`gslapper-qsw` is a separate build of [gSlapper](https://github.com/Nomadcxx/gSlapper) 1.6.0 for playing GIFs and videos on one monitor. Stills don't need it.

Upstream gSlapper matches monitors by substring. If you start it on `eDP-1` and later connect `DP-1`, it also draws on `DP-1`. This build adds a mode that compares the whole connector name and stays with one connected monitor.

## Requirements

You need Git, a C compiler, Meson, Ninja, `patch`, `pkg-config` and `wayland-scanner`, plus development files for Wayland, wayland-protocols, EGL, GStreamer 1.0 with its base plugins, and libsystemd. The build stops if libsystemd is missing because the picker needs its readiness notification.

On Arch Linux:

```bash
sudo pacman -S --needed base-devel git meson wayland wayland-protocols libglvnd \
    gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav systemd-libs
```

`gst-libav` is a runtime package that provides the FFmpeg decoders used for common video formats.

## Build and test

Run these commands from the repository root. The output directory must be new or empty.

```bash
git clone --branch v1.6.0 https://github.com/Nomadcxx/gSlapper.git /path/to/gSlapper
bash packaging/gslapper/build.sh /path/to/gSlapper /path/to/renderer
bash packaging/gslapper/test.sh /path/to/renderer
```

`build.sh` accepts only a checkout at commit `42cbc83f66aa49f6709e74e241606cb900ef0e9d`. It exports that commit, so uncommitted changes in the checkout are not built. It doesn't download or install anything.

The result is `/path/to/renderer/gslapper-qsw`. To put it on your `PATH`, copy it under that name. An installed `gslapper` stays as it is.

```bash
install -D -m 755 /path/to/renderer/gslapper-qsw ~/.local/bin/gslapper-qsw
```

`test.sh` also runs the new checks against an unpatched copy and expects the monitor matching, replug, watch list and saved state checks to fail there. The `stock-` checks must pass on both. It needs no compositor, so it doesn't cover drawing, playback or a real unplug.

## Exact mode

```bash
gslapper-qsw --qsw-capabilities
gslapper-qsw --qsw-exact [options] DP-1 file:///path/to/video.mp4
```

`--qsw-capabilities` must be the only argument. It prints `qsw-exact-v1` and a newline, then exits with status 0 before checking other processes or connecting to Wayland. Check for this marker before using `--qsw-exact`, because upstream gSlapper only warns about unknown options and carries on with substring matching.

With `--qsw-exact`:

- The connector must equal the monitor's Wayland output name, including case. Descriptions are ignored. Empty names, `all` and anything containing `*` are rejected.
- The player exits with status 1 if the connector isn't connected at startup.
- It also exits with status 1 when the monitor or its wallpaper layer goes away. It never moves to a monitor that is plugged back in, even under the same name.
- `--auto-stop`, `--restore` and `--save-state` are rejected. These either replace the monitor or restart through `gslapper-holder`, which still matches substrings.
- The mpvpaper `pauselist` and `stoplist` are not read.
- State is never saved, with or without `--no-save-state`, so gSlapper's existing state files stay as they are.
- `-d` (`--help-output`) turns exact mode off and lists all outputs, wherever it appears among the options.

With `--systemd`, the player sends `READY=1` once GStreamer reports that the pipeline is playing. The thread that sends it starts after the player has found the monitor, so a missing connector never reports readiness. The message can still arrive before the wallpaper layer is mapped, and it doesn't prove that a video frame is visible. Check for the mapped layer as well.

Without `--qsw-exact`, monitor matching works as in upstream 1.6.0.

## Source and license

gSlapper is licensed under GPL-3.0-only. [`qsw-exact.patch`](qsw-exact.patch) modifies gSlapper and [`tests/test_qsw_exact.c`](tests/test_qsw_exact.c) compiles its source, so both are GPL-3.0-only too. The rest of this repository remains under its [MIT license](../../LICENSE).

This repository doesn't ship a gSlapper binary. The build keeps the patched source and upstream license in `/path/to/renderer/source`. If you give the binary to someone else, follow the GPL's source requirements.
