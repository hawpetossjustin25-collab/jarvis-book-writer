# Deep doc: Zubzero Studio makes its own pictures and 3D assets (free, on the laptop)

## What Justin asked

> "add a free 100% image generater for the game making studio an make sure it use is it when it needs land an city
> an any asset creations for in game assets ... make sure it dose this automaticaly 3d assets an all games are 3d games"

So: a free picture maker inside Jarvis; Zubzero Studio (OpenClaw) uses it by itself whenever a game needs land, a
city or any asset; the pictures end up as 3D assets in Godot; every game is 3D.

## What it is

| Part | Choice | Licence | Why |
|---|---|---|---|
| Picture maker | diffusers 0.33.1 in the kit's own Python (CPU PyTorch) | Apache-2.0 | no downloaded .exe for Windows to block; 3.2 s a 512x512 picture on 2 VM cores, 2.4 GB peak |
| Picture model | SDXS-512-DreamShaper (`IDKiro/sdxs-512-dreamshaper` rev `76f72026`, one step, tiny VAE) | openrail++ (selling games is allowed) | 1.77 GB, 13 pinned files |
| Picture to 3D | TripoSR (code commit `107cefdc`, weights `stabilityai/TripoSR`) | MIT | 40 s a model on 2 VM cores, 3.7 GB memory; vertex colours Godot uses as albedo |
| ViT config | `facebook/dino-vitb16` config.json | Apache-2.0 | TripoSR reads it at start; pinned so nothing is fetched later |

All of it is downloaded once into `JarvisBooks\assets3d` with SHA-256 checks, then runs offline and costs no Ergo
tokens. TripoSR runs in its own Python environment (`assets3d\venv`, CPU PyTorch) so Jarvis's own packages are untouched.
Its compiled `torchmcubes` and its `rembg` background remover are replaced by scikit-image's marching cubes and a
plain-background flood fill in Jarvis's worker, so nothing needs a C++ compiler on Windows and nothing else is downloaded.

Measured on the VM (2 cores pinned with taskset): picture 3.2 s, model 39.7 s. The laptop's i3-7100U is older; its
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

- `AssetKit.image(prompt, out, kind)` runs `worker.py image` in the venv (diffusers, one step, no guidance).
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

## Change: pictures in the kit's own Python (no sd-cli.exe)

The first laptop install downloaded everything, but every picture failed with `OSError: [WinError 4551] An
Application Control policy has blocked this file`: Windows refused to start stable-diffusion.cpp's unsigned
`sd-cli.exe`. Pictures now run in the same venv as TripoSR, through diffusers and the SDXS-512 DreamShaper weights in
diffusers' layout (`assets3d\sdxs`). Tiling (`texture` both ways, `sky` left/right) comes from `worker.seamless`,
which makes every padded convolution in the UNet and VAE wrap round the picture's edges, as `--circular` did.
The next install removes the first kit's `sd\` and `models\` folders, and the old `installed.json` no longer counts for
pictures (its `sdxs` entry must be the pinned revision). On the VM: 3.2 s a 512x512 picture on 2 cores (sd.cpp took
10.7 s), 2.4 GB peak.
