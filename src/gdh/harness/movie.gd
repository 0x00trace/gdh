extends SceneTree
## gdh movie's main loop. Godot runs with --write-movie, so Movie Maker writes every frame drawn and the game's audio;
## this loads the scene, lets it run an exact number of frames, and writes what it saw beside the movie.
##
## GDH_ARGS: --frames N, --started-file PATH (written once Godot has read the project's settings, so gdh can remove
## the override.cfg it wrote), --result-file PATH, --scene res://x.tscn (default: the main scene), --input-file PATH
## (the movie's steps of input, below) and --display (the display gdh started the game on).
##
## Input (gdh movie --step): the input file holds {"steps": [{"frames": N, "events": [...]}]}, each step's events as
## bridge.gd's step takes them. The steps run one after another from the movie's first frame: a step that starts
## once frame k is drawn sends an event with "at": j before frame k + j + 1, the frames a live session's steps give.

const Common := preload("common.gd")
const Covered := preload("covered.gd")
const ErrorCollector := preload("errors.gd")
const GameInput := preload("input.gd")

# About this many samples of what covers the screen over a run.
const COVER_SAMPLES := 48

var _errors := ErrorCollector.new()
var _args := {}
var _frames := 0
var _target := 1
var _every := 1
var _samples := []
var _window := []
var _done := false
var _input: GameInput
var _steps := []
## The step to start next, and the frame it starts after: the one the step before it ends with.
var _next_step := 0
var _step_start := 0
## {frame: [InputEvent]}: what to send once that frame is drawn, so it reaches the game before the next.
var _timeline := {}
var _sent := -1
var _begun := []
var _notes := []
var _input_error := {}


func _initialize() -> void:
	if not Common.windows_guarded():
		quit(71)
		return
	OS.add_logger(_errors)
	_args = Common.harness_args()
	_target = maxi(int(_args.get("frames", "1")), 1)
	_every = maxi(_target / COVER_SAMPLES, 1)
	_write(_args.get("started-file", ""), {"settings": {
		"window_width_override": ProjectSettings.get_setting("display/window/size/window_width_override", 0),
		"window_height_override": ProjectSettings.get_setting("display/window/size/window_height_override", 0),
		"video_quality": ProjectSettings.get_setting("editor/movie_writer/video_quality", -1.0),
	}})
	var scene: String = _args.get("scene", "")
	if scene.is_empty():
		scene = ProjectSettings.get_setting("application/run/main_scene", "")
	var packed := load(scene) as PackedScene if not scene.is_empty() else null
	if packed == null:
		_finish("Can't load scene \"%s\"." % scene, 3)
		return
	# Added now, not at the next frame as change_scene_to_* would, so the movie's first frame is the scene's.
	var node := packed.instantiate()
	root.add_child(node)
	current_scene = node
	var input_file: String = _args.get("input-file", "")
	if not input_file.is_empty():
		var input: Variant = JSON.parse_string(FileAccess.get_file_as_string(input_file))
		if not (input is Dictionary and input.get("steps") is Array):
			_finish("Can't read the movie's steps in %s." % input_file, 3)
			return
		_steps = input.steps
		for i in _steps.size():
			var key := GameInput.unknown_key(_steps[i].get("events", []) if _steps[i] is Dictionary else [])
			if not key.is_empty():
				_finish(("step %d: no key is named \"%s\". key:NAME takes a Godot key name, such as key:Space, "
						+ "key:Escape or key:ctrl+s.") % [i + 1, key], 3)
				return
		# Last in the tree, so its _input sees each event first (input.gd).
		_input = GameInput.new()
		_input.name = "GdhInput"
		_input.display = _args.get("display", "")
		root.add_child(_input, false, Node.INTERNAL_MODE_BACK)
		RenderingServer.frame_post_draw.connect(_after_draw)
		# The first step starts once the tree is set up, which it isn't yet: the node's _ready comes after the scene's,
		# and before Godot first reads its input, so its events reach the game before the first frame.
		_input.ready.connect(_send_input.bind(0), CONNECT_ONE_SHOT)
	process_frame.connect(_on_frame)


func _on_frame() -> void:
	_frames += 1
	if _frames == 2:
		var size := DisplayServer.window_get_size()
		_window = [size.x, size.y]
	if _frames % _every == 0:
		_samples.append(Covered.sample(self))
	if _frames >= _target:
		process_frame.disconnect(_on_frame)
		_finish("", 0)


func _after_draw() -> void:
	_send_input(_frames)


## Frame `frame` is drawn (0: none yet, the scene is loaded): starts the step that begins here, and sends what's due
## before the next frame. Godot reads its input before each frame, so that's when the game gets it, as a player's.
func _send_input(frame: int) -> void:
	if _done or frame <= _sent or not _input_error.is_empty():
		return
	_sent = frame
	while _next_step < _steps.size() and frame >= _step_start:
		var error := _begin_step(frame)
		if not error.is_empty():
			# The movie stops with the next frame, and keeps what it has: the frames show why the step failed.
			_input_error = {"step": _next_step, "frame": frame, "message": error}
			_target = _frames + 1
			return
	if _timeline.has(frame):
		_input.send(_timeline[frame])
		_timeline.erase(frame)


## Makes the next step's events, as bridge.gd's step does before its first frame: a click aimed at a node or a text
## finds where it shows now. Returns an error, or "".
func _begin_step(frame: int) -> String:
	var step: Variant = _steps[_next_step]
	if not (step is Dictionary and step.get("events", []) is Array):
		return "Not a step: %s" % JSON.stringify(step)
	var frames := maxi(int(step.get("frames", 1)), 0)
	var events: Array = step.get("events", [])
	# An action no game has would press nothing, and the movie would show a game left alone. (Checked as the step
	# begins: a game can add its actions as it runs.)
	for spec in events:
		if spec is Dictionary and spec.has("action") and not InputMap.has_action(str(spec.action)):
			var own := Array(InputMap.get_actions()).filter(func(a: StringName) -> bool: return not str(a).begins_with("ui_"))
			return "The game has no input action named \"%s\". Its actions: %s. A key is key:NAME." % [spec.action,
					", ".join(own.slice(0, 30).map(func(a: StringName) -> String: return str(a))) + " and Godot's ui_ ones"
					if not own.is_empty() else "Godot's ui_ ones only"]
	# What the steps before still have to send (a hold let go as its step ended) reaches the game with this step's
	# first events, so the screen doesn't show it yet. A click can't be aimed at a text or a node then (gdh refuses
	# the pair before it records: movie.py), and what takes a click at a pixel can't be read: reading it moves the
	# pointer there, off a button that's still held down, which would then not fire.
	var settled := not _timeline.has(frame)
	if not settled and events.any(func(spec: Variant) -> bool: return spec is Dictionary and spec.has("on")):
		return ("The step before is still letting go of its input as this one is aimed at a text or a node. Put a "
				+ "step of one frame between them.")
	var aimed: Variant = _input.aim(events)
	if aimed is String:
		return aimed
	var clicked: Variant = _input.check_clicks(events, _notes) if settled else []
	if clicked is String:
		return clicked
	_input.sync_pointer()
	for spec in events:
		var event := _input.make(spec)
		if event == null:
			return "Bad input event: %s" % JSON.stringify(spec)
		_timeline.get_or_add(frame + clampi(int(spec.get("at", 0)), 0, frames), []).append(event)
	var begun := {"frame": frame, "frames": frames}
	if not aimed.is_empty():
		begun.aimed = aimed
	if not clicked.is_empty():
		begun.clicked = clicked
	_begun.append(begun)
	_next_step += 1
	_step_start = frame + frames
	return ""


## The game quit by itself before the frames asked for: say so, and how far it got.
func _finalize() -> void:
	if not _done:
		_finish("", 0, true)


func _finish(error: String, code: int, quit_early := false) -> void:
	_done = true
	_write(_args.get("result-file", ""), {
		"quit_early": quit_early,
		"error": error,
		"frames": _frames,
		"window_size": _window,
		"image_size": Common.image_size(self) if error.is_empty() and not quit_early else [],
		"scene": current_scene.scene_file_path if current_scene else "",
		"adapter": RenderingServer.get_video_adapter_name(),
		"cover_samples": _samples,
		"errors": _errors.all(),
		"steps": _begun,
		"input_error": _input_error,
		"notes": _notes,
	})
	if not quit_early:
		quit(code)


func _write(path: String, data: Dictionary) -> void:
	if path.is_empty():
		return
	var tmp := path + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	f.store_string(JSON.stringify(data))
	f.close()
	DirAccess.rename_absolute(tmp, path)
