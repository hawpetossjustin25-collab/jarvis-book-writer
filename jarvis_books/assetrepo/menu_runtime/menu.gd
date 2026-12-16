# A Zubzero Games menu, installed by Jarvis's Menu & Interface Studio. It builds real Godot controls from the
# menu.json next to its scene: a background, a themed panel, buttons in containers and settings controls in tabs,
# all with anchors and containers so it fits any screen size. It opens with a button focused, so the Xbox
# controller works it alone (D-pad or left stick, A picks, B goes back).
extends Control

signal action_requested(action: String, target: String)

const THEME_PATH := "res://ui/zubzero_menus/theme.json"

@export_file("*.json") var spec_path := ""

var spec := {}
var setting_controls := {}
var buttons: Array[Button] = []
var first_focus: Control


func _ready() -> void:
	set_anchors_preset(Control.PRESET_FULL_RECT)
	process_mode = Node.PROCESS_MODE_ALWAYS
	var path := spec_path if spec_path != "" else scene_file_path.get_base_dir().path_join("menu.json")
	var data = JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null
	if typeof(data) != TYPE_DICTIONARY:
		push_error("Menu: %s isn't a menu file" % path)
		return
	spec = data
	spec["theme"] = game_theme(spec.get("theme_overrides", {}))
	theme = make_theme(spec["theme"])
	_build()
	focus_first()


func focus_first() -> void:
	if first_focus != null and is_inside_tree() and is_visible_in_tree():
		first_focus.grab_focus()


func settings_service() -> Node:
	return get_node_or_null("/root/GameSettings")


## The game's theme (theme.json, shared by all its menus) with this menu's own overrides on top.
static func game_theme(overrides: Dictionary) -> Dictionary:
	var t := {}
	if FileAccess.file_exists(THEME_PATH):
		var data = JSON.parse_string(FileAccess.get_file_as_string(THEME_PATH))
		if typeof(data) == TYPE_DICTIONARY:
			t = data
	for key in overrides:
		if key == "colors" and typeof(overrides[key]) == TYPE_DICTIONARY:
			var colours: Dictionary = t.get("colors", {}).duplicate()
			colours.merge(overrides[key], true)
			t["colors"] = colours
		else:
			t[key] = overrides[key]
	return t


static func color(t: Dictionary, key: String, fallback: String) -> Color:
	var text := str(t.get("colors", {}).get(key, fallback))
	return Color.html(text) if Color.html_is_valid(text) else Color.html(fallback)


static func make_theme(t: Dictionary) -> Theme:
	var th := Theme.new()
	var size := int(t.get("font_size", 24))
	var radius := int(t.get("corner_radius", 10))
	var text := color(t, "text", "#e8f4ff")
	var accent := color(t, "accent", "#3ec5ff")
	var panel_colour := color(t, "panel", "#0b1a2a")
	panel_colour.a = clampf(float(t.get("panel_opacity", 0.8)), 0.0, 1.0)
	th.default_font_size = size
	var panel := StyleBoxFlat.new()
	panel.bg_color = panel_colour
	panel.border_color = accent
	panel.set_border_width_all(2)
	panel.set_corner_radius_all(radius)
	panel.set_content_margin_all(size)
	th.set_stylebox("panel", "PanelContainer", panel)
	var normal := StyleBoxFlat.new()
	normal.bg_color = panel_colour.lightened(0.08)
	normal.set_corner_radius_all(radius)
	normal.set_content_margin_all(size * 0.5)
	var hover := normal.duplicate()
	hover.bg_color = accent.darkened(0.45)
	var pressed := normal.duplicate()
	pressed.bg_color = accent.darkened(0.2)
	var focus := StyleBoxFlat.new()
	focus.draw_center = false
	focus.border_color = accent
	focus.set_border_width_all(3)
	focus.set_corner_radius_all(radius)
	for kind in ["Button", "OptionButton", "CheckButton", "ColorPickerButton"]:
		th.set_stylebox("normal", kind, normal)
		th.set_stylebox("hover", kind, hover)
		th.set_stylebox("pressed", kind, pressed)
		th.set_stylebox("focus", kind, focus)
		th.set_color("font_color", kind, text)
		th.set_color("font_hover_color", kind, text)
		th.set_color("font_focus_color", kind, accent.lightened(0.4))
	for kind in ["HSlider", "LineEdit", "TabContainer"]:
		th.set_stylebox("focus", kind, focus)
	th.set_color("font_color", "Label", text)
	th.set_color("font_color", "LineEdit", text)
	return th


func _build() -> void:
	var t: Dictionary = spec.get("theme", {})
	var background := _background(str(spec.get("background", "")))
	if background == null:
		var fill := ColorRect.new()
		fill.color = color(t, "background", "#050b14")
		background = fill
	background.name = "Background"
	background.set_anchors_preset(Control.PRESET_FULL_RECT)
	background.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(background)

	var margin := MarginContainer.new()
	margin.name = "Margin"
	margin.set_anchors_preset(Control.PRESET_FULL_RECT)
	for side in ["left", "right", "top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, int(t.get("font_size", 24)) * 2)
	add_child(margin)
	var row := HBoxContainer.new()
	margin.add_child(row)
	var align := str(spec.get("align", "center"))
	if align != "left":
		row.add_child(_spacer())
	var panel := PanelContainer.new()
	panel.name = "Panel"
	panel.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	panel.custom_minimum_size.x = float(t.get("font_size", 24)) * 16.0
	row.add_child(panel)
	if align != "right":
		row.add_child(_spacer())

	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", int(t.get("font_size", 24)) / 2)
	panel.add_child(column)
	var title_text := str(spec.get("title", ""))
	if title_text != "":
		var title := Label.new()
		title.name = "Title"
		title.text = title_text
		title.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		title.add_theme_font_size_override("font_size", int(float(t.get("font_size", 24)) * 1.6))
		column.add_child(title)
	var settings: Array = spec.get("settings", [])
	if not settings.is_empty():
		column.add_child(_settings_tabs(settings))
	column.add_child(_buttons(spec.get("buttons", [])))
	if first_focus == null and not buttons.is_empty():
		first_focus = buttons[0]


func _spacer() -> Control:
	var c := Control.new()
	c.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	return c


func _background(path: String) -> Control:
	if path == "":
		return null
	var texture: Texture2D = null
	if ResourceLoader.exists(path):
		texture = load(path) as Texture2D
	if texture == null and FileAccess.file_exists(path):
		var image := Image.load_from_file(path)
		if image != null and not image.is_empty():
			texture = ImageTexture.create_from_image(image)
	if texture == null:
		push_warning("Menu: background %s couldn't be loaded" % path)
		return null
	var rect := TextureRect.new()
	rect.texture = texture
	rect.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	rect.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_COVERED
	return rect


func _buttons(items: Array) -> Control:
	var layout := str(spec.get("layout", "vertical"))
	var box: Container
	if layout == "horizontal":
		box = HBoxContainer.new()
	elif layout == "grid":
		var grid := GridContainer.new()
		grid.columns = 2
		box = grid
	else:
		box = VBoxContainer.new()
	box.name = "Buttons"
	for item in items:
		var b := Button.new()
		b.text = str(item.get("text", ""))
		b.name = "Button_" + b.text.validate_node_name().replace(" ", "_")
		b.tooltip_text = str(item.get("description", ""))
		b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		b.focus_mode = Control.FOCUS_ALL
		b.pressed.connect(_on_action.bind(str(item.get("action", "")), str(item.get("target", ""))))
		box.add_child(b)
		buttons.append(b)
	return box


func _settings_tabs(items: Array) -> Control:
	var tabs := TabContainer.new()
	tabs.name = "Settings"
	tabs.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tabs.custom_minimum_size.y = float(spec.get("theme", {}).get("font_size", 24)) * 10.0
	var pages := {}
	for s in items:
		var category := str(s.get("category", "general"))
		if not pages.has(category):
			var scroll := ScrollContainer.new()
			scroll.name = category.capitalize()
			scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
			var grid := GridContainer.new()
			grid.columns = 2
			grid.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			scroll.add_child(grid)
			tabs.add_child(scroll)
			pages[category] = grid
		var label := Label.new()
		label.text = str(s.get("display_name", s.get("setting_id", "")))
		label.tooltip_text = str(s.get("description", ""))
		label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		pages[category].add_child(label)
		var control := _setting_control(s)
		control.tooltip_text = str(s.get("description", ""))
		control.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		control.focus_mode = Control.FOCUS_ALL
		pages[category].add_child(control)
		setting_controls[str(s["setting_id"])] = control
		if first_focus == null:
			first_focus = control
	return tabs


func _current(s: Dictionary):
	var service := settings_service()
	return service.get_value(s["setting_id"]) if service != null else s.get("default")


func _store(id: String, value) -> void:
	var service := settings_service()
	if service != null:
		service.set_value(id, value)


func _setting_control(s: Dictionary) -> Control:
	var id := str(s["setting_id"])
	var value = _current(s)
	match str(s.get("type", "")):
		"bool":
			var check := CheckButton.new()
			check.button_pressed = bool(value)
			check.toggled.connect(func(on: bool): _store(id, on))
			return check
		"int", "float":
			var slider := HSlider.new()
			slider.min_value = float(s["minimum"])
			slider.max_value = float(s["maximum"])
			slider.step = float(s.get("step", 1.0 if s["type"] == "int" else 0.01))
			slider.value = float(value)
			slider.custom_minimum_size.x = 200
			var whole: bool = s["type"] == "int"
			slider.value_changed.connect(func(v: float): _store(id, int(round(v)) if whole else v))
			return slider
		"choice":
			var option := OptionButton.new()
			var choices: Array = s.get("choices", [])
			for c in choices:
				option.add_item(str(c))
			option.select(maxi(choices.find(value), 0))
			option.item_selected.connect(func(i: int): _store(id, str(choices[i])))
			return option
		"color":
			var picker := ColorPickerButton.new()
			picker.color = Color.html(str(value)) if Color.html_is_valid(str(value)) else Color.WHITE
			picker.color_changed.connect(func(c: Color): _store(id, "#" + c.to_html(false)))
			return picker
	var line := LineEdit.new()
	line.text = str(value)
	line.max_length = int(s.get("max_length", 200))
	line.text_submitted.connect(func(text: String): _store(id, text))
	line.focus_exited.connect(func(): _store(id, line.text))
	return line


## Shows the saved values again (after Restore defaults).
func refresh() -> void:
	for s in spec.get("settings", []):
		var control: Control = setting_controls.get(str(s["setting_id"]))
		var value = _current(s)
		if control is CheckButton:
			control.set_pressed_no_signal(bool(value))
		elif control is HSlider:
			control.set_value_no_signal(float(value))
		elif control is OptionButton:
			control.select(maxi(s.get("choices", []).find(value), 0))
		elif control is ColorPickerButton:
			control.color = Color.html(str(value))
		elif control is LineEdit:
			control.text = str(value)


func _unhandled_input(event: InputEvent) -> void:
	if not is_visible_in_tree():
		return
	var back := str(spec.get("back", ""))
	if event.is_action_pressed("ui_cancel") and back != "":
		get_viewport().set_input_as_handled()
		_on_action(back, str(spec.get("back_target", "")))


func _on_action(action: String, target: String) -> void:
	action_requested.emit(action, target)
	match action:
		"start_game", "open_menu", "main_menu":
			if target != "":
				get_tree().paused = false
				get_tree().change_scene_to_file(target)
		"resume", "close":
			get_tree().paused = false
			hide()
		"restart":
			get_tree().paused = false
			get_tree().reload_current_scene()
		"reset_settings":
			var service := settings_service()
			if service != null:
				service.reset_defaults()
			refresh()
		"quit":
			get_tree().quit()
