"""Headless wallpaper commands: ``random [monitor]`` and ``apply <monitor|all> <path> [fit]``."""

from __future__ import annotations

import argparse
import sys

from backend import hyprpaper
from backend.prefs import PrefsStore
from backend.scanner import ScanError, check_folder, find_files, resolve_folder


def _random(target: str) -> hyprpaper.ApplyOutcome:
    prefs = PrefsStore().data
    folder = check_folder(resolve_folder(prefs["folder"]))
    candidates = [found.path for found in find_files(folder, prefs["subfolders"])]
    if not candidates:
        raise ScanError(f"No wallpapers found in {folder}")
    # The budget covers the apply only, so a slow folder cannot use it up.
    return hyprpaper.apply_plan(
        hyprpaper.random_planner(candidates, target, prefs["fit_mode"]), hyprpaper.Budget()
    )


def _apply(target: str, path: str, fit_mode: str | None) -> hyprpaper.ApplyOutcome:
    # Only a missing argument means the preference; an explicit "" is invalid.
    chosen = PrefsStore().data["fit_mode"] if fit_mode is None else fit_mode
    return hyprpaper.apply_wallpapers({target: path}, chosen)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quickshell-wallpaper")
    commands = parser.add_subparsers(dest="command", required=True)
    pick = commands.add_parser("random", help="apply a random wallpaper")
    pick.add_argument("monitor", nargs="?", default=hyprpaper.ALL_MONITORS)
    apply = commands.add_parser("apply", help="apply a specific wallpaper")
    apply.add_argument("monitor", help="connected monitor name, or 'all'")
    apply.add_argument("path")
    # Not an argparse choice: validate_fit_mode explains why stretch is missing.
    apply.add_argument("fit_mode", nargs="?", help=" | ".join(hyprpaper.ALLOWED_FIT_MODES))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "random":
            outcome = _random(args.monitor)
        else:
            outcome = _apply(args.monitor, args.path, args.fit_mode)
    except (hyprpaper.WallpaperError, ScanError) as error:
        print(f"quickshell-wallpaper: {error}", file=sys.stderr)
        return 1
    if not outcome.ok:
        print(f"quickshell-wallpaper: {outcome.summary()}", file=sys.stderr)
        return 1
    print(outcome.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
