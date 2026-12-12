"""gdh live step's wheel, modifiers, gamepad, touches and mouse-look, against testbed/input/devices.tscn.

The scene records each wheel notch, key, touch and drag its _input sees, counts mouse motions, sums relative motion
while the mouse is captured, and zooms its Map on Ctrl and the wheel. "save" is Ctrl+S, added to the Input Map by the
scene. The gamepad goes through Godot's built-in actions: ui_select is its Y button, ui_left and ui_right its D-pad
and left stick.
"""
import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import TESTBED, gdh, gdh_json
from gdh import live as client

SESSION = f"test-input-{os.getpid()}"
LIST = "get_node('List').scroll_vertical"


@pytest.fixture(scope="module")
def devices(tmp_path_factory, display):
    out = tmp_path_factory.mktemp("input")
    gdh("live", "start", "--project", TESTBED, "--scene", "res://input/devices.tscn",
        "--session", SESSION, "--out", out)
    yield out
    gdh("live", "stop", "--session", SESSION)


def live(*args):
    return gdh_json("live", *args, "--session", SESSION)


def value(expr):
    return live("eval", expr)["result"]["value"]


def test_the_wheel_scrolls_what_the_pointer_is_over(devices):
    live("step", "1", "--move", "190,230")
    seen = value("wheel.size()")
    live("step", "1", "--wheel", "down")
    one = value(LIST)
    assert one > 0
    live("step", "2", "--wheel", "down:2")
    assert value(LIST) == pytest.approx(3 * one, abs=2)  # a notch a frame, each seen
    assert value(f"wheel.slice({seen})") == [[5, False, False]] * 3
    live("step", "3", "--wheel", "up:3")
    assert value(LIST) == 0


def test_ctrl_and_the_wheel_zoom_the_map(devices):
    zoom = value("zoom")
    live("step", "1", "--wheel", "up", "--wheel-at", "900,230")
    assert value("zoom") == zoom  # (the wheel alone doesn't zoom)
    live("step", "2", "--wheel", "up:2", "--wheel-at", "900,230", "--mod", "ctrl")
    assert value("zoom") == pytest.approx(zoom * 1.25 ** 2)
    # Each notch carries Ctrl, and the Ctrl key is down while it turns; let go at the step's end, it's up from the
    # game's next frame.
    assert value("wheel.slice(-2)") == [[4, True, True]] * 2
    assert value("Input.is_key_pressed(OS.find_keycode_from_string('Ctrl'))") is True
    live("step", "1")
    assert value("Input.is_key_pressed(OS.find_keycode_from_string('Ctrl'))") is False
    assert value(LIST) == 0


def test_a_key_with_its_modifiers_reaches_the_input_map(devices):
    saves = value("saves")
    seen = value("keys.size()")
    live("step", "3", "--tap", "key:ctrl+s")
    live("step", "1")  # (what a step lets go as it ends reaches the game before its next frame)
    assert value("saves") == saves + 1
    assert value(f"keys.slice({seen})") == [["Ctrl", True, False, False], ["S", True, True, False],
                                            ["S", False, True, False], ["Ctrl", False, False, False]]
    live("step", "3", "--tap", "key:s")
    assert value("saves") == saves + 1  # (S alone isn't save)
    seen = value("keys.size()")
    live("step", "3", "--tap", "key:a", "--mod", "shift")
    live("step", "1")
    assert value(f"keys.slice({seen})") == [["Shift", True, False, False], ["A", True, False, True],
                                            ["A", False, False, True], ["Shift", False, False, False]]


def test_gamepad_buttons_reach_the_input_map(devices):
    frames, just = value("[select_frames, select_just]")
    live("step", "5", "--hold", "joy:y")
    assert value("[select_frames, select_just]") == [frames + 5, just + 1]
    live("step", "2", "--press", "joy:dpad_left")
    assert value("[Input.is_action_pressed('ui_left'), Input.is_joy_button_pressed(0, 13)]") == [True, True]
    live("step", "1", "--release", "joy:dpad_left")
    assert value("Input.is_action_pressed('ui_left')") is False


def test_a_stick_reaches_the_input_map_and_stays_put(devices):
    live("step", "2", "--axis", "left_x=0.75")
    deadzone = value("InputMap.action_get_deadzone('ui_right')")
    assert value("right_strength") == pytest.approx((0.75 - deadzone) / (1 - deadzone))
    assert value("[Input.get_action_raw_strength('ui_right'), Input.get_joy_axis(0, 0)]") == [0.75, 0.75]
    live("step", "2")
    assert value("Input.is_action_pressed('ui_right')") is True
    live("step", "1", "--axis", "left_x=-1")
    assert value("[Input.is_action_pressed('ui_right'), Input.get_action_strength('ui_left')]") == [False, 1.0]
    live("step", "1", "--axis", "left_x=0")
    assert value("Input.get_vector('ui_left', 'ui_right', 'ui_up', 'ui_down')") == [0, 0]


def test_a_touch_taps_and_stands_in_for_the_mouse(devices):
    seen, taps = value("[touches.size(), taps]")
    live("step", "2", "--touch", "560,525")  # on the Tap button
    assert value(f"touches.slice({seen})") == [[0, True, 560, 525], [0, False, 560, 525]]
    assert value("taps") == taps + 1
    assert value("[get_viewport().get_mouse_position(), DisplayServer.mouse_get_position()]") == [[560, 525]] * 2


def test_fingers_drag_together(devices):
    touches, drags = value("[touches.size(), drags.size()]")
    live("step", "5", "--touch-drag", "300,600:400,600", "--touch-drag", "900,600:800,650")
    live("step", "1")  # (the fingers lift as the step ends: the game has it on its next frame)
    assert value(f"touches.slice({touches})") == [[0, True, 300, 600], [1, True, 900, 600],
                                                  [0, False, 400, 600], [1, False, 800, 650]]
    moved = value(f"drags.slice({drags})")
    assert [d[0] for d in moved] == [0, 1] * 4  # each finger, every frame after the first
    for finger, end, total in ((0, [400, 600], [100, 0]), (1, [800, 650], [-100, 50])):
        mine = [d for d in moved if d[0] == finger]
        assert mine[-1][1:3] == end
        assert [sum(d[3] for d in mine), sum(d[4] for d in mine)] == total


def test_moves_put_the_display_pointer_there(devices):
    motions = value("motions")
    live("step", "1", "--move", "321,187")
    live("step", "3")
    # One motion: X's own for the pointer's warp never reaches the game.
    assert value("motions") == motions + 1
    assert value("[get_viewport().get_mouse_position(), DisplayServer.mouse_get_position()]") == [[321, 187]] * 2
    live("step", "1", "--look", "15,-7")
    assert value("[get_global_mouse_position(), DisplayServer.mouse_get_position()]") == [[336, 180]] * 2
    assert value("motions") == motions + 2


def test_look_turns_a_captured_mouse(devices):
    value("Input.set_mouse_mode(2)")  # captured
    try:
        look = value("look")
        live("step", "1", "--look", "40,-12")
        live("step", "1", "--look=-10,2")
        assert value("look") == [look[0] + 30, look[1] - 10]
        width, height = value("DisplayServer.window_get_size()")
        assert value("look_at") == [width // 2, height // 2]
    finally:
        value("Input.set_mouse_mode(0)")


HOLD = f"test-input-hold-{os.getpid()}"


@pytest.fixture
def lamp(tmp_path, display):
    """A session on testbed/movie/input.tscn, which keeps each frame ui_right went down or up on and was just pressed
    or just released on, as its _process saw them (`seen`) and as its _physics_process did (`ticks`)."""
    gdh("live", "start", "--project", TESTBED, "--scene", "res://movie/input.tscn", "--session", HOLD,
        "--out", tmp_path)
    yield lambda *args: gdh_json("live", *args, "--session", HOLD)
    gdh("live", "stop", "--session", HOLD)


def read(lamp, expr):
    return lamp("eval", expr)["result"]["value"]


@pytest.mark.parametrize("hold", ["ui_right", "key:Right", "joy:dpad_right"])
def test_a_holds_release_is_just_released_on_the_next_frame(lamp, hold):
    lamp("step", "30", "--hold", hold)
    # Held between the steps, the game hasn't run a frame since the release: it reaches the game before the next.
    assert read(lamp, "Input.is_action_pressed('ui_right')") is True
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 31], ["just_released", 31]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 31]]
    # The game's _input is given the release once, before the next step's first frame, and nothing of gdh's own.
    assert read(lamp, "actions") == ([["ui_right", True], ["ui_right", False]] if hold == "ui_right" else [])


@pytest.mark.parametrize("accumulated", [True, False])
def test_a_hold_and_a_tap_are_just_pressed_and_released_with_accumulated_input_on_or_off(lamp, accumulated):
    # Games that want every mouse motion turn accumulated input off; Godot then applies an event the moment it's sent.
    lamp("eval", f"Input.set_use_accumulated_input({str(accumulated).lower()})")
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "3")
    lamp("step", "2", "--tap", "ui_right")
    lamp("step", "2")
    assert read(lamp, "seen") == [
        ["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6],
        ["down", 9], ["just_pressed", 9], ["up", 10], ["just_released", 10],
    ]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 6], ["just_pressed", 9], ["just_released", 10]]
    assert read(lamp, "Input.is_using_accumulated_input()") is accumulated


def test_gdhs_mouse_motions_in_one_frame_stay_apart_with_accumulated_input_off(lamp):
    lamp("eval", "Input.set_use_accumulated_input(false)")
    lamp("step", "1", "--move", "100,100", "--move", "150,120", "--move", "200,140")
    lamp("step", "1")
    assert read(lamp, "motions") == 3
    assert read(lamp, "actions") == []  # (nothing gdh puts between them to keep them apart)
    assert read(lamp, "strays") == []


def test_gdhs_drags_of_a_finger_in_one_frame_stay_apart_with_accumulated_input_off(lamp):
    lamp("eval", "Input.set_use_accumulated_input(false)")
    instance = client.instances(client.load_session(HOLD))[0]
    drag = [{"touch": [100, 100], "index": 0, "pressed": True, "at": 0}] + [
        {"touch_drag": [100 + 20 * k, 100], "index": 0, "at": 0} for k in (1, 2, 3)]
    assert client.request(instance, "step", {"frames": 1, "events": drag})["ok"]
    lamp("step", "1")
    assert read(lamp, "drags") == 3
    assert read(lamp, "strays") == []


def test_the_games_own_mouse_motion_stays_one_event_at_a_time_with_accumulated_input_off(lamp):
    lamp("eval", "Input.set_use_accumulated_input(false)")
    lamp("step", "2", "--hold", "ui_right")
    lamp("eval", "set('wiggles', 3)")  # three motions sent in the game's next frame, as a real mouse's arrive
    lamp("step", "1")
    assert read(lamp, "motions") == 3


def test_a_tap_in_a_step_of_one_frame_is_just_released_on_the_next(lamp):
    lamp("step", "1", "--tap", "ui_right")
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 2], ["just_released", 2]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 2]]


def test_a_hold_an_until_ends_early_is_just_released_on_the_next_frame(lamp):
    lamp("step", "30", "--hold", "ui_right", "--until", "frame >= 10")
    assert read(lamp, "frame") == 10
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 11], ["just_released", 11]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 11]]


def test_a_hold_after_a_hold_is_let_go_and_pressed_between_their_frames(lamp):
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "3")
    # As for a player who lets go and presses again between two frames: the action never reads as up.
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["just_pressed", 6], ["just_released", 6],
                                  ["up", 11], ["just_released", 11]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_pressed", 6], ["just_released", 6],
                                   ["just_released", 11]]


def test_a_holds_release_is_just_released_on_a_step_that_moves_the_pointer(lamp):
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "3", "--move", "300,100")  # (moving the display's pointer reads the display's events early)
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 6]]


def test_a_holds_release_is_just_released_in_a_window_that_takes_no_input(lamp):
    lamp("step", "5", "--hold", "ui_right")
    lamp("eval", "get_viewport().set_disable_input(true)")  # Input still has the action's state, as for a player.
    lamp("step", "3")
    lamp("eval", "get_viewport().set_disable_input(false)")
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6]]


def test_letting_a_key_go_leaves_a_stick_where_it_rests(lamp):
    # ui_right is the Right key and the left stick. Short of the action's dead zone the stick doesn't press it, and
    # Input.get_vector still reads how far it's pushed.
    lamp("step", "5", "--hold", "key:Right", "--axis", "left_x=0.3")
    lamp("step", "3")
    assert read(lamp, "Input.get_action_raw_strength('ui_right')") == pytest.approx(0.3)
    assert [e for e in read(lamp, "seen") if e[0] in ("down", "up")] == [["down", 1], ["up", 6]]


def test_a_holds_release_is_just_released_with_a_gamepad_that_rests_off_centre(lamp):
    lamp("eval", "drift(0.02)")  # the machine's own gamepad, not a --axis: nothing of gdh's rests on the action
    lamp("step", "5", "--hold", "key:Right")
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6]]


def test_a_command_waiting_as_a_hold_ends_leaves_its_release_just_released(lamp):
    # A game left running takes the next request in the frame a step ends in: here a step of no frames, which reads
    # the input sent so far, the marker for the hold's release with it.
    instance = client.instances(client.load_session(HOLD))[0]
    hold = [{"action": "ui_right", "pressed": True, "at": 0}, {"action": "ui_right", "pressed": False, "at": 2000}]
    lamp("run")
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.request, instance, "step", {"frames": 2000, "events": hold})
        time.sleep(0.05)  # (a step runs its frames as fast as they draw: 2000 last well past this)
        second = pool.submit(client.request, instance, "step", {"frames": 0, "events": []})
        first, second = first.result(), second.result()
    assert first["ok"] and second["ok"] and first["frame"] == second["frame"]  # (the same frame: the case meant)
    time.sleep(0.3)
    lamp("pause")
    seen = read(lamp, "seen")
    down = seen[0][1]
    assert seen == [["down", down], ["just_pressed", down], ["up", down + 2000], ["just_released", down + 2000]]


def both(instance, *requests):
    """Sends requests to a game one behind the other, each on a connection of its own, before any is answered, so the
    later ones wait while the first runs. Returns their replies."""
    socks = []
    for cmd, args in requests:
        sock = socket.create_connection(("127.0.0.1", instance["port"]), timeout=10)
        sock.sendall((json.dumps({"id": 1, "token": instance["token"], "cmd": cmd, "args": args}) + "\n").encode())
        socks.append(sock)
    replies = []
    for sock in socks:
        with sock:
            sock.settimeout(120)
            data = b""
            while b"\n" not in data:
                data += sock.recv(1 << 16)
        replies.append(json.loads(data.split(b"\n", 1)[0]))
    return replies


def test_a_pause_waiting_as_a_hold_ends_leaves_its_release_for_the_next_step(lamp):
    instance = client.instances(client.load_session(HOLD))[0]
    hold = [{"action": "ui_right", "pressed": True, "at": 0}, {"action": "ui_right", "pressed": False, "at": 2000}]
    lamp("run")
    first, second = both(instance, ("step", {"frames": 2000, "events": hold}), ("pause", {}))
    assert first["ok"] and second["ok"] and first["frame"] == second["frame"]
    lamp("step", "3")
    seen = read(lamp, "seen")
    down = seen[0][1]
    assert seen == [["down", down], ["just_pressed", down], ["up", down + 2000], ["just_released", down + 2000]]


def test_a_step_that_fails_pushes_no_stick(lamp):
    instance = client.instances(client.load_session(HOLD))[0]
    failed = client.request(instance, "step", {"frames": 5, "events": [{"joy_axis": 0, "value": 0.3, "at": 0}],
                                               "track": ["Nope"]})
    assert not failed["ok"]
    lamp("step", "5", "--hold", "key:Right")
    lamp("step", "3")
    assert read(lamp, "Input.get_action_raw_strength('ui_right')") == 0
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6]]


def test_a_stick_on_another_gamepad_stays_where_it_rests(lamp):
    instance = client.instances(client.load_session(HOLD))[0]
    sticks = [{"joy_axis": 0, "value": 0.3, "device": 1, "at": 0}, {"joy_axis": 0, "value": 0.0, "device": 0, "at": 0}]
    assert client.request(instance, "step", {"frames": 1, "events": sticks})["ok"]
    lamp("step", "5", "--hold", "key:Right")
    lamp("step", "3")
    assert read(lamp, "Input.get_action_raw_strength('ui_right')") == pytest.approx(0.3)


def test_a_stick_the_game_let_go_itself_stays_let_go(lamp):
    lamp("step", "1", "--axis", "left_x=0.3")
    lamp("eval", "Input.action_release('ui_right')")
    lamp("step", "5", "--hold", "key:Right")
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 2], ["just_pressed", 2], ["up", 7], ["just_released", 7]]


def test_a_click_by_text_after_a_click_let_go_as_its_step_ended_lands(lamp):
    # Play shows Start when it's let go, and a click of one frame is let go as its step ends.
    lamp("step", "1")
    lamp("step", "1", "--click-text", "Play")
    reply = lamp("step", "5", "--click-text", "Start")
    assert "went to it at once" in json.dumps(reply)
    assert [e[0] for e in read(lamp, "seen")] == ["play", "start"]


def test_a_click_by_text_after_a_click_let_go_as_its_step_ended_sees_deferred_changes(lamp):
    lamp("eval", "set('deferred', true)")
    lamp("step", "1")
    lamp("step", "1", "--click-text", "Play")
    lamp("step", "5", "--click-text", "Start")
    assert [e[0] for e in read(lamp, "seen")] == ["play", "start"]


def test_a_click_by_text_after_a_resume_runs_no_game_frame(lamp):
    lamp("eval", "set('unpause', true)")
    lamp("step", "1")
    lamp("step", "1", "--click-text", "Play")
    before = read(lamp, "frame")
    lamp("step", "5", "--click-text", "Start")
    assert read(lamp, "frame") == before + 5


def test_a_click_by_text_after_a_scene_change_lands_in_the_new_scene(lamp):
    lamp("eval", "set('change_scene', true)")
    lamp("step", "1")
    lamp("step", "1", "--click-text", "Play")
    lamp("step", "3", "--click-text", "Go")
    assert read(lamp, "went") is True


def test_a_click_at_a_pixel_after_a_click_let_go_as_its_step_ended_lets_the_first_press(lamp):
    lamp("step", "1")
    lamp("step", "1", "--click-text", "Play")
    lamp("step", "3", "--click", "10,10")  # (checking what takes this click moves the pointer off Play)
    assert [e[0] for e in read(lamp, "seen")] == ["play"]


def test_a_click_by_text_that_fails_after_a_release_runs_no_frame(lamp):
    lamp("step", "5", "--hold", "ui_right")
    proc = gdh("live", "step", "5", "--click-text", "Nope", "--session", HOLD, check=False)
    assert proc.returncode == 1
    assert read(lamp, "frame") == 5


def test_a_step_of_no_frames_leaves_the_release_for_the_next_frame(lamp):
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "0", "--move", "10,10")
    lamp("step", "3")
    assert read(lamp, "seen") == [["down", 1], ["just_pressed", 1], ["up", 6], ["just_released", 6]]
    assert read(lamp, "ticks") == [["just_pressed", 1], ["just_released", 6]]


def test_an_action_pressed_again_before_the_next_frame_stays_down(lamp):
    lamp("step", "5", "--hold", "ui_right")
    lamp("step", "0", "--press", "ui_right")
    lamp("step", "3")
    assert read(lamp, "Input.is_action_pressed('ui_right')") is True
    assert [e for e in read(lamp, "seen") if e[0] in ("down", "up")] == [["down", 1]]
    lamp("step", "1", "--release", "ui_right")
    assert read(lamp, "seen")[-2:] == [["up", 9], ["just_released", 9]]


def test_a_holds_release_is_just_released_in_a_game_left_running(lamp):
    lamp("run")
    lamp("step", "5", "--hold", "ui_right")
    time.sleep(0.3)  # The game runs on after the step: the frame after the hold's last is one of these.
    lamp("pause")
    seen = read(lamp, "seen")
    down = seen[0][1]
    assert seen == [["down", down], ["just_pressed", down], ["up", down + 5], ["just_released", down + 5]]
    assert [e[0] for e in read(lamp, "ticks")] == ["just_pressed", "just_released"]


@pytest.mark.parametrize("args, message", [
    (["--wheel", "sideways"], "--wheel takes"),
    (["--wheel", "down:3"], "step at least 3 frames"),
    (["--wheel-at", "10,10"], "--wheel-at needs a --wheel"),
    (["--axis", "left_x=2"], "--axis takes"),
    (["--tap", "joy:z"], "unknown gamepad button"),
    (["--tap", "key:hyper+s"], "unknown modifier"),
    (["--mod", "ctrl,super"], "unknown modifier"),
    (["--touch-drag", "1,2"], "--touch-drag takes X,Y:X,Y"),
])
def test_bad_input_is_refused(devices, args, message):
    proc = gdh("live", "step", *args, "--session", SESSION, check=False)
    assert proc.returncode != 0
    assert message in proc.stderr
