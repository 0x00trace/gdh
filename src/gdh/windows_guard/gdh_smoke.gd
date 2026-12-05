extends Node
## An autoload that gdh export --smoke adds to a Windows build, through the override.cfg beside gdh's copy of the build
## (windows_smoke.py). It stops a game that gdh's window guard doesn't keep off the desktop (exit code 71), and saves
## the game's screen to smoke.png in GDH_SMOKE_DIR once gdh makes the file "shoot" there. A headless build (a dedicated
## server's) has no window to guard and no screen to save.

var _dir := OS.get_environment("GDH_SMOKE_DIR")
var _saved := false


func _enter_tree() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	if DisplayServer.get_name() == "headless":
		print("gdh_smoke: a headless build: no window to guard, and no screen to save")
		_saved = true
		return
	print("gdh_smoke: watching for gdh's request for the screen")
	if OS.get_environment("GDH_WINDOWS_GUARD") != "1":
		printerr("gdh_smoke: gdh's window guard isn't loaded, so the game could reach the desktop: stopping it")
		get_tree().quit(71)


func _process(_delta: float) -> void:
	if _saved or _dir.is_empty() or not FileAccess.file_exists(_dir.path_join("shoot")):
		return
	_saved = true
	var image := get_tree().root.get_texture().get_image()
	var error := image.save_png(_dir.path_join("smoke-part.png"))
	if error == OK:
		error = DirAccess.rename_absolute(_dir.path_join("smoke-part.png"), _dir.path_join("smoke.png"))
	print("gdh_smoke: screen %dx%d: %s" % [image.get_width(), image.get_height(), error_string(error)])
