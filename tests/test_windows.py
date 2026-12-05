"""--display windows: Godot for Windows, run from WSL (windows.py), and gdh_windows_guard.

The unit tests run anywhere. The tests that run games need WSL and Godot for Windows, and skip without them."""
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from conftest import TESTBED, gdh
from gdh import display as display_module
from gdh import windows
from gdh.godot import HARNESS, GdhError
from gdh.windows import LAUNCHER

MOUNTS = {"/mnt/c": "C", "/mnt/d": "D"}
WINDOWS = windows.unavailable(TESTBED) is None if windows.under_wsl() else False
needs_windows = pytest.mark.skipif(not WINDOWS, reason="needs WSL and Godot for Windows")


def test_to_windows_names_drive_paths_by_letter_and_the_rest_through_wsl_localhost():
    assert windows.to_windows("/mnt/c/Users/me/x.png", MOUNTS, "arch") == "C:/Users/me/x.png"
    assert windows.to_windows("/mnt/d", MOUNTS, "arch") == "D:/"
    assert windows.to_windows("/home/me/game/out", MOUNTS, "arch") == "//wsl.localhost/arch/home/me/game/out"
    assert windows.to_windows("/mnt/cd/x", MOUNTS, "arch") == "//wsl.localhost/arch/mnt/cd/x"
    assert windows.to_windows("/home/me/../me/./x", MOUNTS, "arch") == "//wsl.localhost/arch/home/me/x"


def test_wsl_path_of_reads_back_what_to_windows_wrote_and_leaves_other_text():
    gdh_dir = ("C:/Users/me/AppData/Local/gdh",)
    for path in ("/mnt/c/Users/me/AppData/Local/gdh/user-data/x.png", "/home/me/game/out", "/"):
        assert windows.wsl_path_of(windows.to_windows(path, MOUNTS, "arch"), MOUNTS, "arch", gdh_dir) == path
    assert windows.wsl_path_of(r"\\wsl.localhost\arch\home\me", MOUNTS, "arch") == "/home/me"
    assert windows.wsl_path_of("//wsl$/arch/home/me", MOUNTS, "arch") == "/home/me"
    assert windows.wsl_path_of("c:\\users\\me\\appdata\\local\\gdh\\x", MOUNTS, "arch", gdh_dir) == \
        "/mnt/c/users/me/appdata/local/gdh/x"
    for text in ("res://x.tscn", "/root/Main", "//wsl.localhost/other/home", "E:/x", "a label: C:/x", "",
                 "C:/save", "C:/Users/me/AppData/Local/gdhx/y"):
        assert windows.wsl_path_of(text, MOUNTS, "arch", gdh_dir) is None


def test_to_wsl_strings_changes_whole_strings_in_replies():
    reply = {"ok": True, "shots": {"normal": "//wsl.localhost/arch/home/me/s.png"}, "names": ["/root/Main", "C:/x"],
             "frame": 3, "text": "saved to //wsl.localhost/arch/home/me", "user": "C:/gdh/user-data/Godot"}
    assert windows.to_wsl_strings(reply, MOUNTS, "arch", ("C:/gdh",)) == {
        "ok": True, "shots": {"normal": "/home/me/s.png"}, "names": ["/root/Main", "C:/x"], "frame": 3,
        "text": "saved to //wsl.localhost/arch/home/me", "user": "/mnt/c/gdh/user-data/Godot"}


def test_translate_args_points_godot_at_the_copies_and_leaves_the_games_own_arguments(monkeypatch):
    monkeypatch.setattr(windows, "drive_mounts", lambda: MOUNTS)
    monkeypatch.setenv("WSL_DISTRO_NAME", "arch")
    project, copy, harness = Path("/home/me/game"), Path("/mnt/c/gdh/projects/game-1"), Path("/mnt/c/gdh/harness/abc")
    args = ["--display-driver", "x11", "--rendering-driver", "vulkan", "--resolution", "1280x720",
            "--path", str(project), "--script", str(HARNESS / "capture.gd"), "--write-movie", "/home/me/out/m.avi",
            "--", "--level", "/home/me/level.json"]
    assert windows.translate_args(args, project, copy, harness) == [
        "--display-driver", "windows", "--rendering-driver", "vulkan", "--resolution", "1280x720",
        "--path", "C:/gdh/projects/game-1", "--script", "C:/gdh/harness/abc/capture.gd",
        "--write-movie", "//wsl.localhost/arch/home/me/out/m.avi", "--", "--level", "/home/me/level.json"]
    assert windows.translate_args(["--scene", "res://a.tscn", "--out", "/home/me/out"], project, copy, harness) == [
        "--scene", "res://a.tscn", "--out", "//wsl.localhost/arch/home/me/out"]
    # The project's own path is the copy only as --path: an --out there is where it is.
    assert windows.translate_args(["--out", str(project)], project, copy, harness) == [
        "--out", "//wsl.localhost/arch/home/me/game"]


def test_add_wslenv_adds_each_name_once_after_the_users_own():
    env = {"WSLENV": "WT_SESSION:WT_PROFILE_ID", "GDH_ARGS": "[]", "APPDATA": "C:/x", "GDH_TOKEN": "t"}
    windows.add_wslenv(env, ["GDH_ARGS", "GDH_TOKEN", "APPDATA", "GDH_MISSING"])
    assert env["WSLENV"] == "WT_SESSION:WT_PROFILE_ID:GDH_ARGS:GDH_TOKEN:APPDATA"
    # The user's own entry for one of them, with a flag that would keep it from reaching Windows, gives way.
    env = {"WSLENV": "APPDATA/u:USERPROFILE/p", "APPDATA": "C:/gdh/user-data"}
    windows.add_wslenv(env, ["APPDATA"])
    assert env["WSLENV"] == "USERPROFILE/p:APPDATA"
    env = {"GDH_ARGS": "[]"}
    windows.add_wslenv(env, ["GDH_ARGS"])
    assert env["WSLENV"] == "GDH_ARGS"


def test_version_key_picks_the_newest_stable_godot():
    names = ["Godot_v4.7.2-rc1_win64.exe", "Godot_v4.10.1-stable_win64.exe", "Godot_v4.7.2-stable_win64.exe",
             "Godot_v4.9-stable_win64.exe"]
    assert max((Path(n) for n in names), key=windows.version_key).name == "Godot_v4.10.1-stable_win64.exe"
    assert max((Path(n) for n in names[:3:2]), key=windows.version_key).name == "Godot_v4.7.2-stable_win64.exe"


def test_godot_exe_takes_64_bit_godot_and_its_console_wrappers_name(tmp_path, monkeypatch):
    def exe(name, machine):
        path = tmp_path / name
        path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + machine.to_bytes(2, "little"))
        return path
    gui = exe("Godot_v4.7.2-stable_win64.exe", windows.AMD64)
    exe("Godot_v4.7.2-stable_win64_console.exe", windows.AMD64)
    for chosen in ("Godot_v4.7.2-stable_win64.exe", "Godot_v4.7.2-stable_win64_console.exe"):
        monkeypatch.setenv("GDH_WINDOWS_GODOT", str(tmp_path / chosen))
        assert windows.godot_exe() == gui
    monkeypatch.setenv("GDH_WINDOWS_GODOT", str(exe("Godot_v4.7.2-stable_win32.exe", 0x14C)))
    with pytest.raises(GdhError, match="isn't Godot for 64-bit Windows"):
        windows.godot_exe()
    monkeypatch.setenv("GDH_WINDOWS_GODOT", str(tmp_path / "missing.exe"))
    with pytest.raises(GdhError, match="isn't a file"):
        windows.godot_exe()


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file())


def test_sync_copies_what_changed_and_removes_what_went(tmp_path):
    src, dst = tmp_path / "game", tmp_path / "copy"
    files = {"project.godot": "x", "main.tscn": "scene", "art/hero.png": "png", "art/hero.png.import": "imp",
             ".gitignore": "*", "data/.gdignore": "", "data/level.json": "{}", ".hidden/x.gd": "h",
             ".godot/imported/a.ctex": "c", "captures/live/s.png": "s", "override.cfg": "o", "sub/captures/k.txt": "k",
             "addons/guard/theirs.txt": "never copied"}
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    assert windows.sync(src, dst, protected=["addons/guard"]) == 8
    assert tree(dst) == [".gitignore", "art/hero.png", "art/hero.png.import", "data/.gdignore", "data/level.json",
                         "main.tscn", "project.godot", "sub/captures/k.txt"]
    assert (dst / "main.tscn").stat().st_mtime_ns // 100_000 == (src / "main.tscn").stat().st_mtime_ns // 100_000
    assert windows.sync(src, dst, protected=["addons/guard"]) == 0

    # What only the copy has: Godot's import cache, a guard, and what an import there wrote beside a source.
    for name in (".godot/uid_cache.bin", "addons/guard/guard.dll", "main.tscn.uid", "stray.txt", "gone/old.gd"):
        (dst / name).parent.mkdir(parents=True, exist_ok=True)
        (dst / name).write_text("copy's")
    (src / "main.tscn").write_text("scene, changed")
    (src / "art/hero.png").unlink()
    (src / "art/hero.png.import").unlink()
    assert windows.sync(src, dst, protected=["addons/guard"]) == 5  # main.tscn; hero.png and .import, stray, old.gd
    assert tree(dst) == [".gitignore", ".godot/uid_cache.bin", "addons/guard/guard.dll", "data/.gdignore",
                         "data/level.json", "main.tscn", "main.tscn.uid", "project.godot", "sub/captures/k.txt"]
    assert (dst / "main.tscn").read_text() == "scene, changed"
    assert not (dst / "gone").exists() and not (dst / "art").exists()


def test_sync_follows_renames_in_case_and_files_that_became_folders(tmp_path):
    src, dst = tmp_path / "game", tmp_path / "copy"
    (src / "Art").mkdir(parents=True)
    (src / "Art/Hero.png").write_text("png")
    (src / "level").write_text("a file")
    windows.sync(src, dst)
    # On Windows, Art/Hero.png and art/hero.png are one file: a rename in case keeps it, in the new case.
    (src / "Art/Hero.png").rename(src / "Art/hero.png")
    (src / "Art").rename(src / "art")
    (src / "level").unlink()
    (src / "level").mkdir()
    (src / "level/one.tscn").write_text("scene")
    windows.sync(src, dst)
    assert tree(dst) == ["art/hero.png", "level/one.tscn"]
    assert sorted(os.listdir(dst)) == ["art", "level"]


def test_sync_follows_links_to_folders_but_not_loops(tmp_path):
    shared, src, dst = tmp_path / "shared", tmp_path / "game", tmp_path / "copy"
    (shared / "sub").mkdir(parents=True)
    (shared / "sub/tex.png").write_text("png")
    src.mkdir()
    (src / "assets").symlink_to(shared, target_is_directory=True)
    (src / "levels").mkdir()
    (src / "levels/shared").symlink_to(shared, target_is_directory=True)  # the same folder by a second path
    (shared / "sub/loop").symlink_to(shared, target_is_directory=True)
    (shared / "other").mkdir()
    (shared / "other/back").symlink_to(shared / "sub", target_is_directory=True)
    (shared / "sub/over").symlink_to(shared / "other", target_is_directory=True)  # sub -> other -> sub
    windows.sync(src, dst)
    assert tree(dst) == ["assets/other/back/tex.png", "assets/sub/tex.png", "levels/shared/other/back/tex.png",
                         "levels/shared/sub/tex.png"]
    assert not (dst / "assets").is_symlink()


def test_sync_keeps_what_an_import_wrote_beside_its_source(tmp_path):
    src, dst = tmp_path / "game", tmp_path / "copy"
    (src / "text").mkdir(parents=True)
    (src / "text/strings.csv").write_text("keys,en\n")
    windows.sync(src, dst)
    # Godot's import of a CSV writes its translations beside it, and names them in its .import.
    (dst / "text/strings.csv.import").write_text(
        '[remap]\n\nimporter="csv_translation"\n\n[deps]\n\nfiles=["res://text/strings.en.translation"]\n\n'
        'source_file="res://text/strings.csv"\ndest_files=["res://text/strings.en.translation"]\n')
    (dst / "text/strings.en.translation").write_text("RSRC")
    (dst / "text/stray.translation").write_text("RSRC")
    windows.sync(src, dst)
    assert tree(dst) == ["text/strings.csv", "text/strings.csv.import", "text/strings.en.translation"]
    (src / "text/strings.csv").unlink()
    windows.sync(src, dst)
    assert tree(dst) == []


def test_write_override_puts_no_focus_after_the_projects_own(tmp_path):
    project, copy = tmp_path / "game", tmp_path / "copy"
    project.mkdir()
    copy.mkdir()
    windows.write_override(project, copy)
    assert (copy / "override.cfg").read_text() == windows.NO_FOCUS
    (project / "override.cfg").write_text("[display]\n\nwindow/size/window_width_override=640\n")
    windows.write_override(project, copy)
    text = (copy / "override.cfg").read_text()
    assert text.startswith("[display]\n\nwindow/size/window_width_override=640\n")
    assert text.endswith("window/size/no_focus=true\n")


def test_resolve_choice(monkeypatch, capsys):
    monkeypatch.setattr(windows, "under_wsl", lambda: False)
    assert display_module.resolve_choice("auto", TESTBED) == "auto"
    assert display_module.resolve_choice("gpu", TESTBED) == "gpu"
    monkeypatch.setattr(windows, "under_wsl", lambda: True)
    monkeypatch.setattr(windows, "unavailable", lambda project, live=False: None)
    assert display_module.resolve_choice("auto", TESTBED) == "windows"
    assert display_module.resolve_choice("windows", TESTBED) == "windows"
    assert display_module.resolve_choice("xvfb", TESTBED) == "xvfb"
    monkeypatch.setattr(windows, "unavailable", lambda project, live=False: "Godot for Windows isn't installed")
    capsys.readouterr()
    assert display_module.resolve_choice("auto", TESTBED) == "auto"
    assert "not with Godot for Windows: Godot for Windows isn't installed" in capsys.readouterr().err
    with pytest.raises(GdhError, match="--display windows can't run this: Godot for Windows isn't installed"):
        display_module.resolve_choice("windows", TESTBED)


def test_a_live_game_on_windows_needs_mirrored_networking(monkeypatch):
    monkeypatch.setattr(windows, "under_wsl", lambda: True)
    monkeypatch.setattr(windows, "godot_exe", lambda: Path("Godot_v4.7.2-stable_win64_console.exe"))
    monkeypatch.setattr(windows, "root", lambda: Path("/mnt/c/gdh"))
    monkeypatch.setattr(windows, "networking_mode", lambda: "nat")
    assert windows.unavailable(TESTBED) is None
    assert "mirrored networking, and this WSL's is nat" in windows.unavailable(TESTBED, live=True)
    for mode in ("mirrored", ""):
        monkeypatch.setattr(windows, "networking_mode", lambda: mode)
        assert windows.unavailable(TESTBED, live=True) is None


def test_only_the_commands_that_run_there_open_the_windows_display():
    with pytest.raises(GdhError, match="works with capture, live start, scenario run and movie"):
        display_module.open_display("windows", "640x360")
    assert display_module.open_display("windows", "640x360", windows=True).record() == {
        "kind": "windows", "name": "windows", "pid": None, "groups": []}


def test_the_guard_ships_built_with_its_entry_symbol():
    dll = (windows.GUARD / "gdh_windows_guard.dll").read_bytes()
    assert windows.pe_machine(windows.GUARD / "gdh_windows_guard.dll") == windows.AMD64
    assert windows.pe_machine(windows.LAUNCHER) == windows.AMD64
    assert b"gdh_windows_guard_init" in dll
    # Its copy for export --smoke starts from DllMain, as Godot loads it in place of the tablet API.
    assert windows.pe_machine(windows.GUARD / "wintab32.dll") == windows.AMD64
    assert b"gdh_windows_guard_init" not in (windows.GUARD / "wintab32.dll").read_bytes()
    config = (windows.GUARD / "gdh_windows_guard.gdextension").read_text()
    assert 'entry_symbol = "gdh_windows_guard_init"' in config
    assert f'"res://{windows.GUARD_DIR}/gdh_windows_guard.dll"' in config
    for source, built in (("gdh_windows_guard.c", "gdh_windows_guard.dll"), ("gdh_windows_guard.c", "wintab32.dll"),
                          ("gdh_windows_launch.c", LAUNCHER.name)):
        assert (windows.GUARD / source).stat().st_mtime <= (windows.GUARD / built).stat().st_mtime, \
            f"{source} changed after {built} was built: run windows_guard/build.sh"


# --- With Godot for Windows -------------------------------------------------------------------------------------

def evaluate(session, expr):
    return json.loads(gdh("live", "eval", "--session", session, "--json", expr).stdout)["result"]["value"]


def godot_on_windows():
    """Godot processes running on Windows."""
    out = subprocess.run(["tasklist.exe", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.startswith('"Godot')]


@needs_windows
def test_sync_renames_in_case_on_a_windows_drive():
    # On a Windows drive, renaming Player.gd to player.gd alone does nothing, and the next pass would remove the file.
    base = windows.root() / "test-case-rename"
    shutil.rmtree(base, ignore_errors=True)
    src = Path(tempfile.mkdtemp(prefix="gdh-case-"))
    try:
        (src / "Player.gd").write_text("extends Node")
        windows.sync(src, base)
        (src / "Player.gd").rename(src / "player.gd")
        windows.sync(src, base)
        assert os.listdir(base) == ["player.gd"]
        assert (base / "player.gd").read_text() == "extends Node"
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(src, ignore_errors=True)


def test_a_guard_that_isnt_loaded_stops_the_harness():
    common = (HARNESS / "common.gd").read_text()
    assert 'OS.get_environment("GDH_WINDOWS_GUARD") == "1"' in common
    for script in ("capture.gd", "live.gd", "movie.gd"):
        text = (HARNESS / script).read_text()
        start = text.index("func _initialize() -> void:")
        assert "if not Common.windows_guarded():\n\t\tquit(71)" in text[start:start + 200], script


@needs_windows
def test_capture_on_windows(tmp_path):
    out = gdh("capture", "--project", TESTBED, "--scene", "res://smoke/smoke.tscn", "--out", tmp_path,
              "--display", "windows", "--modes", "normal").stdout
    assert "display=windows" in out and "errors=0" in out
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["display"] == "windows" and report["window_size"] == [1280, 720]
    assert (tmp_path / "normal.png").exists()


@needs_windows
def test_capture_on_windows_larger_than_the_monitors(tmp_path):
    gdh("capture", "--project", TESTBED, "--scene", "res://smoke/smoke.tscn", "--out", tmp_path,
        "--display", "windows", "--modes", "normal", "--resolution", "7680x4320")
    assert json.loads((tmp_path / "report.json").read_text())["window_size"] == [7680, 4320]


@needs_windows
def test_live_on_windows_keeps_to_itself(tmp_path):
    session = f"wtest-{os.getpid()}"
    gdh("live", "start", "--project", TESTBED, "--session", session, "--display", "windows", "--out", tmp_path)
    try:
        state = evaluate(session, "[get_window().has_focus(), get_viewport().get_mouse_position()]")
        assert state == [True, [640.0, 360.0]]  # focused, with the pointer in the middle, as on X
        gdh("live", "step", "5", "--session", session, "--move", "100,200")
        where = evaluate(session, "[get_viewport().get_mouse_position(), DisplayServer.mouse_get_position() - "
                                  "DisplayServer.window_get_position()]")
        assert where == [[100.0, 200.0], [100.0, 200.0]]
        gdh("live", "eval", "--session", session, "DisplayServer.clipboard_set('gdh test clipboard')")
        assert evaluate(session, "DisplayServer.clipboard_get()") == "gdh test clipboard"
        shot = gdh("live", "step", "1", "--session", session, "--shot").stdout
        assert f"normal: {tmp_path}/shots/" in shot  # a WSL path, not //wsl.localhost/...
    finally:
        gdh("live", "stop", "--session", session)
    time.sleep(1)
    assert godot_on_windows() == []
