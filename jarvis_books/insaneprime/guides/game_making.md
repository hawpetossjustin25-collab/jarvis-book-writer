# Making a 3D game with InsanePrime

## overview
A 3D game is made in stages, and each stage has its own app. **Design** (Jarvis, in `design/`) says what the game
is: the idea, the player, the world, the goal, the story, characters and quests. **Models** (Blender) are the 3D
shapes: people, buildings, props. **2D art** (Krita) is menus, icons, the HUD and painted textures. **Materials**
(Material Maker) are how surfaces look: rust, wood, stone, skin. **The game** (Godot 4.8) puts everything together
into scenes, adds the rules in GDScript, the lights, sound and camera, and exports the finished game.
In InsanePrime one game folder holds all of it. Edit art in `assets/source/<app>`, export game-ready files to
`assets/export/`, and copy them into `game/assets/` for Godot. Source files are never overwritten by an import.

## workflow
1. Say "make a new 3D game about ..." to Jarvis. He makes the folder, the Godot project and the design brief.
2. Shape the design by talking: Jarvis writes the change and shows it to you for a yes before saving.
3. Run the starter game ("run my game"). It's a capsule you walk with WASD and jump with Space, on a floor.
4. Replace placeholders one at a time: model the player in Blender, paint its texture in Krita or make a
   material in Material Maker, export, then put it in the scene in Godot.
5. Run the game after every change, and say "check my game" so Godot loads it headless and reports errors.
6. Write down what's next in `notes/tasks.json` (ask Jarvis "what should I do next on my game").

## design
A good brief answers four questions in a few lines each: who is the player, what do they do most of the time (the
core loop: e.g. explore, find, fight, escape), where it happens, and what they're trying to reach. Keep the first
version small: one place, one goal, one enemy type. Story, characters and quests go in their own files so each
can grow. A finished Jarvis book can be turned into a game design too (the book-to-game pipeline).

## scenes
Godot builds everything from **nodes** in a tree, saved as **scenes** (`.tscn`). The starter `scenes/main.tscn`
has a WorldEnvironment (sky and ambient light), a Sun (DirectionalLight3D with shadows), a Floor (StaticBody3D with
a mesh and a collision shape) and a Player (CharacterBody3D with a capsule mesh, a collision shape, a Camera3D and
`scripts/player.gd`). Every physics body needs a CollisionShape3D, or things fall through it.
A scene can be placed inside another one (instancing): make the zombie once as `zombie.tscn`, then put it in the
level many times.

## scripting
Behaviour is GDScript attached to a node. `_ready()` runs once when the node appears, `_process(delta)` every
frame and `_physics_process(delta)` every physics step (use it for movement). The starter player reads the input
actions move_forward, move_back, move_left, move_right and jump (Project > Project Settings > Input Map), sets
`velocity`, and calls `move_and_slide()`. `@export` variables (speed, jump_velocity) show up in the Inspector so you
can tune them without code.

## models
In Blender, work in metres (1 unit = 1 m), face the model down -Y, and keep the origin at its feet. Apply scale
(Ctrl+A) before exporting. Export as glTF Binary (`.glb`) into `assets/export/models`, then copy into
`game/assets`; Godot imports it as a scene you can drop in the level. Keep the `.blend` in
`assets/source/blender`. Low-poly is fine on a laptop without a graphics card: aim for a few thousand triangles per
character.

## textures
Krita paints 2D images: UI, icons, the HUD, and colour maps for models. Use power-of-two sizes (512, 1024, 2048
pixels). Save the editable `.kra` in `assets/source/krita` and export PNG to `assets/export/textures`.
Material Maker builds materials from nodes; export the maps (albedo, normal, roughness, metallic, ambient occlusion)
to `assets/export/materials` with matching names, and in Godot make a StandardMaterial3D that uses them.

## lighting
One DirectionalLight3D is the sun; turn shadows on for depth. The WorldEnvironment sets the sky, fog, ambient light
and glow. For a dark or horror look lower the ambient light, add fog, and use OmniLight3D/SpotLight3D lamps. On a
laptop with Intel graphics use the Mobile or Compatibility renderer and keep shadow-casting lights few.

## testing
Run the game often. "Check my game" makes Godot import the project and load the main scene without a window, and
it lists any script errors. The output of the last run is kept, so ask Jarvis "what did my game print" after a
crash. Fix the first error first; later errors often come from it.

## exporting
Godot exports a finished game with export templates (Project > Export). Add a Windows Desktop preset, pick an
output folder outside `game/`, and export. Steam needs its own build settings, which the Steam Release Center
handles.
