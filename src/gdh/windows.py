r"""Running a game with Godot for Windows, from WSL: --display windows.

Under WSL, Vulkan on Linux draws wrong images on the GPU (Mesa's dzn) or renders on the CPU (lavapipe). With
--display windows, gdh runs the game with Godot for Windows on the real GPU instead, and drives and checks it from WSL
as on Linux:

- The project is copied to a folder of gdh's on Windows (%LOCALAPPDATA%\gdh\projects), only the files that changed:
  Windows programs read files inside WSL slowly. The copy keeps an import cache (.godot) of its own, which Godot for
  Windows imports by the same check as in WSL (imports.py). gdh's harness scripts and launcher are copied beside it.
- The command line and the harness's arguments name Windows paths: the copies, and everything else (--out, a ready
  file) where it is in WSL, through \\wsl.localhost.
- The game never reaches the user's desktop. The copy's override.cfg sets display/window/size/no_focus, so its window
  never takes the focus, and gdh_windows_guard, a GDExtension that only the copy holds, keeps its window hidden and
  its hands off the user's mouse (windows_guard/gdh_windows_guard.c).
- user:// is gdh's own, under %LOCALAPPDATA%\gdh\user-data (APPDATA), or what GDH_USER_DATA names.
- Godot starts through gdh_windows_launch.exe (windows_guard/gdh_windows_launch.c), a console program, so stopping
  its process in WSL stops it, and it ends Godot and everything the game started with it. It waits for Godot alone
  (Godot's own console wrapper waits for everything the game started too), so a game that quits has ended.
"""
import fcntl
import functools
from contextlib import contextmanager
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from gdh.godot import HARNESS, GdhError, csharp_project
from gdh.imports import ensure_imported

GUARD = Path(__file__).resolve().parent / "windows_guard"
LAUNCHER = GUARD / "gdh_windows_launch.exe"
GUARD_DIR = "addons/gdh_windows_guard"  # in the copy
GUARD_FILES = ("gdh_windows_guard.dll", "gdh_windows_guard.gdextension")
GUARD_ENTRY = f"res://{GUARD_DIR}/gdh_windows_guard.gdextension"
EXTENSION_LIST = ".godot/extension_list.cfg"
# Folders not copied, wherever they are: Godot's and git's, and others no game reads. Hidden folders aren't copied
# either; nor, at the top, captures (gdh's output) and override.cfg (written for each run: write_override). Folders
# with a .gdignore are: Godot doesn't import them, but a game can still read their files.
SKIPPED_DIRS = {".godot", ".git", ".import", "node_modules", "__pycache__"}
TOP_SKIPPED = {"captures", "override.cfg"}
# Files Godot writes beside a source when it imports it: kept in the copy when the source is there.
GENERATED = (".import", ".uid")
NO_FOCUS = ("\n; gdh --display windows: the game's window never takes the focus from the user's.\n"
            "[display]\n\nwindow/size/no_focus=true\n")
DRIVE_FS = {"9p", "drvfs", "virtiofs"}
AMD64 = 0x8664  # a PE file's machine type for x86_64
SUPPORTED = "capture, live start, scenario run and movie"

# Projects synced and imported in this process, so several scenes or instances sync once.
_synced = {}  # project: whether its copy's import was checked, this process


class WindowsError(GdhError):
    pass


def under_wsl():
    return bool(os.environ.get("WSL_DISTRO_NAME")) and any(Path("/proc/sys/fs/binfmt_misc").glob("WSLInterop*"))


@functools.cache
def drive_mounts():
    """{mount point: drive letter} for the Windows drives WSL mounts (/mnt/c: c)."""
    found = {}
    try:
        lines = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return found
    for line in lines:
        fields = line.split()
        if len(fields) < 3 or fields[2] not in DRIVE_FS:
            continue
        point = fields[1].replace("\\040", " ")
        match = re.fullmatch(r".*/([a-zA-Z])", point)
        if match:
            found[point] = match.group(1).upper()
    return found


def to_windows(path, mounts=None, distro=None):
    """A WSL path as Godot for Windows opens it, with forward slashes: /mnt/c/x is C:/x, and a path inside WSL is
    //wsl.localhost/<distro>/x. Godot takes both, and makes folders on both (DirAccess.make_dir_recursive_absolute)."""
    path = os.path.normpath(os.path.join("/", str(path)))
    mounts = drive_mounts() if mounts is None else mounts
    for point, letter in mounts.items():
        if path == point or path.startswith(point + "/"):
            return f"{letter}:/{path[len(point):].lstrip('/')}"
    distro = distro or os.environ.get("WSL_DISTRO_NAME", "")
    return f"//wsl.localhost/{distro}{path}"


def to_wsl(path, mounts=None):
    r"""A Windows path (C:\x\y) as WSL names it (/mnt/c/x/y), or None when no drive mount has it."""
    match = re.fullmatch(r"([A-Za-z]):[\\/]*(.*)", path.strip())
    if not match:
        return None
    mounts = drive_mounts() if mounts is None else mounts
    for point, letter in mounts.items():
        if letter == match.group(1).upper():
            rest = match.group(2).replace("\\", "/").strip("/")
            return Path(point, rest) if rest else Path(point)
    return None


def wsl_path_of(text, mounts=None, distro=None, drives=()):
    """The WSL path a path from Godot for Windows names, or None when text isn't one: //wsl.localhost/<distro>/x
    (gdh's own translation, to_windows) is /x, and C:/x is /mnt/c/x when it starts with one of drives (folders such
    as gdh's own on Windows), since a game's text can look like a drive path too."""
    distro = distro or os.environ.get("WSL_DISTRO_NAME", "")
    unix = text.replace("\\", "/")
    for host in ("wsl.localhost", "wsl$"):
        prefix = f"//{host}/{distro}"
        if distro and (unix == prefix or unix.startswith(prefix + "/")):
            return unix[len(prefix):] or "/"
    for drive in drives:
        drive = drive.rstrip("/")
        if re.match(r"[A-Za-z]:/", unix) and (unix.lower() == drive.lower() or unix.lower().startswith(drive.lower() + "/")):
            found = to_wsl(unix, mounts)
            return str(found) if found else None
    return None


def to_wsl_strings(value, mounts=None, distro=None, drives=()):
    """value (a game's reply) with each string that is a path wsl_path_of reads made the WSL path it names."""
    if isinstance(value, str):
        return wsl_path_of(value, mounts, distro, drives) or value
    if isinstance(value, list):
        return [to_wsl_strings(v, mounts, distro, drives) for v in value]
    if isinstance(value, dict):
        return {k: to_wsl_strings(v, mounts, distro, drives) for k, v in value.items()}
    return value


@functools.cache
def windows_variable(name):
    """A variable from the user's Windows environment, read through cmd.exe ("" if it can't be read)."""
    cmd = shutil.which("cmd.exe") or next((f"{p}/Windows/System32/cmd.exe" for p, letter in drive_mounts().items()
                                          if letter == "C"), None)
    if not cmd or not os.path.exists(cmd):
        return ""
    # From a Windows folder, so cmd.exe doesn't warn that it can't start in a WSL one.
    cwd = next((p for p, letter in drive_mounts().items() if letter == "C"), None)
    try:
        # /u: cmd writes UTF-16, so a user name in any language comes through (else it's the console's code page).
        out = subprocess.run([cmd, "/d", "/u", "/c", f"echo %{name}%"], cwd=cwd, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    value = out.stdout.decode("utf-16-le", errors="replace").strip()
    return "" if value == f"%{name}%" else value


def root():
    r"""gdh's folder on Windows, as a WSL path: GDH_WINDOWS_DIR, else %LOCALAPPDATA%\gdh. The project copies, the
    harness, and the user:// and editor settings of games gdh runs there live in it."""
    chosen = os.environ.get("GDH_WINDOWS_DIR")
    if chosen:
        return Path(os.path.expanduser(chosen)).resolve()
    local = to_wsl(windows_variable("LOCALAPPDATA"))
    if not local:
        raise WindowsError("gdh can't find %LOCALAPPDATA% on Windows (through cmd.exe). Set GDH_WINDOWS_DIR to a "
                           "folder on a Windows drive (/mnt/c/...), where gdh keeps its copies of projects.")
    return local / "gdh"


def version_key(path):
    """Sorts Godot_v4.7.2-stable_win64.exe after Godot_v4.7.1-stable and Godot_v4.7.2-rc1."""
    numbers = tuple(int(n) for n in re.findall(r"\d+", path.name.split("_win64")[0]))
    return "stable" in path.name, numbers


def pe_machine(path):
    """A Windows executable's machine type (AMD64 for x86_64), or None when path isn't one."""
    try:
        with open(path, "rb") as f:
            head = f.read(2)
            f.seek(0x3C)
            offset = int.from_bytes(f.read(4), "little")
            f.seek(offset)
            signature, machine = f.read(4), f.read(2)
    except OSError:
        return None
    if head != b"MZ" or signature != b"PE\0\0" or len(machine) != 2:
        return None
    return int.from_bytes(machine, "little")


def godot_exe():
    """Godot for Windows (Godot_v..._win64.exe), as a WSL path: GDH_WINDOWS_GODOT (it, or its console wrapper
    Godot_v..._win64_console.exe), else the newest that winget installed. gdh starts it through its own launcher."""
    chosen = os.environ.get("GDH_WINDOWS_GODOT")
    if chosen:
        path = Path(os.path.expanduser(chosen))
        if path.name.lower().endswith("_console.exe"):
            path = path.with_name(path.name[:-len("_console.exe")] + ".exe")
        if not path.is_file():
            raise WindowsError(f"GDH_WINDOWS_GODOT is {chosen}, and {path} isn't a file.")
        found = [path]
    else:
        local = to_wsl(windows_variable("LOCALAPPDATA"))
        found = []
        if local:
            for package in (local / "Microsoft" / "WinGet" / "Packages").glob("GodotEngine.GodotEngine_*"):
                found += package.glob("**/Godot_v*_win64.exe")
        if not found:
            raise WindowsError("Godot for Windows isn't installed. Install it on Windows (winget install --id "
                               "GodotEngine.GodotEngine), or set GDH_WINDOWS_GODOT to it (Godot_v..._win64.exe) as a "
                               "WSL path.")
    path = max(found, key=version_key)
    if pe_machine(path) != AMD64:
        raise WindowsError(f"{path} isn't Godot for 64-bit Windows (x86_64), which gdh's window guard is built for.")
    return path


@functools.cache
def networking_mode():
    """WSL's networking mode (mirrored, nat...), or "" when wslinfo can't say."""
    try:
        out = subprocess.run(["wslinfo", "--networking-mode"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip().lower() if out.returncode == 0 else ""


def unavailable(project, live=False):
    """Why a game in project can't run with Godot for Windows here, in a phrase, or None when it can. live: for a live
    session, whose game gdh reaches on Windows' 127.0.0.1, which WSL reaches with mirrored networking only."""
    if not under_wsl():
        return "gdh isn't running under WSL"
    if csharp_project(project):
        return "it's a C# project, which needs .NET on Windows: gdh doesn't run those on Windows yet"
    mode = networking_mode()
    if live and mode not in ("", "mirrored"):
        return (f"a live game listens on Windows' 127.0.0.1, which WSL reaches only with mirrored networking, and "
                f"this WSL's is {mode} (set networkingMode=mirrored under [wsl2] in %UserProfile%\\.wslconfig, then "
                f"wsl --shutdown)")
    try:
        godot_exe()
        root()
    except WindowsError as e:
        return str(e)
    return None


def copy_of(project):
    """Where a project's copy goes: a folder named for the project and its path."""
    project = Path(project).resolve()
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", project.name) or "project"
    return root() / "projects" / f"{name}-{hashlib.sha1(str(project).encode()).hexdigest()[:8]}"


def same_file(a, b):
    """Whether two stats say a copy is current: the same size and modification time, to NTFS's 100 ns (and within a
    0.1 ms step, whichever way a file system rounds)."""
    return a.st_size == b.st_size and a.st_mtime_ns // 100_000 == b.st_mtime_ns // 100_000


def copy_file(src, dst, st):
    """Copy src to dst with src's modification time, through a temporary file, so a reader sees one or the other."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.gdh-copy")
    shutil.copyfile(src, tmp)
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, dst)


def sync(src, dst, protected=()):
    """Make dst a copy of the project src: copy what's new or changed, remove what's gone. Leaves alone dst's .godot,
    the folders and files in protected (relative paths), and a .import or .uid file Godot made beside a source that's
    there, or another file an import wrote beside its source (a CSV's .translation files: the dest_files of a .import
    beside it). Follows links to folders, but not into a folder it's already inside (a loop). dst's names keep src's
    case, since Windows sees Hero.png and hero.png as one file and Godot warns when the case differs. Returns how many
    files it copied, renamed or removed."""
    src, dst = Path(src), Path(dst)
    protected = {Path(p) for p in protected}
    changed = 0
    kept = set()
    inside = {}  # each folder to walk: the folders (device, inode) it's inside
    for directory, dirs, files in os.walk(src, followlinks=True):
        here = Path(directory).relative_to(src)
        st = os.stat(directory)
        chain = inside.pop(here, frozenset()) | {(st.st_dev, st.st_ino)}
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS and not d.startswith(".")
                         and not (here == Path(".") and d in TOP_SKIPPED) and here / d not in protected
                         and not loops(Path(directory) / d, chain))
        for d in dirs:
            inside[here / d] = chain
        files = [f for f in files if not (here == Path(".") and f in TOP_SKIPPED) and here / f not in protected]
        changed += match_names(dst / here, dirs, files)
        for name in files:
            rel = here / name
            try:
                st = (src / rel).stat()
            except OSError:
                continue  # (a link to nothing)
            kept.add(rel)
            try:
                if same_file(st, (dst / rel).stat()):
                    continue
            except FileNotFoundError:
                pass
            copy_file(src / rel, dst / rel, st)
            changed += 1
    for directory, dirs, files in os.walk(dst, topdown=False):
        here = Path(directory).relative_to(dst)
        if here.parts[:1] == (".godot",) or any(p == here or p in here.parents for p in protected):
            continue
        outputs = None
        for name in files:
            rel = here / name
            if rel in kept or rel in protected or (here == Path(".") and name in TOP_SKIPPED):
                continue
            if name.endswith(GENERATED) and here / name.rsplit(".", 1)[0] in kept:
                continue
            if outputs is None:
                outputs = import_outputs(dst, here, files, kept)
            if rel in outputs:
                continue
            (dst / rel).unlink()
            changed += 1
        if here != Path(".") and not any((dst / here).iterdir()):
            (dst / here).rmdir()
    return changed


def loops(path, chain):
    """Whether the folder at path is one of chain's (device, inode): one it's inside, reached again by a link."""
    try:
        st = os.stat(path)
    except OSError:
        return True  # (a link to nothing)
    return (st.st_dev, st.st_ino) in chain


def import_outputs(dst, here, files, kept):
    """The files the imports of the sources in dst/here (those still in kept) write beside them, read from their
    .import files: dest_files outside .godot, as relative paths."""
    found = set()
    for name in files:
        if not name.endswith(".import") or here / name[:-len(".import")] not in kept:
            continue
        try:
            text = (dst / here / name).read_text(errors="replace")
        except OSError:
            continue
        dest = re.search(r"^dest_files=\[(.*)\]", text, re.M)
        for res in re.findall(r'"res://([^"]+)"', dest.group(1) if dest else ""):
            if not res.startswith(".godot/"):
                found.add(Path(res))
    return found


def match_names(target, dirs, files):
    """Before copying a folder's files into target: give each entry of target that has a name of the source's in
    another case the source's case, and remove an entry that is a file where the source has a folder, or the other
    way round. Returns how many it changed."""
    try:
        present = {name.lower(): name for name in os.listdir(target)}
    except (FileNotFoundError, NotADirectoryError):
        return 0
    changed = 0
    for name, is_dir in [*((d, True) for d in dirs), *((f, False) for f in files)]:
        have = present.get(name.lower())
        if have is None:
            continue
        if have != name:
            # Through another name: on a Windows drive, renaming Player.gd to player.gd does nothing.
            step = target / f".{name}.{os.getpid()}.gdh-rename"
            os.rename(target / have, step)
            os.rename(step, target / name)
            changed += 1
        if (target / name).is_dir() != is_dir:
            if (target / name).is_dir() and not (target / name).is_symlink():
                shutil.rmtree(target / name)
            else:
                (target / name).unlink()
            changed += 1
    return changed


def install_guard(copy):
    for name in GUARD_FILES:
        src, dst = GUARD / name, copy / GUARD_DIR / name
        st = src.stat()
        try:
            if same_file(st, dst.stat()):
                continue
        except FileNotFoundError:
            pass
        copy_file(src, dst, st)


def guard_registered(copy):
    try:
        return GUARD_ENTRY in (copy / EXTENSION_LIST).read_text().split()
    except OSError:
        return False


def write_override(project, copy):
    """The copy's override.cfg: the project's own, if it has one (gdh writes one for some runs: override.py), with
    no_focus after it."""
    own = Path(project) / "override.cfg"
    text = own.read_text(errors="replace") if own.is_file() else ""
    text += NO_FOCUS
    path = copy / "override.cfg"
    try:
        if path.read_text() == text:
            return
    except OSError:
        pass
    tmp = path.with_name(f".override.cfg.{os.getpid()}.gdh-copy")
    tmp.write_text(text)
    os.replace(tmp, path)


def copied(kind, folder, files):
    """files (in folder) on Windows, under root()/kind, in a folder named for their contents, so a run never sees
    another gdh's. Returns that folder."""
    digest = hashlib.sha1()
    for path in files:
        digest.update(str(path.relative_to(folder)).encode() + b"\0" + path.read_bytes() + b"\0")
    base = root() / kind
    dst = base / digest.hexdigest()[:12]
    if not dst.is_dir():
        tmp = base / f".{dst.name}.{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        for path in files:
            target = tmp / path.relative_to(folder)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        try:
            os.rename(tmp, dst)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)  # another run made it first
            if not dst.is_dir():
                raise
    return dst


@functools.cache
def harness_copy():
    """gdh's harness scripts on Windows."""
    return copied("harness", HARNESS, sorted(p for p in HARNESS.rglob("*") if p.is_file() and p.suffix == ".gd"))


@functools.cache
def launcher():
    """gdh_windows_launch.exe on Windows, as a WSL path (Windows starts programs inside WSL slowly)."""
    return copied("bin", GUARD, [LAUNCHER]) / LAUNCHER.name


def launch_cmd(args):
    """The command that starts Godot for Windows with args, through gdh's launcher."""
    return [str(launcher()), to_windows(godot_exe()).replace("/", "\\"), *args]


def add_wslenv(env, names):
    """Pass the variables named to Windows programs, through WSLENV, as they are: an entry the user's WSLENV has for
    one of them, with its flags (APPDATA/u passes it only the other way), gives way."""
    ours = [n for n in dict.fromkeys(names) if n in env]
    kept = [n for n in env.get("WSLENV", "").split(":") if n and n.split("/")[0] not in ours]
    env["WSLENV"] = ":".join(kept + ours)


def editor_env(env):
    """env for Godot for Windows' editor (an import): its settings and caches in gdh's folder, not the user's."""
    home = root() / "editor-home"
    for sub in ("roaming", "local"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    env["APPDATA"] = to_windows(home / "roaming")
    env["LOCALAPPDATA"] = to_windows(home / "local")
    add_wslenv(env, ["APPDATA", "LOCALAPPDATA"])
    return env


def run_import(copy, quiet=True):
    """Godot for Windows' headless import of the copy. Returns its exit code."""
    cmd = launch_cmd(["--headless", "--import", "--path", to_windows(copy)])
    out = subprocess.DEVNULL if quiet else None
    env = editor_env(dict(os.environ))
    code = subprocess.run(cmd, env=env, cwd=copy, stdin=subprocess.DEVNULL, stdout=out, stderr=out).returncode
    if code != 0:
        print(f"gdh: Godot for Windows exited with code {code} while importing; importing again", file=sys.stderr)
        code = subprocess.run(cmd, env=env, cwd=copy, stdin=subprocess.DEVNULL, stdout=out, stderr=out).returncode
    return code


@contextmanager
def locked(copy):
    """One gdh at a time changes a project's copy: a lock in the runtime directory."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache") / "gdh"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(base / f"windows-{copy.name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def refresh(project):
    """Copy what changed in the project to its copy, without importing (gdh live reload: changed scripts)."""
    project = Path(project).resolve()
    copy = copy_of(project)
    with locked(copy):
        return sync(project, copy, protected=[GUARD_DIR])


def prepare_copy(project, imports=True):
    """Bring the project's copy on Windows up to date (files, guard, import), once a process; returns the copy.
    imports=False (--no-import) skips the import check, except for a copy never imported: only an import registers
    the guard. One gdh at a time does this for a project: a lock in the runtime directory keeps two from importing at
    once."""
    project = Path(project).resolve()
    copy = copy_of(project)
    if _synced.get(project, None) in (True, imports):
        return copy
    copy.mkdir(parents=True, exist_ok=True)
    with locked(copy):
        sync(project, copy, protected=[GUARD_DIR])
        install_guard(copy)
        if imports:
            ensure_imported(copy, importer=run_import, where=" on Windows")
        if not guard_registered(copy):
            print("gdh: importing the project on Windows first: gdh's window guard isn't registered in its copy",
                  file=sys.stderr)
            run_import(copy)
        if not guard_registered(copy):
            raise WindowsError(f"Godot for Windows didn't register gdh's window guard in the project's copy "
                               f"({copy / EXTENSION_LIST} lacks {GUARD_ENTRY}). Without it the game would show its "
                               f"window and could take the user's mouse, so gdh doesn't start it. gdh import "
                               f"--project {project} shows Godot's output as it imports the copy.")
    _synced[project] = imports
    return copy


def import_copy(project):
    """gdh import: import the project's copy on Windows, showing Godot's output. Returns its exit code."""
    project = Path(project).resolve()
    copy = copy_of(project)
    copy.mkdir(parents=True, exist_ok=True)
    with locked(copy):
        sync(project, copy, protected=[GUARD_DIR])
        install_guard(copy)
        code = run_import(copy, quiet=False)
    _synced.pop(project, None)
    return code


def user_data():
    """APPDATA for a game, as a Windows path, or None to keep the user's own (GDH_USER_DATA=real)."""
    chosen = os.environ.get("GDH_USER_DATA", "")
    if chosen == "real":
        return None
    home = Path(os.path.abspath(os.path.expanduser(chosen))) if chosen else root() / "user-data"
    home.mkdir(parents=True, exist_ok=True)
    return to_windows(home)


def translate_args(args, project, copy, harness):
    """Godot's arguments with Windows paths: --path's to the copy, the harness's to its copy, and any other absolute
    path to where it is in WSL (the project's own too: an --out there). Arguments after "--" are the game's own, and
    stay as they are."""
    out = []
    for i, arg in enumerate(args):
        if arg == "--":
            return out + list(args[i:])
        previous = args[i - 1] if i else None
        if previous == "--display-driver":
            arg = "windows"
        elif isinstance(arg, str) and arg.startswith("/"):
            path = Path(arg)
            if previous == "--path" and path == project:
                arg = to_windows(copy)
            elif HARNESS == path or HARNESS in path.parents:
                arg = to_windows(harness / path.relative_to(HARNESS))
            else:
                arg = to_windows(path)
        out.append(arg)
    return out


def prepare(project, cmd, env, imports=True):
    """cmd and env, made for Godot for Windows, and the folder to start it in (the copy)."""
    project = Path(project).resolve()
    copy = prepare_copy(project, imports)
    with locked(copy):
        write_override(project, copy)
    harness = harness_copy()
    cmd = launch_cmd(translate_args(cmd[1:], project, copy, harness))
    env = dict(env)
    env.pop("GDH_WINDOWS_GUARD", None)  # (the guard sets it in Godot itself; the harness checks it)
    if "GDH_ARGS" in env:
        env["GDH_ARGS"] = json.dumps(translate_args(json.loads(env["GDH_ARGS"]), project, copy, harness))
    appdata = user_data()
    if appdata:
        env["APPDATA"] = appdata
    add_wslenv(env, [*sorted(n for n in env if n.startswith("GDH_")), *(["APPDATA"] if appdata else [])])
    return cmd, env, copy
