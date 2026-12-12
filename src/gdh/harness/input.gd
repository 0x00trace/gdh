extends Node
## The input gdh sends a game: the protocol's event specs (bridge.gd's step, movie.gd's steps) made into InputEvents,
## with the pointer, its buttons and the fingers followed from one event to the next as a real device's are. Added to
## the root as an internal child after the game's nodes (live.gd, movie.gd), so its _input sees each event before the
## game does.

const Common := preload("common.gd")
const Screen := preload("screen.gd")

## The display gdh started the game on: "gpu", "xvfb" or "windows".
var display := ""


func _init() -> void:
	process_mode = PROCESS_MODE_ALWAYS  # (its _input runs while the game is paused too)


## The first key these event specs name that isn't one ("" when each is): make() finds it only as its step begins, and
## a movie checks its steps before it records.
static func unknown_key(specs: Array) -> String:
	for spec in specs:
		if spec is Dictionary and spec.has("key") and OS.find_keycode_from_string(str(spec.key)) == KEY_NONE:
			return str(spec.key)
	return ""


## Sends a frame's events to the game, in order, with the display's pointer where they leave gdh's. They reach the
## game when Godot next reads its input: before the next frame, as a player's do. A game that turns accumulated input
## off has Godot apply each event the moment it's sent, on the frame that's ending, so its next frame would never see
## it as just pressed or released: gdh's events wait in Godot's buffer all the same, and the game's setting is back
## before its own input (a real mouse's motion) comes in. Two in a row that Godot would merge (a frame's mouse motions,
## or a finger's drags) get a separator between them, so the game gets each, as it turned accumulation off to.
func send(events: Array) -> void:
	warp_pointer(events)
	var accumulated := Input.is_using_accumulated_input()
	Input.set_use_accumulated_input(true)
	var last: InputEvent = null
	for event in events:
		if not accumulated and last != null and last.duplicate().accumulate(event):
			Input.parse_input_event(_separator())
		Input.parse_input_event(event)
		last = event
	Input.set_use_accumulated_input(accumulated)


## An event that keeps two in Godot's input buffer from merging and that nothing sees: a gesture changes nothing Input
## keeps, matches no action, and the display drops it, as it's for a window there isn't.
static func _separator() -> InputEvent:
	var separator := InputEventPanGesture.new()
	separator.window_id = 1 << 30
	return separator


## Where the injected pointer is (window coordinates) and which buttons it holds: a motion carries how far it moved
## and the buttons down, as a real one does, so a drag or a point-while-held reaches the game the way a player's does.
var _mouse_at := Vector2.ZERO
var _mouse_mask := 0


func _make_event(spec: Dictionary) -> InputEvent:
	var pressed: bool = spec.get("pressed", true)
	if spec.has("action"):
		var e := InputEventAction.new()
		e.action = spec.action
		e.pressed = pressed
		e.strength = float(spec.get("strength", 1.0)) if pressed else 0.0
		return e
	if spec.has("text"):
		# A typed character: the key it's on (when it has one) and the character itself, with Shift for a capital,
		# so a LineEdit or TextEdit takes it as a keyboard's typing.
		var ch: String = spec.text
		var e := InputEventKey.new()
		var key := OS.find_keycode_from_string(ch.to_upper()) if ch != " " else KEY_SPACE
		e.keycode = key
		e.physical_keycode = key
		e.unicode = ch.unicode_at(0)
		e.shift_pressed = ch != ch.to_lower()
		e.pressed = pressed
		return e
	if spec.has("key"):
		var code := OS.find_keycode_from_string(spec.key)
		if code == KEY_NONE:
			return null
		var e := InputEventKey.new()
		e.keycode = code
		e.physical_keycode = code
		e.pressed = pressed
		return e
	if spec.has("mouse_button"):
		var e := InputEventMouseButton.new()
		e.button_index = int(spec.mouse_button)
		# Without a position, the button goes where the pointer is.
		e.position = Common.shot_to_window(get_tree(), Vector2(spec.position[0], spec.position[1])) if spec.has("position") else _mouse_at
		e.global_position = e.position
		e.pressed = pressed
		var bit := 1 << (e.button_index - 1)
		_mouse_mask = (_mouse_mask | bit) if pressed else (_mouse_mask & ~bit)
		e.button_mask = _mouse_mask
		_mouse_at = e.position
		return e
	if spec.has("mouse_motion"):
		var e := InputEventMouseMotion.new()
		e.position = Common.shot_to_window(get_tree(), Vector2(spec.mouse_motion[0], spec.mouse_motion[1]))
		e.global_position = e.position
		e.relative = e.position - _mouse_at
		e.screen_relative = e.relative
		e.button_mask = _mouse_mask
		_mouse_at = e.position
		return e
	return null


## Where each finger on the touchscreen is, by index: a drag carries how far it moved.
var _touches := {}
## Where the display's own pointer was (screen coordinates) when gdh last looked or moved it.
var _pointer_seen := Vector2i(-1, -1)
## While gdh takes the motion event X sends for its warp (warp_pointer), _input drops it.
var _taking_echo := false
var _echoes := 0

const MODIFIERS := {"ctrl": KEY_MASK_CTRL, "shift": KEY_MASK_SHIFT, "alt": KEY_MASK_ALT, "meta": KEY_MASK_META}


## A step's input event: one of _make_event's, a gamepad's, a touch or a mouse-look, holding the modifiers its
## "mods" names (ctrl, shift, alt, meta). A key can name its modifiers too: "ctrl+s".
func make(spec: Dictionary) -> InputEvent:
	var event := _make_event(spec)
	if event == null:
		event = _make_device_event(spec)
	var key := event as InputEventKey
	if key:
		var mask: int = key.keycode & KEY_MODIFIER_MASK
		key.keycode = (key.keycode & KEY_CODE_MASK) as Key
		key.physical_keycode = (key.physical_keycode & KEY_CODE_MASK) as Key
		for mod in MODIFIERS:
			if mask & MODIFIERS[mod]:
				key.set(mod + "_pressed", true)
	for mod in spec.get("mods", []):
		if not (event is InputEventWithModifiers) or not MODIFIERS.has(mod):
			return null
		event.set(mod + "_pressed", true)
	return event


func _make_device_event(spec: Dictionary) -> InputEvent:
	var pressed: bool = spec.get("pressed", true)
	if spec.has("joy_button"):
		var e := InputEventJoypadButton.new()
		e.device = int(spec.get("device", 0))
		e.button_index = int(spec.joy_button) as JoyButton
		e.pressed = pressed
		return e
	if spec.has("joy_axis"):
		var e := InputEventJoypadMotion.new()
		e.device = int(spec.get("device", 0))
		e.axis = int(spec.joy_axis) as JoyAxis
		e.axis_value = clampf(float(spec.get("value", 0.0)), -1.0, 1.0)
		return e
	if spec.has("touch"):
		var e := InputEventScreenTouch.new()
		e.index = int(spec.get("index", 0))
		e.position = Common.shot_to_window(get_tree(), Vector2(spec.touch[0], spec.touch[1]))
		e.pressed = pressed
		if pressed:
			_touches[e.index] = e.position
		else:
			_touches.erase(e.index)
		_follow_finger(e.index, e.position)
		return e
	if spec.has("touch_drag"):
		# Input works out the drag's velocity itself.
		var e := InputEventScreenDrag.new()
		e.index = int(spec.get("index", 0))
		e.position = Common.shot_to_window(get_tree(), Vector2(spec.touch_drag[0], spec.touch_drag[1]))
		e.relative = e.position - _touches.get(e.index, e.position)
		e.screen_relative = e.relative
		_touches[e.index] = e.position
		_follow_finger(e.index, e.position)
		return e
	if spec.has("look"):
		# Relative motion, as a mouse moved by hand. A captured mouse stays at the window's centre, as X keeps it.
		var e := InputEventMouseMotion.new()
		var tree := get_tree()
		var to := Common.shot_to_window(tree, Vector2(spec.look[0], spec.look[1]))
		e.relative = to - Common.shot_to_window(tree, Vector2.ZERO)
		e.screen_relative = e.relative
		var size := Vector2(DisplayServer.window_get_size())
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			e.position = (size / 2).floor()
		else:
			e.position = (_mouse_at + e.relative).clamp(Vector2.ZERO, size - Vector2.ONE)
		e.global_position = e.position
		e.button_mask = _mouse_mask
		_mouse_at = e.position
		return e
	return null


## While touch stands in for the mouse (Input.emulate_mouse_from_touch), the first finger moves the pointer, as on a
## touchscreen.
func _follow_finger(index: int, at: Vector2) -> void:
	if Input.emulate_mouse_from_touch and index == 0:
		_mouse_at = at


## gdh's pointer starts each step where the display's pointer is, if something else moved it (the game warped it, or
## gdh hasn't yet): a captured mouse is the game's to place.
func sync_pointer() -> void:
	if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		return
	var real := DisplayServer.mouse_get_position()
	if real != _pointer_seen:
		_pointer_seen = real
		_mouse_at = Vector2(real - DisplayServer.window_get_position())


## Moves the display's own pointer to where a frame's injected events leave gdh's (a first finger's too:
## _follow_finger), so get_mouse_position() and DisplayServer.mouse_get_position() say where it is. X answers a warp
## with a motion event of its own, which would reach the game a frame or so later, on top of gdh's: it's taken now,
## before the frame's events go in, and dropped (_input).
func warp_pointer(events: Array) -> void:
	var to := Vector2.INF
	for event in events:
		if event is InputEventMouse:
			to = event.global_position
		elif (event is InputEventScreenTouch or event is InputEventScreenDrag) and event.index == 0 \
				and Input.emulate_mouse_from_touch:
			to = event.position
	if to == Vector2.INF or Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		return
	var window := Rect2i(DisplayServer.window_get_position(), DisplayServer.window_get_size())
	var before := DisplayServer.mouse_get_position()
	if before == window.position + Vector2i(to.round()):
		_pointer_seen = before
		return
	DisplayServer.warp_mouse(Vector2i(to.round()))
	# A round trip: once it answers, X has moved the pointer and sent its motion event.
	_pointer_seen = DisplayServer.mouse_get_position()
	if _pointer_seen == before or not window.has_point(_pointer_seen) or display == "windows":
		return  # (a pointer that didn't move, or left the window, sends the game nothing; nor does the one on Windows,
		# gdh_windows_guard's, which only the game sees)
	_echoes = 0
	_taking_echo = true
	var deadline := Time.get_ticks_msec() + 100
	while _echoes == 0 and Time.get_ticks_msec() < deadline:
		OS.delay_usec(500)
		DisplayServer.process_events()
	_taking_echo = false


## _input reaches the nodes last in the tree first, and this one comes after the game's, so it sees each event before
## the game does.
func _input(event: InputEvent) -> void:
	if _taking_echo and event is InputEventMouseMotion:
		_echoes += 1
		get_viewport().set_input_as_handled()


## Events aimed at a node: "on": {"node": PATH} or {"text": TEXT} puts a mouse event at the centre of the part of it
## that shows, worked out once before the step's first frame. Returns [{path, class, text?, at}], one for each
## target, or an error naming the candidates.
func aim(events: Array) -> Variant:
	var aimed := {}
	for spec in events:
		if not (spec is Dictionary and spec.has("on")):
			continue
		var key := JSON.stringify(spec.on)
		if not aimed.has(key):
			var target: Dictionary = Screen.aim(get_tree(), spec.on if spec.on is Dictionary else {})
			if target.has("error"):
				return target.error
			aimed[key] = target
		if spec.has("mouse_motion"):
			spec.mouse_motion = aimed[key].at
		else:
			spec.position = aimed[key].at
			spec.aimed = aimed[key]
		spec.erase("on")
	return aimed.values()


## Before the step's first frame: what takes each click that starts it, as Godot picks it (Screen.taker_at). A click
## aimed at a node that something else takes fails the step, naming what took it; for a node that isn't a Control
## (a click into the world), a control that keeps the click from the game's _unhandled_input is a note. Its aimed
## entry gets "took" when something other than the node took it. Returns [{at, took}] for the clicks at a pixel, or
## an error.
func check_clicks(events: Array, notes: Array) -> Variant:
	var tree := get_tree()
	var clicked := []
	var done := {}
	for spec in events:
		if not (spec is Dictionary and spec.has("mouse_button") and spec.get("pressed", false) and spec.has("position")
				and int(spec.get("at", 0)) == 0):
			continue
		var key := JSON.stringify(spec.position)
		if done.has(key):
			continue
		done[key] = true
		var taker := Screen.taker_at(tree, Vector2(spec.position[0], spec.position[1]))
		if not spec.has("aimed"):
			clicked.append({"at": spec.position, "took": Screen.took(tree, taker) if taker != null else null})
			continue
		var entry: Dictionary = spec.aimed
		var target := Screen.node_at(tree, entry.path)
		if taker != null and taker != target:
			entry.took = Screen.took(tree, taker)
		var why := Screen.blocked(tree, target, taker)
		if why.is_empty():
			continue
		if not (target is Control):
			notes.append("The click on %s (%s) at %s: %s." % [entry.path, entry["class"], _xy(entry.at), why])
			continue
		hover_back()
		return ("%s (%s) can't be clicked at %s: %s. Hide that or set its mouse_filter to Ignore, or click there "
				+ "anyway with --click %s.") % [entry.path, entry["class"], _xy(entry.at), why, _xy(entry.at)]
	return clicked


static func _xy(at: Array) -> String:
	return ",".join(at.map(func(v: float) -> String: return str(roundi(v)) if is_equal_approx(v, roundf(v)) else "%.1f" % v))


## Puts the controls' hover back where gdh's pointer is, after a click that won't happen moved it (Screen.taker_at).
func hover_back() -> void:
	sync_pointer()
	var motion := InputEventMouseMotion.new()
	motion.position = _mouse_at
	motion.global_position = _mouse_at
	get_tree().root.push_input(motion)
