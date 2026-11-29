# Krita 5

## overview
Krita paints the 2D art: menus, the HUD, icons, spellstone and wand badges, concept art, hand-painted textures.
Its files are `.kra` (layers kept). Jarvis exports them from the command line without a window:
`krita <file.kra> --export --export-filename <out.png>` (flattens all visible layers).

## canvas
File > New: width/height in pixels and resolution (PPI only matters for print; games use pixels). Game sizes:
icons 128-512 px square, badges 256 px, HUD pieces at the size they show on a 1920x1080 screen, full-screen menu
backgrounds 1920x1080 (or 3840x2160 to downscale). Colour model RGB/Alpha, 8-bit integer, profile sRGB: what
Godot expects. Use 16-bit only for height maps.

## layers
Paint layers, vector layers (sharp shapes and text), group layers, filter and fill layers. Blending modes
(Multiply for shadows, Screen/Add for glow) are flattened on export. Hidden layers aren't exported. Keep a
transparent background (no filled background layer) for icons and HUD parts.

## brushes_and_tools
Brush presets (F6), size (Shift+drag), opacity and flow; the eraser toggle (E); the selection tools; Transform
(Ctrl+T); the Assistant tools for straight lines and perspective; Wrap-around mode (W) for seamless textures.

## export
PNG with alpha for UI and badges (no compression loss); JPG only for big opaque pictures. Working files go in the game's
`assets/art_source/krita/`; the pipeline (`send_art_to_game`) exports every changed `.kra` from there to
`assets/art/ui/<name>.png`, and Godot imports it with the UI preset (lossless, no mipmaps, filter on).

## safety
Exporting writes a new image and needs a yes; opening Krita is free.
