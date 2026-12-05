"""gdh export: lists a project's presets, says what's missing before exporting, and exports a pack headless."""
import os
import subprocess
import sys

import pytest

from conftest import gdh

PRESETS = ('[preset.0]\n\nname="Linux"\nplatform="Linux"\nrunnable=true\nexport_filter="all_resources"\n'
           'export_path="build/game.x86_64"\n\n[preset.0.options]\n\nbinary_format/architecture="x86_64"\n')


@pytest.fixture
def project(tmp_path, display):
    if display != "gpu" and os.environ.get("GDH_EXPORT_TESTS_RAN") == "done":
        pytest.skip("gdh export runs headless: once is enough")
    directory = tmp_path / "game"
    directory.mkdir()
    (directory / "project.godot").write_text(
        'config_version=5\n\n[application]\n\nconfig/name="game"\nrun/main_scene="res://main.tscn"\n')
    (directory / "main.tscn").write_text('[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n')
    (directory / "export_presets.cfg").write_text(PRESETS)
    return directory


def test_lists_presets_and_refuses_an_unknown_one(project):
    assert "Linux   [Linux]   build/game.x86_64" in gdh("export", "--project", project).stdout
    proc = gdh("export", "--project", project, "--preset", "Windows", check=False)
    assert proc.returncode == 1 and "presets: Linux" in proc.stderr


def test_says_when_the_export_templates_are_missing(project, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "no-templates"))
    proc = gdh("export", "--project", project, "--preset", "Linux", check=False)
    assert proc.returncode == 1 and "export templates" in proc.stderr and "--pack" in proc.stderr


def test_says_when_captures_has_no_gdignore_and_marks_the_build_folder_it_makes(project):
    """A captures/ folder without a .gdignore (an older gdh's, or the game's own: gdh can't tell) goes into the build,
    so gdh says so and leaves it; a build folder gdh makes in the project gets a .gdignore, so Godot doesn't import what
    the build leaves there (a web build's icons) and ship it in the next one."""
    project = project.rename(project.with_name("My Game"))  # the command it suggests works on a path with a space
    old = project / "captures" / "main"
    old.mkdir(parents=True)
    (old / "godot.log").write_text("log\n")
    proc = gdh("export", "--project", project, "--preset", "Linux", "--pack")
    assert "captures has no .gdignore" in proc.stderr
    assert not (project / "captures" / ".gdignore").exists()
    assert (project / "build" / ".gdignore").exists()
    assert ".gdignore" not in proc.stdout  # not one of the build's files
    subprocess.run(["sh", "-c", proc.stderr.split("add one: ")[1].splitlines()[0]], check=True)
    assert (project / "captures" / ".gdignore").exists()


def test_a_captures_folder_the_projects_own_plugin_makes_is_exported(project):
    """An export without --smoke saves nothing in captures/, so a captures folder an editor plugin makes as gdh imports
    the project is the game's, and stays in the build."""
    addon = project / "addons" / "maker"
    addon.mkdir(parents=True)
    (addon / "plugin.cfg").write_text('[plugin]\n\nname="maker"\ndescription=""\nauthor=""\nversion="1"\n'
                                      'script="plugin.gd"\n')
    (addon / "plugin.gd").write_text('@tool\nextends EditorPlugin\n\nfunc _enter_tree() -> void:\n'
                                     '\tDirAccess.make_dir_recursive_absolute("res://captures")\n'
                                     '\tImage.create(8, 8, false, Image.FORMAT_RGB8).save_png("res://captures/player.png")\n')
    with open(project / "project.godot", "a") as f:
        f.write('\n[editor_plugins]\n\nenabled=PackedStringArray("res://addons/maker/plugin.cfg")\n')
    subprocess.run([sys.executable, "-m", "gdh", "export", "--project", ".", "--preset", "Linux", "--pack"], cwd=project,
                   capture_output=True, text=True, timeout=600)
    assert (project / "captures" / "player.png").exists()
    assert not (project / "captures" / ".gdignore").exists()


def test_smoke_without_a_preset_lists_the_presets(project):
    proc = gdh("export", "--project", project, "--smoke", "1", check=False)
    assert proc.returncode == 0 and "Linux   [Linux]" in proc.stdout, proc.stderr


def test_smoke_takes_a_number_of_seconds(project):
    for value in ("nan", "inf", "0", "-1"):
        proc = gdh("export", "--project", project, "--preset", "Linux", "--smoke", value, check=False)
        assert proc.returncode == 2 and "a number of seconds above 0" in proc.stderr, (value, proc.stderr)


def test_a_gdignore_gdh_cannot_check_doesnt_stop_an_export(project):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    locked = project.parent / "locked"
    locked.mkdir(mode=0)
    (project / "captures").mkdir()
    (project / "captures" / ".gdignore").symlink_to(locked / "gdignore")  # checking it is a PermissionError
    try:
        proc = gdh("export", "--project", project, "--preset", "Linux", "--pack", check=False)
    finally:
        locked.chmod(0o755)
    assert proc.returncode == 0, proc.stderr


def test_exports_a_pack_without_templates(project):
    proc = gdh("export", "--project", project, "--preset", "Linux", "--pack")
    assert (project / "build" / "game.pck").stat().st_size > 0
    assert "game.pck" in proc.stdout
    os.environ["GDH_EXPORT_TESTS_RAN"] = "done"


def test_a_project_without_presets_is_told_how_to_add_one(project):
    (project / "export_presets.cfg").unlink()
    proc = gdh("export", "--project", project, check=False)
    assert proc.returncode == 1 and "Project > Export" in proc.stderr


def test_reads_presets_with_values_over_several_lines(tmp_path):
    # As the editor writes a dedicated server's preset: its customized_files a dictionary over several lines.
    from gdh.export import read_presets
    (tmp_path / "export_presets.cfg").write_text(
        '[preset.0]\n\nname="Server (Linux)"\nplatform="Linux"\ndedicated_server=true\nexport_filter="customized"\n'
        'customized_files={\n"res://": "strip",\n"res://name=\\"odd\\"": "keep"\n}\nexport_path="build/server.x86_64"\n\n'
        '[preset.0.options]\n\nbinary_format/embed_pck=true\n\n'
        '[preset.1]\n\nname="Windows"\nplatform="Windows Desktop"\nexport_path="build/game.exe"\n')
    assert read_presets(tmp_path) == [
        {"name": "Server (Linux)", "platform": "Linux", "export_path": "build/server.x86_64"},
        {"name": "Windows", "platform": "Windows Desktop", "export_path": "build/game.exe"}]
