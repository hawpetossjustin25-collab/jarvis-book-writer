# Deep doc: more detailed assets from Zubzero's free picture and 3D makers

Built: everything in "What was built" below is in Jarvis. The research that chose it comes first.

## What Justin asked

> "can we add sothing to the asset generation prossess for the free generater can we add deep doc on detailed
> explanation for image genration so we can get much moore detailed assets"

So: explain how the free picture maker makes a picture and what decides how detailed it is, test what works on a
laptop with no graphics card, and plan the changes that make Zubzero's textures, skies, land and 3D models more
detailed. Everything stays free, offline, inside Jarvis, and Ergo 1.0 stays the only brain.

## Short answer

Detail does not come from one setting. It comes from five places, and today Zubzero leaves detail on the table at
each of them:

| Where detail comes from | Before | Now (*high*) | Tested here |
|---|---|---|---|
| 1. The words (prompt) | Zubzero's sentence plus a fixed tail; words repeat; the ground texture gets the landscape sentence | An **asset brief** for every asset, turned by Jarvis into a short prompt: framing words first, under the 77-word-piece limit, no repeats | yes (fig 1, 2) |
| 2. Picking the best try | 1 picture, whatever comes out | 3 tries with different seeds, Jarvis scores them and keeps the best | yes (4 seeds each) |
| 3. Picture size | 512 x 512 (the size the model learned) | keep 512 to draw, then **Real-ESRGAN x4** to 2048 x 2048 (sky 4096 x 2048), seams kept | yes (fig 3) |
| 4. Surface bumps | flat colour only | **normal and roughness maps** made from every texture, used by the land and Godot materials | yes (fig 2) |
| 5. 3D models | about 87,000 faces, colour stored per corner (pale), **inside out** | fix inside-out; cut to a game budget (20,000 faces); **bake a 1024 x 1024 texture** with the right colours | yes (fig 4) |

## How the free picture maker draws (plain words)

1. **Words to numbers.** CLIP's text reader splits the prompt into word pieces and reads at most **77** of them
   (75 plus a start and end mark). Anything after that is cut off silently. Earlier words count more than later ones.
2. **Noise to picture.** The picture starts as random noise on a small 64 x 64 grid (one cell per 8 x 8 pixels).
   The **seed** decides that noise, so a different seed gives a different picture from the same words.
   The U-Net turns noise into a picture guided by the words.
3. **One step.** Normal Stable Diffusion repeats that 20-50 times with "guidance" (comparing with and without the
   words). SDXS-512 was trained (distilled) to do it in **one** step with no guidance, which is why it takes about
   3 s instead of minutes on a CPU. More steps don't add detail to SDXS, and partial re-drawing doesn't work (fig 3).
4. **Grid to pixels.** A small decoder (TAESD) turns the 64 x 64 grid into the 512 x 512 picture.
5. **Size.** SDXS learned at 512 x 512. Asking for 768 or 1024 doesn't add finer detail; it adds more things
   (extra doors, windows and walls in fig 1, picture 4), which is bad for a single object.

So for this model, detail is decided by **what the words ask for, in what order**, by **which seed** is used, and by
what Jarvis does **after** the picture (upscale, maps, baking).

## What was tested (VM, 2 processor cores pinned, like the laptop)

All files are from the real SDXS-512 and TripoSR that Zubzero uses (same pinned versions).

### Words: the order matters more than the length (fig 1)

- **Zubzero's real prompts** (from the ball game's `ai_assets.jsonl`, read on the laptop) repeat themselves:
  "seamless tileable ... seamless tileable ... texture, top-down, flat even lighting, game asset" with "flat even
  lighting" twice. The **ground texture** got the landscape sentence ("gentle green grassy hills with a shallow
  river valley ... texture"), because `terrain_make` sends the same words to the heightmap and the texture. The
  **heightmap** got colour and mood words ("green", "cheerful bright daytime") that a black-and-white height
  picture can't use.
- A **long detailed sentence with the framing at the end** ("... three-quarter view, centred, plain white background")
  drew a whole scene with a path and walls instead of one object, because the framing words came last.
  TripoSR needs one object on a plain background.
- A sentence over 77 word pieces (130) fed in parts drew a front door close-up: also not an object.
- **Framing first** ("3d game asset, single object, plain white background, full view, three-quarter view, centred,"
  then the details, 62 word pieces) gave a clean house with stone blocks, chimney, windows, iron-hinged door and
  plants in 4 out of 4 seeds. This is the pattern to use.

### Words: "quality" words break textures (fig 2)

Adding "high detail, sharp focus" and many details to the stone wall turned it into noise. Plain, concrete material
words ("grey granite castle wall, irregular stone blocks, deep mortar joints") after the framing words gave clean
tiling stone in 4 of 4 seeds. Rule: describe the material, never "quality".

### Picking the best of several tries

Each extra try costs one more picture (3.3 s on the VM). Of 4 house seeds, all were usable but they differed in how
much ground was included (ground becomes part of the 3D model). An automatic score can pick: object fills 25-75% of
the picture, background cut-out works from every edge, one main piece, nothing touching the border. Textures:
seam score (difference across the wrapped edge), detail score (how much fine contrast), not flat.

### Bigger pictures: upscale after drawing, don't draw bigger (fig 3)

- **Real-ESRGAN general x4 v3** (BSD-3-Clause, 4.9 MB, 1.2 million numbers, runs in the same PyTorch): 512 to 2048
  in **5.6 s** on 2 VM cores. Stone edges and the door get sharp instead of blurry.
- **On the laptop** (measured): 512 to 2048 in **8.9 s**, and its normal map in 2.1 s.
- Seamless textures stay seamless if the picture is wrapped round before upscaling (16 pixels in this test; Jarvis uses 34) and trimmed after.
  Measured on the stone wall: the colour jump across the wrapped edge is 2.6, the same as between any two
  neighbouring pixels (2.4). Without wrapping it is 8.8, a visible seam. Skies wrap left/right only.
- SDXS re-drawing the upscaled picture (img2img at strength 0.3 and 0.5) came out blurry: the one-step model can't
  do partial steps. Not used.

### Bumps: normal and roughness maps (fig 2)

A normal map (which way each pixel faces, so light catches the mortar lines) and a roughness map are worked out from
the texture's brightness in **1.8 s** for 2048 x 2048, wrapping round so they tile too. Godot's StandardMaterial3D
and the glTF land use them directly.

### 3D models (fig 4)

| TripoSR step | VM time (2 cores) | Result |
|---|---|---|
| Read the picture | 16.3 s | |
| Shape at resolution 160 (today) | 5.0 s | 87,190 faces |
| Shape at resolution 256 | 20.4 s | 350,732 faces, too many for a game prop, little extra visible detail |
| Cut 87,190 to 20,000 faces (fast-simplification) | 0.1 s | |
| Bake a 1024 x 1024 texture on the 20,000-face model | 4.5 s | colours match the picture |
| Bake on the full 350,732-face model | 168 s | thousands of tiny pieces, unusable texture |

Two real problems found in today's models:

1. **They are inside out.** Every TripoSR model Zubzero makes has its faces pointing inward (trimesh measures a
   volume of -101 m³ for the 6 m house instead of +101). The reason: TripoSR expects torchmcubes' face order from marching cubes; Jarvis's
   scikit-image stand-in winds faces the other way, so every face pointed inward. With a normal
   one-sided material (like a baked texture) Blender showed the inside of the back walls. The fix is to reverse
   each face's corner order in the stand-in; then the volume is +101 m³ and it renders correctly.
2. **Colours are pale.** glTF stores per-corner (vertex) colours as linear light, but TripoSR's colours are normal
   picture colours (sRGB), so the red roof shows pink. A baked texture is read as sRGB and keeps the real red.

## What was built (all inside Jarvis's asset kit and Zubzero's game stage)

| Step | What it does | Where |
|---|---|---|
| 1 | Models face outward: `tsr_marching_cubes()` reverses each face's corners, matching torchmcubes' winding. Per-corner colours (setting *normal*, or if baking fails) go through `srgb_to_linear()` so a red roof stays red | `assets3d/worker.py` |
| 2 | **Asset brief**: `image_make`, `asset_make` and `terrain_make` take `prompt` (the subject), `details` (shape, materials, small parts, colours, most important first) and `style` (one look for the whole game). `prompts.build()` puts the kind's framing first, then subject, style and details; drops "quality" words, words the framing already says, repeats, and (heightmaps) colour and mood words. The worker counts word pieces with SDXS's own CLIP tokenizer and drops whole details from the end until it fits 77; dropped ones are reported. `terrain_make` takes `ground` for the texture, so the heightmap and the ground get their own words | `assets3d/prompts.py`, `worker.py` `fit_prompt`, `studio_apps/api.py`, `openclaw/games.py` stage 2 |
| 3 | **Best of N**: the worker loads SDXS once, draws seeds `seed..seed+N-1` and keeps the best by `object_score` (one piece that cuts out, not tiny or filling the frame, not running off the edges), `texture_score` (stone-sized shapes, minus speckle pixels and any seam), `sky_score` or `heightmap_score` (uses most of black to white, smooth). Seeds and scores go in `ai_assets.jsonl` (`how`) | `worker.py`, `kit.py` |
| 4 | **Real-ESRGAN x4** (SRVGGNetCompact, built in the worker) for textures (2048), skies (4096 x 2048) and pictures. The picture is wrapped round by 34 pixels (as far as its 34 layers see) before upscaling and trimmed after: a texture upscaled after being moved half-way round is exactly the upscaled texture moved half-way round, so there is no seam. Pinned with SHA-256, downloaded by `assets_install` | `pins.py` `UPSCALER`, `worker.py` `upscale` |
| 5 | **Normal and roughness maps** beside every texture (`<name>_normal.png`, `<name>_rough.png`, OpenGL/glTF green-up, tiling). `terrain_make` puts the ground's normal map on the land .glb; stages 2 and 4 tell Zubzero to use them in Godot materials | `worker.py` `material_maps`, `kit.py`, `games.py` |
| 6 | **Game-ready models**: TripoSR shape at 160, cut to the face budget with fast-simplification (it aims lower until it is within budget), unwrapped with xatlas, TripoSR's colours painted into a texture by Jarvis's own rasterizer (`rasterize`, no graphics card or OpenGL), gaps filled from the nearest painted texel. If baking fails, the job says so (`note`) and the model keeps per-corner colours, so the game still builds | `worker.py` `decimate`, `baked`, `make_model` |
| 7 | **Land**: 192 squares a side at *high* (73,728 faces), 256 at *max*; ground texture with its normal map. The heightmap is not upscaled: the land grid (257 points at most) is already smaller than the 512 px heightmap | `kit.py` `DETAIL`, `worker.py` `make_terrain` |
| 8 | **Detail level** `asset_detail` (Jarvis setting, the Zubzero Studio tab, `change_setting`, or `detail=` per call) | `kit.py` `DETAIL`, `studio.py`, `assistant/tools.py`, `ui/openclaw_tab.py` |

| Level | Tries | Upscale + maps | Model faces | Model texture | Land grid |
|---|---|---|---|---|---|
| normal | 1 | no | as made (about 80,000-130,000) | per-corner colours | 128 |
| high (default) | 3 | yes | 20,000 | 1024 | 192 |
| max | 5 | yes | 40,000 | 2048 | 256 |

An older kit (installed before this) is missing the upscaler and the two packages: `assets_status` shows
`detail_tools: not installed`, and the next game build (or `assets_install`) adds them, keeping the 3 GB it has.

Nothing here calls a model: the brief is part of Zubzero's normal stage-2 answer on Ergo 1.0, and every other step
runs offline on the laptop.

### Tests

`tests/test_asset_detail.py` (with `tests/test_assets3d.py` and `tests/test_openclaw_games.py`):

- Prompts: framing first in order; quality words, framing repeats and duplicates gone; heightmap without colours;
  Zubzero's real ball-game prompts as cases; whole details dropped from the end until 77 word pieces fit.
- Scores: clean tiling stones beat speckle, flat colour and a seam; a centred object beats ground running off the
  edges, scattered pieces and a scene; real hills beat flat and noise; a sky with a seam loses.
- Maps: tile exactly (moved texture -> moved maps), flat -> straight up, crevices rougher.
- Models: a sphere through TripoSR's own steps (density, x/z swap) has positive volume (negative without the reversal); sRGB -> linear;
  rasterizer texel positions and glTF's top-down rows; gap filling.
- Kit: each level's arguments; an older kit asks for one more install; a wrong upscaler download is thrown away;
  the land gets the texture's normal map; logs for Valve include the maps, tries and upscaler.
- Real tools (where the kit's Python, SDXS, TripoSR and Real-ESRGAN are): seamless upscaling; a real *high* texture
  is 2048 with maps from the best of 3; a real *high* building is outward, 20,000 faces or fewer, with a painted
  1024 texture, and Godot 4.8 imports it with the texture; fast-simplification keeps the face budget.

## Time on the laptop

Measured on the laptop: Real-ESRGAN x4 **8.9 s**, normal map **2.1 s**. The other new steps are not measured there
yet. TripoSR took about 10 times the VM's time on the laptop (40 s vs 6 min 51 s), so baking (4.5 s on the VM) is
estimated at under a minute. Cutting faces took 0.1 s on the VM. Estimates:

| Asset | Today (laptop) | *high* (estimate) |
|---|---|---|
| Seamless texture | about 1 min | about 2-3 min (3 tries, upscale, maps) |
| 3D object | about 8 min | about 9-10 min (3 tries, bake; cutting faces is instant) |
| Land | about 2 min | about 4 min |

A game with 8 objects, 3 textures, a sky and land would take roughly 15-20 minutes longer in stage 2. That's more than one
Zubzero turn's 30 minutes allows, so Zubzero only answers with the asset plan (saved as `design/assets.json`) and Jarvis makes
the assets itself after the turn, one call per asset with each call's own time limit; stage 3 hears what was made.
*normal* keeps today's speed.

## Not used, and why

| Idea | Why not |
|---|---|
| More steps or guidance on SDXS | It was trained for one step; partial re-draws came out blurry (tested) |
| Drawing at 768 or 1024 | More clutter, not finer detail (tested) |
| Longer prompts split in parts | Over 77 word pieces drew a close-up instead of the object (tested) |
| TripoSR shape at 256 | 4 times slower, 350,732 faces, baking on it is unusable (tested) |
| Bigger picture models (SD 1.5 at 20+ steps, SDXL, FLUX) | Not tested here: tens of times more work per picture than SDXS's one step, too slow on 2 cores with no graphics card |
| Paid image services | Not free, and Justin wants it offline |

## Licences (all allow selling games)

| Part | Licence | Size |
|---|---|---|
| Real-ESRGAN general x4 v3 weights (xinntao/Real-ESRGAN release v0.2.5.0, sha256 `8dc7edb9...96292`) | BSD-3-Clause | 4.9 MB |
| fast-simplification 0.2.0 (pyvista) | MIT | small wheel, Windows Python 3.12 build exists |
| xatlas 0.0.9 (Python) | MIT | Windows Python 3.12 build exists |
| SDXS-512, TripoSR (unchanged) | openrail++, MIT | already installed |

## Figures

Sent to Justin with this doc (not kept in the repo): the same house written four ways; the wall with plain words,
with "quality" words, and its normal map; a door enlarged vs Real-ESRGAN vs SDXS re-draw; the picture, the old
model and the model with a baked texture.
