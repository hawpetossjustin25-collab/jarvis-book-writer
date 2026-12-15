extends Node
## Zubzero play-test recorder (autoload "EventLog"): one JSON line per event, read by Jarvis's game data (DuckDB).
## Call EventLog.event("death"), EventLog.event("win"), EventLog.event("lose") or
## EventLog.event("pickup", {"item": "coin"}) where those happen. The player's position is added when a Node3D is in
## the "player" group, and every second a "frame" line has the frames per second.

const SAMPLE_SECONDS := 1.0

## Set this when one scene holds several levels; otherwise the scene's file name is the level.
var level := ""
var _file: FileAccess
var _session := ""
var _time := 0.0
var _since := 0.0
var _frames := 0
var _headless := false


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	_headless = DisplayServer.get_name() == "headless"
	_session = "%d-%05d" % [int(Time.get_unix_time_from_system()), randi() % 100000]
	var path := ""
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--events="):
			path = arg.substr(9)
	if path == "":
		if _headless:
			return  # Godot's headless imports and checks aren't play-tests; Jarvis's play-tests pass --events
		path = "user://playtests/%s.jsonl" % _session
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	_file = FileAccess.open(path, FileAccess.WRITE)
	event("start")


func event(kind: String, data: Dictionary = {}) -> void:
	if _file == null:
		return
	var row := {"session": _session, "t": snappedf(_time, 0.001), "event": kind, "level": _level_name(),
		"headless": _headless}
	var body := get_tree().get_first_node_in_group("player") as Node3D
	if body != null:
		var p := body.global_position
		row["x"] = snappedf(p.x, 0.01)
		row["y"] = snappedf(p.y, 0.01)
		row["z"] = snappedf(p.z, 0.01)
	row.merge(data, true)
	_file.store_line(JSON.stringify(row))


func _process(delta: float) -> void:
	_time += delta
	_since += delta
	_frames += 1
	if _since >= SAMPLE_SECONDS:
		event("frame", {"fps": snappedf(_frames / _since, 0.1), "ms": snappedf(1000.0 * _since / _frames, 0.01)})
		if _file != null:
			_file.flush()
		_since = 0.0
		_frames = 0


func _level_name() -> String:
	if level != "":
		return level
	var scene := get_tree().current_scene
	if scene == null:
		return ""
	var file := scene.scene_file_path.get_file().get_basename()
	return file if file != "" else String(scene.name)  # a scene built in code has no file


func _exit_tree() -> void:
	if _file != null:
		event("end")
		_file.close()
		_file = null
