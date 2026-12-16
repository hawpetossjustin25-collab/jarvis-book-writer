"""OpenClaw makes a whole game in stages. Each stage is its own OpenClaw turn in one session per game, so a game is
never held to one turn's time limit, Justin hears after every stage, and Jarvis itself opens the finished game in
headless Godot and hands any failure back to OpenClaw until it opens."""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from jarvis_books.assets3d.kit import AssetError, AssetKit
from jarvis_books.openclaw import NAME as STUDIO
from jarvis_books.insaneprime.workspace import InsanePrimeError, StudioHub, check_name, log_activity
from jarvis_books.openclaw.manager import OpenClawError
from jarvis_books.studio_apps.api import slug
from jarvis_books.studio_apps.proc import cancelling
from jarvis_books.writer.pipeline import Cancelled

MAX_OBJECTS = 8
MAX_TEXTURES = 6
PLAN = "design/assets.json"
STILL_FIXING_EVERY = 5
SAY_CHARS = 700
NEW_GAME = re.compile(r"\b(make|build|create|design)\s+(?:me\s+|us\s+)?(?:a|an)\s+(?:new\s+)?"
                      r"(?:[\w'\-]+\s+){0,6}?(?:video\s*)?game\b(?!['’])"
                      r"(?!\s*(?:plan|night|show|list|board|card|idea)s?\b)", re.I)
_CALLED = re.compile(r"\b(?:called|named|titled)\s+[\"'“]?([A-Za-z0-9][^\"'”.,!?\n]{0,40})", re.I)
_ABOUT = re.compile(r"\b(?:about|where|with)\s+(.+)", re.I)
_FILLER = {"a", "an", "the", "me", "us", "my", "some", "small", "little", "simple", "new", "game", "video", "make",
           "build", "create", "design", "please", "openclaw", "open", "claw", "where", "you", "that", "and", "of"}


def is_new_game(text: str) -> bool:
    """'make me a racing game', 'OpenClaw, build a small game about cats'; not 'make the game's jump higher'."""
    return bool(NEW_GAME.search(text or ""))


def game_name(idea: str, taken: Callable[[str], bool]) -> str:
    """A folder-safe name from the idea ('called X' wins, else a few words of what it's about), made unique."""
    m = _CALLED.search(idea or "")
    if m:
        base = m.group(1).strip()
    else:
        about = _ABOUT.search(idea or "")
        words = [w for w in re.findall(r"[A-Za-z0-9']+", about.group(1) if about else idea or "")
                 if w.lower() not in _FILLER][:3]
        base = " ".join(w.capitalize() for w in words)
    base = re.sub(r"[^A-Za-z0-9 _\-'&!,]", "", base).strip(" .,'") or "Zubzero Game"
    try:
        base = check_name(base[:56].strip())
    except InsanePrimeError:
        base = "Zubzero Game"
    name, n = base, 2
    while taken(name):
        name, n = f"{base} {n}", n + 1
    return name


@dataclass(frozen=True)
class Stage:
    key: str
    title: str
    prompt: str


START = ("You are making a new game for Justin with Jarvis's tools (look each one up with jarvis_find_tools before "
         "using it). The game is '{name}': its InsanePrime folder is {root} and its Godot 4.8 project is {game}. "
         "Every Godot, Blender, Krita and Material Maker tool takes game='{name}', and relative paths are inside the "
         "Godot project (res://). studio_guide explains each app's settings. Every game is a 3D game (Node3D, "
         "Camera3D, 3D models), whatever the idea. Justin's idea: {idea}\n\n")
STAGES = (
    Stage("design", "the design",
          START + "Stage 1, the design: pick the genre, the player, the controls (keyboard and gamepad), the goal, "
          "how you win and lose, and 3 to 6 objects or characters. Keep it small enough to finish today. Save it as "
          "design/brief.md with insaneprime_propose_change then insaneprime_apply_change (game='{name}'). Answer "
          "with the design in at most 6 lines."),
    Stage("assets", "the land, city and assets",
          "Stage 2, the land, city and assets: write the asset plan, and Jarvis then makes every asset in it on this "
          "computer with the free picture and 3D makers, outside your turns (each 3D model takes minutes). Answer "
          "with only the plan (Jarvis saves it as design/assets.json; don't save it with a tool), one JSON object: {{\"style\": one look for the whole game, \"terrain\": {{\"prompt\": the land's shape, "
          "\"ground\": what covers the ground, \"size\": metres across, \"height\": metres from lowest to highest}}, "
          "\"sky\": {{\"prompt\": ..., \"details\": ...}}, \"textures\": [{{\"name\": ..., \"prompt\": ..., "
          "\"details\": ...}}], \"objects\": [{{\"name\": ..., \"prompt\": ..., \"details\": ..., \"height\": "
          "metres}}]}}. Leave terrain out (null) if the game is set indoors or in space. objects are every building, "
          "prop, vehicle, tree and character from the design (at most " + str(MAX_OBJECTS) + "; for a city, 3 to 5 "
          "different buildings to repeat along the streets); textures are the seamless ones for roads, walls and "
          "floors (at most " + str(MAX_TEXTURES) + "). Each is an asset brief: prompt is the subject in a few words, "
          "details its shape, materials, small parts and colours (comma-separated, most important first, under "
          "about 40 words). Leave out \"high detail\", \"4k\" and words the kind already says (seamless, tileable, "
          "game asset, white background). Leave detail out: Jarvis's setting picks it."),
    Stage("models", "the 3D models",
          "Stage 3, the 3D models. What Jarvis made from design/assets.json (with normal maps beside the textures):\n"
          "{made}\n\nIn Blender (blender_add_object or blender_run_code, game='{name}') make what's still missing: "
          "anything above that wasn't made, and exact shapes like walls, floors, platforms, roads, pickups and the "
          "city's street layout. Save each as ../assets/source/blender/<object>.blend and export it with "
          "blender_export to models/<object>.glb. Answer with the list of .glb files."),
    Stage("art", "colours and pictures",
          "Stage 4, colours and pictures: give the Blender models their colours and materials (the textures from "
          "stage 2 for roads, walls and floors, with their _normal.png maps as normal maps) and export them again, and make any other texture or menu picture "
          "the game needs with image_make (material_maker_export and krita_export turn .ptex and .kra files into "
          "pictures). Skip what this game doesn't need. Answer with the files you made."),
    Stage("scenes", "the scenes and scripts",
          "Stage 5, the scenes and scripts (game='{name}'): run godot_import, build res://scenes/main.tscn with "
          "godot_new_scene (overwrite=true) with a Camera3D, a light, the sky (a WorldEnvironment with the sky "
          "picture as a PanoramaSkyMaterial), the land, the player and the models (the city's buildings repeated "
          "along its streets), give the land and buildings collision, write the scripts "
          "with godot_write_script (movement on the arrow keys, WASD and a gamepad; the goal; winning and losing) "
          "and check each with godot_check_script. The game has Jarvis's play-test recorder: keep the player in "
          "the 'player' group and call EventLog.event(\"death\"), EventLog.event(\"win\"), EventLog.event(\"lose\") "
          "and EventLog.event(\"pickup\", {{\"item\": \"coin\"}}) where those happen. Set application/run/main_scene "
          "to res://scenes/main.tscn with "
          "godot_set_setting. Answer with the scenes and scripts."),
)
FIX = ("Jarvis opened '{name}' in headless Godot and it failed:\n{errors}\n\nFix it with the same tools "
       "(game='{name}'), check the scripts again, and answer with what you changed.")
SAME = ("\n\nThis is the same problem as last time, so that fix didn't work. Find the real cause first (read the "
        "script and the scene it names, and studio_guide for the Godot setting) and try a different fix.")


def _text(item: dict, key: str) -> str:
    value = item.get(key)
    return " ".join(value.split())[:400] if isinstance(value, str) else ""


def _number(item: dict, key: str, default: float, low: float, high: float) -> float:
    try:
        value = float(item.get(key, default))
    except (TypeError, ValueError):
        return default
    return min(max(value, low), high) if value == value else default


def asset_jobs(plan) -> list[tuple[str, str, dict]]:
    """Zubzero's design/assets.json as the studio calls that make it: (what, call, arguments), land first, at most
    MAX_TEXTURES textures and MAX_OBJECTS objects. Entries without a subject are left out; a plan that isn't a JSON
    object is refused."""
    if not isinstance(plan, dict):
        raise ValueError("it isn't one JSON object")
    style = _text(plan, "style")
    jobs = []
    land = plan.get("terrain")
    if isinstance(land, dict) and (_text(land, "prompt") or _text(land, "ground")):
        args = {"prompt": _text(land, "prompt") or _text(land, "ground"), "ground": _text(land, "ground"),
                "style": style, "size": _number(land, "size", 200.0, 10.0, 4000.0),
                "height": _number(land, "height", 20.0, 0.0, 1000.0)}
        jobs.append(("the land", "terrain_make", args))
    sky = plan.get("sky")
    if isinstance(sky, dict) and _text(sky, "prompt"):
        jobs.append(("the sky", "image_make", {"prompt": _text(sky, "prompt"), "details": _text(sky, "details"),
                                                "style": style, "kind": "sky", "path": "art/ai/sky.png"}))
    # one file name each across textures and objects, kept off the sky, the land's pictures and every map
    taken = {"sky", "terrain", "terrain_height", "terrain_ground"}
    for kind, call, most in (("textures", "image_make", MAX_TEXTURES), ("objects", "asset_make", MAX_OBJECTS)):
        listed = plan.get(kind)
        items = [i for i in (listed if isinstance(listed, list) else []) if isinstance(i, dict) and _text(i, "prompt")]
        for item in items[:most]:
            name = slug(_text(item, "name") or _text(item, "prompt"))
            while {name, f"{name}_normal", f"{name}_rough"} & taken:
                name += "_2"
            taken |= {name, f"{name}_normal", f"{name}_rough"}
            args = {"prompt": _text(item, "prompt"), "details": _text(item, "details"), "style": style}
            if kind == "textures":
                args.update(kind="texture", path=f"art/ai/{name}.png")
            else:
                args.update(name=name, height=_number(item, "height", 2.0, 0.05, 500.0))
            jobs.append((name, call, args))
    return jobs


_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def plan_from(answer: str):
    """The JSON object in Zubzero's answer: a ```json block, else from the first { to the last }; None if none."""
    text = answer or ""
    m = _FENCED.search(text)
    body = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""
    try:
        return json.loads(body) if body else None
    except ValueError:
        return None


def _saved(root) -> dict:
    """Every game file and when it last changed, leaving out notes/ (Jarvis's log), Godot's .godot cache and the asset
    plan (Jarvis saves that, so it isn't game output)."""
    return {p: p.stat().st_mtime_ns for p in root.rglob("*")
            if p.is_file() and not {"notes", ".godot"} & set(p.relative_to(root).parts)
            and p.relative_to(root).as_posix() != PLAN}


def _short(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= SAY_CHARS else text[:SAY_CHARS].rstrip() + "..."


class GameBuild:
    def __init__(self, openclaw, hub: StudioHub, notify: Optional[Callable[[str], object]] = None,
                 max_fixes: Optional[int] = None, assets: Optional[AssetKit] = None, studio=None):
        self.openclaw, self.hub, self.notify, self.max_fixes = openclaw, hub, notify, max_fixes
        self.assets = assets  # the free picture and 3D makers, installed here before the asset stage needs them
        self.studio = studio  # StudioApps: makes the assets in Zubzero's plan

    def _install_assets(self, name: str, progress: Callable[[float, str], None], at: float,
                        cancel: threading.Event) -> None:
        """A first install (about 3.5 GB) can take longer than one OpenClaw turn, so Jarvis does it outside the turns."""
        if self.assets is None or self.assets.ready():
            return
        self._say(f"'{name}': installing the free picture and 3D model makers first (about 3.5 GB, once).")
        try:
            with cancelling(cancel):
                self.assets.install(lambda f, t: progress(at, t), missing_only=True)
        except (AssetError, OSError) as exc:  # OSError: a full disk while unpacking, say
            self._say(f"'{name}': the picture and 3D model makers didn't install ({exc}); {STUDIO} makes the "
                      "assets in Blender instead.")

    def _make_assets(self, project, name: str, answer: str, progress: Callable[[float, str], None], at: float,
                     cancel: threading.Event) -> str:
        """Makes every asset in Zubzero's plan, one studio call each and outside OpenClaw's turns (a model takes
        minutes on the laptop, more than a turn's time limit allows for a whole game). Returns what was made and what
        wasn't, for the next stage."""
        plan, file = plan_from(answer), project.root / PLAN
        try:
            if plan is None:  # Zubzero saved it with a tool after all
                plan = json.loads(file.read_text(encoding="utf-8"))
            else:  # in the answer, so no reviewed change (and its yes) stands between the plan and the assets
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps(plan, indent=1), encoding="utf-8")
            jobs = asset_jobs(plan)
        except (OSError, ValueError) as exc:  # JSONDecodeError is a ValueError
            if self.studio is None or self.assets is None or not self.assets.images_ready():
                return "nothing: the free picture and 3D makers aren't installed, so make everything in Blender."
            self._say(f"'{name}': {STUDIO}'s asset plan ({PLAN}) couldn't be read ({exc}); it makes the assets in "
                      "Blender instead.")
            return f"nothing: {PLAN} couldn't be read ({exc}), so make everything in Blender."
        # pictures are enough to start: an older kit without the detail tools still makes normal-detail assets, and
        # each call says what it lacks
        if self.studio is None or self.assets is None or not self.assets.images_ready():
            return (f"nothing: the free picture and 3D makers aren't installed, so make everything in {PLAN} in "
                    "Blender.")
        if not jobs:
            return f"nothing: {PLAN} lists no assets, so make everything in Blender."
        self._say(f"'{name}': making {len(jobs)} assets from {STUDIO}'s plan on this computer; each 3D model takes "
                  "several minutes.")
        lines, failed = [], 0
        with cancelling(cancel):
            for n, (what, call, args) in enumerate(jobs, 1):
                if cancel.is_set():
                    raise Cancelled(f"stopped while making the assets ({n - 1}/{len(jobs)} made)")
                progress(at, f"Making asset {n}/{len(jobs)}: {what}")
                try:
                    out = self.studio.call(call, {"game": str(project.game_dir), **args})
                except Exception as exc:  # one asset's failure (a crash in a maker) mustn't end the whole game
                    out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                if cancel.is_set():
                    raise Cancelled(f"stopped while making the assets ({n - 1}/{len(jobs)} made)")
                if out.get("ok") is False or out.get("error"):
                    failed += 1
                    lines.append(f"- {what}: NOT made ({str(out.get('error'))[:200]})")
                    continue
                files = [out.get(k) for k in ("out", "model", "picture", "texture") if isinstance(out.get(k), str)]
                files += list((out.get("maps") or {}).values())
                note = f" ({out['note']})" if out.get("note") else ""
                lines.append(f"- {what}: {', '.join(dict.fromkeys(files))}{note}")
        log_activity(project.root, "assets_made", failed == 0, f"{len(jobs) - failed}/{len(jobs)} made")
        self._say(f"'{name}': {len(jobs) - failed} of {len(jobs)} assets made"
                  + (f"; {STUDIO} makes the other {failed} in Blender." if failed else "."))
        return "\n".join(lines)

    def _say(self, text: str) -> None:
        if self.notify is not None:
            self.notify(text)

    def _check(self, project) -> dict:
        try:
            return self.hub.check_game(project)
        except InsanePrimeError as exc:
            return {"ok": False, "errors": [str(exc)], "setup": not self._has_godot()}

    def _has_godot(self) -> bool:
        """False when no Godot is chosen or found: the check can't run, so fixing the game can't make it pass."""
        try:
            return bool(self.hub.app_path("godot"))
        except (AttributeError, InsanePrimeError):
            return True

    def run(self, idea: str, name: str, progress: Callable[[float, str], None], cancel: threading.Event) -> dict:
        project = self.hub.create(name, idea)
        session = f"game-{project.id}"
        total = len(STAGES) + 1
        fill = {"name": name, "idea": idea, "root": project.root, "game": project.game_dir, "made": ""}
        self._say(f"Making the game '{name}' in {project.root}: {total} stages, and I'll tell you after each one.")
        answers: dict[str, str] = {}
        before = _saved(project.root)
        for i, stage in enumerate(STAGES, 1):
            if cancel.is_set():
                raise Cancelled(f"stopped before stage {i}")
            progress(i / (total + 1), f"Stage {i}/{total}: {stage.title}")
            if stage.key == "assets":
                self._install_assets(name, progress, i / (total + 1), cancel)
                if cancel.is_set():
                    raise Cancelled(f"stopped before stage {i}")
            try:
                answer = self.openclaw.ask(stage.prompt.format(**fill), session)
            except OpenClawError as exc:
                log_activity(project.root, f"openclaw_{stage.key}", False, str(exc))
                self._say(f"'{name}' stopped at stage {i}/{total} ({stage.title}): {exc}")
                raise
            answers[stage.key] = answer
            log_activity(project.root, f"openclaw_{stage.key}", True, answer[:500])
            self._say(f"'{name}' stage {i}/{total}, {stage.title}, is done.\n{_short(answer)}")
            if stage.key == "assets":
                fill["made"] = self._make_assets(project, name, answer, progress, i / (total + 1), cancel)
        if _saved(project.root) == before:
            log_activity(project.root, "openclaw_build", False, "no files saved")
            self._say(f"'{name}' wasn't made: {STUDIO} finished the stages without saving any game files, so it's "
                      "still the empty starter game.")
            return {"ok": False, "game": name, "folder": str(project.root), "error": f"{STUDIO} saved no game files",
                    "fix_rounds": 0, "answers": {k: _short(v) for k, v in answers.items()}}
        progress(total / (total + 1), f"Stage {total}/{total}: opening the game in Godot")
        # Justin's rule: a failure is fixed and checked again until it passes, so there is no round limit
        # (max_fixes is for tests); only cancelling the job stops it
        check, fixes, last = self._check(project), 0, None
        while not check.get("ok") and not check.get("setup") and (self.max_fixes is None or fixes < self.max_fixes):
            if cancel.is_set():
                raise Cancelled(f"stopped while fixing (after {fixes} rounds)")
            fixes += 1
            errors = "\n".join(str(e) for e in (check.get("errors") or [check.get("error") or "it didn't open"]))[:3000]
            if fixes % STILL_FIXING_EVERY == 0:
                self._say(f"'{name}' still doesn't open after {fixes - 1} fixes; {STUDIO} keeps fixing it until it "
                          "does. Cancel the job to stop it.")
            else:
                self._say(f"'{name}' didn't open in Godot yet; {STUDIO} is fixing it (round {fixes}).")
            prompt = FIX.format(name=name, errors=errors) + (SAME if errors == last else "")
            last = errors
            try:
                answers[f"fix{fixes}"] = self.openclaw.ask(prompt, session)
            except OpenClawError as exc:
                self._say(f"'{name}' stopped while fixing: {exc}")
                raise
            check = self._check(project)
        if check.get("ok"):
            self._say(f"'{name}' is made and opens in Godot ({len(check.get('nodes') or [])} parts in "
                      f"{check.get('scene')}). It's in {project.root}.")
        elif check.get("setup"):
            self._say(f"'{name}' is saved but couldn't be opened to check it: "
                      f"{_short(chr(10).join(map(str, check.get('errors') or [])))}")
        else:
            self._say(f"'{name}' still doesn't open after {fixes} fixes. The last problem: "
                      f"{_short(chr(10).join(map(str, check.get('errors') or [])))}")
        return {"ok": bool(check.get("ok")), "game": name, "folder": str(project.root), "check": check,
                "fix_rounds": fixes, "answers": {k: _short(v) for k, v in answers.items()}}
