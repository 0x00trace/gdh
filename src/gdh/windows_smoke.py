r"""gdh export --smoke of a Windows build: the build runs natively on Windows, from WSL, on the real GPU, and never on
the user's desktop. gdh doesn't run Windows builds anywhere else (no Wine): off WSL it says so, before exporting.

gdh copies the build to a folder of its own on Windows (%LOCALAPPDATA%\gdh\smoke\<build>-<hash>, emptied afterwards), since
Windows programs read files inside WSL slowly, and starts it there through gdh's launcher (windows.py), as
--display windows starts Godot for Windows:

- gdh_windows_guard keeps its window hidden and its hands off the user's mouse, keyboard and clipboard
  (windows_guard/gdh_windows_guard.c). An exported game holds no GDExtension of gdh's, so the guard goes beside the
  copy as wintab32.dll, which Godot's display server loads from the game's folder before it makes a window. The build
  itself runs as it was exported.
- override.cfg beside the copy, which an exported game reads, keeps its window from taking the focus and adds
  gdh_smoke.gd as an autoload: it stops a game the guard doesn't hold (exit code 71), and saves the game's screen when
  gdh asks for it, at the end of the run.
- Its user:// starts empty each run, as a new player's does: APPDATA is a folder of the run's.
- The launcher keeps it in a Windows job and has Windows show no dialog when it crashes, so stopping the launcher from
  WSL ends the game and whatever it started, and a crash ends it with its exit code (the low byte of the Windows
  exception's: 29 for an illegal instruction, 5 for an access violation).
"""
import hashlib
import os
import re
import shutil
import time
from pathlib import Path

from gdh import blackbox, windows
from gdh.display import parse_resolution
from gdh.godot import GdhError, pid_alive

GUARD_AS = "wintab32.dll"  # (the name Godot's display server loads it by)
SMOKE_SCRIPT = windows.GUARD / "gdh_smoke.gd"
SHOT_SECONDS = 10  # how long the game has to save its screen once asked
HEADLESS = "gdh_smoke: a headless build"  # (gdh_smoke.gd's line for one: a dedicated server's)
GUARDED = "gdh_windows_guard: keeping the game off the desktop"  # (the guard's line, once it holds the game)
OVERRIDE = """
; gdh export --smoke: the window never takes the focus, and gdh_smoke.gd stops a game gdh's window guard doesn't hold
; and saves its screen when gdh asks.
[display]

window/size/no_focus=true

[autoload]

gdh_smoke="*{script}"
"""


def unavailable(display_choice):
    """Why a Windows build can't run here, in a phrase, or None when it can."""
    if display_choice not in ("auto", "windows"):
        return f"--display {display_choice} is an X display, where a Windows build would need Wine, which gdh doesn't use"
    if not windows.under_wsl():
        return "gdh isn't running under WSL here"
    try:
        windows.root()
    except windows.WindowsError as e:
        return str(e)
    return None


def build_files(binary, since=None):
    """What gdh copies of a Windows build, as paths in its folder: the executable, its pack, every file beside them
    (whenever it was put there: GodotSteam's steam_appid.txt), and the files the export wrote in folders below (since:
    when it started, in ns), in folders it made or ones that were there before (a GDExtension's libraries, by their
    target path; a C# build's data folder). Other files in those folders may be anything (--out ~/game.exe). Hidden
    files and folders, links that lead nowhere and gdh's .gdignore aren't copied."""
    binary = Path(binary)
    folder = binary.parent
    cutoff = binary.stat().st_mtime_ns if since is None else min(since, binary.stat().st_mtime_ns)
    cutoff -= 2_000_000_000  # (a Windows drive's clock can be a little off WSL's)

    def changed(path):
        try:
            return path.stat().st_mtime_ns >= cutoff
        except OSError:
            return False

    found = {binary.name}
    pack = blackbox.export_pack(binary)
    if pack and pack.parent == folder:
        found.add(pack.name)
    for root, dirs, files in os.walk(folder):
        root = Path(root)
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            path = root / name
            if name.startswith(".") or name == "override.cfg" or not path.is_file():  # (run() reads override.cfg)
                continue
            if root == folder or changed(path):
                found.add(path.relative_to(folder).as_posix())
    return sorted(found)


def remove(folder, seconds=15):
    """Delete a run's folder: Windows keeps a program's files open a moment after it ends."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            shutil.rmtree(folder)
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                print(f"gdh: note: couldn't delete {folder} (a file in it is still open on Windows)")
                return
            time.sleep(0.5)


def run(binary, seconds, out, resolution, game_args, since=None):
    """Run a Windows build for `seconds` and check it, as blackbox.smoke does a Linux one: still running at the end,
    and no engine errors in its log. Saves the game's screen at the end to <out>/smoke.png. since is when the export
    started (build_files). Returns (passed, report lines)."""
    parse_resolution(resolution)
    binary = Path(binary).resolve()
    if windows.pe_machine(binary) != windows.AMD64:
        raise GdhError(f"{binary.name} isn't a build for 64-bit Windows (x86_64), which gdh's window guard is built for.")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    log, exit_file = out / "program.log", out / "exit.json"
    (out / "smoke.png").unlink(missing_ok=True)
    # A folder for each build, the same each run: Windows remembers each program it runs by its path (the shell's
    # MuiCache), so a new one each run would leave an entry each time. One gdh at a time runs a build there.
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", binary.stem) or "build"
    folder = windows.root() / "smoke" / f"{name}-{hashlib.sha1(str(binary).encode()).hexdigest()[:8]}"
    with windows.locked(folder):
        remove(folder)  # (what a run that was stopped left)
        return run_in(folder, binary, seconds, out, log, exit_file, resolution, game_args, since)


def run_in(folder, binary, seconds, out, log, exit_file, resolution, game_args, since):
    mark = os.urandom(8).hex()
    pid = runner = shot = None
    alive = False
    try:
        game, mine, appdata = folder / "game", folder / "gdh", folder / "appdata"
        for directory in (game, mine, appdata):
            directory.mkdir(parents=True)
        for path in build_files(binary, since):
            (game / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(binary.parent / path, game / path)
        shutil.copy(windows.GUARD / GUARD_AS, game / GUARD_AS)
        shutil.copy(SMOKE_SCRIPT, mine / SMOKE_SCRIPT.name)
        override = binary.parent / "override.cfg"  # (the build's own, if it has one, comes first)
        before = override.read_text(errors="replace") if override.is_file() else ""
        (game / "override.cfg").write_text(before + OVERRIDE.format(script=windows.to_windows(mine / SMOKE_SCRIPT.name)))
        env = dict(os.environ)
        env.pop("GDH_WINDOWS_GUARD", None)  # (the guard sets it in the game itself)
        env.pop("DISPLAY", None)  # (none of gdh's: the game's window is on Windows)
        env["GDH_SMOKE_DIR"] = windows.to_windows(mine)
        env["APPDATA"] = windows.to_windows(appdata)
        windows.add_wslenv(env, ["GDH_SMOKE_DIR", "APPDATA"])
        gpu = ["--gpu-index", os.environ["GDH_GPU_INDEX"]] if "GDH_GPU_INDEX" in os.environ else []
        cmd = [str(windows.launcher()), windows.to_windows(game / binary.name).replace("/", "\\"), "--audio-driver",
               "Dummy", "--resolution", resolution, *gpu, *(["--", *game_args] if game_args else [])]
        runner, pid = blackbox.run(cmd, env, log, exit_file, mark, cwd=game)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.1)
        ran = pid_alive(pid)
        if ran and HEADLESS not in log.read_text(errors="replace"):
            (mine / "shoot").touch()
            deadline = time.monotonic() + SHOT_SECONDS
            while time.monotonic() < deadline and pid_alive(pid) and not (mine / "smoke.png").exists():
                time.sleep(0.1)
            if (mine / "smoke.png").exists():
                shot = out / "smoke.png"
                shutil.copy(mine / "smoke.png", shot)
        # A game that ended as gdh waited for its screen ran its seconds, unless it crashed.
        ended = None if not ran or pid_alive(pid) else blackbox.read_exit(exit_file, 2)
        alive = ran and not (ended and blackbox.crashed(ended, log))
    finally:
        blackbox.stop_run(pid, runner, None, mark)
        remove(folder)
    text = log.read_text(errors="replace")
    if alive and HEADLESS not in text and GUARDED not in text:
        return False, [f"the build ran without gdh's window guard (its log has no {GUARDED!r} line), so its window "
                       f"may have shown on the desktop: is its export template one that loads wintab32.dll, Godot's "
                       f"tablet API, as it starts?", f"log: {log}"]
    if shot:
        screen = shot
    elif HEADLESS in text:
        screen = "none (a headless build draws nothing)"
    elif ended:
        screen = (f"none (it exited with code {ended['code']} at {ended['seconds']:.1f} s, before it saved its screen)")
    elif "gdh_smoke:" in text:
        screen = f"none (the game didn't save one in {SHOT_SECONDS:g} s)"
    else:
        screen = ("none (the build ignored the override.cfg gdh put beside it, so gdh_smoke.gd, which saves it, didn't "
                  "run: does the project set application/config/disable_project_settings_override?)")
    return blackbox.smoke_report(alive, seconds, " on Windows", screen, exit_file, log)
