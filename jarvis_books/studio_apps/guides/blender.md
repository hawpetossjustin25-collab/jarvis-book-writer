# Blender 5.3

## overview
Blender makes the 3D models: characters, creatures, buildings, props. Jarvis runs it in the background
(`blender -b --factory-startup <file.blend> --python-expr ...`), so no window opens. Inside, the `bpy` module is
Blender's whole API: `bpy.data` holds everything in the file (objects, meshes, materials), `bpy.context` is the
current scene and selection, `bpy.ops` are the menu operations. Results come back as one `JARVIS_RESULT:` JSON line.

## units_and_scale
Godot uses metres with Y up; Blender uses metres with Z up. The project's Blender setup starts new files in Metric,
unit scale 1.0, so 1 Blender unit = 1 metre = 1 Godot unit. A person is about 1.7-1.8 m tall, a door about 2.1 m,
a room's ceiling about 2.7 m. Apply scale and rotation (Ctrl+A > All Transforms, `bpy.ops.object.transform_apply`)
before export, or the model imports stretched or turned. The glTF exporter turns Z-up into Y-up by itself
(`export_yup=True`).

## objects_and_meshes
Primitives: cube, UV sphere, cylinder, cone, plane, torus, monkey (`bpy.ops.mesh.primitive_*_add`). An object has
location, rotation_euler (radians), scale, and data (a mesh). Edit Mode edits vertices/edges/faces. Keep models
game-friendly: quads/triangles, no n-gons with holes, normals pointing out (Shift+N recalculates), one object per
moving part. Origin at the base for props and characters, so they stand on the floor in Godot.

## modifiers
Non-destructive operations, applied at export when `export_apply=True`:
- **Subdivision Surface**: smooths (levels 1-2 for games; each level is 4x the faces).
- **Mirror**: model one half; **Array**: repeat (fences, stairs); **Solidify**: gives planes thickness;
- **Bevel**: rounded edges that catch light; **Decimate**: fewer faces for LODs (ratio 0.5 = half);
- **Weighted Normal**: cleaner shading on hard-surface models.

## materials
Use the **Principled BSDF** node: Base Color, Metallic (0 = plastic/wood/stone, 1 = bare metal), Roughness
(0 = mirror, 1 = matte), Normal (a normal map through a Normal Map node), Emission (glowing spellstones, lanterns),
Alpha. glTF and Godot understand exactly these, so keep materials to Principled BSDF + image textures; procedural
node trees don't export (bake them to images, or make the textures in Material Maker).

## uv_and_textures
UV unwrap (U > Smart UV Project, or seams + Unwrap) so image textures fit. Texture sizes 512-2048 px, powers of two.
Name texture sets `<name>_albedo.png`, `_orm.png` (occlusion/roughness/metal), `_normal.png` so the game's importer
builds the material by itself.

## export_gltf
`bpy.ops.export_scene.gltf(filepath=..., export_format='GLB', export_apply=True, export_yup=True)`. GLB is one file
with meshes, materials, textures and animations. Useful options: `use_selection` (only selected), `export_animations`,
`export_draco_mesh_compression_enable` (smaller files; Godot reads it). Working files go in `assets/art_source/blender/`;
`send_art_to_game` exports each changed one to `assets/art/models/<name>.glb`, and Godot imports it on its own. The **Imagination > Send to Imagination** button (N panel) checks the model and does this.

## animation
Armatures (bones) deform meshes with weights (Ctrl+P > With Automatic Weights). Actions are animation clips;
push each to the NLA or name them so glTF exports them as separate animations Godot's AnimationPlayer can play.
Frame rate 24-30 fps; keep bone counts under ~60 for the laptop.

## laptop_limits
No GPU: render with EEVEE at low samples or Workbench; Cycles is very slow. Keep game models under ~20k triangles
for characters and ~5k for props, and make LODs (the pipeline does 50% and 25%).

## safety
Reading a .blend needs no yes. Adding objects, saving and exporting change files and need a yes. Running any
Blender Python is a System action.
