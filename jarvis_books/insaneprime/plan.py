"""The next steps for a game, read from the workspace itself: what's still a placeholder in the design, the art and
the Godot project, in the order a game is made (design, art, godot, test). No guessing: every step names the file
or folder it was found from, and the lesson that explains how to do it."""
from __future__ import annotations

from jarvis_books.insaneprime import drafts
from jarvis_books.insaneprime.workspace import GameProject, activity

STAGES = ("design", "art", "godot", "test")
BRIEF_PLACEHOLDERS = {"Player": "Who the player is and what they do most of the time.",
                      "World": "Where the game happens.", "Goal": "What the player is trying to reach.",
                      "Idea": "Not written yet."}
STORY_PLACEHOLDER = "Write the story here, or ask Jarvis to draft it from the brief."


def _files(project: GameProject, rel: str, *exts: str) -> list[str]:
    folder = project.root / rel
    if not folder.is_dir():
        return []
    return sorted(str(f.relative_to(project.root)).replace("\\", "/") for f in folder.rglob("*")
                  if f.is_file() and (not exts or f.suffix.lower() in exts))


def _read(project: GameProject, rel: str) -> str:
    f = project.root / rel
    return f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""


def steps(project: GameProject) -> list[dict]:
    out: list[dict] = []

    def add(stage: str, title: str, found: str, lesson: str) -> None:
        out.append({"stage": stage, "title": title, "found": found, "lesson": lesson})

    brief = _read(project, "design/brief.md")
    for section, placeholder in BRIEF_PLACEHOLDERS.items():
        if placeholder in brief:
            add("design", f"Write the brief's {section.lower()} section", "design/brief.md", "design")
    if STORY_PLACEHOLDER in _read(project, "design/story.md"):
        add("design", "Write the story", "design/story.md", "design")
    if not _files(project, "design/characters", ".md"):
        add("design", "Describe the main character", "design/characters/ is empty", "design")
    if not _files(project, "design/quests", ".md"):
        add("design", "Plan the first quest", "design/quests/ is empty", "design")
    if not _files(project, "assets/source/blender", ".blend"):
        add("art", "Model the player in Blender", "assets/source/blender/ has no .blend file", "models")
    if not _files(project, "assets/export/models", ".glb", ".gltf", ".fbx", ".obj"):
        add("art", "Export the player model as .glb", "assets/export/models/ is empty", "models")
    if not _files(project, "assets/source/krita") and not _files(project, "assets/export/textures"):
        add("art", "Paint a texture or the HUD in Krita", "no Krita files or textures yet", "textures")
    if not _files(project, "assets/source/material_maker", ".ptex") and not _files(project, "assets/export/materials"):
        add("art", "Make a floor material in Material Maker", "no materials yet", "textures")
    scene = _read(project, "game/scenes/main.tscn")
    if "CapsuleMesh_player" in scene:
        add("godot", "Replace the placeholder capsule with the player model", "game/scenes/main.tscn", "scenes")
    if not _files(project, "game/assets", ".glb", ".gltf", ".fbx", ".obj", ".png", ".jpg", ".tres"):
        add("godot", "Copy the exported art into game/assets", "game/assets/ is empty", "models")
    if len(_files(project, "game/scenes", ".tscn")) < 2:
        add("godot", "Build the first level as its own scene", "game/scenes/ only has main.tscn", "scenes")
    checks = [e for e in activity(project.root, 200) if e.get("action") == "check_game"]
    if not checks or not checks[-1].get("ok"):
        add("test", "Check the game loads in Godot" + (" (the last check failed)" if checks else ""),
            "notes/activity.jsonl", "testing")
    return out


def plan(project: GameProject) -> dict:
    have = {t["title"].lower() for t in drafts.tasks(project) if not t.get("done")}
    todo = [s for s in steps(project) if s["title"].lower() not in have]
    return {"game": project.name, "steps": todo, "open_tasks": [t for t in drafts.tasks(project) if not t.get("done")],
            "stages": {s: sum(1 for x in todo if x["stage"] == s) for s in STAGES}}


def save_plan(project: GameProject) -> dict:
    added = [drafts.add_task(project, s["title"], s["stage"]) for s in plan(project)["steps"]]
    return {"added": len(added), "tasks": drafts.tasks(project)}
