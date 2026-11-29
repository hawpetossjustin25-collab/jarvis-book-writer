"""Finds the Game Studio apps and the game project on this computer (Windows laptop or Linux)."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

APPS = ("godot", "blender", "krita", "material_maker")
LABELS = {"godot": "Godot 4.8 Game Studio", "blender": "Blender", "krita": "Krita", "material_maker": "Material Maker"}
ENV = {"godot": "JARVIS_GODOT", "blender": "JARVIS_BLENDER", "krita": "JARVIS_KRITA",
       "material_maker": "JARVIS_MATERIAL_MAKER"}
# Most specific first: the console Godot prints to the terminal, the plain one doesn't.
GLOBS = {
    "godot": ["GameDev/Tools/Godot/versions/4.8*/Godot_v4.8*_win64_console.exe",
              "GameDev/Tools/Godot/versions/4.8*/Godot_v4.8*_win64.exe", "tools/godot48/godot", "tools/godot/godot"],
    "blender": ["GameDev/Tools/Blender/*/blender.exe", "GameDev/Tools/Blender/blender.exe",
                "tools/blender/blender-*/blender"],
    "krita": ["GameDev/Tools/Krita/*/bin/krita.exe", "GameDev/Tools/Krita/bin/krita.exe", "tools/krita/*.AppImage"],
    "material_maker": ["GameDev/Tools/MaterialMaker/*/material_maker.exe", "GameDev/Tools/MaterialMaker/material_maker.exe",
                       "tools/mm/*/material_maker.x86_64"],
}
NAMES = {"godot": ["godot"], "blender": ["blender"], "krita": ["krita"], "material_maker": ["material_maker"]}
PROJECTS = ("GameDev/GameStudioFoundation", "repos/GameStudioFoundation")


def find_app(app: str, home: Optional[Path] = None) -> Optional[str]:
    if app not in APPS:
        raise ValueError(f"unknown app {app!r}; one of {', '.join(APPS)}")
    home = Path(home) if home else Path.home()
    candidates = [os.environ.get(ENV[app])]
    for g in GLOBS[app]:
        candidates += [str(p) for p in sorted(home.glob(g), reverse=True)]
    candidates += [shutil.which(n) for n in NAMES[app]]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def find_project(home: Optional[Path] = None) -> Optional[Path]:
    env = os.environ.get("JARVIS_GAME_PROJECT")
    if env and (Path(env) / "project.godot").is_file():
        return Path(env)
    home = Path(home) if home else Path.home()
    return next((home / p for p in PROJECTS if (home / p / "project.godot").is_file()), None)


def inventory(home: Optional[Path] = None) -> dict:
    project = find_project(home)
    return {"apps": {a: {"label": LABELS[a], "path": find_app(a, home)} for a in APPS},
            "project": str(project) if project else None, "platform": sys.platform}
