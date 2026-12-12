"""gdh movie against testbed/movie/movie.tscn (a spinning cube, a 440 Hz tone, and a HUD, a dialog or a popup picked
with the game's arguments), the override.cfg written for a run, the covered-screen check and the contact sheets; and
its --step input against testbed/movie/input.tscn (a lamp and a tone that answer ui_right, and a Play button)."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import textwrap

import pytest

from conftest import TESTBED, gdh, gdh_json
from gdh.covered import covered_findings
from gdh.movie import audio_facts, video_facts

SCENE = "res://movie/movie.tscn"
INPUT = "res://movie/input.tscn"
SESSION = f"test-movie-{os.getpid()}"

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    pytest.skip("needs ffmpeg and ffprobe on PATH", allow_module_level=True)


def movie(out, *args, game=(), check=True):
    return gdh("movie", "--project", TESTBED, "--scene", SCENE, "--out", out, *args, *(["--", *game] if game else []),
               check=check)


def leftovers(out):
    return [p for p in [TESTBED / "override.cfg", *out.glob(".gdh-movie-*")] if p.exists()]


def test_a_movie_is_the_size_and_length_asked_for_with_its_sound(tmp_path):
    # 1600x900 is neither the project's size (1152x648) nor gdh's default: Movie Maker would record 1152x648 alone.
    movie(tmp_path, "--resolution", "1600x900", "--fps", "30", "--frames", "45", game=["--hud"])
    mp4 = tmp_path / "movie.mp4"
    facts = video_facts(mp4)
    assert (facts["width"], facts["height"], facts["frames"], facts["codec"]) == (1600, 900, 45, "h264")
    audio = audio_facts(mp4)
    assert audio["codec"] == "aac" and not audio["silent"]
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["problems"] == [] and report["findings"] == []  # the HUD covers nothing
    assert report["window_size"] == [1600, 900] and report["seconds"] == 1.5
    assert (tmp_path / "sheet.png").exists() and not (tmp_path / "movie.avi").exists()
    assert leftovers(tmp_path) == []


def test_seconds_quality_and_keep_avi(tmp_path):
    sizes = {}
    for quality in ("1.0", "0.5"):
        out = tmp_path / quality
        # (gdh stops if the quality Godot read isn't the one asked for)
        movie(out, "--resolution", "640x360", "--fps", "20", "--seconds", "1.5", "--quality", quality, "--keep-avi",
              "--no-sheet")
        assert video_facts(out / "movie.mp4")["frames"] == 30
        assert video_facts(out / "movie.avi")["codec"] == "mjpeg"
        assert not (out / "sheet.png").exists()
        sizes[quality] = (out / "movie.avi").stat().st_size
    assert sizes["0.5"] < sizes["1.0"]


def test_an_override_cfg_gdh_did_not_write_is_refused_and_left_alone(tmp_path):
    theirs = TESTBED / "override.cfg"
    theirs.write_text("[application]\n\nconfig/name=\"theirs\"\n")
    try:
        proc = movie(tmp_path, "--frames", "5", check=False)
        assert proc.returncode == 1 and "never changes a file it didn't write" in proc.stderr
        assert theirs.read_text() == "[application]\n\nconfig/name=\"theirs\"\n"
    finally:
        theirs.unlink()


def test_an_override_cfg_left_by_a_killed_gdh_is_removed(tmp_path):
    dead = subprocess.Popen(["true"])
    dead.wait()
    (TESTBED / "override.cfg").write_text(f"; gdh: written for one run by process {dead.pid}, and removed when it "
                                          f"ends. Delete it if no gdh is running.\n[display]\n")
    movie(tmp_path, "--frames", "5", "--resolution", "640x360", "--no-sheet")
    assert leftovers(tmp_path) == []


def test_the_override_is_removed_on_sigterm(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    script = textwrap.dedent(f"""
        import os, signal, time
        from gdh.override import project_override
        with project_override({str(project)!r}, {{"display/window/size/window_width_override": 640}}):
            assert os.path.exists({str(project / "override.cfg")!r})
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
    """)
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 128 + signal.SIGTERM, proc.stderr
    assert not (project / "override.cfg").exists()


def test_a_game_that_quits_by_itself_keeps_its_movie_and_says_so(tmp_path):
    proc = movie(tmp_path, "--resolution", "640x360", "--frames", "30", "--no-sheet", game=["--quit-at", "10"],
                 check=False)
    assert proc.returncode == 1 and "the game quit by itself after 10 of the 30 frames" in proc.stderr
    assert 9 <= video_facts(tmp_path / "movie.mp4")["frames"] <= 11


def test_odd_sizes_are_refused(tmp_path):
    proc = movie(tmp_path, "--resolution", "641x360", "--frames", "5", check=False)
    assert proc.returncode == 1 and "even width and height" in proc.stderr


@pytest.mark.parametrize("game, node", [(["--hud", "--dialog"], "Modal/Dialog"), (["--hud", "--popup"], "Popup")])
def test_a_panel_over_the_middle_for_most_of_a_movie_is_flagged(tmp_path, game, node):
    movie(tmp_path, "--resolution", "640x360", "--fps", "30", "--frames", "30", game=game)
    findings = json.loads((tmp_path / "report.json").read_text())["findings"]
    assert [(f["probe"], f["node"]) for f in findings] == [("covered", node)]
    assert findings[0]["data"]["time_share"] == 1.0 and 0.3 < findings[0]["data"]["screen_share"] < 0.4
    assert (tmp_path / findings[0]["crop"]).exists()


def test_a_panel_up_for_the_end_only_is_not_flagged(tmp_path):
    movie(tmp_path, "--resolution", "640x360", "--fps", "30", "--frames", "40", game=["--hud", "--dialog-at", "30"])
    assert json.loads((tmp_path / "report.json").read_text())["findings"] == []


def test_covered_needs_most_of_the_samples():
    panel = {"node": "Modal/Dialog", "class": "Panel", "share": 0.4, "rect": [0, 0, 10, 10]}
    assert covered_findings([[panel], [panel], [], []])[0]["data"]["time_share"] == 0.5
    assert covered_findings([[panel], [], [], []]) == []
    assert covered_findings([]) == []


def test_record_flags_a_covering_panel_and_makes_a_sheet(tmp_path):
    gdh("live", "start", "--project", TESTBED, "--scene", SCENE, "--session", SESSION, "--out", tmp_path / "live",
        "--resolution", "640x360", "--", "--hud", "--dialog")
    try:
        out = gdh_json("live", "record", "24", "--out", tmp_path / "frames", "--session", SESSION)
    finally:
        gdh("live", "stop", "--session", SESSION)
    assert len(out["frames"]) == 24
    assert out["sheet"] == str(tmp_path / "frames-sheet.png") and (tmp_path / "frames-sheet.png").exists()
    assert [f["node"] for f in out["findings"]] == ["Modal/Dialog"]
    assert sorted(p.name for p in (tmp_path / "frames").iterdir()) == [f"frame-{i:04d}.png" for i in range(24)]


def test_measure_sheet_from_frames_and_from_a_video(tmp_path):
    movie(tmp_path / "m", "--resolution", "640x360", "--frames", "20", "--no-sheet")
    from PIL import Image
    sheet = gdh_json("measure", "sheet", tmp_path / "m/movie.mp4", "--out", tmp_path / "sheet.png")["sheet"]
    assert Image.open(sheet).width <= 1280


def steps(out, *args, check=True):
    return gdh("movie", "--project", TESTBED, "--scene", INPUT, "--out", out, "--resolution", "640x360", "--no-sheet",
               *args, check=check)


def seen(out):
    """What the input scene saw, from its prints in the movie's log: [[what, frame], ...]."""
    return [[m[1], int(m[2])] for m in re.finditer(r"^input: (\w+) (\d+)$", (out / "godot.log").read_text(), re.M)]


def held(events):
    """The frames the action went down and up on and Play was pressed on, of what the input scene saw."""
    return [e for e in events if e[0] in ("down", "up", "play", "start")]


def test_steps_press_and_release_on_their_frames(tmp_path):
    steps(tmp_path, "--step", "30", "--step", "30 --hold ui_right", "--step", "step 10")
    # Held for the second step's 30 frames, 31 to 60, and no other.
    assert seen(tmp_path) == [["down", 31], ["just_pressed", 31], ["up", 61], ["just_released", 61]]
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["frames"] == 70 and report["problems"] == []  # the steps' total, with no --frames
    assert report["steps"] == [{"step": "30", "frame": 0, "frames": 30},
                               {"step": "30 --hold ui_right", "frame": 30, "frames": 30},
                               {"step": "step 10", "frame": 60, "frames": 10}]
    assert leftovers(tmp_path) == [] and not list(TESTBED.glob("**/input.json"))


def test_a_first_step_holds_from_the_first_frame(tmp_path):
    steps(tmp_path, "--step", "5 --hold ui_right", "--frames", "12")
    assert held(seen(tmp_path)) == [["down", 1], ["up", 6]]
    assert video_facts(tmp_path / "movie.mp4")["frames"] == 12  # the movie runs on after its steps


def test_steps_keep_their_frames_in_a_game_that_redraws_only_on_change(tmp_path):
    # (The harness sends a frame's input once it's drawn: Movie Maker draws every frame, low processor mode or not.)
    steps(tmp_path, "--step", "30", "--step", "30 --hold ui_right", "--step", "10", "--", "--low-processor")
    assert held(seen(tmp_path)) == [["down", 31], ["up", 61]]


def test_steps_land_on_the_frames_a_live_session_gives_them(tmp_path):
    lines = (["30"], ["30", "--hold", "ui_right"], ["10"], ["10", "--click-text", "Play"], ["5", "--tap", "ui_right"])
    steps(tmp_path / "movie", *[word for line in lines for word in ("--step", " ".join(line))])
    gdh("live", "start", "--project", TESTBED, "--scene", INPUT, "--session", SESSION, "--out", tmp_path / "live",
        "--resolution", "640x360")
    try:
        for line in lines:
            gdh("live", "step", *line, "--session", SESSION)
        live = gdh_json("live", "eval", "seen", "--session", SESSION)["result"]["value"]
    finally:
        gdh("live", "stop", "--session", SESSION)
    assert live == seen(tmp_path / "movie") == [
        ["down", 31], ["just_pressed", 31], ["up", 61], ["just_released", 61], ["play", 72],
        ["down", 81], ["just_pressed", 81], ["up", 82], ["just_released", 82]]


def test_the_movie_holds_what_the_input_did(tmp_path):
    from PIL import Image
    from gdh.audio import read_samples
    steps(tmp_path, "--step", "30", "--step", "30 --hold ui_right", "--step", "10", "--keep-avi")
    avi = tmp_path / "movie.avi"
    # The picture: the lamp is dark in the movie's 30th frame and lit in its 31st.
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", avi, "-vf", "select='between(n,29,30)'", "-fps_mode", "vfr",
                    tmp_path / "f-%d.png"], check=True)
    lamp = [Image.open(tmp_path / f"f-{i}.png").convert("RGB").getpixel((480, 180)) for i in (1, 2)]
    assert lamp[0][1] < 80 and lamp[1][1] > 200
    # The sound: 440 Hz while the action is up, 880 Hz while it's down, changing with frame 31 and frame 61.
    samples, rate = read_samples(avi, 48000)
    per_frame = rate // 60

    def hz(first, last):
        """The tone over the movie's frames first to last, from how often it crosses zero."""
        below = samples[(first - 1) * per_frame:last * per_frame] < 0
        return int((below[1:] != below[:-1]).sum()) / 2 / (len(below) / rate)

    assert hz(5, 28) == pytest.approx(440, abs=15)
    assert hz(34, 58) == pytest.approx(880, abs=15)
    assert hz(64, 70) == pytest.approx(440, abs=30)
    report = json.loads((tmp_path / "report.json").read_text())
    assert not report["audio"]["silent"]


def test_a_movie_shorter_than_its_steps_is_refused(tmp_path):
    proc = steps(tmp_path, "--step", "30", "--step", "30 --hold ui_right", "--frames", "40", check=False)
    assert proc.returncode == 1 and "60 frames" in proc.stderr and "40" in proc.stderr
    assert not (tmp_path / "godot.log").exists()  # refused before Godot starts
    proc = gdh("movie", "--project", TESTBED, "--scene", INPUT, "--out", tmp_path, check=False)
    assert proc.returncode == 1 and "--seconds or --frames, or --step" in proc.stderr


@pytest.mark.parametrize("step, message", [
    ("ten --hold ui_right", "invalid int value"),
    ("10 --until done", "unrecognized arguments"),
    ("0 --hold ui_right", "1 frame or more"),
    ("10 --wheel sideways", "--wheel takes"),
])
def test_a_step_that_is_not_one_is_refused(tmp_path, step, message):
    proc = steps(tmp_path, "--step", step, check=False)
    assert proc.returncode == 1 and message in proc.stderr and repr(step) in proc.stderr
    assert not (tmp_path / "godot.log").exists()


@pytest.mark.parametrize("click", ["--click-text Play", "--click-node Play"])
def test_a_step_clicks_a_button_by_its_text_or_its_path(tmp_path, click):
    proc = steps(tmp_path, "--step", "5", "--step", f"5 {click}", "--step", "5")
    assert ["play", 7] in seen(tmp_path)  # pressed before frame 6 and let go before frame 7, when a Button fires
    step = json.loads((tmp_path / "report.json").read_text())["steps"][1]
    assert step["aimed"][0]["path"] == "Play" and step["aimed"][0]["text"] == "Play"
    assert "clicked Play (Button)" in proc.stdout


def test_a_first_step_cannot_point_at_the_screen(tmp_path):
    proc = steps(tmp_path, "--step", "5 --click-text Play", check=False)
    assert proc.returncode == 1 and "first step" in proc.stderr and "--step 1" in proc.stderr
    assert not (tmp_path / "godot.log").exists()


def test_a_click_on_a_text_nothing_shows_stops_the_movie_there(tmp_path):
    proc = steps(tmp_path, "--step", "5", "--step", "5 --click-text Nope", "--step", "20", check=False)
    assert proc.returncode == 1
    assert "step 2 (--step '5 --click-text Nope'), at frame 5" in proc.stderr and "Nope" in proc.stderr
    assert 5 <= video_facts(tmp_path / "movie.mp4")["frames"] <= 7  # the movie made so far is kept
    report = json.loads((tmp_path / "report.json").read_text())
    assert len(report["problems"]) == 1 and leftovers(tmp_path) == []


def test_a_click_by_text_after_a_click_that_ends_with_its_step_is_refused(tmp_path):
    # Play shows Start when it's let go. A click of one frame is let go as its step ends, so Start isn't drawn when
    # the next step would be aimed: a live session holds the game between steps and a movie can't.
    proc = steps(tmp_path, "--step", "1", "--step", "1 --click-text Play", "--step", "5 --click-text Start",
                 check=False)
    assert proc.returncode == 1 and "'1 --click-text Play'" in proc.stderr and "--step 1 between" in proc.stderr
    assert not (tmp_path / "godot.log").exists()  # refused before Godot starts
    # With the frame after it, the click before shows what the next one is aimed at, on a live session's frames.
    lines = (["1"], ["2", "--click-text", "Play"], ["5", "--click-text", "Start"])
    steps(tmp_path, *[word for line in lines for word in ("--step", " ".join(line))])
    gdh("live", "start", "--project", TESTBED, "--scene", INPUT, "--session", SESSION, "--out", tmp_path / "live",
        "--resolution", "640x360")
    try:
        for line in lines:
            gdh("live", "step", *line, "--session", SESSION)
        live = gdh_json("live", "eval", "seen", "--session", SESSION)["result"]["value"]
    finally:
        gdh("live", "stop", "--session", SESSION)
    assert live == seen(tmp_path) == [["play", 3], ["start", 5]]


def test_a_key_no_keyboard_has_is_refused_before_the_recording(tmp_path):
    proc = steps(tmp_path, "--step", "20", "--step", "5 --hold key:nosuchkey", check=False)
    assert proc.returncode == 1 and "nosuchkey" in proc.stderr and "step 2" in proc.stderr
    assert not (tmp_path / "movie.mp4").exists()


def test_an_action_the_game_does_not_have_stops_the_movie(tmp_path):
    proc = steps(tmp_path, "--step", "5", "--step", "5 --hold no_such_action", "--step", "5", check=False)
    assert proc.returncode == 1 and "no_such_action" in proc.stderr and "step 2" in proc.stderr


def test_steps_that_did_not_begin_are_reported_so(tmp_path):
    proc = steps(tmp_path, "--step", "5", "--step", "5 --click-text Nope", "--step", "20", check=False)
    report = json.loads((tmp_path / "report.json").read_text())
    assert [s["frame"] for s in report["steps"]] == [0, None, None]
    assert "1 of 3 steps" in proc.stdout and "frames 1 to 30" not in proc.stdout


@pytest.mark.parametrize("before", ["1 --tap ui_accept", "30 --hold ui_right", "30 --left-hold 400,300"])
def test_a_click_by_text_after_any_input_that_ends_with_its_step_is_refused(tmp_path, before):
    # (Play has the focus, and a button fires as ui_accept is let go: Start shows as the tap's step ends.)
    proc = steps(tmp_path, "--step", "1", "--step", before, "--step", "5 --click-text Start", check=False)
    assert proc.returncode == 1 and repr(before) in proc.stderr and "--step 1 between" in proc.stderr
    assert "2 frames" not in proc.stderr and not (tmp_path / "godot.log").exists()


def test_a_click_at_a_pixel_is_not_said_to_miss_what_the_click_before_it_shows(tmp_path):
    # Play's click is let go as its step ends, and shows Start, which the next step clicks at its pixel: what takes
    # that click can't be read before Start is there, so the report leaves it out instead of naming no control.
    steps(tmp_path, "--step", "1", "--step", "1 --click 160,240", "--step", "5 --click 160,320")
    assert [e[0] for e in held(seen(tmp_path))] == ["play", "start"]
    report = json.loads((tmp_path / "report.json").read_text())
    assert "clicked" in report["steps"][1] and "clicked" not in report["steps"][2]
