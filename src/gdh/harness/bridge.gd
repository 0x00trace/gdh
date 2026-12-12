extends Node
## Control channel into a running game. live.gd adds it to the root as an
## internal child, so game code walking the tree doesn't see it.
##
## Protocol: one JSON object per line over TCP on 127.0.0.1.
##   request  {"id": 1, "token": "...", "cmd": "step", "args": {...}}
##   reply    {"id": 1, "ok": true, "result": {...}, "errors": [...], "frame": 120, "held": true}
## "errors" holds engine errors raised since the previous reply, merged by message, each raised from a script with
## its "backtrace". "output" holds what the game printed since the previous reply (errors.gd caps it, and
## "output_cut" says how many lines it cut).
## "frame" counts game frames: frames in which the game ran. Rendered frames
## keep coming while it's held, and with --fixed-fps so do physics ticks.
##
## The game is held (SceneTree.paused) between commands, so no game time passes
## while the client thinks. "step" runs an exact number of frames. With
## --fixed-fps set to the physics tick rate, each frame is one physics tick.

const Annotate := preload("annotate.gd")
const Camera := preload("camera.gd")
const Clip := preload("clip.gd")
const Common := preload("common.gd")
const Covered := preload("covered.gd")
const ErrorCollector := preload("errors.gd")
const Expressions := preload("expressions.gd")
const GameInput := preload("input.gd")
const Probes := preload("probes.gd")
const Reload := preload("reload.gd")
const Screen := preload("screen.gd")
const Track := preload("track.gd")

const Monitors := preload("monitors.gd")
const Pick := preload("pick.gd")

# Frame rate caps. Held: rendering continues, so cap it to spare the GPU.
# Running: about real time. Stepping, or answering a command: uncapped.
# The bridge paces frames itself (_pace): under --fixed-fps Godot skips its
# own frame limiter, so Engine.max_fps does nothing.
const HELD_FPS := 20
const TREE_MAX_NODES := 300
## An array in a reply keeps this many items, then says how many more there were.
const JSON_MAX_ITEMS := 100

signal _frame_done

var errors: ErrorCollector
var token := ""
var out_dir := ""
var ready_file := ""
var idle_timeout_s := 1800.0
var warmup_frames := 10
var ticks_per_second := 60
## The display gdh started the game on: "gpu" or "xvfb".
var display := ""
## The window size gdh asked for (--resolution), or zero: a step notes once if the game's window isn't that size.
var resolution := Vector2i.ZERO
var input: GameInput  # input.gd: makes a step's events and follows the pointer
var recorder: Node  # frames.gd: each game frame's render times
var listener: Node  # audio.gd: the buses' levels and the players over the last step

static var _identifier := RegEx.create_from_string("[\\p{L}\\p{N}_]+")
var _server := TCPServer.new()
var _conns: Array[Dictionary] = []
var _queue: Array[Dictionary] = []
var _busy := false
var _held := true
## Whether the game paused itself (a pause menu's get_tree().paused = true). Holding pauses the tree too, so this
## keeps the game's own pause apart while gdh holds it, and _set_held gives it back when gdh lets go.
var _game_paused := false
var _last_request_ms := 0
var _notes: Array[String] = []
## The InputEvents due as a step ended (a --hold's release, a press sent at its end): they go to the game before its
## next frame, as a player's would, so is_action_just_released and is_action_just_pressed are true on that frame. While
## gdh holds the game they wait, since the frames it draws while held aren't the game's: _cmd_step sends them before its
## first frame, and _process as soon as the game runs.
var _carried: Array = []
var _shot_count := 0
var _game_frames := 0
var _vsync_noted := false
## Stands in for GDScript's load, len and range in expressions (expressions.gd).
var _gdscript_calls := Expressions.new()
var _size_noted := false
var _next_frame_us := 0
## What `set` changed: {key: [object, property, the value before]}, for `restore`.
var _changed := {}
## The game's events ({frame, name, data}): all of them (the latest MAX_EVENTS) for `events`, and the ones since the
## last reply, which go with it.
var _events := []
var _new_events := []
const MAX_EVENTS := 20000


func _ready() -> void:
	process_mode = PROCESS_MODE_ALWAYS
	process_priority = 1 << 30  # Run after every game node each frame.
	get_tree().paused = true
	_last_request_ms = Time.get_ticks_msec()
	# The game's own events (GdhEvents.emit, from gdh events install) come here; outside gdh nothing takes them.
	Engine.set_meta("gdh_event", _on_game_event)
	_start.call_deferred()


func _start() -> void:
	# Let the scene load, then render some held frames so shaders compile
	# before the first screenshot. No game time passes.
	while get_tree().current_scene == null:
		await get_tree().process_frame
	for i in warmup_frames:
		await get_tree().process_frame
	# Shots number on from the highest already there, so a session started again in the same out dir keeps them.
	_shot_count = _last_shot_number()
	var err := _server.listen(0, "127.0.0.1")
	var info := {
		"port": _server.get_local_port() if err == OK else 0,
		"error": "" if err == OK else error_string(err),
		"status": _status(),
		"errors": errors.drain(),
		"output": errors.drain_output().output,
		"user_dir": OS.get_user_data_dir(),
	}
	write_ready(info)
	if err != OK:
		get_tree().quit(4)


## The highest number among the shots in out_dir/shots, or 0.
func _last_shot_number() -> int:
	var dir := out_dir.path_join("shots")
	var last := 0
	if DirAccess.dir_exists_absolute(dir):
		for file in DirAccess.get_files_at(dir):
			var number := file.get_slice("-", 0)
			if number.is_valid_int():
				last = maxi(last, number.to_int())
	return last


## Writes the ready file in one step (temp file, then rename), so the CLI never
## reads it half-written.
func write_ready(info: Dictionary) -> void:
	var tmp := ready_file + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	f.store_string(JSON.stringify(info))
	f.close()
	DirAccess.rename_absolute(tmp, ready_file)


func _process(_delta: float) -> void:
	# The bridge runs last, so the pause state now is the state the game ran with.
	if not get_tree().paused:
		_game_frames += 1
	_frame_done.emit()
	if _held and not get_tree().paused:
		_game_paused = false  # It runs when gdh next lets it go.
		get_tree().paused = true
		_notes.append("The game unpaused itself while held. gdh paused it again.")
	_poll_network()
	if not _busy and not _queue.is_empty():
		_handle(_queue.pop_front())
	if not _held and not _carried.is_empty():
		input.send(_carried)  # (the game runs next frame: run, or a step that left it running)
		_carried = []
	if idle_timeout_s > 0 and not _busy and Time.get_ticks_msec() - _last_request_ms > idle_timeout_s * 1000.0:
		print("gdh bridge: no requests for %d s, quitting." % idle_timeout_s)
		get_tree().quit()
	_pace()


## Sleeps out the rest of the frame: HELD_FPS while held, the tick rate (real
## time) while running, and not at all while a command is under way (a step).
## A request that comes in wakes it at once, so a script's commands never wait.
func _pace() -> void:
	var fps := 0 if _busy or not _queue.is_empty() else (HELD_FPS if _held else ticks_per_second)
	if fps <= 0:
		_next_frame_us = 0
		return
	var period := 1000000 / fps
	var now := Time.get_ticks_usec()
	_next_frame_us = now if _next_frame_us == 0 else _next_frame_us + period
	if now - _next_frame_us > period:
		_next_frame_us = now  # A frame that ran long (or a pause): no sleep, and count again from here.
	while now < _next_frame_us and not _request_waiting():
		OS.delay_usec(mini(_next_frame_us - now, 1000))
		now = Time.get_ticks_usec()


func _request_waiting() -> bool:
	if _server.is_connection_available():
		return true
	for conn in _conns:
		var peer: StreamPeerTCP = conn.peer
		peer.poll()
		# (A client that has hung up is dropped by _poll_network; asking it for bytes is an engine error.)
		if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED and peer.get_available_bytes() > 0:
			return true
	return false


# --- Network --------------------------------------------------------------------

func _poll_network() -> void:
	if not _server.is_listening():
		return
	while _server.is_connection_available():
		var peer := _server.take_connection()
		peer.set_no_delay(true)
		_conns.append({"peer": peer, "buf": PackedByteArray()})
	for conn in _conns.duplicate():
		var peer: StreamPeerTCP = conn.peer
		peer.poll()
		if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			_conns.erase(conn)
			continue
		var available := peer.get_available_bytes()
		if available > 0:
			conn.buf.append_array(peer.get_data(available)[1])
		var newline: int = conn.buf.find(10)
		while newline >= 0:
			var line: String = conn.buf.slice(0, newline).get_string_from_utf8()
			conn.buf = conn.buf.slice(newline + 1)
			_queue.append({"conn": conn, "line": line})
			newline = conn.buf.find(10)


func _reply(conn: Dictionary, id: Variant, ok: bool, payload: Variant, abandoned := false) -> void:
	var reply := {
		"id": id,
		"ok": ok,
		"frame": _game_frames,
		"held": _held,
		"errors": errors.drain(),
	}
	if abandoned:
		reply.abandoned = true  # (an eval --file that gdh stopped waiting for: _eval_file)
	reply["result" if ok else "error"] = payload
	if not _notes.is_empty():
		reply.notes = _notes
		_notes = []
	if not _new_events.is_empty():
		reply.events = _new_events
		_new_events = []
	var printed := errors.drain_output()
	if not printed.output.is_empty():
		reply.output = printed.output
		if printed.output_cut > 0:
			reply.output_cut = printed.output_cut
	var peer: StreamPeerTCP = conn.peer
	if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED:
		peer.put_data((JSON.stringify(reply) + "\n").to_utf8_buffer())


func _handle(item: Dictionary) -> void:
	_busy = true
	_last_request_ms = Time.get_ticks_msec()
	var request: Variant = JSON.parse_string(item.line)
	if not request is Dictionary:
		_reply(item.conn, null, false, "Request is not a JSON object.")
		_busy = false
		return
	if request.get("token", "") != token:
		_reply(item.conn, request.get("id"), false, "Wrong token.")
		(item.conn.peer as StreamPeerTCP).disconnect_from_host()
		_busy = false
		return
	var args: Dictionary = request.get("args", {})
	var result: Variant
	match request.get("cmd", ""):
		"status":
			result = _status()
		"step":
			result = await _cmd_step(args)
		"shot":
			result = await _cmd_shot(args)
		"probes":
			result = await _cmd_probes()
		"tree":
			result = _cmd_tree(args)
		"find":
			result = _cmd_find(args)
		"snapshot":
			result = _cmd_snapshot(args)
		"annotate":
			result = _cmd_annotate(args)
		"pick":
			result = _cmd_pick(args)
		"events":
			result = _cmd_events(args)
		"set":
			result = _cmd_set(args)
		"restore":
			result = _cmd_restore()
		"camera":
			result = Camera.command(get_tree(), args)
		"frames":
			result = recorder.command(args)
		"monitors":
			result = Monitors.read(_game_frames)
		"audio":
			result = listener.command(args)
		"eval":
			result = await _eval_file(args) if args.has("source") else _cmd_eval(args)
		"run":
			_set_held(false)
			result = _status()
		"pause":
			_set_held(true)
			result = _status()
		"reload":
			result = Reload.command(get_tree(), args)
		"quit":
			_reply(item.conn, request.get("id"), true, {"quitting": true})
			get_tree().quit.call_deferred()
			return
		var other:
			result = {"error": "Unknown command: %s" % other}
	if result is Dictionary and result.has("error"):
		_reply(item.conn, request.get("id"), false, result.error, result.get("abandoned", false))
	else:
		_reply(item.conn, request.get("id"), true, result)
	_last_request_ms = Time.get_ticks_msec()
	_busy = false


# --- Commands -------------------------------------------------------------------

## Holds the game, or lets it go. Letting go gives back the game's own pause, so a game that paused itself (its pause
## menu open) stays paused: only its nodes that process while paused run, as for a player.
func _set_held(held: bool) -> void:
	if held == _held:
		return
	if held:
		_game_paused = get_tree().paused
	_held = held
	get_tree().paused = held or _game_paused


## args: frames, events [{at, ...event}], shot_every, views, cover_every (sample the panels over the screen's centre
## every K frames: covered.gd), until, trace and every (_watch_start), warmup (seconds of held frames drawn back to
## back first, so the GPU has clocked up), clear_record (start the frame record over just before the first frame),
## monitors (-1: none; 0: the Performance monitors before the first frame and after the last; K: every K frames too),
## track ([node path, ...]: where each is before the first frame and after every frame, track.gd), clip ({node, mask}:
## the node's points inside solid geometry after every frame, clip.gd), sound_starts (true: the frames each audio
## player started a sound, _sound_starts).
## Events with "at": k are injected before frame k+1 of the step (0 = before
## the first frame). They're injected right after unpausing, where real input
## arrives, so _input, is_action_just_pressed and is_action_pressed all see them.
## Those at the step's end ("at": frames) are carried to the game's next frame
## (_carried). A step of 0 frames runs none: its events are carried too.
func _cmd_step(args: Dictionary) -> Dictionary:
	if not _carried.is_empty() and args.get("events", []).any(func(spec: Variant) -> bool:
			return spec is Dictionary and spec.has("on")):
		await _settle_carried()
	var aimed: Variant = input.aim(args.get("events", []))
	if aimed is String:
		return {"error": aimed}
	var clicked: Variant = input.check_clicks(args.get("events", []), _notes)
	if clicked is String:
		return {"error": clicked}
	var frames := maxi(int(args.get("frames", 1)), 0)
	var shot_every := int(args.get("shot_every", 0))
	var cover_every := int(args.get("cover_every", 0))
	var cover_samples := []
	var timeline := {}
	input.sync_pointer()
	for spec in args.get("events", []):
		var event := input.make(spec)
		if event == null:
			return {"error": "Bad input event: %s" % JSON.stringify(spec)}
		timeline.get_or_add(clampi(int(spec.get("at", 0)), 0, frames), []).append(event)
	var watch := _watch_start(args)
	if watch.has("error"):
		return {"error": watch.error}
	var track: Track = null
	if args.get("track") is Array and not args.track.is_empty():
		track = Track.new(get_tree(), args.track)
		if not track.error.is_empty():
			return {"error": track.error}
		track.sample(_game_frames)
	var sounds := {}  # audio player: the instance id of its playback before the step, for sound_starts
	if args.get("sound_starts", false):
		_sound_starts(sounds, -1, [])
	var clip: Clip = null
	if args.get("clip") is Dictionary:
		clip = Clip.new(get_tree(), str(args.clip.get("node", "")), int(args.clip.get("mask", 0xFFFFFFFF)))
		if not clip.error.is_empty():
			return {"error": clip.error}

	# gdh live bench: no gap for the GPU to idle and clock down between the warm-up, the record's start and the step.
	var warm_until := Time.get_ticks_msec() + int(float(args.get("warmup", 0.0)) * 1000.0)
	while Time.get_ticks_msec() < warm_until:
		await _frame_done
	if args.get("clear_record", false):
		recorder.command({"clear": true})
	var monitors_every := int(args.get("monitors", -1))
	var monitor_samples := [Monitors.read(_game_frames)] if monitors_every >= 0 else []
	_note_vsync()
	_note_window_size()
	var was_held := _held
	var start_frame := _game_frames
	var ran := 0  # The step's frames, the game paused or not; _game_frames counts the ones it ran in.
	_set_held(false)
	var shots := []
	var shot_frames := []
	var started_sounds := []
	for i in frames + 1:
		var due: Array = timeline.get(i, [])
		if i == 0:
			due = _carried + due
			_carried = []
		if i == frames:
			_carried = due  # The step's last events (a --hold's release) reach the game before its next frame.
			break
		input.send(due)
		await _frame_done
		ran += 1
		if track != null:
			track.sample(_game_frames)
		if clip != null:
			clip.sample(_game_frames)
		if args.get("sound_starts", false):
			_sound_starts(sounds, _game_frames, started_sounds)
		if shot_every > 0 and (i + 1) % shot_every == 0:
			await RenderingServer.frame_post_draw
			shots.append(_save_image("step-f%d" % (i + 1)))
			shot_frames.append(_game_frames)
		if cover_every > 0 and (i + 1) % cover_every == 0:
			cover_samples.append(Covered.sample(get_tree()))
		if not watch.is_empty() and _watch_check(watch, i + 1):
			# --until holds: the step ends here. The events due before the next frame, and those at the step's end
			# (a --hold's release), are carried to the game's next frame, so nothing is left down that the step would
			# have let go; later ones are dropped.
			_carried = timeline.get(i + 1, [])
			if i + 1 < frames:
				_carried = _carried + timeline.get(frames, [])
			break

		if monitors_every >= 0 and ((monitors_every > 0 and (i + 1) % monitors_every == 0) or i + 1 == frames):
			monitor_samples.append(Monitors.read(_game_frames))
	_set_held(was_held)
	Common.wait_saves()  # every frame written before the reply names it
	var result := {"frames": _game_frames - start_frame, "shots": shots, "status": _status()}
	if ran != result.frames:
		result.ran = ran  # The game was paused for some of the step's frames.
	if not shots.is_empty():
		result.shot_frames = shot_frames
	if track != null:
		result.track = track.result()
	if clip != null:
		result.clip = clip.result()
	if args.get("sound_starts", false):
		result.sound_starts = started_sounds
	if cover_every > 0:
		result.cover_samples = cover_samples
	if not watch.is_empty():
		result.merge(_watch_result(watch))
	if not aimed.is_empty():
		result.aimed = aimed
	if not clicked.is_empty():
		result.clicked = clicked

	if monitors_every >= 0:
		result.monitors = monitor_samples
	return result


## A click by text or node is aimed at what the game shows, so the input the last step let go as it ended (a click's
## release, which presses a Button) goes to the game at once, before it's aimed, and one held frame passes for what it
## put off to the frame's end (a deferred call, a scene change, a container's layout). It runs no game frame: every
## instance of a session stays on the same frame, and a step that then fails has run nothing. The game reads the input
## in the frame that is over, so is_action_just_pressed and is_action_just_released don't see it.
func _settle_carried() -> void:
	var was_held := _held
	_set_held(false)
	input.send(_carried)
	_carried = []
	Input.flush_buffered_events()
	_set_held(true)
	# Held: deferred calls run, the game's nodes don't. One that unpauses the game (a Resume button's) runs at the end
	# of this frame, before it's drawn: it's the game's own pause that's let go, and gdh still holds it.
	await RenderingServer.frame_pre_draw
	_keep_held()
	await _frame_done  # (a scene change, and what the new scene puts off to its first frame's end)
	await RenderingServer.frame_pre_draw
	_keep_held()
	_set_held(was_held)
	_notes.append("The input the last step left for the game's next frame went to it at once, so this step's click is "
			+ "aimed at what it did; is_action_just_pressed and is_action_just_released don't see it.")


func _keep_held() -> void:
	if not get_tree().paused:
		_game_paused = false
		get_tree().paused = true


## gdh starts the game with V-Sync off, so steps run as fast as the GPU goes. On the GPU
## display a game that turns it on itself waits for each frame's turn at the refresh rate.
func _note_vsync() -> void:
	if _vsync_noted or display != "gpu" or DisplayServer.window_get_vsync_mode() == DisplayServer.VSYNC_DISABLED:
		return
	_vsync_noted = true
	_notes.append("The game turned V-Sync on, so each frame waits for the display's refresh: steps run at about 60 "
			+ "frames a second, not as fast as the GPU can draw them.")


## The window was the size asked for when the game started (gdh checks); a game that resizes it later is noted once.
func _note_window_size() -> void:
	var size := DisplayServer.window_get_size()
	if _size_noted or resolution == Vector2i.ZERO or size == resolution:
		return
	_size_noted = true
	_notes.append("The game's window is now %dx%d, not the %dx%d asked for: the game resized it. Shots are at the "
			% [size.x, size.y, resolution.x, resolution.y] + "window's new size.")


func _cmd_shot(args: Dictionary) -> Dictionary:
	var views: Array = args.get("views", ["normal"])
	for view in views:
		if not Common.VIEWS.has(view):
			return {"error": "Unknown view %s. Views: %s" % [view, ", ".join(Common.VIEWS.keys())]}
	var label: String = args.get("label", "shot").validate_filename()
	var framing := Screen.framing(get_tree(), args)
	if framing.has("error"):
		return framing
	var paths: Variant = _shot_paths(args.get("out", ""), views)
	if paths is String:
		return {"error": paths}
	_shot_count += 1
	var hidden := Screen.hide_ui(get_tree()) if args.get("no_ui", false) else []
	var saved: Dictionary = await Common.save_views(get_tree(), views, out_dir.path_join("shots"),
			"%04d-%s-" % [_shot_count, label], framing.edit, paths)
	Screen.show_layers(get_tree(), hidden)
	var result := {"shots": saved, "image_size": Common.image_size(get_tree())}
	if framing.edit.is_valid():
		result.merge(framing.report)
	return result


## --out: the file a shot goes to, with the view's name added when there are several (shot.png: shot-normal.png,
## shot-wireframe.png). A relative path is under the session's output directory. Returns {view: path}, or an error.
func _shot_paths(out: String, views: Array) -> Variant:
	if out.is_empty():
		return {}
	if out.is_relative_path():
		out = out_dir.path_join(out)
	if DirAccess.dir_exists_absolute(out):
		return "--out takes a file, and %s is a directory." % out
	if out.get_extension().is_empty():
		out += ".png"
	elif out.get_extension().to_lower() != "png":
		return "--out writes a PNG, so give it a .png file, not %s." % out.get_file()
	DirAccess.make_dir_recursive_absolute(out.get_base_dir())
	var paths := {}
	for view in views:
		paths[view] = out if views.size() == 1 else "%s-%s.png" % [out.get_basename(), view]
	return paths


func _cmd_probes() -> Dictionary:
	var probes: Dictionary = await Probes.new().run(get_tree())
	var views := ["normal"]
	for f in probes.findings:
		if f.view not in views:
			views.append(f.view)
	_shot_count += 1
	var saved: Dictionary = await Common.save_views(get_tree(), views, out_dir.path_join("shots"),
			"%04d-probes-" % _shot_count)
	return {"findings": probes.findings, "stats": probes.stats, "shots": saved, "image_size": Common.image_size(get_tree())}


func _cmd_tree(args: Dictionary) -> Dictionary:
	var scene := get_tree().current_scene
	if scene == null:
		return {"error": "No current scene."}
	var path: String = args.get("path", "")
	var start: Node = scene if path.is_empty() else scene.get_node_or_null(path)
	if start == null:
		return {"error": "No node at %s." % path}
	var budget := [int(args.get("max_nodes", TREE_MAX_NODES))]
	var described := _describe(start, scene, int(args.get("depth", 4)), budget, args.get("visible_only", false))
	return {"tree": described, "cut_nodes": -budget[0] if budget[0] < 0 else 0}


## args: text (shown, any case), name (a pattern with * and ?), class (or one it extends); each given must match.
## Nodes that show only, each with its box on screen; up to 10 that match but don't show, with why.
func _cmd_find(args: Dictionary) -> Dictionary:
	var filters := {}
	for key in ["text", "name", "class"]:
		if args.has(key) and not str(args[key]).is_empty():
			filters[key] = str(args[key])
	if filters.is_empty():
		return {"error": "find takes a text, a name or a class."}
	return Screen.find(get_tree(), filters)


## args: path (a node to start from; default the current scene and the autoloads). The UI on screen as an outline
## (Screen.snapshot).
func _cmd_snapshot(args: Dictionary) -> Dictionary:
	var from: Node = null
	if not str(args.get("path", "")).is_empty():
		from = Screen.node_at(get_tree(), str(args.path))
		if from == null:
			return {"error": "No node at %s." % args.path}
	return {"nodes": Screen.snapshot(get_tree(), from)}


## args: layers (annotate.gd's LAYERS; default names), filter ({path, group, class}), no_ui (leave out the UI drawn
## on CanvasLayers 1 and up, as a shot --no-ui does). What's on screen as geometry, for a shot's --annotate.
func _cmd_annotate(args: Dictionary) -> Dictionary:
	var layers: Array = args.get("layers", ["names"])
	for layer in layers:
		if not Annotate.LAYERS.has(layer):
			return {"error": "Unknown layer %s. Layers: %s, or all" % [layer, ", ".join(Annotate.LAYERS)]}
	var filters: Dictionary = args.get("filter", {})
	var hidden := Screen.hide_ui(get_tree()) if args.get("no_ui", false) else []
	var found := Annotate.collect(get_tree(), layers, filters)
	Screen.show_layers(get_tree(), hidden)
	found.image_size = Common.image_size(get_tree())
	return found


## The audio players that started a sound since the last look: each play() makes a new playback, so a playback
## that isn't the one seen before is a start, even while the last is still playing (gdh's dummy driver mixes in real
## time, so under a step a short sound can still be playing when it's played again). frame -1 only notes them.
func _sound_starts(seen: Dictionary, frame: int, out: Array) -> void:
	for player in get_tree().root.find_children("*", "", true, false):
		if not (player is AudioStreamPlayer or player is AudioStreamPlayer2D or player is AudioStreamPlayer3D):
			continue
		if not player.has_stream_playback():
			continue
		var id: int = player.get_stream_playback().get_instance_id()
		var key: int = player.get_instance_id()
		if seen.get(key, 0) != id:
			seen[key] = id
			if frame >= 0:
				out.append([frame, str(player.get_path())])


func _on_game_event(event: Variant, data: Variant = null) -> void:
	# The frame it happened in: while the game runs, the one under way (the count goes up at its end); held, the last.
	var frame := _game_frames if get_tree().paused else _game_frames + 1
	var entry := {"frame": frame, "name": str(event), "data": _to_json(data)}
	_events.append(entry)
	if _events.size() > MAX_EVENTS:
		_events.pop_front()
	_new_events.append(entry)


## args: name (only events of that name), clear (forget them after). The game's events: {"events", "dropped"}.
func _cmd_events(args: Dictionary) -> Dictionary:
	var wanted := str(args.get("name", ""))
	var found := _events if wanted.is_empty() else _events.filter(func(e: Dictionary) -> bool: return e.name == wanted)
	var result := {"events": found.duplicate(), "kept": MAX_EVENTS}
	if args.get("clear", false):
		_events.clear()
	return result


## args: object (an expression, as eval takes; "" for the current scene), property (a name, or a path with ":" as
## set_indexed takes it), value (an expression). Sets it, keeping the value it had the first time it's set, for
## restore. Returns {"was", "now"}.
func _cmd_set(args: Dictionary) -> Dictionary:
	var target: Variant = get_tree().current_scene
	var object_text := str(args.get("object", ""))
	if not object_text.is_empty():
		var found := _evaluate(object_text)
		if found.has("error"):
			return {"error": "%s: %s" % [object_text, found.error]}
		target = found.value
	if not target is Object or target == null:
		return {"error": "%s isn't an object, so it has no property to set." % (object_text if object_text else "scene")}
	var property := NodePath(str(args.get("property", "")))
	var base := str(property.get_name(0)) if property.get_name_count() > 0 else str(property)
	if not base in target:
		return {"error": "%s has no property %s." % [object_text if object_text else "The scene", base]}
	var value := _evaluate(str(args.get("value", "")))
	if value.has("error"):
		return {"error": "%s: %s" % [args.get("value", ""), value.error]}
	var before: Variant = (target as Object).get_indexed(property)
	var key := "%s|%s" % [object_text, property]
	if not _changed.has(key):
		_changed[key] = [target, property, before]
	(target as Object).set_indexed(property, value.value)
	var now: Variant = (target as Object).get_indexed(property)
	return {"was": _to_json(before), "now": _to_json(now)}


## Puts back every value `set` changed, as it was before the first set. Returns {"restored": n}.
func _cmd_restore() -> Dictionary:
	var count := 0
	for key in _changed:
		var entry: Array = _changed[key]
		if is_instance_valid(entry[0]):
			(entry[0] as Object).set_indexed(entry[1], entry[2])
			count += 1
	_changed.clear()
	return {"restored": count}


## An expression evaluated as eval does: {"value"} or {"error"}.
func _evaluate(text: String) -> Dictionary:
	var expression := Expression.new()
	var scene := get_tree().current_scene
	var inputs := _eval_inputs(text)
	if expression.parse(Expressions.rewrite(text, scene), inputs[0]) != OK:
		return {"error": expression.get_error_text()}
	var value: Variant = expression.execute(inputs[1], scene, false)
	if expression.has_execute_failed():
		return {"error": Expressions.explain(expression.get_error_text(), text, scene)}
	return {"value": value}


## args: points ([[x, y], ...] in screenshot pixels). What's drawn at each, topmost first (pick.gd).
func _cmd_pick(args: Dictionary) -> Dictionary:
	var points: Variant = args.get("points")
	if not points is Array or (points as Array).is_empty():
		return {"error": "pick takes points: [[x, y], ...]."}
	for p in points:
		if not (p is Array and p.size() == 2):
			return {"error": "A point is [x, y], not %s." % JSON.stringify(p)}
	return {"points": Pick.at(get_tree(), points), "image_size": Common.image_size(get_tree())}


## Evaluates a Godot Expression with the current scene as base. Inputs: tree,
## scene, root, each autoload by name, the engine's singletons (OS, Engine,
## Input, Time, RenderingServer...) and the GDScript global classes it names, as in GDScript. A bare load, preload,
## len or range call reaches GDScript's (expressions.gd).
func _cmd_eval(args: Dictionary) -> Dictionary:
	var expression := Expression.new()
	var scene := get_tree().current_scene
	var text := str(args.get("expr", ""))
	var inputs := _eval_inputs(text)
	var err := expression.parse(Expressions.rewrite(text, scene), inputs[0])
	if err != OK:
		return {"error": expression.get_error_text()}
	var value: Variant = expression.execute(inputs[1], scene, false)
	if expression.has_execute_failed():
		return {"error": "Evaluation failed: %s" % Expressions.explain(expression.get_error_text(), text, scene)}
	return {"value": _to_json(value)}


## args: source (a GDScript's text) and path (the file it came from, which may be outside the project). Compiles it as
## one of the game's scripts, so it names the game's classes, autoloads and engine singletons, makes one (it extends
## RefCounted) and calls its run(scene) with the current scene, awaiting it when it's a coroutine: frames go on while
## it waits, held or running as gdh left the game. {"value": what run returned} as JSON, or {"error"} when it doesn't
## compile or raises an error as it runs; the reply's errors say which, with the file's lines.
func _eval_file(args: Dictionary) -> Dictionary:
	var path := str(args.get("path", "script"))
	var earlier := errors.drain()  # Raised before the script: kept apart, so they aren't blamed on it.
	var script := GDScript.new()
	script.source_code = str(args.source)
	var err := script.reload()
	if err != OK:
		errors.restore(earlier + _named(errors.drain(), script, path))
		return {"error": "%s didn't compile (%s): see the errors above." % [path, error_string(err)]}
	# Only an error raised while the file's code is running, anywhere down from it, is its: the game's own nodes go on
	# raising theirs as it waits. Godot names a script made from text by its id, so this run's are its own.
	var id := "gdscript://%d.gd" % script.get_instance_id()
	errors.watch(id)  # (from its making on: _init and its variables' initial values are the file's code too)
	var made: Variant = script.new() if script.can_instantiate() else null
	if not (made is RefCounted and (made as Object).has_method("run")):
		if made is Object and not made is RefCounted:
			(made as Object).free()
		errors.watch("")
		errors.restore(earlier + _named(errors.drain(), script, path))
		return {"error": "%s needs func run(scene), in a script that extends RefCounted." % path}
	# run goes on beside this, which waits for it up to args.timeout seconds: one that never returns (an await on a
	# signal that never comes) gives the session back then. One that never ends without awaiting can't be stopped.
	var box := {}
	_run_file(made, box)
	var seconds := float(args.get("timeout", 1800))
	var deadline := Time.get_ticks_msec() + int(seconds * 1000.0)
	while not box.has("value") and Time.get_ticks_msec() < deadline:
		await _frame_done
	var own := errors.watch("")
	errors.restore(earlier + _named(errors.drain(), script, path))
	# A run still waiting is abandoned, whatever else it did: it may go on changing the game, so the input log marks it
	# and a replay refuses the session (restart.py).
	var waiting := not box.has("value")
	if own > 0:
		return {"error": "%s raised errors as it ran: see the errors above." % path, "abandoned": waiting}
	if waiting:
		return {"error": "%s didn't return within %s s: its run is still waiting, and gdh has stopped waiting for it."
				% [path, seconds], "abandoned": true}
	return {"value": _to_json(box.value)}


## Calls a script's run with the current scene and keeps what it returns in box.value, once it has (_eval_file).
func _run_file(made: RefCounted, box: Dictionary) -> void:
	box.value = await made.call(&"run", get_tree().current_scene)


## Error entries with the file a script came from where Godot names the script by its id ("gdscript://ID.gd"), as it
## does a script made from text, so its errors and backtraces point at the file's lines.
static func _named(entries: Array[Dictionary], script: GDScript, path: String) -> Array[Dictionary]:
	var id := "gdscript://%d.gd" % script.get_instance_id()
	for entry in entries:
		entry.where = str(entry.where).replace(id, path)
		if entry.has("backtrace"):
			entry.backtrace = (entry.backtrace as Array).map(func(frame: Variant) -> String:
				return str(frame).replace(id, path))
	return entries


## The input names and their values for expressions in text: [names, values]. "scene" is the second.
func _eval_inputs(text: String) -> Array:
	var names := PackedStringArray(["tree", "scene", "root", Expressions.INPUT])
	var values := [get_tree(), get_tree().current_scene, get_tree().root, _gdscript_calls]
	for setting in ProjectSettings.get_property_list():
		var autoload: String = setting.name.trim_prefix("autoload/")
		if setting.name.begins_with("autoload/") and get_tree().root.has_node(autoload):
			names.append(autoload)
			values.append(get_tree().root.get_node(autoload))
	for singleton in Engine.get_singleton_list():
		if not names.has(singleton):
			names.append(singleton)
			values.append(Engine.get_singleton(singleton))
	# Only the classes text names are loaded: loading one runs its static initialisers, and loading them all would
	# put every broken script's errors in each reply. GDScript only: a loaded GDScript answers for its constants,
	# static functions and static vars, as the class's name does in GDScript.
	var words := {}
	for found in _identifier.search_all(text):
		words[found.get_string()] = true
	for info in ProjectSettings.get_global_class_list():
		var name := str(info["class"])
		if info.language == &"GDScript" and words.has(name) and not names.has(name):
			names.append(name)
			values.append(load(info.path))
	return [names, values]


## A step's --until and --trace: Godot Expressions, evaluated as eval does after every `every` frames of the step.
## args.until: the step ends after the first check where it's truthy (args.frames is then the most it runs).
## args.trace: [expression, ...], each one's value at every check. Returns {} when there are neither, or {"error"}.
func _watch_start(args: Dictionary) -> Dictionary:
	var until: String = "" if args.get("until") == null else str(args.until)
	var traces: Array = []
	if args.get("trace") is String:
		traces = [args.trace]
	elif args.get("trace") is Array:
		traces = args.trace
	if until.is_empty() and traces.is_empty():
		return {}
	var inputs := _eval_inputs("\n".join(PackedStringArray([until] + traces.map(str))))
	var watch := {"every": maxi(int(args.get("every", 1)), 1), "names": inputs[0], "values": inputs[1],
			"traces": [], "texts": traces, "rows": [], "failed": {}}
	var scene := get_tree().current_scene
	for text in traces:
		var expression := Expression.new()
		if expression.parse(Expressions.rewrite(str(text), scene), inputs[0]) != OK:
			return {"error": "trace %s: %s" % [text, expression.get_error_text()]}
		watch.traces.append(expression)
	if not until.is_empty():
		var expression := Expression.new()
		if expression.parse(Expressions.rewrite(until, scene), inputs[0]) != OK:
			return {"error": "until %s: %s" % [until, expression.get_error_text()]}
		watch.until = expression
		watch.state = {"expr": until, "met": false, "value": null, "frame": _game_frames, "checks": 0}
	return watch


## Checks after the step's nth frame, when n is a multiple of every. Returns whether until holds.
func _watch_check(watch: Dictionary, n: int) -> bool:
	if n % watch.every != 0:
		return false
	var scene := get_tree().current_scene
	watch.values[1] = scene
	if not watch.traces.is_empty():
		var row := [_game_frames]
		for i in watch.traces.size():
			row.append(_watch_value(watch, watch.traces[i], watch.texts[i], scene))
		watch.rows.append(row)
	if not watch.has("until"):
		return false
	var state: Dictionary = watch.state
	state.checks += 1
	state.frame = _game_frames
	state.erase("error")
	var expression: Expression = watch.until
	var value: Variant = expression.execute(watch.values, scene, false)
	if expression.has_execute_failed():
		# A node that isn't there yet, a scene changing: not yet, and the reply says why if it never holds.
		state.value = null
		state.error = Expressions.explain(expression.get_error_text(), state.expr, scene)
		return false
	state.value = _to_json(value)
	state.met = true if value else false
	return state.met


## A traced expression's value, or null when it fails (and the result's "failed" says why).
func _watch_value(watch: Dictionary, expression: Expression, text: String, scene: Node) -> Variant:
	var value: Variant = expression.execute(watch.values, scene, false)
	if expression.has_execute_failed():
		watch.failed[text] = Expressions.explain(expression.get_error_text(), text, scene)
		return null
	return _to_json(value)


func _watch_result(watch: Dictionary) -> Dictionary:
	var out := {}
	if watch.has("until"):
		out.until = watch.state
	if not watch.traces.is_empty():
		out.trace = {"exprs": watch.texts, "every": watch.every, "rows": watch.rows}
		if not watch.failed.is_empty():
			out.trace.failed = watch.failed
	return out


# --- Helpers --------------------------------------------------------------------

func _status() -> Dictionary:
	var scene := get_tree().current_scene
	var status := {
		"scene": scene.scene_file_path if scene else "",
		"held": _held,
		"frame": _game_frames,
		"ticks_per_second": ticks_per_second,
		"image_size": Common.image_size(get_tree()),
		"window_size": [DisplayServer.window_get_size().x, DisplayServer.window_get_size().y],
		"runs_while_held": _unpausable_nodes(),
	}
	if (_game_paused if _held else get_tree().paused):
		status.game_paused = true  # The game paused itself: held or not, it stays paused until it unpauses.
	return status


## Nodes whose own process mode keeps them running while the game is held.
func _unpausable_nodes() -> Array:
	var out := []
	var scene := get_tree().current_scene
	for node in _walk(get_tree().root):
		if node == self or out.size() >= 20:
			continue
		if node.process_mode in [PROCESS_MODE_ALWAYS, PROCESS_MODE_WHEN_PAUSED]:
			var path := str(scene.get_path_to(node)) if scene and scene.is_ancestor_of(node) else str(node.get_path())
			out.append({"node": path, "mode": "always" if node.process_mode == PROCESS_MODE_ALWAYS else "when_paused"})
	return out


func _walk(node: Node) -> Array[Node]:
	var out: Array[Node] = [node]
	for child in node.get_children():
		out.append_array(_walk(child))
	return out


func _describe(node: Node, scene: Node, depth: int, budget: Array, visible_only := false) -> Dictionary:
	budget[0] -= 1
	var d := {"name": str(node.name), "class": node.get_class()}
	var script: Script = node.get_script()
	if script and not script.resource_path.is_empty():
		d.script = script.resource_path.get_file()
	if (node is CanvasItem or node is Node3D) and not node.visible:
		d.hidden = true
	if node is Node2D or node is Node3D:
		d.pos = _to_json(node.global_position)
	var screen: Variant = _screen_pos(node)
	if screen != null:
		d.screen = screen
	for property in ["text", "value", "velocity", "linear_velocity", "current_animation", "animation"]:
		if property in node:
			var v: Variant = node.get(property)
			if v is String and (v as String).is_empty():
				continue
			d[property] = str(v).left(60) if v is String or v is StringName else _to_json(v)
	if node.process_mode != PROCESS_MODE_INHERIT:
		d.process_mode = ["inherit", "pausable", "when_paused", "always", "disabled"][node.process_mode]
	var children := node.get_children()
	if visible_only:
		children = children.filter(func(child: Node) -> bool: return Screen.shows(child))
	if children.is_empty():
		return d
	if depth <= 0 or budget[0] <= 0:
		d.more_children = children.size()
		budget[0] -= children.size()
		return d
	d.children = []
	for child in children:
		if budget[0] <= 0:
			d.more_children = children.size() - d.children.size()
			budget[0] -= d.more_children
			break
		d.children.append(_describe(child, scene, depth - 1, budget, visible_only))
	return d


func _save_image(label: String) -> String:
	_shot_count += 1
	var dir := out_dir.path_join("shots")
	DirAccess.make_dir_recursive_absolute(dir)
	var path := dir.path_join("%04d-%s.png" % [_shot_count, label])
	Common.save_frame(get_tree(), path)  # written by the time the step replies (Common.wait_saves)
	return path


## Where a node appears in screenshot pixels: [x, y, w, h] for a Control,
## [x, y] for other 2D nodes and for 3D nodes in front of the camera.
func _screen_pos(node: Node) -> Variant:
	var tree := get_tree()
	if node is Control:
		var r := Common.to_shot(tree, (node as Control).get_global_transform_with_canvas() * Rect2(Vector2.ZERO, node.size))
		return [snappedf(r.position.x, 0.1), snappedf(r.position.y, 0.1), snappedf(r.size.x, 0.1), snappedf(r.size.y, 0.1)]
	if node is Node2D:
		var p := (node as Node2D).get_global_transform_with_canvas().origin * Common.shot_scale(tree)
		return [snappedf(p.x, 0.1), snappedf(p.y, 0.1)]
	if node is Node3D:
		var camera := get_viewport().get_camera_3d()
		var world_pos := (node as Node3D).global_position
		if camera and not camera.is_position_behind(world_pos):
			var p := camera.unproject_position(world_pos) * Common.shot_scale(tree)
			return [snappedf(p.x, 0.1), snappedf(p.y, 0.1)]
	return null


## Converts a Variant into something JSON can hold.
func _to_json(v: Variant) -> Variant:
	match typeof(v):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_FLOAT, TYPE_STRING:
			return v
		TYPE_STRING_NAME, TYPE_NODE_PATH:
			return str(v)
		TYPE_VECTOR2, TYPE_VECTOR2I:
			return [snappedf(v.x, 0.001), snappedf(v.y, 0.001)]
		TYPE_VECTOR3, TYPE_VECTOR3I:
			return [snappedf(v.x, 0.001), snappedf(v.y, 0.001), snappedf(v.z, 0.001)]
		TYPE_ARRAY, TYPE_PACKED_STRING_ARRAY, TYPE_PACKED_INT32_ARRAY, TYPE_PACKED_FLOAT32_ARRAY:
			var items := Array(v)
			var kept := items.slice(0, JSON_MAX_ITEMS).map(_to_json)
			if items.size() > JSON_MAX_ITEMS:
				kept.append("... %d more (%d in all)" % [items.size() - JSON_MAX_ITEMS, items.size()])
			return kept
		TYPE_DICTIONARY:
			var out := {}
			for key in v:
				out[str(key)] = _to_json(v[key])
			return out
		TYPE_OBJECT:
			if v == null:
				return null
			if v is Node:
				return {"node": str(v.get_path()), "class": v.get_class()}
			if v is Resource and not v.resource_path.is_empty():
				return {"resource": v.resource_path, "class": v.get_class()}
			return {"object": v.get_class()}
	return var_to_str(v)
