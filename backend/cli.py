"""Headless wallpaper commands behind bin/quickshell-wallpaper.

``random [--media KIND] [monitor]``, ``apply <monitor|all> <path> [fit]``,
``stop-animation [monitor]`` and ``restore``.
"""

from __future__ import annotations

import argparse
import sys

from backend import coordinator, hyprpaper
from backend.coordinator import ApplyOutcome
from backend.media import GIF, STILL, VIDEO, media_kind
from backend.prefs import PrefsStore
from backend.restore import restore
from backend.scanner import ScanError, check_folder, find_files, resolve_folder

MEDIA = {STILL: "wallpapers", GIF: "GIFs", VIDEO: "videos", "all": "wallpapers"}


def _random(target: str, media: str) -> ApplyOutcome:
    prefs = PrefsStore().data
    folder = check_folder(resolve_folder(prefs["folder"]))
    found = find_files(folder, prefs["subfolders"], include_motion=media != STILL)
    candidates = [item.path for item in found if media in ("all", media_kind(item.path))]
    if not candidates:
        raise ScanError(f"No {MEDIA[media]} found in {folder}")
    planner = coordinator.random_planner(candidates, target, prefs["fit_mode"])
    # The budget covers the apply only, so a slow folder cannot use it up.
    return coordinator.apply_plan(planner, coordinator.budget_for(candidates))


def _apply(target: str, path: str, fit_mode: str | None) -> ApplyOutcome:
    # Only a missing argument means the preference; an explicit "" is invalid.
    chosen = PrefsStore().data["fit_mode"] if fit_mode is None else fit_mode
    return coordinator.apply_wallpapers({target: path}, chosen)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quickshell-wallpaper")
    commands = parser.add_subparsers(dest="command", required=True)
    pick = commands.add_parser("random", help="apply a random wallpaper")
    pick.add_argument("--media", choices=MEDIA, default=STILL, help="what to choose from")
    pick.add_argument("monitor", nargs="?", default=hyprpaper.ALL_MONITORS)
    apply = commands.add_parser("apply", help="apply a specific wallpaper, GIF or video")
    apply.add_argument("monitor", help="connected monitor name, or 'all'")
    apply.add_argument("path")
    # Not an argparse choice: validate_fit_mode explains why stretch is missing.
    apply.add_argument("fit_mode", nargs="?", help=" | ".join(hyprpaper.ALLOWED_FIT_MODES))
    end = commands.add_parser("stop-animation", help="end a GIF or video, which reveals the still below")
    end.add_argument("monitor", nargs="?", default=hyprpaper.ALL_MONITORS)
    commands.add_parser("restore", help="show the last chosen wallpapers again")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    verb = "Assigned"
    try:
        if args.command == "restore":
            verb, outcome = "Restored", restore()
            if not outcome.results and outcome.error is None:
                print("; ".join(outcome.notes))
                return 0
        elif args.command == "random":
            outcome = _random(args.monitor, args.media)
        elif args.command == "stop-animation":
            outcome = coordinator.stop_animation(args.monitor)
        else:
            outcome = _apply(args.monitor, args.path, args.fit_mode)
    except (hyprpaper.WallpaperError, ScanError) as error:
        print(f"quickshell-wallpaper: {error}", file=sys.stderr)
        return 1
    if not outcome.ok:
        print(f"quickshell-wallpaper: {outcome.summary(verb)}", file=sys.stderr)
        return 1
    print(outcome.summary(verb))
    return 0


if __name__ == "__main__":
    sys.exit(main())
