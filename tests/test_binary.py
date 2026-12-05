"""--binary sessions and gdh export --smoke: a build of the testbed's clicker (testbed/binary), and any X program, run
as they are on gdh's display, seen with shot, driven through XTest, waited on, and stopped with nothing left.

Two builds of the clicker run: Godot's release export template beside the clicker's pack, as gdh export writes a Linux
build (skipped without export templates for this Godot version), and gdh's Godot running the pack (--main-pack), which
needs none. gdh export --smoke also runs a Windows export natively on Windows (skipped off WSL on Windows, or without
the Windows template)."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from conftest import TESTBED, gdh
from gdh import blackbox, windows, windows_smoke, x11
from gdh.api import godot_version
from gdh.export import templates_dir
from gdh.godot import GdhError, pid_alive
from gdh.live import LiveError, session_path

SESSION = f"test-binary-{os.getpid()}"
GODOT = shutil.which("godot")
DARK, GREEN = (25, 25, 76), (25, 204, 51)
BUTTON, FIELD = "640,360", "640,460"
PROJECT = 'config_version=5\n\n[application]\n\nconfig/name="clicker"\nrun/main_scene="res://binary/clicker.tscn"\n'
PRESETS = ('[preset.0]\n\nname="Linux"\nplatform="Linux"\nrunnable=true\nexport_filter="all_resources"\n'
           'include_filter=""\nexclude_filter=""\nexport_path="build/clicker.x86_64"\n\n[preset.0.options]\n\n'
           'binary_format/architecture="x86_64"\n\n'
           '[preset.1]\n\nname="Windows"\nplatform="Windows Desktop"\nrunnable=true\nexport_filter="all_resources"\n'
           'include_filter=""\nexclude_filter=""\nexport_path="build/windows/clicker.exe"\n\n[preset.1.options]\n\n'
           'binary_format/architecture="x86_64"\n')
ENGINE = ["--display-driver", "x11", "--audio-driver", "Dummy", "--resolution", "1280x720"]


def release_template():
    """Godot's Linux release export template for the installed version (the .NET build's will do), or None."""
    version = godot_version(GODOT)
    for csharp in (False, True):
        template = templates_dir(version, csharp) / "linux_release.x86_64"
        if template.is_file():
            return template
    return None


@pytest.fixture(scope="session")
def clicker(tmp_path_factory):
    """A project of testbed/binary with a Linux preset, and its pack."""
    project = tmp_path_factory.mktemp("clicker") / "game"
    shutil.copytree(TESTBED / "binary", project / "binary")
    (project / "project.godot").write_text(PROJECT)
    (project / "export_presets.cfg").write_text(PRESETS)
    gdh("export", "--project", project, "--preset", "Linux", "--pack")
    return project


@pytest.fixture(scope="session")
def pack(clicker):
    """How to start the clicker on gdh's Godot: {"binary", "options", "args"}, the user's arguments after args."""
    return {"binary": GODOT, "options": ["--raw"], "export": False,
            "args": ["--main-pack", clicker / "build" / "clicker.pck", *ENGINE, "--"]}


@pytest.fixture(scope="session", params=["export", "pack"])
def build(request, clicker, pack, tmp_path_factory):
    """The clicker as an export (Godot's release template beside its pack), and on gdh's Godot."""
    if request.param == "pack":
        yield pack
        return
    template = release_template()
    if template is None:
        pytest.skip("no Godot export templates for this version")
    directory = tmp_path_factory.mktemp("export")
    binary = directory / "clicker.x86_64"
    shutil.copy(template, binary)
    shutil.copy(clicker / "build" / "clicker.pck", directory / "clicker.pck")
    yield {"binary": binary, "options": [], "args": [], "export": True}
    binary.unlink()


def start(how, name, tmp_path, *user, options=()):
    gdh("live", "start", "--binary", how["binary"], *how["options"], "--session", name, "--out", tmp_path / name,
        *options, "--", *how["args"], *user)
    return json.loads(session_path(name).read_text())


def wait_log(name, regex, timeout=30):
    return gdh("live", "wait", "--log", regex, "--timeout", timeout, "--session", name).stdout


def shot(name):
    path = gdh("live", "shot", "--session", name).stdout.split("normal: ")[1].strip()
    return Image.open(path)


def near(pixel, color):
    return all(abs(a - b) <= 4 for a, b in zip(pixel, color))


def wait_for(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return False


def assert_nothing_left(session):
    """The program, its runner, the watchdog and the display have all stopped, and the session is gone."""
    display = session["instances"][0]["display"]
    pids = [session["pid"], session["runner"], session["watchdog"], *display["groups"]]
    assert wait_for(lambda: not any(pid_alive(p) for p in pids)), [p for p in pids if pid_alive(p)]
    assert not session_path(session["name"]).exists()
    if display.get("runtime_dir"):
        assert not Path(display["runtime_dir"]).exists()


def test_an_export_takes_a_click_that_changes_what_it_draws(build, tmp_path):
    name = f"{SESSION}-click"
    session = start(build, name, tmp_path)
    try:
        ready = wait_log(name, "clicker: ready")
        assert f"export {str(build['export']).lower()}" in ready
        # The program logs that it's ready before its first frame reaches the screen, which comes a while later on
        # software Vulkan: until then the screen shows Godot's boot splash.
        assert wait_for(lambda: near(shot(name).getpixel((20, 20)), DARK))
        sent = gdh("live", "input", "--click", BUTTON, "--session", name).stdout
        assert 'on window 1280x720 at 0,0 "clicker' in sent
        # One click: gdh gives the window the focus first, which Godot would otherwise take from the click.
        assert "clicker: clicked 1" in wait_log(name, "clicker: clicked")
        assert wait_for(lambda: near(shot(name).getpixel((20, 20)), GREEN))
        status = json.loads(gdh("live", "status", "--session", name, "--json").stdout)
        assert status["running"] and status["export"] == build["export"]
        assert [(w["width"], w["height"]) for w in status["windows"]] == [(1280, 720)]
    finally:
        gdh("live", "stop", "--session", name)
    assert_nothing_left(session)


def test_keys_text_and_the_wheel_reach_it(pack, tmp_path):
    name = f"{SESSION}-keys"
    start(pack, name, tmp_path)
    try:
        wait_log(name, "clicker: ready")
        gdh("live", "input", "--click", FIELD, "--type", "Hi there!", "--key", "Return", "--move", "300,300",
            "--wheel", "up:2", "--right-click", "100,100", "--key", "ctrl+a", "--session", name)
        assert "clicker: typed Hi there!" in wait_log(name, "clicker: typed")
        assert "wheel up" in wait_log(name, "wheel up")
        assert "right click at 100,100" in wait_log(name, "right click")
        assert "Ctrl+A" in wait_log(name, "key Ctrl\\+A")
        # A position off the screen, or an unknown key, sends nothing.
        for bad in (["--click", "5000,10"], ["--key", "NoSuchKey"]):
            proc = gdh("live", "input", "--key", "Escape", *bad, "--session", name, check=False)
            assert proc.returncode == 1
        assert "key Escape" not in Path(tmp_path / name / "program.log").read_text()
    finally:
        gdh("live", "stop", "--session", name)


def test_wait_log_returns_when_the_line_appears_and_times_out(pack, tmp_path):
    name = f"{SESSION}-wait"
    start(pack, name, tmp_path, "--exit-after", "8")
    try:
        assert wait_log(name, "clicker: ready").strip() == "clicker: ready, export false"
        # The next --log looks after the line the last one matched.
        began = time.monotonic()
        late = gdh("live", "wait", "--log", "clicker: ready", "--timeout", "1", "--session", name, check=False)
        assert late.returncode == 1 and "No line matching 'clicker: ready'" in late.stderr
        assert 0.9 < time.monotonic() - began < 6
        assert "window 1280x720" in gdh("live", "wait", "--window", "--session", name).stdout
        assert gdh("live", "wait", "--seconds", "0.5", "--session", name).returncode == 0
        # A line written as it quits is found, after it has quit.
        assert "quitting" in wait_log(name, "quitting")
        assert "exited with code 0" in gdh("live", "wait", "--exit", "--session", name).stdout
    finally:
        gdh("live", "stop", "--session", name)


def test_an_exit_is_reported_with_its_code_and_log(pack, tmp_path):
    name = f"{SESSION}-exit"
    session = start(pack, name, tmp_path, "--exit-after", "1", "--code", "3")
    try:
        ended = gdh("live", "wait", "--exit", "--session", name).stdout
        assert "the program exited with code 3" in ended and "clicker: quitting with code 3" in ended
        status = gdh("live", "status", "--session", name)
        assert "exited with code 3" in status.stdout and "quitting with code 3" in status.stdout
        assert json.loads(gdh("live", "status", "--session", name, "--json").stdout)["exit"]["code"] == 3
        # Commands that need it running say how it ended.
        refused = gdh("live", "shot", "--session", name, check=False)
        assert refused.returncode == 1 and "exited with code 3" in refused.stderr
        assert "quitting with code 3" in refused.stderr
    finally:
        gdh("live", "stop", "--session", name)
    assert_nothing_left(session)


def test_a_killed_program_is_reported_with_its_signal(pack, tmp_path):
    name = f"{SESSION}-killed"
    session = start(pack, name, tmp_path, "--kill-after", "1")
    try:
        waited = gdh("live", "wait", "--seconds", "20", "--session", name, check=False)
        assert waited.returncode == 1
        assert "was ended with signal 9 (SIGKILL)" in waited.stderr and "clicker: killing itself" in waited.stderr
        assert json.loads(gdh("live", "status", "--session", name, "--json").stdout)["exit"]["code"] == -9
    finally:
        gdh("live", "stop", "--session", name)
    assert_nothing_left(session)


def test_commands_that_need_the_harness_say_so(pack, tmp_path):
    name = f"{SESSION}-harness"
    start(pack, name, tmp_path)
    try:
        for command in (["eval", "1"], ["step", "1"], ["tree"], ["probes"], ["shot", "--view", "wireframe"]):
            proc = gdh("live", *command, "--session", name, check=False)
            assert proc.returncode == 1 and "harness" in proc.stderr, command
    finally:
        gdh("live", "stop", "--session", name)


def test_the_program_is_kept_off_the_users_session(pack, tmp_path):
    name = f"{SESSION}-isolated"
    session = start(pack, name, tmp_path, "--open", "https://example.com/")
    try:
        assert "clicker: opening https://example.com/: OK" in wait_log(name, "clicker: opening")
        env = dict(item.split("=", 1) for item in
                   Path(f"/proc/{session['pid']}/environ").read_text().split("\0") if "=" in item)
        assert env["DISPLAY"] == session["instances"][0]["display"]["name"]
        assert env["WAYLAND_DISPLAY"] == "gdh-no-wayland"
        assert env["XDG_RUNTIME_DIR"].startswith(session["shims"]) and not os.listdir(env["XDG_RUNTIME_DIR"])
        assert env["DBUS_SESSION_BUS_ADDRESS"].startswith(f"unix:path={session['shims']}")
        assert env["PATH"].split(":")[0] == session["shims"] and env["DISABLE_MANGOHUD"] == "1"
        assert env["XDG_DATA_HOME"].endswith("gdh/user-data")
        # The URL went to the stand-in, which logged it, and no browser started.
        assert "gdh: xdg-open https://example.com/" in Path(session["log"]).read_text()
        assert json.loads(gdh("live", "status", "--session", name, "--json").stdout)["spawned"] == []
    finally:
        gdh("live", "stop", "--session", name)


def test_keep_children_drives_what_a_launcher_hands_off_to(pack, tmp_path):
    launcher = tmp_path / "launcher.sh"
    launcher.write_text('#!/bin/sh\necho "launcher: handing off"\n"$@" &\nexit 0\n')
    launcher.chmod(0o755)
    name = f"{SESSION}-launcher"
    session = start({**pack, "binary": launcher, "args": [GODOT, *pack["args"]]}, name, tmp_path,
                    options=["--keep-children"])
    try:
        wait_log(name, "clicker: ready")
        status = json.loads(gdh("live", "status", "--session", name, "--json").stdout)
        assert not status["running"] and status["exit"]["code"] == 0
        [child] = [p["pid"] for p in status["spawned"]]
        gdh("live", "input", "--click", BUTTON, "--session", name)
        wait_log(name, "clicker: clicked 1")
        assert wait_for(lambda: near(shot(name).getpixel((20, 20)), GREEN))
        assert "the session lasts while the processes it spawned run" in gdh("live", "status", "--session", name).stdout
    finally:
        gdh("live", "stop", "--session", name)
    assert wait_for(lambda: not pid_alive(child))
    assert_nothing_left(session)


def test_any_x_program_runs_and_is_driven(tmp_path):
    if not shutil.which("xmessage"):
        pytest.skip("needs xmessage")
    name = f"{SESSION}-xmessage"
    started = gdh("live", "start", "--binary", "xmessage", "--session", name, "--out", tmp_path, "--",
                  "-center", "-default", "okay", "-buttons", "okay:7,no:4", "hello from gdh").stdout
    try:
        assert "run as it is" in started and '"xmessage"' in started
        gdh("live", "input", "--key", "Return", "--session", name)
        assert "exited with code 7" in gdh("live", "wait", "--exit", "--session", name).stdout
    finally:
        gdh("live", "stop", "--session", name)


def test_a_program_that_ends_before_its_window_fails_start(tmp_path):
    name = f"{SESSION}-early"
    proc = gdh("live", "start", "--binary", "sh", "--session", name, "--out", tmp_path, "--",
               "-c", "echo going; exit 4", check=False)
    assert proc.returncode == 1
    assert "exited with code 4" in proc.stderr and "before it showed a window" in proc.stderr and "going" in proc.stderr
    assert not session_path(name).exists()
    missing = gdh("live", "start", "--binary", tmp_path / "nothing", "--session", name, check=False)
    assert missing.returncode == 1 and "No program" in missing.stderr


def test_the_idle_timeout_stops_the_program(tmp_path):
    name = f"{SESSION}-idle"
    gdh("live", "start", "--binary", "sh", "--no-wait", "--idle-timeout", "2", "--session", name, "--out", tmp_path,
        "--", "-c", "echo idling; sleep 60")
    session = json.loads(session_path(name).read_text())
    try:
        assert wait_for(lambda: not pid_alive(session["pid"]), 10)
        status = json.loads(gdh("live", "status", "--session", name, "--json").stdout)
        assert status["exit"]["idle"]
        assert "--idle-timeout" in gdh("live", "status", "--session", name).stdout
    finally:
        gdh("live", "stop", "--session", name)
    assert_nothing_left(session)


def test_export_smoke_passes_a_good_build_and_fails_a_bad_one(clicker, tmp_path):
    def smoke(*user):
        return gdh("export", "--project", clicker, "--preset", "Linux", "--pack", "--smoke", "2",
                   "--smoke-out", tmp_path / "smoke", *(["--", *user] if user else []), check=False)

    good = smoke()
    assert good.returncode == 0 and "smoke: passed: ran 2 s" in good.stdout
    assert near(Image.open(tmp_path / "smoke" / "smoke.png").getpixel((20, 20)), DARK)
    erring = smoke("--error")
    assert erring.returncode == 1 and "1 engine error in its log" in erring.stdout
    assert "clicker: an error as it starts" in erring.stdout
    early = smoke("--exit-after", "0.2")
    assert early.returncode == 1 and "exited with code 0" in early.stdout and "before 2 s" in early.stdout


def test_export_smoke_runs_a_real_export(clicker, tmp_path):
    if not templates_dir(godot_version(GODOT), False).is_dir():
        pytest.skip("no Godot export templates for this version")
    proc = gdh("export", "--project", clicker, "--preset", "Linux", "--smoke", "2", "--smoke-out", tmp_path, check=False)
    assert proc.returncode == 0 and "smoke: passed" in proc.stdout, proc.stdout + proc.stderr


def smoke_on_windows(clicker, out, *user, seconds="6"):
    """gdh export --smoke of the clicker's Windows preset, natively on Windows; skips off WSL on Windows, or without the
    Windows template. Six seconds by default: a fresh copy of the build takes a few to start (Windows scans it)."""
    why = windows_smoke.unavailable("auto")
    if why:
        pytest.skip(f"needs WSL on Windows: {why}")
    if not (templates_dir(godot_version(GODOT), False) / "windows_release_x86_64.exe").is_file():
        pytest.skip("no Godot Windows export template for this version")
    return gdh("export", "--project", clicker, "--preset", "Windows", "--smoke", seconds, "--smoke-out", out,
               "--display", "auto", *(["--", *user] if user else []), check=False)


def windows_left():
    """The clicker still running on Windows, and the folders gdh left there for its builds."""
    tasks = subprocess.run(["tasklist.exe", "/FI", "IMAGENAME eq clicker.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=30).stdout
    return [line for line in tasks.splitlines() if line.startswith('"clicker.exe"')] + \
        sorted(str(p) for p in (windows.root() / "smoke").glob("clicker-*"))


def test_export_smoke_runs_a_windows_build_natively_on_windows(clicker, tmp_path):
    proc = smoke_on_windows(clicker, tmp_path, seconds="3")
    assert proc.returncode == 0 and "smoke: passed: ran 3 s on Windows" in proc.stdout, proc.stdout + proc.stderr
    assert "clicker: ready, export true" in (tmp_path / "program.log").read_text()
    # The game's own screen, at the size asked for, though its window never showed.
    screen = Image.open(tmp_path / "smoke.png").convert("RGB")
    assert screen.size == (1280, 720)
    assert near(screen.getpixel((20, 20)), DARK) and near(screen.getpixel((1260, 710)), DARK)
    assert wait_for(lambda: not windows_left()), windows_left()
    # The build as it was exported: the guard and override.cfg went beside gdh's copy of it.
    built = sorted(p.name for p in (clicker / "build" / "windows").iterdir() if p.name != ".gdignore")
    assert built == ["clicker.exe", "clicker.pck"]


def test_export_smoke_fails_a_windows_build_that_crashes_errs_or_exits_early(clicker, tmp_path):
    crashed = smoke_on_windows(clicker, tmp_path, "--crash-after", "0.5")
    assert crashed.returncode == 1 and "the build crashed (exit code 29)" in crashed.stdout, crashed.stdout
    assert "Godot crashed (Windows exception 0xC000001D)" in crashed.stdout  # (the end of its log)
    erring = smoke_on_windows(clicker, tmp_path, "--error")
    assert erring.returncode == 1 and "1 engine error in its log" in erring.stdout
    assert "clicker: an error as it starts" in erring.stdout
    early = smoke_on_windows(clicker, tmp_path, "--exit-after", "0.2", "--code", "3")
    assert early.returncode == 1 and "exited with code 3" in early.stdout and "before 6 s" in early.stdout
    assert wait_for(lambda: not windows_left()), windows_left()


def test_export_smoke_runs_a_windows_dedicated_server_build(clicker, tmp_path):
    """A dedicated server build runs headless: no window to guard, and no screen to save."""
    server = clicker.parent / "server"
    if not server.exists():
        shutil.copytree(clicker, server, ignore=shutil.ignore_patterns("build", ".godot"))
        (server / "export_presets.cfg").write_text(
            PRESETS.replace('name="Windows"\nplatform="Windows Desktop"\nrunnable=true\n',
                            'name="Windows"\nplatform="Windows Desktop"\nrunnable=true\ndedicated_server=true\n'))
    proc = smoke_on_windows(server, tmp_path, seconds="3")
    assert proc.returncode == 0 and "smoke: passed: ran 3 s on Windows; screen: none (a headless build" in proc.stdout, \
        proc.stdout + proc.stderr
    assert wait_for(lambda: not windows_left()), windows_left()


def test_export_smoke_of_a_windows_preset_runs_only_on_windows(clicker, tmp_path):
    def smoke(*options, **env):
        return subprocess.run([sys.executable, "-m", "gdh", "export", "--project", str(clicker), "--preset", "Windows",
                               "--smoke", "2", "--out", str(tmp_path / "game.exe"), *options], capture_output=True,
                              text=True, env={**os.environ, **env}, timeout=120)

    # Off WSL, and on an X display, it's refused before exporting: gdh doesn't run Windows builds under Wine.
    off = smoke("--display", "auto", WSL_DISTRO_NAME="")
    assert off.returncode == 1 and "natively on Windows, from WSL, never under Wine" in off.stderr, off.stderr
    assert "gdh isn't running under WSL here" in off.stderr
    x = smoke("--display", "xvfb")
    assert x.returncode == 1 and "--display xvfb is an X display" in x.stderr, x.stderr
    assert not (tmp_path / "game.exe").exists()


def test_a_windows_build_is_copied_with_its_folder(tmp_path):
    def files(folder, names, old=()):
        for name in (*names, *old):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(b"MZ")
        for name in old:
            os.utime(folder / name, (time.time() - 3600, time.time() - 3600))

    # The files beside the build, whenever they were put there (GodotSteam's steam_appid.txt), and what the export
    # wrote in folders (a C# build's data folder, named for its assembly; the D3D12 libraries); not a folder that was
    # there before (it may be anything: --out ~/game.exe), a hidden file, a broken link or gdh's mark.
    build = tmp_path / "build"
    files(build, ["game.exe", "game.pck", "x86_64/D3D12Core.dll", "data_MyGame_windows_x86_64/MyGame.dll", ".gdignore"],
          old=["steam_appid.txt", ".env", "mods/big.pck", "x86_64/old.dll"])
    (build / "gone").symlink_to(build / "nowhere")
    # A dependency the export wrote again into folders that were there before (a GDExtension's, by its target path).
    files(build, [], old=["vendor/plugins/helper.dll"])
    for folder in (build / "vendor" / "plugins", build / "vendor"):
        os.utime(folder, (time.time() - 3600, time.time() - 3600))
    since = time.time_ns()
    (build / "vendor" / "plugins" / "helper.dll").write_bytes(b"MZ again")
    assert windows_smoke.build_files(build / "game.exe", since) == [
        "data_MyGame_windows_x86_64/MyGame.dll", "game.exe", "game.pck", "steam_appid.txt", "vendor/plugins/helper.dll",
        "x86_64/D3D12Core.dll"]
    # A build exported into the project's own folder: the files beside it, and none of the project's folders.
    project = tmp_path / "project"
    files(project, [], old=["project.godot", "art/hero.png"])
    since = time.time_ns()
    files(project, ["game.exe", "game.pck", "libgame.windows.x86_64.dll"])
    assert windows_smoke.build_files(project / "game.exe", since) == ["game.exe", "game.pck",
                                                                     "libgame.windows.x86_64.dll", "project.godot"]


def fake_windows(tmp_path, monkeypatch, script):
    """windows_smoke.run without Windows: gdh's folder on Windows is one here, and gdh's launcher a shell script that
    plays the game, run in the copy's folder (so ../gdh is where gdh asks for the screen). Returns a stand-in build:
    an x86_64 Windows executable's header, beside a pack."""
    monkeypatch.setenv("GDH_WINDOWS_DIR", str(tmp_path / "windows"))
    launcher = tmp_path / "launcher.sh"
    launcher.write_text("#!/bin/sh\n" + script)
    launcher.chmod(0o755)
    monkeypatch.setattr(windows, "launcher", lambda: launcher)
    build = tmp_path / "build"
    build.mkdir()
    exe = build / "game.exe"
    exe.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + windows.AMD64.to_bytes(2, "little"))
    (build / "game.pck").write_bytes(b"GDPC")
    return exe


def saves_its_screen(tmp_path):
    """The stand-in game's script: it starts as gdh_smoke.gd does, and saves its screen when gdh asks."""
    Image.new("RGB", (64, 36), DARK).save(tmp_path / "screen.png")
    return ('echo "gdh_windows_guard: keeping the game off the desktop"; echo "gdh_smoke: watching"; pwd\n'
            'while [ ! -e ../gdh/shoot ]; do sleep 0.05; done\n'
            f'cp {tmp_path / "screen.png"} ../gdh/smoke.png\n'
            'sleep 30\n')


def test_a_windows_build_that_crashes_while_gdh_waits_for_its_screen_fails(tmp_path, monkeypatch):
    exe = fake_windows(tmp_path, monkeypatch, 'echo "gdh_smoke: watching"\n'
                                              'while [ ! -e ../gdh/shoot ]; do sleep 0.05; done\n'
                                              'echo "gdh_windows_launch: Godot crashed (Windows exception 0xC0000005)"\n'
                                              'exit 5\n')
    passed, lines = windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])
    assert not passed and "crashed (exit code 5)" in lines[0], lines


def test_a_windows_smoke_needs_no_x_display(tmp_path, monkeypatch):
    exe = fake_windows(tmp_path, monkeypatch, saves_its_screen(tmp_path))
    monkeypatch.delenv("DISPLAY", raising=False)
    passed, lines = windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])
    assert passed and lines[0] == f"ran 1 s on Windows; screen: {tmp_path / 'out' / 'smoke.png'}", lines
    assert Image.open(tmp_path / "out" / "smoke.png").size == (64, 36)


def test_a_windows_build_runs_from_one_folder_run_after_run(tmp_path, monkeypatch):
    """Windows remembers each program it runs by its path (the shell's MuiCache): one folder a build keeps its entry to
    one. The folder is gone after each run."""
    exe = fake_windows(tmp_path, monkeypatch, saves_its_screen(tmp_path))
    folders = []
    for _ in range(2):
        assert windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])[0]
        folders.append((tmp_path / "out" / "program.log").read_text().splitlines()[1])
    assert folders[0] == folders[1] and not Path(folders[0]).exists(), folders


def test_a_windows_build_the_guard_didnt_hold_fails(tmp_path, monkeypatch):
    """No line from gdh's window guard in the log (a template that never loads the tablet API, say), and no
    gdh_smoke.gd to stop it (a build that ignores override.cfg): its window may have shown, so it fails."""
    exe = fake_windows(tmp_path, monkeypatch, 'echo "Godot Engine (a stand-in)"\nsleep 30\n')
    monkeypatch.setattr(windows_smoke, "SHOT_SECONDS", 0.5)
    passed, lines = windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])
    assert not passed and "without gdh's window guard" in lines[0], lines


def test_a_windows_smoke_checks_its_resolution(tmp_path, monkeypatch):
    exe = fake_windows(tmp_path, monkeypatch, "sleep 30\n")
    with pytest.raises(GdhError):
        windows_smoke.run(exe, 1, tmp_path / "out", "800x600x1", [])


def test_the_runner_stays_in_gdhs_folder_and_starts_the_program_in_its_own(tmp_path):
    """(A relative PYTHONPATH, as with PYTHONPATH=src, must still find gdh from the runner.)"""
    log, exit_file = tmp_path / "log", tmp_path / "exit.json"
    (tmp_path / "game").mkdir()
    runner, pid = blackbox.run(["sh", "-c", "pwd; sleep 30"], dict(os.environ), log, exit_file, "test",
                               cwd=tmp_path / "game")
    try:
        assert wait_for(lambda: log.read_text().strip())
        assert log.read_text().strip() == str(tmp_path / "game")
        assert os.readlink(f"/proc/{runner.pid}/cwd") == os.getcwd()
    finally:
        blackbox.stop_run(pid, runner, None, "test")


def test_a_windows_build_that_exits_after_its_time_passes(tmp_path, monkeypatch):
    """A game alive at the end of its seconds ran them, as on Linux, though it exits before it saves its screen."""
    exe = fake_windows(tmp_path, monkeypatch, 'echo "gdh_windows_guard: keeping the game off the desktop"\n'
                                              'echo "gdh_smoke: watching"\n'
                                              'while [ ! -e ../gdh/shoot ]; do sleep 0.05; done\n'
                                              'exit 0\n')
    passed, lines = windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])
    assert passed and lines[0].startswith("ran 1 s on Windows; screen: none (it exited with code 0"), lines


def test_a_windows_smoke_passes_the_gpu_index_and_says_why_theres_no_screen(tmp_path, monkeypatch):
    # A build that ignores override.cfg (application/config/disable_project_settings_override) has no gdh_smoke.gd.
    exe = fake_windows(tmp_path, monkeypatch, 'echo "gdh_windows_guard: keeping the game off the desktop"\n'
                                              'echo "$@"\nsleep 30\n')
    monkeypatch.setenv("GDH_GPU_INDEX", "1")
    monkeypatch.setattr(windows_smoke, "SHOT_SECONDS", 0.5)
    passed, lines = windows_smoke.run(exe, 1, tmp_path / "out", "640x360", [])
    assert "--gpu-index 1" in (tmp_path / "out" / "program.log").read_text()
    assert passed and "screen: none" in lines[0] and "override.cfg" in lines[0], lines


def test_exports_are_told_from_other_programs_and_endings_described(tmp_path):
    embedded = tmp_path / "embedded.x86_64"
    embedded.write_bytes(b"\x7fELF...pack...GDPC")
    beside = tmp_path / "game.x86_64"
    beside.write_bytes(b"\x7fELF")
    (tmp_path / "game.pck").write_bytes(b"GDPC")
    other = tmp_path / "tool"
    other.write_bytes(b"\x7fELF")
    assert blackbox.export_pack(embedded) == embedded
    assert blackbox.export_pack(beside) == tmp_path / "game.pck"
    assert blackbox.export_pack(other) is None
    assert blackbox.command(other, ["--a"], "640x360", None) == [str(other), "--a"]
    assert blackbox.command(beside, ["--a"], "640x360", beside)[-2:] == ["--", "--a"]
    log = tmp_path / "log"
    log.write_text("handle_crash: Program crashed with signal 11\n")
    assert blackbox.describe_exit({"code": -11, "seconds": 1, "idle": False}, log).startswith("crashed with signal 11 "
                                                                                            "(SIGSEGV)")
    assert blackbox.describe_exit({"code": -15, "seconds": 1, "idle": False}, tmp_path / "none").startswith(
        "was ended with signal 15 (SIGTERM)")
    # On Windows a crash ends the program with an exit code: gdh's launcher says in the log that it was one.
    log.write_text("gdh_windows_launch: Godot crashed (Windows exception 0xC000001D)\n")
    assert blackbox.describe_exit({"code": 29, "seconds": 1, "idle": False}, log).startswith("crashed (exit code 29)")
    assert blackbox.describe_exit({"code": 29, "seconds": 1, "idle": False}, tmp_path / "none").startswith(
        "exited with code 29")
    assert x11.parse_key("ctrl+s") == [0xffe3, ord("s")]
    assert x11.parse_key("Enter") == [0xff0d]
    with pytest.raises(LiveError):
        blackbox.plan([("click", "10,5000")], (1280, 720))
    with pytest.raises(x11.X11Error):
        x11.parse_key("NoSuchKey")
