"""Rendering a film: Godot's movie recorder (--write-movie) turns each shot scene into an .avi at the film's frame
rate, and FFmpeg joins the shots into one .mp4. Godot draws with OpenGL, so it works without a graphics card."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.films.project import FPS, SIZE, FilmError, read_film, shots

SHOT_TIMEOUT_S = 1800
JOIN_TIMEOUT_S = 1800
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _display_prefix() -> list[str]:
    """Linux without a screen draws into a virtual one (xvfb-run); Windows and a desktop need nothing."""
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        return ["xvfb-run", "-a"]
    return []


def render_shot(godot: str, project: Path, scene: str, out: Path, seconds: float, fps: int = FPS,
                size: tuple = SIZE, timeout: int = SHOT_TIMEOUT_S, run: Callable = subprocess.run) -> dict:
    """Renders one shot scene to out (.avi). ok only when Godot exits cleanly and wrote a non-empty video."""
    if not godot:
        return {"ok": False, "scene": scene, "error": "Godot 4.8 wasn't found on this computer"}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    frames = max(1, round(float(seconds) * int(fps)))
    args = _display_prefix() + [godot, "--path", str(project), "--rendering-driver", "opengl3",
                                "--write-movie", str(out), "--fixed-fps", str(int(fps)), "--quit-after",
                                str(frames), "--resolution", f"{int(size[0])}x{int(size[1])}", scene]
    try:
        proc = run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"ok": False, "scene": scene, "error": f"Godot took longer than {timeout} s"}
    except OSError as exc:
        return {"ok": False, "scene": scene, "error": f"Godot couldn't start: {exc}"}
    text = (proc.stdout or "") + (proc.stderr or "")
    errors = [ln.strip() for ln in text.splitlines()
              if ln.lstrip().startswith(("SCRIPT ERROR", "ERROR: Failed to load", "Parse Error"))][:10]
    made = out.is_file() and out.stat().st_size > 0
    ok = proc.returncode == 0 and made and not errors
    result = {"ok": ok, "scene": scene, "file": str(out), "frames": frames, "seconds": float(seconds)}
    if not ok:
        result["error"] = ("; ".join(errors) or (f"Godot exited with code {proc.returncode}" if proc.returncode
                                                 else "Godot wrote no video") + f": {text[-600:]}")
    return result


def assemble(ffmpeg: Optional[str], clips: list[Path], out: Path, timeout: int = JOIN_TIMEOUT_S,
             run: Callable = subprocess.run) -> dict:
    """Joins the shot videos in order into one H.264 .mp4."""
    if not ffmpeg:
        return {"ok": False, "error": "FFmpeg wasn't found, so the shots can't be joined into one video"}
    if not clips:
        return {"ok": False, "error": "there are no rendered shots to join"}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "shots.txt"
        listing.write_text("".join("file '{}'\n".format(str(Path(c).resolve()).replace("'", "'\\''"))
                                   for c in clips), encoding="utf-8")
        args = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-c:a", "aac", str(out)]
        try:
            proc = run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        except (subprocess.TimeoutExpired, OSError) as exc:
            return {"ok": False, "error": f"FFmpeg failed: {exc}"}
    if proc.returncode or not out.is_file() or out.stat().st_size == 0:
        return {"ok": False, "error": f"FFmpeg couldn't join the shots: {(proc.stderr or '')[-600:]}"}
    return {"ok": True, "file": str(out), "shots": len(clips)}


def render_film(godot: str, ffmpeg: Optional[str], project: Path, only: str = "",
                cancel: Optional[Callable[[], bool]] = None, render: Callable = render_shot,
                join: Callable = assemble) -> dict:
    """Renders every shot in film.json (or just `only`, a scene path or name) into renders/, then joins a full
    render into renders/<title>.mp4."""
    project = Path(project)
    film = read_film(project)
    todo = shots(project)
    if only:
        want = only if only.startswith("res://") else f"res://shots/{Path(only).stem}.tscn"
        todo = [s for s in todo if s["scene"] == want]
        if not todo:
            raise FilmError(f"{only} isn't one of the film's shots in film.json")
    elif len(todo) != len(film.get("shots") or []):
        raise FilmError("film.json lists shots whose scene is missing or that have no seconds; fix them before "
                        "rendering the whole film")
    if not todo:
        raise FilmError("film.json lists no shots with a scene and seconds")
    fps = int(film.get("fps") or FPS)
    res = film.get("resolution") or SIZE
    size = (int(res[0]), int(res[1])) if isinstance(res, (list, tuple)) and len(res) == 2 else SIZE
    results = []
    for shot in todo:
        if cancel and cancel():
            break
        out = project / "renders" / f"{shot['index']:03d}_{Path(shot['scene']).stem}.avi"
        results.append(render(godot, project, shot["scene"], out, shot["seconds"], fps=fps, size=size))
    failed = [r for r in results if not r["ok"]]
    out = {"ok": not failed and len(results) == len(todo), "shots": results, "failed": len(failed)}
    if out["ok"] and not only:
        out["video"] = join(ffmpeg, [Path(r["file"]) for r in results], project / "renders" / f"{film['title']}.mp4")
        out["ok"] = out["video"]["ok"]
    return out
