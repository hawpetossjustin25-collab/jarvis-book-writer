"""Every download the asset kit makes, pinned to an exact file and checked with SHA-256 before it is used."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Pin:
    name: str
    url: str
    sha256: str
    size: int
    licence: str


SD_TAG = "master-1247-bb5af6a"
_SD = f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{SD_TAG}/"
SD_BUILDS = {
    True: Pin("sd-win-cpu.zip", _SD + "sd-master-bb5af6a-bin-win-cpu-x64.zip",
              "01bb986dbeeadded7592326d5444922abb2e757066c0cd34a191175021441a58", 20659824, "MIT"),
    False: Pin("sd-linux.zip", _SD + "sd-master-bb5af6a-bin-Linux-Ubuntu-24.04-x86_64.zip",
               "4324c505189a32cffefe0317af798e6f03a172d2ae577b7bf573b9c1bde2d690", 35377312, "MIT"),
}
SDXS = Pin("sdxs.safetensors",
           "https://huggingface.co/akleine/sdxs-512/resolve/17ef024d73ebee1db9b0643f9c90454dae6c5772/sdxs.safetensors",
           "6cca5bfd11b588cdfb4602018c7e623d24c95fdfdc5ab2d4b9e6978b3186980f", 882587118, "openrail++")
TRIPOSR_COMMIT = "107cefdc244c39106fa830359024f6a2f1c78871"
TRIPOSR_CODE = Pin("triposr.zip", f"https://github.com/VAST-AI-Research/TripoSR/archive/{TRIPOSR_COMMIT}.zip",
                   "a7b3871a1b4377bef96cbfb99bdc952bdd4f5df9f65fea4208d978a343fd1162", 31282920, "MIT")
_TSR = "https://huggingface.co/stabilityai/TripoSR/resolve/5b521936b01fbe1890f6f9baed0254ab6351c04a/"
TRIPOSR_WEIGHTS = (
    Pin("model.ckpt", _TSR + "model.ckpt",
        "429e2c6b22a0923967459de24d67f05962b235f79cde6b032aa7ed2ffcd970ee", 1677246742, "MIT"),
    Pin("config.yaml", _TSR + "config.yaml",
        "74ca708ce086bf68e97709ea6b3d91f14717921c04691e84043f0eb8fcc68e62", 987, "MIT"),
)
DINO_CONFIG = Pin("dino-vitb16.json",
                  "https://huggingface.co/facebook/dino-vitb16/resolve/f205d5d8e640a89a2b8ef0369670dfc37cc07fc2/"
                  "config.json", "b87c0270b97db085fd82cf114a761fd0f62ae7914fbd407c752a2260646b689c", 454, "Apache-2.0")

TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
TORCH = "torch==2.14.1"
VENV_PACKAGES = ("transformers==4.46.3", "einops==0.7.0", "omegaconf==2.3.0", "huggingface_hub==0.36.2",
                 "trimesh==4.5.3", "scikit-image==0.25.2", "imageio==2.38.0", "Pillow>=10.1", "numpy>=1.26")
