# Deep doc: Zubzero Studio makes its own pictures and 3D assets (free, on the laptop)

## What Justin asked

> "add a free 100% image generater for the game making studio an make sure it use is it when it needs land an city
> an any asset creations for in game assets ... make sure it dose this automaticaly 3d assets an all games are 3d games"

So: a free picture maker inside Jarvis; Zubzero Studio (OpenClaw) uses it by itself whenever a game needs land, a
city or any asset; the pictures end up as 3D assets in Godot; every game is 3D.

## What it is

| Part | Choice | Licence | Why |
|---|---|---|---|
| Picture maker | stable-diffusion.cpp `master-1247-bb5af6a` (official CPU build for Windows) | MIT | one .exe, no Python, runs on a 2-core CPU without a graphics card |
| Picture model | SDXS-512-DreamShaper (`akleine/sdxs-512`, one step) | openrail++ (selling games is allowed) | 11 s a 512x512 picture on 2 VM cores, 0.9 GB memory |
| Picture to 3D | TripoSR (code commit `107cefdc`, weights `stabilityai/TripoSR`) | MIT | 40 s a model on 2 VM cores, 3.7 GB memory; vertex colours Godot uses as albedo |
| ViT config | `facebook/dino-vitb16` config.json | Apache-2.0 | TripoSR reads it at start; pinned so nothing is fetched later |

All of it is downloaded once into `JarvisBooks\assets3d` with SHA-256 checks, then runs offline and costs no Ergo
tokens. TripoSR runs in its own Python environment (`assets3d\venv`, CPU PyTorch) so Jarvis's own packages are untouched.
Its compiled `torchmcubes` and its `rembg` background remover are replaced by scikit-image's marching cubes and a
plain-background flood fill in Jarvis's worker, so nothing needs a C++ compiler on Windows and nothing else is downloaded.

Measured on the VM (2 cores pinned with taskset): picture 10.7 s, model 39.7 s. The laptop's i3-7100U is older; its
times are not measured yet.

## Code structure

```
jarvis_books/assets3d/
  __init__.py
  pins.py      every download: url, sha256, size; pinned pip packages for the TripoSR environment
  kit.py       AssetKit: status, install (download, check, unpack, venv), image(), model(), terrain(), the AI log
  worker.py    runs inside assets3d\venv: "model" (TripoSR -> .glb) and "terrain" (heightmap + texture -> .glb)
studio_apps/api.py   new calls: assets_status, assets_install, image_make, model_from_image, asset_make, terrain_make
openclaw/games.py    every game is 3D; new stage "land, city and assets" that must use the asset calls
```

## How the code is written

- `AssetKit.image(prompt, out, kind)` runs `sd-cli` with an argument list (`-m sdxs --cfg-scale 1 --steps 1`).
  `kind` sets the size, the prompt wrapping and tiling: `texture` (512x512, `--circular`, seamless ground),
  `sky` (1024x512, `--circularx`), `heightmap` (grayscale terrain), `object` (one object on a plain white
  background, ready for TripoSR), `picture`.
- `AssetKit.model(image, out, height)` runs `worker.py model` in the venv: flood-fills the plain background from the
  border, crops and centres the object like TripoSR's own `resize_foreground`, runs TripoSR on the CPU, turns its Z-up
  mesh to Godot's Y-up, stands it on y=0 at the given height in metres and writes a .glb with vertex colours.
- `AssetKit.terrain(heightmap, texture, out, size, height)` runs `worker.py terrain`: a smoothed grid from the
  heightmap, the ground texture tiled across it, normals, a .glb Godot imports as a mesh.
- Every made file is added to `ai_assets.jsonl` in the game folder (what, prompt, tool), for Valve's AI-content
  question.
- The calls go through `StudioApps.call`, so they get `game=`, the yes/no gate (Change; installing is System), the
  ToolBox job runner and OpenClaw's bridge without new wiring.

## To-do (stages)

### Stage 1: kit and worker
- [x] pins with SHA-256 for every download
- [x] AssetKit install: streamed download with SHA-256, safe unzip, venv + pinned pip, marker file
- [x] image(): kinds, argument lists, timeouts, missing-install errors
- [x] worker model + terrain
- [x] tests: fake runner/fetch for install and image; real sd.cpp and real TripoSR where installed

### Stage 2: Jarvis calls and Zubzero Studio
- [x] studio calls + declarations + permission levels + tool-brain templates
- [x] GameBuild: "every game is 3D" and the "land, city and assets" stage
- [x] tests for the calls, levels and the new stage

### Stage 3: proof
- [x] full suite
- [ ] laptop install and a real picture + model on the laptop (needs the laptop connection)

## Results

- Real run on the VM (2 cores): `terrain_make` made a heightmap and a seamless ground texture with SDXS and a
  120 m textured terrain (32,768 faces) that Godot 4.8 imports with its texture; `asset_make` turned "a small medieval
  stone house with a red roof" into a 6 m tall coloured model (about 59,000 faces, 28 s, 3.7 GB peak) that Godot
  imports with vertex colours as albedo. Both run offline (`HF_HUB_OFFLINE=1`).
- Not yet on the laptop: install time, picture and model times on the i3-7100U.
