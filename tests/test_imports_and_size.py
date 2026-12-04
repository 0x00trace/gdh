"""gdh imports a project whose import cache is missing or stale before running it, reports resources that failed to
load as a defect, and checks that the game's window is the size asked for."""
import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest

from conftest import TESTBED, gdh
from gdh.imports import missing_resources, stale_reason

SESSION = f"test-size-{os.getpid()}"
SCENE = "res://blind/scene_01.tscn"


def fresh_copy(directory):
    """The testbed as a fresh checkout has it: no .godot."""
    shutil.copytree(TESTBED, directory, ignore=shutil.ignore_patterns(".godot"))
    return directory


def test_staleness_is_read_from_file_times_and_hashes(tmp_path):
    project = fresh_copy(tmp_path / "project")
    # A VRAM-compressed texture: its copy is name.png-<hash>.s3tc.ctex (or .bptc, .etc2, .astc), its record
    # name.png-<hash>.md5.
    vram = project / "blind/assets/textures/vram.png"
    vram.write_bytes((project / "blind/assets/textures/bark.png").read_bytes())
    vram.with_name("vram.png.import").write_text('[remap]\n\nimporter="texture"\ntype="CompressedTexture2D"\n\n'
                                                 '[params]\n\ncompress/mode=2\n')
    assert "no .godot" in stale_reason(project)
    gdh("import", "--project", project)
    copies = [p.name for p in project.glob(".godot/imported/vram.png-*.ctex")]
    assert copies and all(re.fullmatch(r"vram\.png-[0-9a-f]{32}\.(s3tc|bptc|etc2|astc)\.ctex", c) for c in copies)
    assert stale_reason(project) is None
    texture = project / "blind/assets/textures/asphalt.png"
    # Touched, as a checkout does, but the same bytes: no import.
    later = time.time() + 5
    for touched in (texture, vram):
        os.utime(touched, (later, later))
    assert stale_reason(project) is None
    vram.write_bytes(vram.read_bytes() + b"\0")
    assert "vram.png changed" in stale_reason(project)
    texture.write_bytes(texture.read_bytes() + b"\0")
    assert "asphalt.png changed" in stale_reason(project)
    (project / "blind/assets/textures/new.png").write_bytes((project / "blind/assets/textures/bark.png").read_bytes())
    gdh("import", "--project", project)
    assert stale_reason(project) is None
    next(project.glob(".godot/imported/bark.png-*.ctex")).unlink()
    assert "bark.png's imported copy is missing" in stale_reason(project)


def test_an_asset_remembered_as_unfixable_hides_no_other(tmp_path, monkeypatch):
    from gdh import imports
    project = fresh_copy(tmp_path / "project")
    gdh("import", "--project", project)
    textures = project / "blind/assets/textures"
    for name in ("asphalt.png", "bark.png"):
        (textures / name).write_bytes((textures / name).read_bytes() + b"\0")
    reasons = list(imports.stale_reasons(project))
    assert len(reasons) == 2 and "asphalt.png changed" in reasons[0] and "bark.png changed" in reasons[1]
    imported = []
    monkeypatch.setattr(imports, "run_import", lambda project, quiet=False: imported.append(project))
    (project / imports.UNFIXABLE).write_text(reasons[0] + "\n")
    imports.ensure_imported(project)
    assert imported == [project]  # bark.png's change isn't hidden behind asphalt.png's
    assert (project / imports.UNFIXABLE).read_text().splitlines() == reasons  # (the stand-in imported nothing)
    imported.clear()
    imports.ensure_imported(project)
    assert imported == []  # both remembered now


def test_the_class_cache_is_stale_when_a_script_declares_a_class_it_lacks(tmp_path):
    project = fresh_copy(tmp_path / "project")
    gdh("import", "--project", project)
    assert stale_reason(project) is None
    (project / "enemy.gd").write_text("@tool\nclass_name Enemy extends Node2D\n")
    assert stale_reason(project) == "enemy.gd declares class Enemy, which the class cache lacks"
    gdh("import", "--project", project)
    assert stale_reason(project) is None
    (project / "enemy.gd").write_text("extends Node2D\n")
    assert stale_reason(project) == "the class cache has class Enemy, which enemy.gd no longer declares"


def test_each_way_godot_says_a_resource_failed_to_load_is_read():
    errors = [{"message": "Error loading resource: 'res://fonts/Oxanium.ttf'."},
              {"message": "Failed loading resource: res://blind/assets/textures/bark.png."},
              {"message": "Unable to open file: res://.godot/imported/bark.png-0123.ctex."},
              {"message": "No loader found for resource: res://fonts/Other.ttf (expected type: FontFile)"},
              {"message": "res://main.tscn:4 - Parse Error: [ext_resource] referenced non-existent resource at: "
                          "res://fonts/Third.otf."}]
    assert missing_resources(errors) == ["res://fonts/Oxanium.ttf", "res://blind/assets/textures/bark.png",
                                         "res://fonts/Other.ttf", "res://fonts/Third.otf"]


def test_a_fresh_checkout_is_imported_before_capture_and_only_once(tmp_path):
    project = fresh_copy(tmp_path / "project")
    first = gdh("capture", "--project", project, "--scene", SCENE, "--modes", "normal", "--out", tmp_path / "a")
    assert "importing the project first" in first.stderr
    report = json.loads((tmp_path / "a/report.json").read_text())
    assert not [e for e in report["errors"] if "Failed loading" in e["message"]]
    assert "missing_resources" not in report
    second = gdh("capture", "--project", project, "--scene", SCENE, "--modes", "normal", "--out", tmp_path / "b")
    assert "importing" not in second.stderr


def test_resources_that_fail_to_load_are_a_defect(tmp_path):
    project = fresh_copy(tmp_path / "project")
    gdh("import", "--project", project)
    for ctex in project.glob(".godot/imported/*.ctex"):
        ctex.unlink()
    proc = gdh("capture", "--project", project, "--scene", SCENE, "--modes", "normal", "--out", tmp_path / "out",
               "--no-import", check=False)
    assert "DEFECT:" in proc.stdout and "failed to load" in proc.stdout
    missing = json.loads((tmp_path / "out/report.json").read_text())["missing_resources"]
    assert "res://blind/assets/textures/wood_planks.png" in missing
    assert not [m for m in missing if m.startswith("res://.godot/")]


def test_capture_reports_the_window_size_and_fails_when_the_game_changes_it(tmp_path):
    gdh("capture", "--project", TESTBED, "--scene", "res://smoke/smoke.tscn", "--modes", "normal",
        "--resolution", "1600x900", "--out", tmp_path / "ok")
    assert json.loads((tmp_path / "ok/report.json").read_text())["window_size"] == [1600, 900]
    proc = gdh("capture", "--project", TESTBED, "--scene", "res://size/resizes_window.tscn", "--modes", "normal",
               "--resolution", "1280x720", "--out", tmp_path / "resized", check=False)
    assert proc.returncode == 1
    assert "640x360, not the 1280x720 asked for" in proc.stderr
    assert "640x360" in json.loads((tmp_path / "resized/report.json").read_text())["size_mismatch"]


def test_live_start_refuses_a_window_the_game_resized(tmp_path):
    from gdh.live import session_path
    proc = gdh("live", "start", "--project", TESTBED, "--scene", "res://size/resizes_window.tscn",
               "--session", SESSION, "--out", tmp_path, check=False)
    assert proc.returncode == 1
    assert "640x360, not the 1280x720 asked for" in proc.stderr
    assert not session_path(SESSION).exists()


def test_gdh_starts_processes_with_no_core_dumps():
    """Godot sometimes aborts at the end of an import; gdh imports again, so the person should hear nothing of it. A
    core size limit of 0, which gdh sets as it starts and its processes inherit, keeps the dump from the desktop's crash
    reporter. This run raises its limit first, since the test suite itself runs under 0."""
    script = """
import resource, subprocess, sys
hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
resource.setrlimit(resource.RLIMIT_CORE, (hard, hard))
sys.argv = ["gdh", "--help"]
from gdh.cli import main
try:
    main()
except SystemExit:
    pass
print(subprocess.run(["sh", "-c", "ulimit -c"], capture_output=True, text=True).stdout.strip(), file=sys.stderr)
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.stderr.strip().splitlines()[-1] == "0", proc.stderr



def tiny_project(directory):
    directory.mkdir()
    (directory / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="game"\n')
    (directory / "main.tscn").write_text('[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n')
    return directory


def gdh_in(directory, *args):
    """Run the gdh CLI from a directory."""
    return subprocess.run([sys.executable, "-m", "gdh", *map(str, args)], cwd=directory, capture_output=True,
                          text=True, timeout=600)


def test_output_in_a_projects_captures_folder_is_kept_out_of_godot(tmp_path):
    """gdh's output goes in the project's captures/ folder (the skills' paths, and the default for live, scenario and
    export --smoke). A folder gdh makes there gets a .gdignore: without one Godot imports every PNG in it as one of the
    game's textures, and an export with all_resources ships them in the game. A captures folder outside a project gets
    none."""
    from PIL import Image
    project = tiny_project(tmp_path / "game")
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(a)
    Image.new("RGB", (64, 64), (200, 100, 100)).save(b)
    gdh("measure", "diff", a, b, "--out", project / "captures" / "diff", check=False)
    assert (project / "captures" / "diff" / ".gdignore").exists()
    outside = tmp_path / "elsewhere" / "captures"
    gdh("measure", "diff", a, b, "--out", outside / "diff", check=False)
    assert outside.is_dir() and not (outside / "diff" / ".gdignore").exists()


def test_a_captures_folder_of_the_games_own_is_left_alone(tmp_path):
    """A captures/ folder gdh didn't make may be the game's, whatever is in it: a command run there (one that reads a
    file in it, or fails saving into it, too) leaves Godot seeing it."""
    from PIL import Image
    project = tiny_project(tmp_path / "game")
    (project / "captures").mkdir()
    texture = project / "captures" / "photo.png"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(texture)
    for name in ("results.json", "report.json", "godot.log"):
        (project / "captures" / name).write_text("{}")
    assert gdh_in(project, "guide").returncode == 0
    gdh_in(project, "measure", "black", texture)
    assert gdh_in(project, "live", "shot", "--session", "no-such-session", "--out", "captures/shot.png").returncode
    assert not (project / "captures" / ".gdignore").exists()


def test_a_folder_gdh_makes_in_a_captures_folder_made_before_is_kept_out_of_godot(tmp_path):
    """mkdir -p captures before the first gdh command: the folder isn't gdh's making, so it's left alone, but the folder
    gdh makes in it is marked."""
    from PIL import Image
    project = tiny_project(tmp_path / "game")
    (project / "captures").mkdir()
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(a)
    Image.new("RGB", (64, 64), (200, 100, 100)).save(b)
    gdh_in(project, "measure", "diff", a, b, "--out", "captures/diff")
    assert (project / "captures" / "diff" / ".gdignore").exists()
    assert not (project / "captures" / ".gdignore").exists()


def test_a_sessions_default_output_in_a_captures_folder_made_before_is_kept_out_of_godot(tmp_path):
    """live start without --out saves in ./captures/live/<session>: under a captures/ folder from before (an older
    gdh's), the live folder gdh makes gets the .gdignore."""
    project = tiny_project(tmp_path / "game")
    (project / "captures").mkdir()
    session = f"test-default-out-{os.getpid()}"
    gdh_in(project, "live", "start", "--project", ".", "--scene", "res://main.tscn", "--session", session)
    gdh_in(project, "live", "stop", "--session", session)
    assert (project / "captures" / "live" / session / ".gdignore").exists()
    assert not (project / "captures" / ".gdignore").exists()


def test_a_sessions_default_output_under_an_old_live_folder_is_kept_out_of_godot(tmp_path):
    project = tiny_project(tmp_path / "game")
    (project / "captures" / "live").mkdir(parents=True)
    session = f"test-default-out-old-{os.getpid()}"
    gdh_in(project, "live", "start", "--project", ".", "--scene", "res://main.tscn", "--session", session)
    gdh_in(project, "live", "stop", "--session", session)
    assert (project / "captures" / "live" / session / ".gdignore").exists()
    assert not (project / "captures" / "live" / ".gdignore").exists()


def test_a_folder_a_batch_makes_in_an_old_captures_folder_is_kept_out_of_godot(tmp_path):
    project = tiny_project(tmp_path / "game")
    (project / "captures").mkdir()
    session = f"test-batch-old-captures-{os.getpid()}"
    gdh_in(tmp_path, "live", "start", "--project", project, "--scene", "res://main.tscn", "--session", session,
           "--out", tmp_path / "out")
    try:
        subprocess.run([sys.executable, "-m", "gdh", "live", "batch", "--session", session], cwd=project,
                       input="shot --out captures/batch-run/shot.png\n", capture_output=True, text=True, timeout=600)
    finally:
        gdh_in(tmp_path, "live", "stop", "--session", session)
    assert (project / "captures" / "batch-run" / "shot.png").exists()
    assert (project / "captures" / "batch-run" / ".gdignore").exists()


def test_a_captures_folder_a_bridge_script_makes_is_the_games(tmp_path):
    """gdh bridge exec changes the project itself: a captures folder its script makes holds the game's files."""
    project = tiny_project(tmp_path / "game")
    script = tmp_path / "make.gd"
    script.write_text('extends RefCounted\n\nfunc run(editor):\n\tDirAccess.make_dir_recursive_absolute("res://captures")\n'
                      '\tvar image := Image.create(8, 8, false, Image.FORMAT_RGB8)\n'
                      '\treturn image.save_png("res://captures/gallery.png")\n')
    gdh_in(project, "bridge", "start", "--project", ".")
    try:
        proc = gdh_in(project, "bridge", "exec", script, "--project", ".")
    finally:
        gdh_in(project, "bridge", "stop", "--project", ".")
    assert (project / "captures" / "gallery.png").exists(), proc.stdout + proc.stderr
    assert not (project / "captures" / ".gdignore").exists()


def test_a_captures_folder_the_projects_own_plugin_makes_is_left_alone(tmp_path):
    """gdh marks only folders on the way to where it saves: a captures folder an editor plugin makes as gdh imports the
    project holds the game's files."""
    project = tiny_project(tmp_path / "game")
    addon = project / "addons" / "maker"
    addon.mkdir(parents=True)
    (addon / "plugin.cfg").write_text('[plugin]\n\nname="maker"\ndescription=""\nauthor=""\nversion="1"\n'
                                      'script="plugin.gd"\n')
    (addon / "plugin.gd").write_text('@tool\nextends EditorPlugin\n\nfunc _enter_tree() -> void:\n'
                                     '\tDirAccess.make_dir_recursive_absolute("res://captures")\n'
                                     '\tImage.create(8, 8, false, Image.FORMAT_RGB8).save_png("res://captures/player.png")\n')
    with open(project / "project.godot", "a") as f:
        f.write('\n[editor_plugins]\n\nenabled=PackedStringArray("res://addons/maker/plugin.cfg")\n')
    gdh_in(project, "import", "--project", ".")
    assert (project / "captures" / "player.png").exists()
    assert not (project / "captures" / ".gdignore").exists()


def test_an_output_path_with_a_nul_in_it_is_skipped():
    from gdh.imports import missing_dirs
    assert missing_dirs("captures/a\x00b.png") == []


def test_only_the_folder_holding_the_output_is_marked(tmp_path):
    """A folder above the output folder that the command made may be shared with the game (an editor plugin filling it
    as gdh imports the project): it's left alone."""
    from PIL import Image
    project = tiny_project(tmp_path / "game")
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(a)
    Image.new("RGB", (64, 64), (200, 100, 100)).save(b)
    gdh_in(project, "measure", "diff", a, b, "--out", "generated/diagnostics")
    assert (project / "generated" / "diagnostics" / ".gdignore").exists()
    assert not (project / "generated" / ".gdignore").exists()


def test_output_through_a_symlink_in_the_project_is_kept_out_of_godot(tmp_path):
    """Godot follows a symlink in the project, so output saved through one needs the .gdignore too."""
    from PIL import Image
    project = tiny_project(tmp_path / "game")
    storage = tmp_path / "storage"
    storage.mkdir()
    (project / "captures").symlink_to(storage)
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (64, 64), (100, 100, 100)).save(a)
    Image.new("RGB", (64, 64), (200, 100, 100)).save(b)
    gdh_in(project, "measure", "diff", a, b, "--out", "captures/new")
    assert (storage / "new" / ".gdignore").exists()


def test_a_command_run_from_a_removed_folder_still_runs(tmp_path):
    gone = tmp_path / "gone"
    gone.mkdir()
    script = f"import os, runpy, sys; os.chdir({str(gone)!r}); os.rmdir({str(gone)!r}); sys.argv = ['gdh', 'guide']; " \
             "runpy.run_module('gdh', run_name='__main__')"
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_a_captures_folder_gdh_cannot_read_doesnt_fail_the_command(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    project = tiny_project(tmp_path / "game")
    (project / "captures").mkdir(mode=0)
    try:
        proc = gdh_in(project, "guide")
    finally:
        (project / "captures").chmod(0o755)
    assert proc.returncode == 0, proc.stderr


def test_a_shot_a_batch_saves_in_the_sessions_captures_folder_is_kept_out_of_godot(tmp_path):
    """A batch reads its commands from stdin, so the paths in them aren't on gdh's command line: the session's project
    is where to look."""
    project = tiny_project(tmp_path / "game")
    session = f"test-batch-captures-{os.getpid()}"
    gdh_in(tmp_path, "live", "start", "--project", project, "--scene", "res://main.tscn", "--session", session,
           "--out", tmp_path / "out")
    try:
        proc = subprocess.run([sys.executable, "-m", "gdh", "live", "batch", "--session", session], cwd=tmp_path,
                              input=f"shot --out {project / 'captures' / 'shot.png'}\n", capture_output=True,
                              text=True, timeout=600)
        assert (project / "captures" / "shot.png").exists(), proc.stdout + proc.stderr
    finally:
        gdh_in(tmp_path, "live", "stop", "--session", session)
    assert (project / "captures" / ".gdignore").exists()
