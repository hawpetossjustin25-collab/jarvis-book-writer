"""A film project: a Godot 4.8 project with film.json (title, movie or series, shot list), story/, storyboard/,
shots/ (one scene per shot), a test suite Jarvis runs before keeping any change, and renders/ for the videos."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

FILM_FILE = "film.json"
FORMS = ("movie", "series")
SCHEMA = 1
FPS, SIZE = 24, (1280, 720)


class FilmError(Exception):
    pass


PROJECT_GODOT = """; Engine configuration file.
config_version=5

[application]
config/name="{title}"
config/features=PackedStringArray("4.8", "GL Compatibility")
run/main_scene="res://shots/shot_001.tscn"

[display]
window/size/viewport_width={w}
window/size/viewport_height={h}

[rendering]
renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
"""

FIRST_SHOT = """[gd_scene load_steps=3 format=3]

[sub_resource type="Environment" id="1"]
background_mode = 1
background_color = Color(0.02, 0.02, 0.05, 1)
ambient_light_color = Color(0.3, 0.3, 0.35, 1)

[sub_resource type="Animation" id="2"]
resource_name = "camera"
length = 4.0
tracks/0/type = "value"
tracks/0/path = NodePath("Camera3D:position")
tracks/0/interp = 1
tracks/0/keys = {{"times": PackedFloat32Array(0, 4), "transitions": PackedFloat32Array(1, 1), "update": 0, "values": [Vector3(0, 0, 6), Vector3(0, 0, 4)]}}

[node name="Shot001" type="Node3D"]

[node name="WorldEnvironment" type="WorldEnvironment" parent="."]
environment = SubResource("1")

[node name="Light" type="DirectionalLight3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 0.707, 0.707, 0, -0.707, 0.707, 0, 3, 3)

[node name="Title" type="Label3D" parent="."]
text = "{title}"
font_size = 96

[node name="Camera3D" type="Camera3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 6)
current = true

[node name="AnimationPlayer" type="AnimationPlayer" parent="."]
autoplay = "camera"
libraries = {{"": SubResource("2")}}
"""

# Every shot must load and have a camera; tests/checks/*.gd add the film's own checks (func check() -> String,
# "" when it passes). Prints the RESULT line Jarvis reads.
TEST_RUNNER_GD = r'''extends Node


func _ready() -> void:
	var passed := 0
	var failed := 0
	var film = JSON.parse_string(FileAccess.get_file_as_string("res://film.json"))
	if typeof(film) == TYPE_DICTIONARY and str(film.get("title", "")) != "":
		passed += 1
		print("PASS film.json")
	else:
		failed += 1
		print("FAIL film.json - missing or has no title")
	for path in _files("res://shots", ".tscn", true):
		var packed := load(path) as PackedScene
		if packed == null:
			failed += 1
			print("FAIL %s - doesn't load" % path)
			continue
		var scene := packed.instantiate()
		var cameras := scene.find_children("*", "Camera3D", true, false)
		cameras.append_array(scene.find_children("*", "Camera2D", true, false))
		if scene is Camera3D or scene is Camera2D or not cameras.is_empty():
			passed += 1
			print("PASS %s" % path)
		else:
			failed += 1
			print("FAIL %s - has no camera" % path)
		scene.free()
	if typeof(film) == TYPE_DICTIONARY:
		for shot in film.get("shots", []):
			var listed := str(shot.get("scene", "")) if typeof(shot) == TYPE_DICTIONARY else ""
			if ResourceLoader.exists(listed) and float(shot.get("seconds", 0)) > 0:
				passed += 1
			else:
				failed += 1
				print("FAIL film.json shot %s - missing scene or no seconds" % listed)
	for path in _files("res://tests/checks", ".gd"):
		var check = load(path).new()
		var problem := str(check.check()) if check.has_method("check") else "has no check() function"
		if problem == "":
			passed += 1
			print("PASS %s" % path)
		else:
			failed += 1
			print("FAIL %s - %s" % [path, problem])
	print("RESULT passed=%d failed=%d skipped=0" % [passed, failed])
	get_tree().quit(1 if failed > 0 else 0)


func _files(folder: String, ending: String, deep := false) -> Array[String]:
	var found: Array[String] = []
	var dir := DirAccess.open(folder)
	if dir:
		for name in dir.get_files():
			if name.ends_with(ending):
				found.append(folder + "/" + name)
		if deep:
			for sub in dir.get_directories():
				found.append_array(_files(folder + "/" + sub, ending, true))
	found.sort()
	return found
'''

TEST_RUNNER_TSCN = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://tests/test_runner.gd" id="1"]

[node name="TestRunner" type="Node"]
script = ExtResource("1")
"""


def _safe_name(title: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title or "")).strip(" .")
    if not name:
        raise FilmError("give the film a title")
    return name[:80]


def create_film(parent: Path, title: str, form: str = "movie", idea: str = "", clock=time.time) -> Path:
    """Makes a new film project folder under parent and returns it. Refuses to touch a folder that already exists."""
    form = (form or "movie").lower().strip()
    if form not in FORMS:
        raise FilmError("a film is a movie or a series")
    name = _safe_name(title)
    folder = Path(parent) / name
    if folder.exists():
        raise FilmError(f"{folder} already exists")
    for sub in ("story", "storyboard", "shots", "tests/checks", "renders", "assets/library"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    w, h = SIZE
    quoted = name.replace("\\", "").replace('"', "'")
    film = {"schema": SCHEMA, "title": name, "form": form, "idea": (idea or "").strip(), "fps": FPS,
            "resolution": [w, h], "created": clock(), "logline": "",
            "shots": [{"scene": "res://shots/shot_001.tscn", "seconds": 4, "note": "title card"}]}
    if form == "series":
        film["episodes"] = []
    files = {
        "project.godot": PROJECT_GODOT.format(title=quoted, w=w, h=h),
        FILM_FILE: json.dumps(film, indent=2) + "\n",
        "shots/shot_001.tscn": FIRST_SHOT.format(title=quoted),
        "tests/test_runner.gd": TEST_RUNNER_GD,
        "tests/test_runner.tscn": TEST_RUNNER_TSCN,
        "story/outline.md": f"# {name}\n\n{(idea or '').strip() or 'The story outline goes here.'}\n",
        "storyboard/boards.md": "# Storyboard\n\nOne line per shot: shot scene, frame picture, what happens.\n",
        ".gitignore": ".godot/\nrenders/\n",
    }
    for rel, text in files.items():
        (folder / rel).write_text(text, encoding="utf-8")
    return folder


def read_film(folder: Path) -> dict:
    try:
        film = json.loads((Path(folder) / FILM_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FilmError(f"{folder} isn't a film project ({FILM_FILE} can't be read: {exc})") from exc
    if not isinstance(film, dict) or not film.get("title"):
        raise FilmError(f"{folder}'s {FILM_FILE} has no title")
    return film


def shots(folder: Path) -> list[dict]:
    """The film's shots in order (scene res:// path, seconds, place in film.json) whose scene file exists."""
    out = []
    for index, shot in enumerate(read_film(folder).get("shots") or [], 1):
        if not isinstance(shot, dict):
            continue
        scene = str(shot.get("scene") or "")
        try:
            seconds = float(shot.get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0
        if scene.startswith("res://") and seconds > 0 and (Path(folder) / scene[6:]).is_file():
            out.append({"scene": scene, "seconds": seconds, "index": index})
    return out
