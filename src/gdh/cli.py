"""gdh: run Godot scenes off-screen on the real GPU and collect what they render.

Godot runs with Vulkan on a display of its own, so windows never reach the
user's desktop: a virtual display the GPU presents to (weston and Xwayland),
or Xvfb when that can't start (--display). Under WSL, capture, live, scenario
and movie run the game with Godot for Windows instead (--display windows),
its window hidden. Environment: GODOT (the binary; default godot-mono for a
C# project and godot otherwise), GDH_GPU_INDEX (Vulkan device index; default
lets Godot choose), GDH_DISPLAY (the default for --display: auto, gpu, xvfb
or windows), GDH_WINDOWS_GODOT (Godot for Windows' .exe). A C#
project is built with `dotnet build` first.

Arguments after `--` go to the game (capture, live start and movie), where
OS.get_cmdline_user_args() returns exactly them. `gdh editor` opens scenes in
the Godot editor itself and saves what it shows.

An agent new to gdh: `gdh guide` prints a one-page cheat sheet.
"""
import argparse
import re
import sys
from importlib.metadata import version
from pathlib import Path

from gdh import api, editor, editor_bridge, events, export, guide, live, measure_cli, movie, review, scenario, testing
from gdh.capture import cmd_capture
from gdh.display import default_choice
from gdh.godot import GdhError, no_core_dumps
from gdh.imports import cmd_import, ignore_made, missing_dirs, option_paths


def build_parser():
    """The gdh command's parser, every subcommand on it."""
    parser = argparse.ArgumentParser(prog="gdh", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"gdh {version('gdh')}")
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="Render scenes and save one PNG per debug view")
    cap.add_argument("--project", required=True, help="Godot project directory")
    cap.add_argument("--scene", required=True, action="append", help="res:// path; repeatable")
    cap.add_argument("--out", required=True, help="Output directory")
    cap.add_argument("--modes", help="Comma list: normal,unshaded,lighting,normals,wireframe,overdraw")
    cap.add_argument("--locale", metavar="CODE",
                     help="Translate the game's text to this locale (fr, de_DE), or pseudo: every text 40%% longer, "
                          "with accents, so the text_overflow probe finds what won't fit")
    cap.add_argument("--warmup", type=int, default=30, help="Frames to render before capturing")
    cap.add_argument("--resolution", default="1280x720")
    live.add_display_option(cap)
    cap.add_argument("--timeout", type=int, default=120, help="Seconds per scene")
    cap.add_argument("--tiles", action="store_true", help="Also save normal.png as 2x2 tiles at 2x zoom")
    cap.add_argument("--baseline", metavar="DIR",
                     help="Compare each view with the PNG of its name here (a subdirectory per scene, as --out); "
                          "exit 1 when one changed past --tolerance")
    cap.add_argument("--update-baseline", action="store_true",
                     help="Write the views into --baseline (changes are listed, never failed)")
    cap.add_argument("--tolerance", type=float, default=0.0, metavar="PCT",
                     help="With --baseline: the percent of a view's pixels that may change (0)")
    cap.add_argument("--threshold", type=float, default=2.0,
                     help="With --baseline: a pixel has changed when a channel differs by more than this (2, of 255)")
    cap.add_argument("--matrix", nargs="?", const="", metavar="SCREENS",
                     help="Capture at each screen, comma-separated: 16:9, 16:10, 21:9, 32:9, 4:3, deck, phone, "
                          "phone-landscape, tablet, or WxH (default 16:9,21:9,4:3,deck,phone), by each --quality, "
                          "into a directory each, and lay them out in matrix.png")
    cap.add_argument("--quality", metavar="PRESETS",
                     help="With --matrix: project (the project's own settings; the default), low, medium, high, "
                          "comma-separated: rendering settings written into an override.cfg for each run")
    cap.add_argument("--set", action="append", default=[], metavar="SECTION/KEY=VALUE",
                     help="With --matrix: a project setting for every cell, on top of its quality; repeatable")
    cap.add_argument("--no-build", action="store_true", help="Don't build a C# project's assemblies first")
    cap.add_argument("--no-import", action="store_true",
                     help="Don't import the project first when its import cache is missing or stale")
    cap.set_defaults(func=cmd_capture, game_args=[])

    imp = sub.add_parser("import", help="Import project assets headlessly")
    imp.add_argument("--project", required=True)
    imp.add_argument("--no-build", action="store_true", help="Don't build a C# project's assemblies first")
    imp.set_defaults(func=cmd_import)

    live.add_parsers(sub)
    editor.add_parser(sub, live.add_display_option)
    editor_bridge.add_parser(sub)
    api.add_parser(sub)
    testing.add_parser(sub)
    scenario.add_parser(sub)
    export.add_parser(sub, live.add_display_option)
    movie.add_parser(sub, live.add_display_option)
    measure_cli.add_parsers(sub)
    guide.add_parser(sub)
    review.add_parser(sub)
    events.add_parser(sub)
    return parser


def main():
    no_core_dumps()
    parser = build_parser()
    argv = sys.argv[1:]
    game_args = []
    if "--" in argv:
        split = argv.index("--")
        argv, game_args = argv[:split], argv[split + 1:]
    for arg in argv:
        # zsh doesn't split an unquoted $VAR, so S="--session x --json"; gdh live step 10 $S passes one argument.
        if re.match(r"--[A-Za-z][\w-]*\s", arg):
            parser.exit(2, f"gdh: {arg!r} reached gdh as one argument holding spaces. Pass each option and value as "
                           f"an argument of its own (in zsh, ${{=VAR}} or an array splits a variable).\n")
    args = parser.parse_args(argv)
    if game_args and not hasattr(args, "game_args"):
        parser.error("arguments after -- go to the game: only capture, live start, movie and export take them")
    if hasattr(args, "game_args"):
        args.game_args = game_args
    # A folder the command makes for its output in a project gets a .gdignore. Not bridge and events: they change the
    # project itself (an exec script may make a captures folder of the game's own).
    made = [] if args.command in ("bridge", "events") else missing_dirs(*output_paths(args))
    try:
        if getattr(args, "display", False) is None:
            args.display = default_choice()
        sys.exit(args.func(args))
    except GdhError as e:
        sys.stdout.flush()
        print(f"gdh: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        ignore_made(made)


def output_paths(args):
    """Where a command saves in a Godot project: each option naming where, and the default output of live start,
    scenario run and export --smoke when they use it (in the working directory's captures/)."""
    defaults = []
    try:
        captures = Path.cwd() / "captures"
    except OSError:  # the working directory was removed: there's no default output to look for
        captures = None
    if captures and args.command == "scenario" and getattr(args, "out", None) is None:
        defaults.append(captures / "scenarios")
    if captures and getattr(args, "live_command", None) == "start" and getattr(args, "out", None) is None:
        defaults.append(captures / "live" / args.session)
    if captures and args.command == "export" and getattr(args, "smoke", None) is not None and \
            getattr(args, "smoke_out", None) is None and isinstance(getattr(args, "preset", None), str):
        defaults.append(captures / "smoke" / re.sub(r"[^A-Za-z0-9_.-]", "_", args.preset))
    return defaults + option_paths(args)
