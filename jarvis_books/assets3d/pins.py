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


# SDXS-512 DreamShaper in diffusers' layout (one-step pictures; its tiny VAE). It runs in the kit's own Python with
# PyTorch, like TripoSR: on Justin's laptop a Windows Application Control policy (WinError 4551) blocked the unsigned
# sd-cli.exe of stable-diffusion.cpp.
SDXS_REVISION = "76f720262bb051da75666b22c902a78c8e16c763"
_SDXS = f"https://huggingface.co/IDKiro/sdxs-512-dreamshaper/resolve/{SDXS_REVISION}/"
SDXS_FILES = tuple(Pin(path, _SDXS + path, sha256, size, "openrail++") for path, sha256, size in (
    ("model_index.json",
     "4d18feafb537f185598af080e8894d99a00425e9ab7861d31c832043c68c840c", 523),
    ("scheduler/scheduler_config.json",
     "91d57030b1a965f4878c952acaaa84d6956b640697b69fc642a13d3bf83e5e9c", 480),
    ("feature_extractor/preprocessor_config.json",
     "6f638fb9401a6d6296feff533ee7efe657b787c49f954f82f5906b36ef2a1b1f", 520),
    ("text_encoder/config.json",
     "52e29b35e93261515dc07bf248ec8398a729e54f1886e946f8c095ede26be29b", 724),
    ("text_encoder/model.safetensors",
     "5cd76eb3ed326974cfd66795384e890742dfdb5a80f5f4e4cb1547d51ec75d86", 492265168),
    ("tokenizer/merges.txt",
     "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a", 524619),
    ("tokenizer/special_tokens_map.json",
     "c4864a9376a8401918425bed71fc14fc0e81f9b59ec45c1cf96cccb2df508eac", 472),
    ("tokenizer/tokenizer_config.json",
     "19d7b034cb0cc3ce9766c2231373ab8aa8991fc72e2c8f76558bfaae3de0d563", 737),
    ("tokenizer/vocab.json",
     "e089ad92ba36837a0d31433e555c8f45fe601ab5c221d4f607ded32d9f7a4349", 1059962),
    ("unet/config.json",
     "cd3c93365b0b198163761cc39e1949412b96be7cd200bc17ae25fd16a1f976b1", 1725),
    ("unet/diffusion_pytorch_model.safetensors",
     "a9cb7932239b22d318f20d80c0062be5f06c9e96b620d3719db49b31f23927cf", 1263018648),
    ("vae/config.json",
     "ad96f19ac8241278e5a472fe8bfec939bc80addea71c17f2501019b712cda23d", 635),
    ("vae/diffusion_pytorch_model.safetensors",
     "d7956d561b1efbd861ad9b03fd8f01510f9e87eddc07bdfd20837009433f6ee5", 9793292),
))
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

# Real-ESRGAN general x4 v3 (SRVGGNetCompact, 4.9 MB): makes textures and skies 4 times bigger without blur.
UPSCALER = Pin("realesr-general-x4v3.pth",
               "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth",
               "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292", 4885111, "BSD-3-Clause")

TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
TORCH = "torch==2.14.1"
VENV_PACKAGES = ("transformers==4.46.3", "einops==0.7.0", "omegaconf==2.3.0", "huggingface_hub==0.36.2",
                 "diffusers==0.33.1", "trimesh==4.5.3", "scikit-image==0.25.2", "imageio==2.38.0", "Pillow>=10.1",
                 "numpy>=1.26", "xatlas==0.0.9", "fast-simplification==0.2.0")
