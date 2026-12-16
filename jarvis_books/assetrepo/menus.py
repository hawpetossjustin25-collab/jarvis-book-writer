"""The Menu & Interface Studio: the asset repository's section for game menus, HUDs and settings.

A menu is a `.zmenu` asset (a zip holding menu.json: its type, title, layout, buttons with real actions, settings
with types, limits, defaults and runtime bindings, background and theme). It gets an ID, versions, a licence and a
usage history like every other asset, so a finished menu (one whose real Godot check passed) can be picked and
rebuilt for any later game: installing it adapts the title, the game's theme and where Start goes, and puts real
Godot controls in the game (`ui/zubzero_menus`, built by menu_runtime/menu.gd) plus the GameSettings autoload that
saves each player's settings (menu_runtime/settings.gd). Every menu works with the Xbox controller alone."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assetrepo.repo import PREFIX, AssetRepoError, AssetRepository

MENU_SUFFIX = ".zmenu"
MENU_SCHEMA = 1
RUNTIME = Path(__file__).with_name("menu_runtime")
GAME_UI = "ui/zubzero_menus"
AUTOLOAD = "GameSettings"
AUTOLOAD_LINE = f'{AUTOLOAD}="*res://{GAME_UI}/settings.gd"'
GENERATOR = "Menu & Interface Studio"
CHECK_TIMEOUT_S = 240
MENU_TYPES = ("start", "main", "pause", "settings", "loading", "hud", "inventory", "character", "multiplayer", "map",
              "mission", "weapon", "perk", "upgrade", "save_load", "credits", "dialog", "developer", "custom")
ACTIONS = ("start_game", "open_menu", "main_menu", "resume", "close", "restart", "reset_settings", "quit", "signal")
BACK_ACTIONS = ("", "resume", "close", "open_menu", "main_menu")
LAYOUTS = ("vertical", "horizontal", "grid")
ALIGNS = ("center", "left", "right")
SETTING_TYPES = ("bool", "int", "float", "choice", "text", "color")
CATEGORIES = ("graphics", "audio", "controls", "gameplay", "accessibility", "interface", "network", "language",
              "notifications", "performance")
SCOPES = ("local_player", "profile", "game")
THEME_COLOURS = ("background", "panel", "text", "accent")
DEFAULT_THEME = {"name": "Zubzero Holo", "colors": {"background": "#050b14", "panel": "#0b1a2a", "text": "#e8f4ff",
                                                      "accent": "#3ec5ff"},
                 "font_size": 24, "corner_radius": 10, "panel_opacity": 0.8}
_ID = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
_SLUG = re.compile(r"[^a-z0-9]+")
_HEX = re.compile(r"^#([0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_BINDING = re.compile(r"^(audio_bus:[A-Za-z0-9_ ]+|window:(fullscreen|vsync|max_fps)|"
                      r"group:[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*)?$")
_ASSET = re.compile(rf"^{PREFIX}-[A-Z0-9]+-[A-Z0-9-]+-\d{{6}}$")

# Settings every game can have, ready to name in a menu's settings list (e.g. "audio.master_volume").
PRESETS = {d["setting_id"]: d for d in (
    {"setting_id": "audio.master_volume", "display_name": "Master Volume", "category": "audio", "type": "float",
     "default": 0.8, "minimum": 0.0, "maximum": 1.0, "step": 0.05, "description": "How loud the whole game is.",
     "runtime_binding": "audio_bus:Master"},
    {"setting_id": "graphics.fullscreen", "display_name": "Full Screen", "category": "graphics", "type": "bool",
     "default": True, "description": "Fill the whole screen.", "runtime_binding": "window:fullscreen"},
    {"setting_id": "graphics.vsync", "display_name": "V-Sync", "category": "graphics", "type": "bool",
     "default": True, "description": "Match the screen's refresh to stop tearing.", "runtime_binding": "window:vsync"},
    {"setting_id": "graphics.max_fps", "display_name": "Frame Limit", "category": "graphics", "type": "int",
     "default": 60, "minimum": 30, "maximum": 240, "step": 10, "description": "The most frames a second.",
     "runtime_binding": "window:max_fps"},
    {"setting_id": "graphics.camera_shake", "display_name": "Camera Shake", "category": "graphics", "type": "float",
     "default": 0.5, "minimum": 0.0, "maximum": 1.0, "step": 0.05,
     "description": "Controls the intensity of camera shake.", "runtime_binding": "group:camera_effects.shake_intensity"},
    {"setting_id": "controls.look_sensitivity", "display_name": "Look Speed", "category": "controls", "type": "float",
     "default": 2.5, "minimum": 0.5, "maximum": 6.0, "step": 0.1,
     "description": "How fast the right stick turns the camera.", "runtime_binding": "group:player.look_speed"},
    {"setting_id": "controls.invert_y", "display_name": "Invert Look", "category": "controls", "type": "bool",
     "default": False, "description": "Push the stick up to look down.", "runtime_binding": "group:player.invert_y"},
    {"setting_id": "accessibility.reduce_motion", "display_name": "Reduce Motion", "category": "accessibility",
     "type": "bool", "default": False, "description": "Calmer menus and screen effects.",
     "runtime_binding": "group:motion_effects.reduce_motion"},
    {"setting_id": "interface.subtitles", "display_name": "Subtitles", "category": "interface", "type": "bool",
     "default": True, "description": "Show what characters say.", "runtime_binding": "group:subtitles.visible"},
)}

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class MenuError(AssetRepoError):
    pass


def slug(text: str) -> str:
    return _SLUG.sub("_", (text or "").lower()).strip("_")[:40]


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MenuError(f"{what} must be a number")
    return value


def check_theme(theme: Optional[dict]) -> dict:
    """A theme with every value checked; anything missing comes from the default theme."""
    theme = theme or {}
    if not isinstance(theme, dict):
        raise MenuError("the theme must be an object")
    out = deepcopy(DEFAULT_THEME)
    out["name"] = str(theme.get("name") or out["name"]).strip()[:60]
    colours = theme.get("colors") or {}
    if not isinstance(colours, dict):
        raise MenuError("the theme's colors must be an object")
    for key, value in colours.items():
        if key not in THEME_COLOURS:
            raise MenuError(f"theme colour {key!r} isn't one of {', '.join(THEME_COLOURS)}")
        if not _HEX.match(str(value)):
            raise MenuError(f"theme colour {key} must look like #1a2b3c, not {value!r}")
        out["colors"][key] = str(value)
    for key, low, high in (("font_size", 12, 96), ("corner_radius", 0, 48), ("panel_opacity", 0.0, 1.0)):
        if key in theme:
            value = _number(theme[key], f"theme {key}")
            if not low <= value <= high:
                raise MenuError(f"theme {key} must be between {low} and {high}")
            out[key] = int(value) if key != "panel_opacity" else float(value)
    return out


def check_setting(setting) -> dict:
    """One setting definition, checked: what the game can really do with it, its limits and a valid default.
    A preset's name (e.g. "audio.master_volume") gives that preset."""
    if isinstance(setting, str):
        if setting not in PRESETS:
            raise MenuError(f"{setting!r} isn't a preset setting ({', '.join(PRESETS)}); give its full definition")
        return deepcopy(PRESETS[setting])
    if not isinstance(setting, dict):
        raise MenuError("a setting is a preset name or a definition object")
    s = {**PRESETS.get(setting.get("setting_id", ""), {}), **setting}
    sid = str(s.get("setting_id", ""))
    if not _ID.match(sid):
        raise MenuError(f"setting_id {sid!r} must look like category.name (lowercase, e.g. graphics.camera_shake)")
    if s.get("scope", "local_player") == "server":
        raise MenuError(f"{sid} is controlled by the game's server, so it can't be a player's own setting")
    if s.get("scope", "local_player") not in SCOPES:
        raise MenuError(f"{sid}: scope must be one of {', '.join(SCOPES)}")
    kind = s.get("type")
    if kind not in SETTING_TYPES:
        raise MenuError(f"{sid}: type must be one of {', '.join(SETTING_TYPES)}")
    category = s.get("category") or sid.split(".")[0]
    if category not in CATEGORIES:
        raise MenuError(f"{sid}: category must be one of {', '.join(CATEGORIES)}")
    binding = str(s.get("runtime_binding", ""))
    if not _BINDING.match(binding):
        raise MenuError(f"{sid}: the game can't do runtime_binding {binding!r}. It can do audio_bus:<bus>, "
                        "window:fullscreen, window:vsync, window:max_fps or group:<group>.<property>")
    if binding.startswith("audio_bus:") and kind not in ("float", "int"):
        raise MenuError(f"{sid}: a volume (audio_bus) setting must be a number")
    out = {"setting_id": sid, "display_name": str(s.get("display_name") or sid.split(".")[1].replace("_", " ")
                                                  .title())[:60],
           "category": category, "type": kind, "description": str(s.get("description", ""))[:300],
           "runtime_binding": binding, "requires_restart": bool(s.get("requires_restart", False)),
           "scope": s.get("scope", "local_player")}
    default = s.get("default")
    if kind in ("int", "float"):
        low, high = _number(s.get("minimum"), f"{sid} minimum"), _number(s.get("maximum"), f"{sid} maximum")
        if low >= high:
            raise MenuError(f"{sid}: minimum must be below maximum")
        step = _number(s.get("step", 1 if kind == "int" else 0.01), f"{sid} step")
        if step <= 0:
            raise MenuError(f"{sid}: step must be above 0")
        default = _number(default, f"{sid} default")
        if not low <= default <= high:
            raise MenuError(f"{sid}: default {default} isn't between {low} and {high}")
        cast = int if kind == "int" else float
        out.update(minimum=cast(low), maximum=cast(high), step=cast(step), default=cast(default))
    elif kind == "bool":
        if not isinstance(default, bool):
            raise MenuError(f"{sid}: default must be true or false")
        out["default"] = default
    elif kind == "choice":
        choices = s.get("choices")
        if not (isinstance(choices, list) and choices and all(isinstance(c, str) and c for c in choices)):
            raise MenuError(f"{sid}: a choice setting needs choices (a list of words)")
        if len(set(choices)) != len(choices):
            raise MenuError(f"{sid}: its choices repeat")
        if default not in choices:
            raise MenuError(f"{sid}: default must be one of its choices")
        out.update(choices=list(choices), default=default)
    elif kind == "text":
        length = int(_number(s.get("max_length", 200), f"{sid} max_length"))
        if not isinstance(default, str) or len(default) > length:
            raise MenuError(f"{sid}: default must be text of at most {length} characters")
        out.update(default=default, max_length=length)
    else:
        if not (isinstance(default, str) and _HEX.match(default)):
            raise MenuError(f"{sid}: default must be a colour like #1a2b3c")
        out["default"] = default
    return out


def check_menu(spec) -> dict:
    """A menu description, checked and filled in. Every menu has at least one button, so the controller always has
    something focused."""
    if not isinstance(spec, dict):
        raise MenuError("the menu must be an object")
    name = str(spec.get("name", "")).strip()
    if not name or not slug(name):
        raise MenuError("give the menu a name")
    kind = spec.get("type", "custom")
    if kind not in MENU_TYPES:
        raise MenuError(f"type must be one of {', '.join(MENU_TYPES)}")
    layout, align = spec.get("layout", "vertical"), spec.get("align", "center")
    if layout not in LAYOUTS:
        raise MenuError(f"layout must be one of {', '.join(LAYOUTS)}")
    if align not in ALIGNS:
        raise MenuError(f"align must be one of {', '.join(ALIGNS)}")
    buttons = spec.get("buttons") or []
    if not isinstance(buttons, list) or not buttons:
        raise MenuError("a menu needs at least one button (so the controller has something to pick)")
    checked, seen = [], set()
    for b in buttons:
        if not isinstance(b, dict) or not str(b.get("text", "")).strip():
            raise MenuError("every button needs text")
        text = str(b["text"]).strip()[:40]
        if text.lower() in seen:
            raise MenuError(f"two buttons say {text!r}")
        seen.add(text.lower())
        action, target = b.get("action", ""), str(b.get("target", "")).strip()
        if action not in ACTIONS:
            raise MenuError(f"button {text!r}: action must be one of {', '.join(ACTIONS)}")
        if action == "open_menu" and not target:
            raise MenuError(f"button {text!r} opens a menu: target is that menu's name")
        if target.startswith("res://") and not target.endswith((".tscn", ".scn")):
            raise MenuError(f"button {text!r}: a scene target must be a .tscn file")
        checked.append({"text": text, "action": action, "target": target,
                        "description": str(b.get("description", ""))[:200]})
    back = spec.get("back", "")
    if back not in BACK_ACTIONS:
        raise MenuError(f"back (what B does) must be one of {', '.join(a for a in BACK_ACTIONS if a)}, or empty")
    settings = [check_setting(s) for s in (spec.get("settings") or [])]
    ids = [s["setting_id"] for s in settings]
    if len(set(ids)) != len(ids):
        raise MenuError("a setting is listed twice")
    background = str(spec.get("background", "")).strip()
    if background and not (_ASSET.match(background) or background.startswith("res://")):
        raise MenuError("background is a repository asset ID or a res:// picture in the game")
    overrides = spec.get("theme_overrides") or {}
    if overrides:
        check_theme(overrides)
    return {"schema": MENU_SCHEMA, "name": name[:80], "slug": slug(name), "type": kind,
            "title": str(spec.get("title", name)).strip()[:80], "layout": layout, "align": align, "buttons": checked,
            "back": back, "back_target": str(spec.get("back_target", "")).strip(), "settings": settings,
            "background": background, "theme_overrides": overrides}


def _lock_for(project: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(Path(project).resolve()).lower(), threading.Lock())


def _project_value(text: str, section: str, key: str) -> str:
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1]
        elif current == section and stripped.startswith(f"{key}="):
            return stripped.split("=", 1)[1].strip().strip('"')
    return ""


def _set_project_line(text: str, section: str, key: str, line: str) -> str:
    """project.godot with `line` as `key` in `section` (replacing the old one, adding the section if needed)."""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{section}]"), None)
    if start is None:
        return text.rstrip("\n") + f"\n\n[{section}]\n\n{line}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    for i in range(start + 1, end):
        if lines[i].strip().startswith(f"{key}="):
            lines[i] = line
            return "\n".join(lines) + "\n"
    insert = end
    while insert > start + 1 and not lines[insert - 1].strip():
        insert -= 1
    lines.insert(insert, line)
    return "\n".join(lines) + "\n"


def _scene(menu_slug: str) -> str:
    return f"res://{GAME_UI}/menus/{menu_slug}/{menu_slug}.tscn"


def _node_name(text: str) -> str:
    return "".join(w.capitalize() for w in slug(text).split("_")) or "Menu"


class MenuStudio:
    def __init__(self, repo: AssetRepository):
        self.repo = repo
        self.work = repo.root / "Menu_Interface_Studio"

    # ---- the repository side
    def _bundle(self, menu: dict, description: str) -> Path:
        self.work.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=self.work))
        path = folder / f"{menu['slug']}{MENU_SUFFIX}"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("menu.json", json.dumps(menu, indent=2, sort_keys=True))
            z.writestr("README.md", f"# {menu['name']}\n\n{description or menu['title']}\n\nA {menu['type']} menu "
                                    f"made by Jarvis's {GENERATOR}. Install it with menu_install.\n")
        return path

    def create(self, spec: dict, description: str = "", tags=(), creator: str = "Zubzero Studio") -> dict:
        menu = check_menu(spec)
        path = self._bundle(menu, description)
        try:
            out = self.repo.add(path, menu["name"], f"MENU-{menu['type']}", description or menu["title"],
                                ["menu", menu["type"], *(tags or ())], "original", creator=creator,
                                generator=GENERATOR, prompt=description)
        finally:
            shutil.rmtree(path.parent, ignore_errors=True)
        out["menu"] = menu
        return out

    def revise(self, asset_id: str, spec: dict, note: str = "", major: bool = False) -> dict:
        self._menu_record(asset_id)
        menu = check_menu(spec)
        path = self._bundle(menu, note)
        try:
            out = self.repo.add_version(asset_id, path, note or "menu changed", major)
        finally:
            shutil.rmtree(path.parent, ignore_errors=True)
        out["menu"] = menu
        return out

    def _menu_record(self, asset_id: str) -> dict:
        record = self.repo.get(asset_id)
        if record["kind"] != "menu":
            raise MenuError(f"{asset_id} is a {record['kind']} asset, not a menu")
        return record

    def read(self, asset_id: str) -> dict:
        record = self._menu_record(asset_id)
        with zipfile.ZipFile(record["file"]) as z:
            return check_menu(json.loads(z.read("menu.json").decode("utf-8")))  # an imported bundle isn't trusted

    def finished(self, text: str = "", menu_type: str = "", limit: int = 20) -> list[dict]:
        """Menus whose last real check passed, ready to rebuild in a new game."""
        found = self.repo.search(text, kind="menu", releasable_only=True, limit=200)
        out = []
        for a in found:
            if a["validation"] != "approved" or (menu_type and f"MENU-{menu_type}".upper().replace("_", "-")
                                                 != a["category"]):
                continue
            out.append({k: a[k] for k in ("id", "name", "category", "version", "description", "tags")})
        return out[:limit]

    # ---- the game side
    def install(self, asset_id: str, game: Path, title: str = "", theme: Optional[dict] = None,
                make_main: bool = False, requester: str = "Zubzero Studio") -> dict:
        """Rebuilds a repository menu in a game: real controls from the shared runtime, the game's own theme and
        title, its settings added to the game's settings schema (players keep their saved values) and the
        GameSettings autoload. make_main: the menu becomes the scene the game opens with."""
        from jarvis_books.openclaw.takeover import godot_dir
        project = godot_dir(Path(game))
        if project is None:
            raise MenuError(f"{game} isn't a Godot game")
        record = self._menu_record(asset_id)
        menu = self.read(asset_id)
        new_theme = check_theme(theme) if theme else None
        with _lock_for(project):
            ui = project / GAME_UI
            (ui / "menus" / menu["slug"]).mkdir(parents=True, exist_ok=True)
            for name in ("menu.gd", "settings.gd"):
                shutil.copy2(RUNTIME / name, ui / name)
            theme_file = ui / "theme.json"
            if new_theme or not theme_file.is_file():
                theme_file.write_text(json.dumps(new_theme or check_theme(None), indent=2), encoding="utf-8")
            config = project / "project.godot"
            text = config.read_text(encoding="utf-8")
            menu = self._adapt(menu, project, text, title)
            if menu["background"] and _ASSET.match(menu["background"]):
                menu["background"] = self.repo.use(menu["background"], project, requester=requester)["path"]
            menu.update(asset_id=asset_id, version=record["version"])
            folder = ui / "menus" / menu["slug"]
            (folder / "menu.json").write_text(json.dumps(menu, indent=2), encoding="utf-8")
            scene = _scene(menu["slug"])
            (folder / f"{menu['slug']}.tscn").write_text(
                f'[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://{GAME_UI}/menu.gd" '
                f'id="1_menu"]\n\n[node name="{_node_name(menu["name"])}" type="Control"]\nlayout_mode = 3\n'
                "anchors_preset = 15\nanchor_right = 1.0\nanchor_bottom = 1.0\ngrow_horizontal = 2\n"
                f'grow_vertical = 2\nscript = ExtResource("1_menu")\nspec_path = "res://{GAME_UI}/menus/'
                f'{menu["slug"]}/menu.json"\n', encoding="utf-8")
            added = self._merge_settings(ui / "settings_schema.json", menu["settings"])
            text = _set_project_line(text, "autoload", AUTOLOAD, AUTOLOAD_LINE)
            if make_main:
                text = _set_project_line(text, "application", "run/main_scene", f'run/main_scene="{scene}"')
            config.write_text(text, encoding="utf-8")
            used = self.repo.use(asset_id, project, requester=requester)
        return {"installed": True, "asset_id": asset_id, "version": record["version"], "game": str(project),
                "scene": scene, "menu": menu["slug"], "settings_added": added, "main_scene": bool(make_main),
                "theme": json.loads(theme_file.read_text(encoding="utf-8"))["name"], "used": used["path"]}

    def _adapt(self, menu: dict, project: Path, config_text: str, title: str) -> dict:
        """The menu fitted to this game: its title, and Start going to the game's own first scene."""
        menu = deepcopy(menu)
        if title.strip():
            menu["title"] = title.strip()[:80]
        main = _project_value(config_text, "application", "run/main_scene")
        if main.startswith(f"res://{GAME_UI}/"):  # the main scene is already a menu: keep where its Start went
            old = project / main[len("res://"):]
            old_spec = old.with_name("menu.json")
            starts = []
            if old_spec.is_file():
                starts = [b["target"] for b in json.loads(old_spec.read_text(encoding="utf-8"))["buttons"]
                          if b["action"] == "start_game" and b["target"]]
            main = starts[0] if starts else ""
        for b in menu["buttons"]:
            if b["action"] in ("open_menu", "main_menu") and b["target"] and not b["target"].startswith("res://"):
                b["target"] = _scene(slug(b["target"]))
            if b["action"] == "start_game":
                there = b["target"] and (project / b["target"][len("res://"):]).is_file()
                if not there:
                    if not main:
                        raise MenuError("the game has no first scene for Start to open; give the button a target")
                    b["target"] = main
        if menu["back"] in ("open_menu", "main_menu") and menu["back_target"] \
                and not menu["back_target"].startswith("res://"):
            menu["back_target"] = _scene(slug(menu["back_target"]))
        return menu

    @staticmethod
    def _merge_settings(path: Path, settings: list[dict]) -> int:
        """Adds the menu's settings to the game's schema; a changed definition replaces the old one and raises the
        schema version (players' saved values stay, and invalid ones go back to their default when loaded)."""
        data = {"version": 1, "settings": []}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                broken = path.with_suffix(".json.bad")
                shutil.copy2(path, broken)
        known = {s["setting_id"]: i for i, s in enumerate(data["settings"])}
        added, changed = 0, False
        for s in settings:
            if s["setting_id"] not in known:
                data["settings"].append(s)
                added += 1
            elif data["settings"][known[s["setting_id"]]] != s:
                data["settings"][known[s["setting_id"]]] = s
                changed = True
        if changed:
            data["version"] = int(data.get("version", 1)) + 1
        if added or changed or not path.is_file():
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return added

    def installed(self, game: Path) -> list[dict]:
        from jarvis_books.openclaw.takeover import godot_dir
        project = godot_dir(Path(game))
        menus = project / GAME_UI / "menus" if project else None
        if menus is None or not menus.is_dir():
            return []
        out = []
        for spec in sorted(menus.glob("*/menu.json")):
            m = json.loads(spec.read_text(encoding="utf-8"))
            out.append({"menu": m["slug"], "name": m["name"], "type": m["type"], "asset_id": m.get("asset_id", ""),
                        "version": m.get("version", ""), "scene": _scene(m["slug"])})
        return out

    # ---- the real check
    def check(self, godot: Optional[str], game: Path, menu_slug: str,
              run: Optional[Callable[[list[str], int], tuple[int, str]]] = None) -> dict:
        """Opens the installed menu in real Godot: a control must have focus, the controller's D-pad must move it,
        and every setting must save and load back. When it passes, the repository marks that menu version as
        finished (approved), so later games can pick it."""
        from jarvis_books.openclaw.takeover import godot_dir
        project = godot_dir(Path(game))
        if project is None:
            raise MenuError(f"{game} isn't a Godot game")
        spec_file = project / GAME_UI / "menus" / slug(menu_slug) / "menu.json"
        if not spec_file.is_file():
            raise MenuError(f"{menu_slug} isn't installed in {project.name} (menu_install first)")
        if not godot and run is None:
            raise MenuError("Godot isn't installed (studio_apps_install or insaneprime settings)")
        menu = json.loads(spec_file.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "menu_check.gd"
            script.write_text(CHECK_SCRIPT.replace("%SCENE%", _scene(menu["slug"])), encoding="utf-8")
            code, output = (run or _run_godot(godot, project))(["--script", str(script)], CHECK_TIMEOUT_S)
        report = next((json.loads(ln.split("MENU_CHECK:", 1)[1]) for ln in output.splitlines()
                       if ln.startswith("MENU_CHECK:")), None)
        errors = [ln.strip() for ln in output.splitlines() if "SCRIPT ERROR" in ln or "Parse Error" in ln][:10]
        problems = list(errors)
        if report is None:
            problems.append(f"the menu didn't open in Godot (exit {code})")
        else:
            focusable = len(report.get("buttons", [])) + int(report.get("settings", 0))
            if not report.get("focused"):
                problems.append("nothing has focus, so the controller can't use the menu")
            if focusable > 1 and not report.get("moved"):
                problems.append("the controller's D-pad doesn't move between the menu's controls")
            if report.get("roundtrip_failed"):
                problems.append("these settings didn't save and load back: " + ", ".join(report["roundtrip_failed"]))
            if report.get("buttons") != [b["text"] for b in menu["buttons"]]:
                problems.append("the menu's buttons aren't the ones in its menu file")
        ok = not problems
        out = {"ok": ok, "menu": menu["slug"], "game": str(project), "report": report, "problems": problems}
        asset_id = menu.get("asset_id", "")
        if asset_id:
            try:
                record = self.repo.get(asset_id)
            except AssetRepoError:
                record = None
            if record is not None and record["version"] == menu.get("version"):
                detail = f"real Godot check in {project.name}: " + ("passed" if ok else "; ".join(problems))
                out["repository"] = self.repo.validate(asset_id, lambda _p: (ok, detail))
        return out


def _run_godot(godot: str, project: Path) -> Callable[[list[str], int], tuple[int, str]]:
    def run(args: list[str], timeout: int) -> tuple[int, str]:
        from jarvis_books.studio_apps.godot import GodotControl
        proc = GodotControl(godot, project, timeout_s=timeout)._run(args, timeout=timeout)
        return proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or "")
    return run


CHECK_SCRIPT = '''extends SceneTree
const SCENE := "%SCENE%"
const RUNTIME := "res://ui/zubzero_menus/settings.gd"
var frame := 0
var menu
var service


func _initialize() -> void:
	service = root.get_node_or_null("GameSettings")
	if service == null:
		service = load(RUNTIME).new()
		service.name = "GameSettings"
		root.add_child(service)
	service.save_path = "user://zubzero_menu_check.cfg"
	menu = load(SCENE).instantiate()
	root.add_child(menu)


func other(d: Dictionary):
	match str(d["type"]):
		"bool":
			return not d["default"]
		"int", "float":
			return d["maximum"] if d["default"] != d["maximum"] else d["minimum"]
		"choice":
			return d["choices"][-1] if d["default"] != d["choices"][-1] else d["choices"][0]
		"color":
			return "#123456"
	return "Zubzero check"


func _process(_delta: float) -> bool:
	frame += 1
	if frame < 3:
		return false
	var out := {}
	var focus := root.gui_get_focus_owner()
	out["focused"] = focus.get_class() if focus != null else ""
	out["buttons"] = menu.buttons.map(func(b): return b.text)
	out["settings"] = menu.setting_controls.size()
	var press := InputEventJoypadButton.new()
	press.button_index = JOY_BUTTON_DPAD_DOWN
	press.pressed = true
	root.push_input(press)
	var after := root.gui_get_focus_owner()
	out["moved"] = after != null and after != focus
	var saved := {}
	for d in service.definitions():
		var id: String = d["setting_id"]
		service.set_value(id, other(d))
		saved[id] = service.get_value(id)
	var again = load(RUNTIME).new()
	again.save_path = service.save_path
	again.load_schema(again.SCHEMA_PATH)
	again.load_settings()
	var bad := []
	for id in saved:
		if str(again.get_value(id)) != str(saved[id]):
			bad.append(id)
	again.free()
	out["roundtrip_failed"] = bad
	DirAccess.remove_absolute(ProjectSettings.globalize_path(service.save_path))
	print("MENU_CHECK:" + JSON.stringify(out))
	return true
'''

