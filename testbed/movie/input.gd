extends Node2D
## gdh movie's input test scene: a lamp that lights, and a tone an octave higher, while ui_right is held; a Play
## button, which has the keyboard's focus, and a Start button that Play shows. Each frame the action went down or up on, and each frame after a press
## of a button, is printed ("input: down 31") and kept in `seen` ([[what, frame], ...]), so a test reads them from a
## movie's log or from a live session. `ticks` keeps what _physics_process saw the same way, by physics tick, and
## `actions` each action event its _input was given ([[action, pressed], ...]), and `motions` how many mouse motions it was given.
## With "--low-processor" after "--", the game redraws only when something changed, as an application does.

var frame := 0
var seen := []
var tick := 0
var ticks := []
var actions := []
var motions := 0
## How many screen drags _input was given, and the class of each event the window was given that a player's input
## never is (gdh's own, which it must keep to itself).
var drags := 0
var strays := []
## Mouse motions to send in the next frame, from the game's own side (wiggle).
var wiggles := 0
var _down := false
var _played := false
var _started := false
## Play shows Start at the end of the frame (set_deferred), as a handler that changes scene or fills a container does.
var deferred := false
## Play unpauses the game at the end of the frame, as a pause menu's Resume button does.
var unpause := false
## Play changes to menu.tscn, whose Go button sits in a VBoxContainer.
var change_scene := false

@onready var lamp: Polygon2D = $Lamp
@onready var tone: AudioStreamPlayer = $Tone
@onready var play: Button = $Play
@onready var start: Button = $Start


func _ready() -> void:
	tone.stream = _sine(440.0)
	tone.play()
	OS.low_processor_usage_mode = "--low-processor" in OS.get_cmdline_user_args()
	play.pressed.connect(func() -> void:
		_played = true
		if unpause:
			get_tree().set_deferred("paused", false)
		if change_scene:
			get_tree().change_scene_to_file("res://movie/menu.tscn")
		if deferred:
			start.set_deferred("visible", true)
		else:
			start.visible = true)
	start.pressed.connect(func() -> void: _started = true)
	play.grab_focus()
	get_window().window_input.connect(func(event: InputEvent) -> void:
		if event is InputEventMIDI or event is InputEventGesture:
			strays.append(event.get_class()))


func _process(_delta: float) -> void:
	frame += 1
	var down := Input.is_action_pressed("ui_right")
	if down != _down:
		_down = down
		_note("down" if down else "up")
	if Input.is_action_just_pressed("ui_right"):
		_note("just_pressed")
	if Input.is_action_just_released("ui_right"):
		_note("just_released")
	if _played:
		_played = false
		_note("play")
	if _started:
		_started = false
		_note("start")
	if wiggles > 0:
		wiggle(wiggles)
		wiggles = 0
	lamp.color = Color(0.2, 1.0, 0.3) if down else Color(0.15, 0.15, 0.2)
	tone.pitch_scale = 2.0 if down else 1.0


## Stands in for a gamepad plugged into the machine whose left stick rests a little off centre: a motion that gdh
## didn't send.
func drift(value: float) -> void:
	var motion := InputEventJoypadMotion.new()
	motion.axis = JOY_AXIS_LEFT_X
	motion.axis_value = value
	Input.parse_input_event(motion)


## Sends `count` mouse motions straight to Input, as the display sends a real mouse's: with accumulated input on,
## Godot merges them into one; with it off, each reaches _input.
func wiggle(count: int) -> void:
	for i in count:
		var motion := InputEventMouseMotion.new()
		motion.position = Vector2(100 + i, 100)
		motion.relative = Vector2(1, 0)
		Input.parse_input_event(motion)


func _input(event: InputEvent) -> void:
	if event is InputEventAction:
		actions.append([String(event.action), event.pressed])
	elif event is InputEventMouseMotion:
		motions += 1
	elif event is InputEventScreenDrag:
		drags += 1
	elif event is InputEventMIDI:
		actions.append(["midi", false])


func _physics_process(_delta: float) -> void:
	tick += 1
	if Input.is_action_just_pressed("ui_right"):
		ticks.append(["just_pressed", tick])
	if Input.is_action_just_released("ui_right"):
		ticks.append(["just_released", tick])


func _note(what: String) -> void:
	seen.append([what, frame])
	print("input: %s %d" % [what, frame])


## A second of a sine at `hz`, looping, as 16-bit PCM at 44.1 kHz.
func _sine(hz: float) -> AudioStreamWAV:
	var rate := 44100
	var data := PackedByteArray()
	data.resize(rate * 2)
	for i in rate:
		data.encode_s16(i * 2, int(sin(TAU * hz * i / rate) * 12000))
	var wav := AudioStreamWAV.new()
	wav.format = AudioStreamWAV.FORMAT_16_BITS
	wav.mix_rate = rate
	wav.data = data
	wav.loop_mode = AudioStreamWAV.LOOP_FORWARD
	wav.loop_end = rate
	return wav
