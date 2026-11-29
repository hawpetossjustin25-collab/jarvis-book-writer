# Material Maker 1.8

## overview
Material Maker (free, made in Godot) builds textures from node graphs: stone, wood, rusted metal, cave rock,
coral, glowing runes. Files are `.ptex`. It is the free stand-in for Substance Painter/Designer. Jarvis renders a
graph from the command line: `material_maker --export -t "Godot/Godot 4 Standard" -o <dir> --size <px> <file.ptex>`.

## graphs
Nodes are joined into a graph that ends in a **Material** node. Generators (Perlin/FBM noise, Voronoi, Bricks,
Tiles, Shapes), filters (Blend, Colorize, Warp, Blur, Normal Map, Emboss, Tones/levels), transforms (Tile,
Rotate, Scale, Mirror) and a 3D preview. Everything is procedural, so a seed or parameter change makes a variant.

## material_node
The Material node's inputs are the maps that get exported: Albedo (colour), Metallic, Roughness, Emission,
Normal, Ambient Occlusion, Depth/Height. Leave unused ones empty. Metallic 0 for stone/wood, 1 for bare metal;
Roughness near 1 for rock, lower for wet or polished surfaces.

## export
The "Godot 4 Standard" target writes `_albedo`, `_orm` (AO in red, roughness in green, metallic in blue),
`_normal`, `_emission` and `_height` PNGs. Size 1024 is right for the laptop; 2048 for hero surfaces; 512 for
small props. All maps are seamless (they tile). Working files go in `assets/art_source/material_maker/`; `send_art_to_game` exports each changed one to
`assets/art/textures/<name>/`, and the game's importer turns the `<name>_albedo/_orm/_normal` set into a
StandardMaterial3D with the right flags (normal map, ORM channels) by itself.

## laptop_limits
Material Maker renders with the GPU; on the Intel HD 620 4096 px renders are slow and may fail; stay at 1024-2048.
Complex graphs (many blur or warp nodes) take longer to render; export one material at a time, and close other
GPU apps (Godot editor, Blender viewport) while it renders.

## safety
Exporting writes new texture files and needs a yes; opening Material Maker is free.
