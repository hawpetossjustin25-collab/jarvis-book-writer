"""The asset kit: installs the free picture maker and TripoSR into JarvisBooks\\assets3d, and makes pictures, 3D
models and terrain for a game. Everything runs on the CPU with argument lists (no shell), and every download is
checked against its pinned SHA-256 before it is used."""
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
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assets3d import pins
from jarvis_books.writer.pipeline import Cancelled

WINDOWS = sys.platform.startswith("win")
WORKER = Path(__file__).with_name("worker.py")
IMAGE_TIMEOUT_S = 15 * 60
MODEL_TIMEOUT_S = 30 * 60
PIP_TIMEOUT_S = 2 * 3600
AI_LOG = "ai_assets.jsonl"
INSTALL_LOCK = threading.Lock()
CHUNK = 1 << 20

# kind -> (width, height, sd-cli flags, how the prompt is wrapped)
KINDS = {
    "texture": (512, 512, ["--circular"], "seamless tileable {p} texture, top-down, flat even lighting, game asset"),
    "sky": (1024, 512, ["--circularx"], "panoramic sky, {p}, wide horizon, game skybox"),
    "heightmap": (512, 512, [], "grayscale heightmap of {p}, top-down, smooth gradients, black is low, white is high"),
    "object": (512, 512, [], "{p}, single object, centred, full view, three-quarter view, plain white background, "
                             "3d game asset"),
    "picture": (512, 512, [], "{p}"),
}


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
                 python: str = sys.executable, windows: bool = WINDOWS, threads: Optional[int] = None):
        self.root = Path(home) / "assets3d"
        self.runner, self.fetch, self.python, self.windows = runner, fetch, python, windows
        self.threads = threads or max(1, os.cpu_count() or 1)

    # ---- where things are (JARVIS_SD_CLI / JARVIS_ASSETS_PYTHON point at copies built elsewhere)
    @property
    def sd_cli(self) -> Path:
        override = os.environ.get("JARVIS_SD_CLI")
        return Path(override) if override else self.root / "sd" / ("sd-cli.exe" if self.windows else "sd-cli")

    @property
    def sdxs(self) -> Path:
        return self.root / "models" / pins.SDXS.name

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

    def images_ready(self) -> bool:
        return self.sd_cli.is_file() and self.sdxs.is_file()

    def _installed(self) -> bool:
        """The marker install() writes last: a stopped install (say, during pip) doesn't count as ready."""
        try:
            done = json.loads((self.root / "installed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return done.get("triposr") == pins.TRIPOSR_COMMIT and done.get("torch") == pins.TORCH

    def models_ready(self) -> bool:
        python_ok = "JARVIS_ASSETS_PYTHON" in os.environ or self._installed()
        return (python_ok and self.venv_python.is_file() and (self.triposr_src / "tsr" / "system.py").is_file()
                and all((self.weights / p.name).is_file() for p in (*pins.TRIPOSR_WEIGHTS, pins.DINO_CONFIG)))

    def status(self) -> dict:
        return {"pictures": "ready" if self.images_ready() else "not installed (assets_install)",
                "3d_models": "ready" if self.models_ready() else "not installed (assets_install)",
                "folder": str(self.root),
                "made_with": f"stable-diffusion.cpp {pins.SD_TAG} + SDXS-512 (pictures), "
                             f"TripoSR {pins.TRIPOSR_COMMIT[:8]} (3D models)"}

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
        """Downloads and checks everything (about 2.6 GB plus CPU PyTorch), then builds TripoSR's own Python.
        One install at a time (a game build's and Justin's would write the same files); `missing_only` skips it
        when another install already finished it."""
        progress(0.01, "waiting for the other install of the picture and 3D makers")
        while not INSTALL_LOCK.acquire(timeout=0.25):
            if cancel_requested():
                raise Cancelled("stopped while waiting for the other install")
        try:
            if missing_only and self.images_ready() and self.models_ready():
                return {"installed": True, **self.status()}
            return self._install(progress)
        finally:
            INSTALL_LOCK.release()

    def _install(self, progress: Callable[[float, str], None]) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "installed.json").unlink(missing_ok=True)
        cache = self.root / "downloads"
        build = pins.SD_BUILDS[self.windows]
        self._download(build, cache / build.name, progress, 0.05)
        sd_dir = self.root / "sd"
        new = self.root / "sd.new"
        shutil.rmtree(new, ignore_errors=True)
        _safe_unzip(cache / build.name, new)
        name = "sd-cli.exe" if self.windows else "sd-cli"
        exe = next(new.rglob(name), None)
        if exe is None:
            shutil.rmtree(new, ignore_errors=True)
            raise AssetError(f"the stable-diffusion.cpp download has no {name}")
        shutil.rmtree(sd_dir, ignore_errors=True)
        exe.parent.replace(sd_dir)
        shutil.rmtree(new, ignore_errors=True)
        if not self.windows:
            (sd_dir / name).chmod(0o755)
        self._download(pins.SDXS, self.sdxs, progress, 0.15)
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
        progress(0.75, "Setting up TripoSR's own Python (CPU PyTorch)")
        if "JARVIS_ASSETS_PYTHON" not in os.environ:
            venv = self.root / "venv"
            # every time: on a venv left by a stopped install it puts pip back, on a good one it changes nothing
            self._run([self.python, "-m", "venv", str(venv)], 600, "making TripoSR's Python")
            self._run([str(self.venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                       "--index-url", pins.TORCH_INDEX, pins.TORCH], PIP_TIMEOUT_S, "installing CPU PyTorch")
            self._run([str(self.venv_python), "-m", "pip", "install", "--disable-pip-version-check", "-q",
                       *pins.VENV_PACKAGES], PIP_TIMEOUT_S, "installing TripoSR's packages")
        shutil.rmtree(cache, ignore_errors=True)
        (self.root / "installed.json").write_text(json.dumps({
            "sd": pins.SD_TAG, "sdxs": pins.SDXS.sha256, "triposr": pins.TRIPOSR_COMMIT, "torch": pins.TORCH,
            "packages": list(pins.VENV_PACKAGES)}, indent=1), encoding="utf-8")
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

    def image(self, prompt: str, out: Path, kind: str = "picture", seed: int = -1) -> dict:
        if kind not in KINDS:
            raise AssetError(f"kind is one of {', '.join(KINDS)}")
        if not (prompt or "").strip():
            raise AssetError("say what the picture should show")
        if not self.images_ready():
            raise AssetError("the picture maker isn't installed yet (assets_install)")
        w, h, flags, wrap = KINDS[kind]
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        text = wrap.format(p=prompt.strip())
        self._run([self.sd_cli, "-m", self.sdxs, "--cfg-scale", "1", "--steps", "1", "-t", self.threads,
                   "-W", w, "-H", h, "--seed", int(seed), *flags, "-p", text, "-o", out],
                  IMAGE_TIMEOUT_S, "making the picture")
        if not out.is_file():
            raise AssetError("the picture maker finished without saving a picture")
        return {"ok": True, "picture": str(out), "kind": kind, "size": f"{w}x{h}", "prompt": text}

    def _worker(self, args: list, timeout: int, what: str) -> dict:
        if not self.models_ready():
            raise AssetError("the 3D model maker isn't installed yet (assets_install)")
        proc = self._run([self.venv_python, WORKER, *args], timeout, what, check=False)
        last = next((line for line in reversed((proc.stdout or "").splitlines()) if line.startswith("{")), "")
        try:
            result = json.loads(last)
        except json.JSONDecodeError:
            raise AssetError(f"{what} failed: {((proc.stdout or '') + (proc.stderr or '')).strip()[-800:]}") from None
        if not result.get("ok"):
            raise AssetError(f"{what} failed: {result.get('error')}")
        return result

    def model(self, image: Path, out: Path, height: float = 2.0, resolution: int = 160) -> dict:
        if not Path(image).is_file():
            raise AssetError(f"there's no picture at {image}")
        if not 0.05 <= float(height) <= 500:
            raise AssetError("height is in metres, from 0.05 to 500")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        return self._worker(["model", "--src", self.triposr_src, "--weights", self.weights, "--image", image,
                             "--out", out, "--height", float(height), "--resolution", int(resolution)],
                            MODEL_TIMEOUT_S, "making the 3D model")

    def terrain(self, heightmap: Path, texture: Path, out: Path, size: float = 200.0, height: float = 20.0,
                tile: float = 16.0) -> dict:
        for p in (heightmap, texture):
            if not Path(p).is_file():
                raise AssetError(f"there's no picture at {p}")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        return self._worker(["terrain", "--heightmap", heightmap, "--texture", texture, "--out", out,
                             "--size", float(size), "--height", float(height), "--tile", float(tile)],
                            MODEL_TIMEOUT_S, "making the terrain")


def record(game: Path, made: str, prompt: str, files: list[str], tool: str) -> None:
    """One line per AI-made file in the game folder, for Valve's AI-content question."""
    line = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "made": made, "prompt": prompt, "files": files, "tool": tool}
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
