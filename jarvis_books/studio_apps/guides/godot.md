# Godot 4.8 Game Studio

## overview
Godot is the game engine Imagination is built in (project GameStudioFoundation, Godot 4.8 beta5). A game is a tree
of **nodes** saved as **scenes** (`.tscn`). Behaviour comes from **GDScript** files (`.gd`) attached to nodes.
Data that isn't a node (meshes, materials, textures, audio) is a **resource** (`.tres`, `.res`, or an imported file).
Every path inside the project starts with `res://`; the player's saves live under `user://`.
Jarvis drives Godot without opening a window: it writes a small GDScript, runs `godot --headless --path <project>
--script <file>`, and reads one `JARVIS_RESULT:` JSON line back. Every script Jarvis writes is parse-checked, and
the old file is put back if the check fails.

## nodes
- **Node3D**: position, rotation (radians), scale in 3D; the base for every 3D thing. `position` is in metres.
- **MeshInstance3D**: shows a mesh. Built-in meshes: BoxMesh, SphereMesh, CylinderMesh, CapsuleMesh, PlaneMesh,
  PrismMesh, TorusMesh. `mesh.material` / `material_override` set its look.
- **CharacterBody3D**: a player or NPC moved by code with `velocity` + `move_and_slide()`; needs a CollisionShape3D.
- **RigidBody3D**: moved by physics (mass, gravity_scale). **StaticBody3D**: walls and floors that never move.
- **Area3D**: detects bodies entering (triggers, pickups, portal zones); signals `body_entered` / `body_exited`.
- **CollisionShape3D**: the shape for a body/area (BoxShape3D, SphereShape3D, CapsuleShape3D, ConcavePolygonShape3D).
- **Camera3D**: what the player sees; `fov` (degrees, default 75), `near`/`far` clip distances, `current`.
- **DirectionalLight3D** (sun: only its rotation matters, `shadow_enabled`), **OmniLight3D** (bulb: `omni_range`),
  **SpotLight3D** (cone: `spot_range`, `spot_angle`). `light_energy` is brightness, `light_color` is the colour.
- **WorldEnvironment**: sky, ambient light, fog, glow, tonemap for the whole scene (holds an Environment resource).
- **NavigationRegion3D** + **NavigationAgent3D**: walkable areas and path-finding for NPCs and creatures.
- **AnimationPlayer** / **AnimationTree**: animations. **AudioStreamPlayer3D**: positional sound.
- 2D/UI: **Control** nodes (Label, Button, TextureRect, Panel, VBoxContainer); anchors place them on screen.

## scenes
A scene file has one root node; children are listed with `parent=` paths. Scenes can be instanced inside other
scenes (a house scene placed many times in a town). `godot_new_scene` takes the root type and name and a list of
nodes: `{"type": "MeshInstance3D", "name": "Box", "parent": "", "mesh": "BoxMesh", "props": {"position": [0, 1, 0]}}`.
`parent` is the name of a node made earlier in the list ("" = the root). Vectors are lists: 2 numbers = Vector2,
3 = Vector3, 4 = Color for colour properties. Node names are letters, digits, spaces and `_`.

## scripts
GDScript is indented with tabs. `extends Node3D` names the node type it attaches to; `class_name Foo` makes it a
global type. `_ready()` runs once when the node enters the tree, `_process(delta)` every frame,
`_physics_process(delta)` every physics tick (60/s by default). `@export var speed := 5.0` shows a value in the
Inspector. Signals: `signal opened`, `opened.emit()`, `button.pressed.connect(_on_pressed)`. Static typing
(`var hp: int = 10`, `-> void`) catches mistakes before the game runs and is the project's style.

## project_settings
Stored in `project.godot`; `godot_get_setting` / `godot_set_setting` read and change them by key.
- `application/config/name`: game name ("Imagination"). `application/run/main_scene`: the first scene.
- `display/window/size/viewport_width`, `viewport_height`: base resolution (1920x1080 here);
  `display/window/stretch/mode` (`canvas_items` keeps UI sharp), `display/window/vsync/vsync_mode`.
- `rendering/renderer/rendering_method`: `forward_plus` (best look), `mobile` (lighter), `gl_compatibility`
  (oldest GPUs; the laptop's Intel HD 620 runs this most smoothly).
- `rendering/anti_aliasing/quality/msaa_3d` (0 off .. 3 = 8x), `screen_space_aa` (1 = FXAA).
- `rendering/lights_and_shadows/directional_shadow/size` (shadow detail; 2048 is a good laptop value).
- `rendering/textures/canvas_textures/default_texture_filter`, `rendering/textures/vram_compression/import_etc2_astc`.
- `physics/common/physics_ticks_per_second` (60), `physics/3d/default_gravity` (9.8).
- `input/<action>`: key/controller bindings (the project's input manager adds the voice and controller actions).
- `audio/buses/default_bus_layout`, `audio/driver/mix_rate`.
Changing the renderer or physics rate affects the whole game: run the full test suite after.

## import
New files in the project are imported into `.godot/imported` (`godot_import` runs `--import`). Each source has a
`.import` file with its settings: textures (compression: VRAM Compressed for 3D, Lossless for UI; mipmaps on for 3D;
normal maps flagged as normal), 3D scenes (`.glb`/`.gltf`/`.blend`: root type, scale, generate collisions/LODs,
extract materials), audio (loop, BPM). The project's art importer applies these presets by itself for files in the
art folders, and the asset checker flags broken models and textures.

## testing
The project's runner: `godot --headless --path . res://tests/test_runner.tscn -- --gsf-test [--filter=name]`;
it prints `RESULT passed=N failed=N skipped=N`. `godot_run_tests` runs it and reports those numbers and the failed
tests. Run focused tests after small changes and the full suite before saying a change works.

## export
Exports use presets in `export_presets.cfg` ("Windows Desktop", "Linux"). Export templates for the exact Godot
version must be installed. `godot_export` runs `--export-release <preset> <file>`; a debug export
(`--export-debug`) keeps the console and error messages.

## laptop_limits
The laptop is an i3-7100U, 2 cores, 16 GB RAM, Intel HD 620 graphics. Keep scenes light: under ~300k visible
triangles, few shadow-casting lights (one DirectionalLight3D plus a couple of OmniLight3D), LODs on big models,
2048 shadows, MSAA off or 2x, Compatibility or Mobile renderer for big scenes. Headless imports and tests take minutes.

## safety
Reading files, settings and tests needs no yes. Writing scripts and scenes, changing settings, imports and exports
change the project and wait for the author's yes (unless Full control is on). Running arbitrary GDScript is a
System action. Paths must stay inside `res://`.
