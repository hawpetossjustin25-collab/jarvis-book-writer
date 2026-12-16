# Zubzero Games settings service (autoload GameSettings), installed by Jarvis's Menu & Interface Studio.
# Every setting is defined in settings_schema.json; each player's values are saved in user://settings.cfg.
extends Node

signal changed(setting_id: String, value)

const SCHEMA_PATH := "res://ui/zubzero_menus/settings_schema.json"
const SAVE_PATH := "user://settings.cfg"
const SECTION := "settings"
const STICK := 0.5

var schema := {}
var order: Array[String] = []
var values := {}
var schema_version := 1
var save_path := SAVE_PATH
var recovered := false


func _ready() -> void:
	controller_navigation()
	load_schema(SCHEMA_PATH)
	load_settings()


## The menus answer the Xbox controller: D-pad and left stick move, A picks, B goes back.
static func controller_navigation() -> void:
	var stick := {"ui_up": [JOY_AXIS_LEFT_Y, -1.0], "ui_down": [JOY_AXIS_LEFT_Y, 1.0],
			"ui_left": [JOY_AXIS_LEFT_X, -1.0], "ui_right": [JOY_AXIS_LEFT_X, 1.0]}
	var pad := {"ui_up": JOY_BUTTON_DPAD_UP, "ui_down": JOY_BUTTON_DPAD_DOWN, "ui_left": JOY_BUTTON_DPAD_LEFT,
			"ui_right": JOY_BUTTON_DPAD_RIGHT, "ui_accept": JOY_BUTTON_A, "ui_cancel": JOY_BUTTON_B}
	for action in pad:
		if not InputMap.has_action(action):
			InputMap.add_action(action)
		var button := InputEventJoypadButton.new()
		button.button_index = pad[action]
		if not InputMap.action_has_event(action, button):
			InputMap.action_add_event(action, button)
	for action in stick:
		var motion := InputEventJoypadMotion.new()
		motion.axis = stick[action][0]
		motion.axis_value = stick[action][1]
		if not InputMap.action_has_event(action, motion):
			InputMap.action_add_event(action, motion)
		InputMap.action_set_deadzone(action, STICK)


func load_schema(path: String) -> void:
	schema.clear()
	order.clear()
	if not FileAccess.file_exists(path):
		return
	var data = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(data) != TYPE_DICTIONARY:
		push_error("GameSettings: %s isn't a settings schema" % path)
		return
	schema_version = int(data.get("version", 1))
	for definition in data.get("settings", []):
		var id := str(definition.get("setting_id", ""))
		if id != "" and not schema.has(id):
			schema[id] = definition
			order.append(id)


## The settings of one category (all of them for ""), in schema order.
func definitions(category := "") -> Array:
	var out := []
	for id in order:
		if category == "" or schema[id].get("category", "") == category:
			out.append(schema[id])
	return out


## `value` made valid for the setting, or null when it can't be.
func clean(id: String, value):
	if not schema.has(id):
		return null
	var s: Dictionary = schema[id]
	match str(s.get("type", "")):
		"bool":
			if typeof(value) == TYPE_BOOL:
				return value
		"int":
			if typeof(value) in [TYPE_INT, TYPE_FLOAT]:
				return clampi(int(round(value)), int(s["minimum"]), int(s["maximum"]))
		"float":
			if typeof(value) in [TYPE_INT, TYPE_FLOAT]:
				var v := clampf(float(value), float(s["minimum"]), float(s["maximum"]))
				var step := float(s.get("step", 0.0))
				if step > 0.0:
					v = clampf(float(s["minimum"]) + snappedf(v - float(s["minimum"]), step),
							float(s["minimum"]), float(s["maximum"]))
				return v
		"choice":
			if str(value) in s.get("choices", []):
				return str(value)
		"text":
			if typeof(value) == TYPE_STRING:
				return value.substr(0, int(s.get("max_length", 200)))
		"color":
			if typeof(value) == TYPE_STRING and Color.html_is_valid(value):
				return value
	return null


func get_value(id: String):
	if values.has(id):
		return values[id]
	return schema[id]["default"] if schema.has(id) else null


func set_value(id: String, value, save := true) -> bool:
	var v = clean(id, value)
	if v == null:
		push_warning("GameSettings: %s can't be %s" % [id, str(value)])
		return false
	values[id] = v
	apply(id)
	changed.emit(id, v)
	if save:
		save_settings()
	return true


func reset_defaults(category := "") -> void:
	for definition in definitions(category):
		var id: String = definition["setting_id"]
		values[id] = definition["default"]
		apply(id)
		changed.emit(id, values[id])
	save_settings()


## Loads the player's saved values. Unknown or broken values fall back to their defaults; a damaged file is kept
## beside it as settings.cfg.bad and the game starts with the defaults.
func load_settings() -> void:
	values.clear()
	recovered = false
	var cfg := ConfigFile.new()
	if FileAccess.file_exists(save_path):
		if cfg.load(save_path) != OK:
			recovered = true
			DirAccess.copy_absolute(ProjectSettings.globalize_path(save_path),
					ProjectSettings.globalize_path(save_path + ".bad"))
		else:
			for id in order:
				if cfg.has_section_key(SECTION, id):
					var v = clean(id, cfg.get_value(SECTION, id))
					if v != null:
						values[id] = v
	for id in order:
		if not values.has(id):
			values[id] = schema[id]["default"]
		apply(id)
	save_settings()


func save_settings() -> void:
	var cfg := ConfigFile.new()
	cfg.set_value("meta", "schema_version", schema_version)
	for id in order:
		cfg.set_value(SECTION, id, get_value(id))
	var err := cfg.save(save_path)
	if err != OK:
		push_error("GameSettings: couldn't save %s (%d)" % [save_path, err])


## Puts a setting into effect. runtime_binding is audio_bus:<bus> (0-1 volume), window:fullscreen, window:vsync,
## window:max_fps, or group:<group>.<property> (set on every node in the group that has the property; nodes that
## join later read GameSettings.get_value in their _ready).
func apply(id: String) -> void:
	if not schema.has(id):
		return
	var binding := str(schema[id].get("runtime_binding", ""))
	var value = get_value(id)
	if binding == "":
		return
	var parts := binding.split(":", true, 1)
	if parts.size() != 2:
		return
	match parts[0]:
		"audio_bus":
			var bus := AudioServer.get_bus_index(parts[1])
			if bus >= 0:
				AudioServer.set_bus_volume_db(bus, linear_to_db(maxf(float(value), 0.0001)))
				AudioServer.set_bus_mute(bus, float(value) <= 0.0)
		"window":
			if DisplayServer.get_name() == "headless":
				return
			match parts[1]:
				"fullscreen":
					DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_FULLSCREEN if value
							else DisplayServer.WINDOW_MODE_WINDOWED)
				"vsync":
					DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_ENABLED if value
							else DisplayServer.VSYNC_DISABLED)
				"max_fps":
					Engine.max_fps = int(value)
		"group":
			var target := parts[1].split(".", true, 1)
			if target.size() == 2 and is_inside_tree():
				for node in get_tree().get_nodes_in_group(target[0]):
					if target[1] in node:
						node.set(target[1], value)
