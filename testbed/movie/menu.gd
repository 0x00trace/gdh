extends VBoxContainer
## The scene input.tscn's Play changes to, for gdh's input tests: a Back and a Go button laid out by the container, so
## Go is where it shows only once the container has sorted its children.

var went := false


func _ready() -> void:
	for text in ["Back", "Go"]:
		var button := Button.new()
		button.text = text
		button.custom_minimum_size = Vector2(200, 80)
		add_child(button)
		if text == "Go":
			button.pressed.connect(func() -> void: went = true)
