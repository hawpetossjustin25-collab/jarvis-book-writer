"""Krita and Material Maker from the command line: Krita exports .kra paintings to PNG for menus and the HUD;
Material Maker renders .ptex materials to Godot texture maps (albedo, ORM, normal, emission, height)."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from jarvis_books.studio_apps.proc import run as run_app

MM_TARGET = "Godot/Godot 4 Standard"
MM_MAPS = ("albedo", "orm", "normal", "emission", "heightmap")
KRITA_OUT = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")


class PaintError(Exception):
    pass


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform.startswith("win") else 0
    try:
        return run_app(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=flags)
    except subprocess.TimeoutExpired:
        raise PaintError(f"{Path(cmd[0]).name} didn't finish within {timeout} seconds")


def _stamp(p: Path) -> Optional[tuple[int, int]]:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")


class KritaControl:
    def __init__(self, exe: Optional[str]):
        self.exe = exe

    def export(self, source: str, out: str) -> dict:
        if not self.exe:
            raise PaintError("Krita wasn't found on this computer")
        if not Path(source).is_file():
            raise PaintError(f"no such file: {source}")
        if not out.lower().endswith(KRITA_OUT):
            raise PaintError(f"Krita can export to {', '.join(KRITA_OUT)}")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        before = _stamp(Path(out))
        proc = _run([self.exe, str(source), "--export", "--export-filename", str(out)], 300)
        ok = Path(out).is_file() and _stamp(Path(out)) != before  # an old picture left in place is not an export
        return {"ok": ok, "file": out, "exit": proc.returncode, "error": "" if ok else (proc.stderr or proc.stdout)[-800:]}

    def open(self, source: str = "") -> dict:
        if not self.exe:
            raise PaintError("Krita wasn't found on this computer")
        subprocess.Popen([self.exe] + ([source] if source else []), close_fds=True)
        return {"ok": True, "opened": "Krita"}


def _texture_name(stem: str) -> str:
    """A file name as a texture name. Changed names get a short tag of the original, so 'Cave Rock' and
    'Cave_Rock' never write over each other's maps, and the same file always gets the same name."""
    if NAME.match(stem):
        return stem
    clean = re.sub(r"[^A-Za-z0-9_\-]+", "_", stem).strip("_-")[:55] or "texture"
    return f"{clean}_{hashlib.sha1(stem.encode('utf-8')).hexdigest()[:6]}"


class MaterialMakerControl:
    def __init__(self, exe: Optional[str]):
        self.exe = exe

    def export(self, source: str, out_dir: str, name: str = "", size: int = 1024) -> dict:
        """Renders a .ptex to <out_dir>/<name>_<map>.png for every map Material Maker makes."""
        if not self.exe:
            raise PaintError("Material Maker wasn't found on this computer")
        src = Path(source)
        if src.suffix != ".ptex" or not src.is_file():
            raise PaintError(f"no such .ptex: {source}")
        if size not in (256, 512, 1024, 2048, 4096):
            raise PaintError("size is 256, 512, 1024, 2048 or 4096")
        name = name or _texture_name(src.stem)
        if not NAME.match(name):
            raise PaintError("the texture name is letters, digits, - and _ (no folders)")
        dest = Path(out_dir)
        with tempfile.TemporaryDirectory(prefix="jarvis-mm-") as tmp:
            proc = _run([self.exe, "--export", "-t", MM_TARGET, "-o", tmp, "--size", str(size), str(src)], 900)
            made = []
            for m in MM_MAPS:
                found = sorted(Path(tmp).glob(f"*_{m}.png"))
                if found:
                    dest.mkdir(parents=True, exist_ok=True)
                    made.append(str(shutil.copyfile(found[0], dest / f"{name}_{m}.png")))
        ok = any(p.endswith("_albedo.png") for p in made)
        return {"ok": ok, "files": made, "exit": proc.returncode,
                "error": "" if ok else f"no albedo map was made: {(proc.stderr or proc.stdout)[-800:]}"}

    def open(self, source: str = "") -> dict:
        if not self.exe:
            raise PaintError("Material Maker wasn't found on this computer")
        subprocess.Popen([self.exe] + ([source] if source else []), close_fds=True)
        return {"ok": True, "opened": "Material Maker"}
