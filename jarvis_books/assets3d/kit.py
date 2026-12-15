"""The asset kit: installs the free picture maker (SDXS) and TripoSR into JarvisBooks\\assets3d, and makes pictures,
3D models and terrain for a game. Everything runs on the CPU in the kit's own Python, started with argument lists (no
shell), and every download is checked against its pinned SHA-256 before it is used."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assets3d import pins, prompts
from jarvis_books.writer.pipeline import Cancelled

WINDOWS = sys.platform.startswith("win")
WORKER = Path(__file__).with_name("worker.py")
IMAGE_TIMEOUT_S = 15 * 60
MODEL_TIMEOUT_S = 30 * 60
PIP_TIMEOUT_S = 2 * 3600
AI_LOG = "ai_assets.jsonl"
INSTALL_LOCK = threading.Lock()
CHUNK = 1 << 20

# kind -> (width, height SDXS draws, which edges wrap round so the picture tiles); the prompt's framing is in prompts.py
KINDS = {"texture": (512, 512, "xy"), "sky": (1024, 512, "x"), "heightmap": (512, 512, "none"),
         "object": (512, 512, "none"), "picture": (512, 512, "none")}
UPSCALED = ("texture", "sky", "picture")  # object pictures go to TripoSR at 512, heightmaps become a 257-point grid


@dataclass(frozen=True)
class Detail:
    tries: int  # pictures drawn per asset; the best by the worker's score is kept
    upscale: bool  # Real-ESRGAN x4 for textures, skies and pictures
    maps: bool  # normal and roughness maps beside every texture
    faces: int  # a model is cut to about this many faces (0: as TripoSR made it)
    bake: int  # a model's colour texture size (0: per-corner colours)
    grid: int  # land: squares per side


# setting asset_detail. normal is the first kit's speed; high is the default; max is for a computer with time to spare
DETAIL = {"normal": Detail(1, False, False, 0, 0, 128), "high": Detail(3, True, True, 20000, 1024, 192),
          "max": Detail(5, True, True, 40000, 2048, 256)}
LEGACY = ("sd", "models")  # the first kit's stable-diffusion.cpp and model: Windows blocked its unsigned sd-cli.exe


class AssetError(Exception):
    pass


def run_app(cmd: list, **kw) -> subprocess.CompletedProcess:
    """studio_apps.proc.run (stopping the job stops the tool), imported late: studio_apps imports this module."""
    from jarvis_books.studio_apps.proc import run
    return run(cmd, **kw)


def cancel_requested() -> bool:
    from jarvis_books.studio_apps.proc import cancel_requested as stopped
    return stopped()


def _fetch(url: str, dest: Path, progress: Callable[[int], None]) -> str:
    """Streams `url` to `dest`, returning its SHA-256."""
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:  # GitHub / Hugging Face over https
        while True:
            chunk = r.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            f.write(chunk)
            progress(len(chunk))
    return digest.hexdigest()


def _safe_unzip(archive: Path, target: Path, keep: Callable[[str], bool] = lambda name: True) -> None:
    root = target.resolve()
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            if not (target / name).resolve().is_relative_to(root):
                raise AssetError(f"{archive.name} has a file outside its folder ({name}), so it wasn't used")
        z.extractall(target, [n for n in z.namelist() if keep(n)])


class AssetKit:
    def __init__(self, home: Path, runner: Callable[..., subprocess.CompletedProcess] = run_app,
                 fetch: Callable[[str, Path, Callable[[int], None]], str] = _fetch,
                 python: str = sys.executable, windows: bool = WINDOWS, threads: Optional[int] = None,
                 detail: Callable[[], str] = lambda: "high"):
        self.root = Path(home) / "assets3d"
        self.runner, self.fetch, self.python, self.windows = runner, fetch, python, windows
        self.threads = threads or max(1, os.cpu_count() or 1)
        self.detail = detail  # Jarvis's asset_detail setting

    def level(self, detail: str = "") -> tuple[str, Detail]:
        name = (detail or self.detail() or "high").strip().lower()
        if name not in DETAIL:
            raise AssetError(f"detail is one of {', '.join(DETAIL)}")
        return name, DETAIL[name]

    # ---- where things are (JARVIS_ASSETS_PYTHON points at a Python with the packages, set up elsewhere)
    @property
    def sdxs(self) -> Path:
        return self.root / "sdxs"

    @property
    def triposr_src(self) -> Path:
        return self.root / "triposr" / "src"

    @property
    def weights(self) -> Path:
        return self.root / "triposr" / "weights"

    @property
    def venv_python(self) -> Path:
        override = os.environ.get("JARVIS_ASSETS_PYTHON")
        if override:
            return Path(override)
        venv = self.root / "venv"
        return venv / "Scripts" / "python.exe" if self.windows else venv / "bin" / "python"

    @property
    def upscaler(self) -> Path:
        return self.root / "upscaler" / pins.UPSCALER.name

    def _installed(self, part: str, version: str) -> bool:
        """The marker install() writes last: a stopped install (say, during pip) doesn't count as ready."""
        if "JARVIS_ASSETS_PYTHON" in os.environ:
            return self.venv_python.is_file()
        try:
            done = json.loads((self.root / "installed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return done.get(part) == version and done.get("torch") == pins.TORCH and self.venv_python.is_file()

    def images_ready(self) -> bool:
        return (self._installed("sdxs", pins.SDXS_REVISION)
                and all((self.sdxs / p.name).is_file() for p in pins.SDXS_FILES))

    def models_ready(self) -> bool:
        return (self._installed("triposr", pins.TRIPOSR_COMMIT) and (self.triposr_src / "tsr" / "system.py").is_file()
                and all((self.weights / p.name).is_file() for p in (*pins.TRIPOSR_WEIGHTS, pins.DINO_CONFIG)))

    def detail_ready(self) -> bool:
        """The upscaler and the model packer/baker packages (added after the first kit: an older kit needs
        assets_install once more, which keeps the big files it already has)."""
        if not self.upscaler.is_file():
            return False
        if "JARVIS_ASSETS_PYTHON" in os.environ:
            return self.venv_python.is_file()
        try:
            done = json.loads((self.root / "installed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return done.get("upscaler") == pins.UPSCALER.sha256 and done.get("packages") == list(pins.VENV_PACKAGES)

    def ready(self) -> bool:
        return self.images_ready() and self.models_ready() and self.detail_ready()

    def status(self) -> dict:
        return {"pictures": "ready" if self.images_ready() else "not installed (assets_install)",
                "3d_models": "ready" if self.models_ready() else "not installed (assets_install)",
                "detail_tools": "ready" if self.detail_ready() else "not installed (assets_install)",
                "asset_detail": self.detail(),
                "folder": str(self.root),
                "made_with": f"SDXS-512 {pins.SDXS_REVISION[:8]} with diffusers (pictures), "
                             f"TripoSR {pins.TRIPOSR_COMMIT[:8]} (3D models), Real-ESRGAN general x4 v3 (bigger textures)"}

    # ---- install
    def _download(self, pin: pins.Pin, dest: Path, progress: Callable[[float, str], None], at: float) -> None:
        """Puts the pinned file at `dest`; a file already there with the right SHA-256 is kept."""
        if dest.is_file() and dest.stat().st_size == pin.size and _sha256(dest) == pin.sha256:
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        got = [0]
        last = [0.0]

        def tick(n: int) -> None:
            if cancel_requested():
                raise Cancelled(f"stopped while downloading {pin.name}")
            got[0] += n
            if time.monotonic() - last[0] > 2:
                last[0] = time.monotonic()
                progress(at, f"Downloading {pin.name}: {got[0] // 1_000_000} of {pin.size // 1_000_000} MB")

        progress(at, f"Downloading {pin.name} ({pin.size // 1_000_000} MB)")
        if cancel_requested():
            raise Cancelled(f"stopped before downloading {pin.name}")
        try:
            digest = self.fetch(pin.url, part, tick)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise AssetError(f"{pin.name} couldn't be downloaded ({type(exc).__name__})") from None
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        if digest != pin.sha256:
            part.unlink(missing_ok=True)
            raise AssetError(f"the {pin.name} download didn't match its pinned SHA-256, so it wasn't used")
        part.replace(dest)

    def install(self, progress: Callable[[float, str], None] = lambda f, t: None, missing_only: bool = False) -> dict:
        """Downloads and checks everything (about 3.5 GB with CPU PyTorch), then builds the kit's own Python.
        One install at a time (a game build's and Justin's would write the same files); `missing_only` skips it
        when another install already finished it."""
        progress(0.01, "waiting for the other install of the picture and 3D makers")
        while not INSTALL_LOCK.acquire(timeout=0.25):
            if cancel_requested():
                raise Cancelled("stopped while waiting for the other install")
        try:
            if missing_only and self.ready():
                return {"installed": True, **self.status()}
            return self._install(progress)
        finally:
            INSTALL_LOCK.release()

    def _install(self, progress: Callable[[float, str], None]) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        cache = self.root / "downloads"
        for old in LEGACY:
            shutil.rmtree(self.root / old, ignore_errors=True)
        for i, pin in enumerate(pins.SDXS_FILES):
            self._download(pin, self.sdxs / pin.name, progress, 0.05 + 0.3 * i / len(pins.SDXS_FILES))
        self._download(pins.TRIPOSR_CODE, cache / pins.TRIPOSR_CODE.name, progress, 0.4)
        code = self.root / "triposr" / "code.new"
        shutil.rmtree(code, ignore_errors=True)
        top = f"TripoSR-{pins.TRIPOSR_COMMIT}/"
        _safe_unzip(cache / pins.TRIPOSR_CODE.name, code,
                    lambda n: n.startswith((top + "tsr/", top + "LICENSE")))
        shutil.rmtree(self.triposr_src, ignore_errors=True)
        (code / top).replace(self.triposr_src)
        shutil.rmtree(code, ignore_errors=True)
        for i, pin in enumerate((*pins.TRIPOSR_WEIGHTS, pins.DINO_CONFIG)):
            self._download(pin, self.weights / pin.name, progress, 0.45 + 0.1 * i)
        self._download(pins.UPSCALER, self.upscaler, progress, 0.72)
        progress(0.75, "Setting up the picture and 3D makers' own Python (CPU PyTorch)")
        if "JARVIS_ASSETS_PYTHON" not in os.environ:
            venv = self.root / "venv"
            # every time: on a venv left by a stopped install it puts pip back, on a good one it changes nothing
            self._run([self.python, "-m", "venv", str(venv)], 600, "making the kit's Python")
            self._run([str(self.venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                       "--index-url", pins.TORCH_INDEX, pins.TORCH], PIP_TIMEOUT_S, "installing CPU PyTorch")
            self._run([str(self.venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                       *pins.VENV_PACKAGES], PIP_TIMEOUT_S, "installing the kit's packages")
        shutil.rmtree(cache, ignore_errors=True)
        (self.root / "installed.json").write_text(json.dumps({
            "sdxs": pins.SDXS_REVISION, "triposr": pins.TRIPOSR_COMMIT, "torch": pins.TORCH,
            "upscaler": pins.UPSCALER.sha256, "packages": list(pins.VENV_PACKAGES)}, indent=1), encoding="utf-8")
        progress(1.0, "Pictures and 3D models are ready")
        return {"installed": True, **self.status()}

    # ---- making things
    def _run(self, cmd: list, timeout: int, what: str, check: bool = True) -> subprocess.CompletedProcess:
        try:
            proc = self.runner([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if self.windows else 0)
        except subprocess.TimeoutExpired:
            raise AssetError(f"{what} didn't finish within {timeout // 60} minutes") from None
        if check and proc.returncode != 0:
            tail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-800:]
            raise AssetError(f"{what} failed (code {proc.returncode}): {tail}")
        return proc

    def _need_detail(self, level: Detail) -> None:
        if (level.upscale or level.bake or level.faces) and not self.detail_ready():
            raise AssetError("the detail tools (upscaler, model texture baker) aren't installed yet (assets_install), "
                             "or use detail=normal")

    def image(self, prompt: str, out: Path, kind: str = "picture", seed: int = -1, details: str = "",
              style: str = "", detail: str = "") -> dict:
        """One picture from an asset brief: `prompt` is the subject, `details` its materials, small parts and colours
        (most important first), `style` the game's look. The detail level decides tries, upscaling and maps."""
        if kind not in KINDS:
            raise AssetError(f"kind is one of {', '.join(KINDS)}")
        if not (prompt or "").strip():
            raise AssetError("say what the picture should show")
        if not self.images_ready():
            raise AssetError("the picture maker isn't installed yet (assets_install)")
        name, level = self.level(detail)
        w, h, tile = KINDS[kind]
        upscale = level.upscale and kind in UPSCALED
        maps = level.maps and kind == "texture"
        if upscale:
            self._need_detail(level)
        try:
            text, keep = prompts.build(kind, prompt, details, style)
        except ValueError as exc:
            raise AssetError(str(exc)) from None
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        made = self._worker(["image", "--model", self.sdxs, f"--prompt={text}", "--out", out, "--width", w,
                             "--height", h, "--tile", tile, "--seed", int(seed), "--threads", self.threads,
                             "--kind", kind, "--keep", keep, "--tries", level.tries,
                             *(["--upscale", self.upscaler] if upscale else []), *(["--maps"] if maps else [])],
                            IMAGE_TIMEOUT_S * level.tries, "making the picture")
        if not out.is_file():
            raise AssetError("the picture maker finished without saving a picture")
        size = made.get("size") or [w, h]
        result = {"ok": True, "picture": str(out), "kind": kind, "size": f"{size[0]}x{size[1]}",
                  "prompt": made.get("prompt", text), "seed": made.get("seed"), "detail": name,
                  "upscaled": bool(made.get("upscaled"))}
        if made.get("dropped"):
            result["dropped"] = made["dropped"]  # past CLIP's 77 word pieces: the picture maker never read them
        if level.tries > 1 and made.get("seeds"):
            result["tries"] = [{"seed": s, "score": sc} for s, sc in zip(made["seeds"], made.get("scores", []))]
        if made.get("maps"):
            result["maps"] = {k: str(v) for k, v in made["maps"].items()}
        else:  # maps from an earlier picture here would put its bumps on this one (terrain picks them up)
            for suffix in ("_normal.png", "_rough.png"):
                out.with_name(out.stem + suffix).unlink(missing_ok=True)
        return result

    def _need_models(self) -> None:
        if not self.models_ready():
            raise AssetError("the 3D model maker isn't installed yet (assets_install)")

    def _worker(self, args: list, timeout: int, what: str) -> dict:
        proc = self._run([self.venv_python, WORKER, *args], timeout, what, check=False)
        last = next((line for line in reversed((proc.stdout or "").splitlines()) if line.startswith("{")), "")
        try:
            result = json.loads(last)
        except json.JSONDecodeError:
            raise AssetError(f"{what} failed: {((proc.stdout or '') + (proc.stderr or '')).strip()[-800:]}") from None
        if not result.get("ok"):
            raise AssetError(f"{what} failed: {result.get('error')}")
        return result

    def model(self, image: Path, out: Path, height: float = 2.0, resolution: int = 160, detail: str = "") -> dict:
        if not Path(image).is_file():
            raise AssetError(f"there's no picture at {image}")
        if not 0.05 <= float(height) <= 500:
            raise AssetError("height is in metres, from 0.05 to 500")
        self._need_models()
        name, level = self.level(detail)
        self._need_detail(level)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        made = self._worker(["model", "--src", self.triposr_src, "--weights", self.weights, "--image", image,
                             "--out", out, "--height", float(height), "--resolution", int(resolution),
                             "--faces", level.faces, "--bake", level.bake], MODEL_TIMEOUT_S, "making the 3D model")
        return {**made, "detail": name}

    def terrain(self, heightmap: Path, texture: Path, out: Path, size: float = 200.0, height: float = 20.0,
                tile: float = 16.0, detail: str = "", normal: Optional[Path] = None) -> dict:
        """Land from a heightmap and a ground texture; the texture's normal map (made beside it at high detail, or
        given) goes on the land's material too."""
        for p in (heightmap, texture):
            if not Path(p).is_file():
                raise AssetError(f"there's no picture at {p}")
        self._need_models()
        name, level = self.level(detail)
        if normal is None:
            beside = Path(texture).with_name(Path(texture).stem + "_normal.png")
            normal = beside if beside.is_file() else None
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        made = self._worker(["terrain", "--heightmap", heightmap, "--texture", texture, "--out", out,
                             "--size", float(size), "--height", float(height), "--tile", float(tile),
                             "--grid", level.grid, *(["--normal", normal] if normal else [])],
                            MODEL_TIMEOUT_S, "making the terrain")
        return {**made, "detail": name}


def record(game: Path, made: str, prompt: str, files: list[str], tool: str, how: Optional[dict] = None) -> None:
    """One line per AI-made file in the game folder, for Valve's AI-content question; `how` keeps the detail level,
    seeds and scores so a picture can be made again."""
    line = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "made": made, "prompt": prompt, "files": files, "tool": tool}
    if how:
        line["how"] = how
    with open(Path(game) / AI_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def ai_made(game: Path) -> list[dict]:
    path = Path(game) / AI_LOG
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()
