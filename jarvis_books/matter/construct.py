"""The Matter Compiler's building and bridge compiler (Deep Doc 2 sections 6-8).

A design is made from parameters into real components (footings, columns, beams, slabs, walls, doors, windows,
stairs, roofs; abutments, piers, bearings, girders, decks, railings), each with a material, a box in the
structure's own frame (meters, z up) and the parts it rests on or sits inside. `check()` validates the geometry:
units, degenerate parts, collisions, openings inside their walls, a load path from every part down to the ground,
spans, stairs between storeys, deck continuity and clearance. Only a valid design is saved into the world model.

"Geometry valid" is all it ever claims. It is not a structural safety check: a real building or bridge needs
qualified engineering analysis and professional review."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.matter.geometry import BACKEND, TOL, Box, bounds
from jarvis_books.matter.units import Quantity, UnitError, to_base

COMPILER = "matter-construct/1"
SAFETY_NOTE = ("Geometry valid means the parts fit, connect and rest on each other. It is not a structural safety "
               "check; a real structure needs qualified engineering analysis and professional review.")
# kg/m³, and a display colour (linear RGB)
MATERIALS: dict[str, tuple[float, tuple[float, float, float]]] = {
    "reinforced concrete": (2500.0, (0.62, 0.62, 0.6)), "concrete": (2400.0, (0.7, 0.7, 0.68)),
    "steel": (7850.0, (0.35, 0.38, 0.42)), "timber": (500.0, (0.55, 0.38, 0.2)),
    "masonry": (1900.0, (0.66, 0.36, 0.26)), "glass": (2500.0, (0.6, 0.8, 0.9)),
    "aluminium": (2700.0, (0.8, 0.8, 0.82)), "asphalt": (2300.0, (0.15, 0.15, 0.15)),
    "elastomer": (1100.0, (0.1, 0.1, 0.1)),
}
# longest span a member of this material may have in the game's rules (m)
MAX_SPAN = {"steel": 60.0, "reinforced concrete": 40.0, "concrete": 12.0, "timber": 15.0, "aluminium": 20.0}
SLAB_SPAN = 9.0  # a floor slab between two beam lines
# class -> (structure kind, function, rests on the ground itself)
CLASSES: dict[str, tuple[str, str, bool]] = {
    "footing": ("building", "structural", True), "ground slab": ("building", "structural", False),
    "column": ("building", "structural", False), "beam": ("building", "structural", False),
    "floor slab": ("building", "structural", False), "roof": ("building", "envelope", False),
    "wall": ("building", "envelope", False), "partition": ("building", "interior", False),
    "door": ("building", "opening", False), "window": ("building", "opening", False),
    "stair": ("building", "circulation", False),
    "abutment": ("bridge", "structural", True), "pier": ("bridge", "structural", True),
    "bearing": ("bridge", "structural", False), "girder": ("bridge", "structural", False),
    "deck": ("bridge", "structural", False), "railing": ("bridge", "safety", False),
}
OPENINGS = {"door", "window"}


@dataclass
class Part:
    key: str
    cls: str
    box: Box
    material: str
    storey: int = 0
    host: Optional[str] = None  # an opening's wall


@dataclass
class Design:
    kind: str  # building | bridge
    spec: dict
    parts: list[Part] = field(default_factory=list)

    def part(self, key: str) -> Part:
        return next(p for p in self.parts if p.key == key)


def _len(v, what: str) -> float:
    try:
        x = to_base(v, "length")
    except UnitError as exc:
        raise ValidationError(f"{what}: {exc}") from exc
    if x <= 0:
        raise ValidationError(f"{what} must be more than 0 m")
    return x


def _count(v, what: str, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValidationError(f"{what} must be a whole number from {lo} to {hi}")
    return v


def _material(v: str, what: str) -> str:
    m = str(v).strip().lower()
    if m not in MATERIALS:
        raise ValidationError(f"{what}: materials are {', '.join(MATERIALS)}")
    return m


def _box(x0, y0, z0, x1, y1, z1) -> Box:
    return Box((x0, y0, z0), (x1, y1, z1))


# ---- building ---------------------------------------------------------------------------------------------
@dataclass
class BuildingSpec:
    width: str = "20 m"
    depth: str = "12 m"
    storeys: int = 3
    storey_height: str = "3.5 m"
    bays_x: int = 3
    bays_y: int = 2
    column: str = "0.4 m"
    beam_depth: str = "0.5 m"
    slab: str = "0.25 m"
    wall: str = "0.25 m"
    footing: str = "1.2 m"
    frame: str = "reinforced concrete"
    walls: str = "masonry"
    windows_per_bay: int = 1
    stairs: bool = True

    @classmethod
    def of(cls, values: dict) -> "BuildingSpec":
        known = {f.name for f in fields(cls)}
        if bad := sorted(set(values) - known):
            raise ValidationError(f"unknown building setting(s) {', '.join(bad)}; settings: {', '.join(sorted(known))}")
        return cls(**{k: str(v) if isinstance(v, Quantity) else v for k, v in values.items()})


def compile_building(spec: BuildingSpec) -> Design:
    W, D, H = _len(spec.width, "width"), _len(spec.depth, "depth"), _len(spec.storey_height, "storey height")
    c, bd, sl = _len(spec.column, "column"), _len(spec.beam_depth, "beam depth"), _len(spec.slab, "slab")
    t, fd = _len(spec.wall, "wall"), _len(spec.footing, "footing depth")
    n, bx, by = _count(spec.storeys, "storeys", 1, 120), _count(spec.bays_x, "bays_x", 1, 60), \
        _count(spec.bays_y, "bays_y", 1, 60)
    wpb = _count(spec.windows_per_bay, "windows_per_bay", 0, 6)
    frame, walls = _material(spec.frame, "frame"), _material(spec.walls, "walls")
    if t > c:
        raise ValidationError("walls can't be thicker than the columns they sit between")
    if H <= sl + bd + 2.1:
        raise ValidationError(f"a {H:g} m storey leaves no room under the slab and beams for a 2.1 m door")
    xs = [min(max(i * W / bx - c / 2, 0.0), W - c) for i in range(bx + 1)]  # column lo x on each grid line
    ys = [min(max(j * D / by - c / 2, 0.0), D - c) for j in range(by + 1)]
    d = Design("building", {**asdict(spec), "frame": frame, "walls": walls})
    add = d.parts.append
    f = 3 * c
    for i, x in enumerate(xs):
        for j, y in enumerate(ys):
            cx, cy = x + c / 2, y + c / 2
            fx = min(max(cx - f / 2, 0.0), W - f)
            fy = min(max(cy - f / 2, 0.0), D - f)
            add(Part(f"F{i}.{j}", "footing", _box(fx, fy, -fd, fx + f, fy + f, 0.0), frame))
    add(Part("S0", "ground slab", _box(0, 0, 0, W, D, sl), frame))
    door_bay = bx // 2
    for s in range(n):
        base = s * H + sl  # top of this storey's floor
        top = (s + 1) * H  # underside of the slab above
        for i, x in enumerate(xs):
            for j, y in enumerate(ys):
                add(Part(f"C{s}.{i}.{j}", "column", _box(x, y, base, x + c, y + c, top - bd), frame, s))
        for j, y in enumerate(ys):
            add(Part(f"B{s}.{j}", "beam", _box(xs[0], y, top - bd, xs[-1] + c, y + c, top), frame, s))
        run = 0.28 * round(H / 0.175)  # 175 mm risers, 280 mm treads
        sx0, sy0 = xs[0] + c + 0.2, ys[0] + c + 0.3
        stair = spec.stairs and s < n - 1
        if stair:  # the slab above gets an opening the stair comes up through
            hx, hy = (sx0, sx0 + run), (sy0, sy0 + 1.2)
            pieces = [(0, 0, W, hy[0]), (0, hy[1], W, D), (0, hy[0], hx[0], hy[1]), (hx[1], hy[0], W, hy[1])]
            for k, (x0, y0, x1, y1) in enumerate(pieces):
                add(Part(f"S{s + 1}:{k}", "floor slab", _box(x0, y0, top, x1, y1, top + sl), frame, s + 1))
        else:
            add(Part(f"S{s + 1}", "roof" if s == n - 1 else "floor slab", _box(0, 0, top, W, D, top + sl), frame,
                     s + 1))
        for side, (y0, y1) in (("front", (ys[0], ys[0] + t)), ("back", (ys[-1] + c - t, ys[-1] + c))):
            for i in range(bx):
                x0, x1 = xs[i] + c, xs[i + 1]
                wk = f"W{s}.{side}.{i}"
                add(Part(wk, "wall", _box(x0, y0, base, x1, y1, top - bd), walls, s))
                openings = []
                if s == 0 and side == "front" and i == door_bay:
                    openings.append(("door", 1.0, 0.0, 2.1))
                    k = 0
                else:
                    k = wpb
                openings += [("window", 1.2, 0.9, 1.2)] * k
                gap = (x1 - x0) / (len(openings) + 1)
                for o, (cls, ow, sill, oh) in enumerate(openings):
                    ox = x0 + gap * (o + 1) - ow / 2
                    add(Part(f"{wk}.{cls[0]}{o}", cls, _box(ox, y0, base + sill, ox + ow, y1, base + sill + oh),
                             "timber" if cls == "door" else "glass", s, host=wk))
        for side, (x0, x1) in (("left", (xs[0], xs[0] + t)), ("right", (xs[-1] + c - t, xs[-1] + c))):
            for j in range(by):
                add(Part(f"W{s}.{side}.{j}", "wall", _box(x0, ys[j] + c, base, x1, ys[j + 1], top), walls, s))
        if stair:  # runs along x, up through the opening to the next floor
            add(Part(f"ST{s}", "stair", _box(sx0, sy0, base, sx0 + run, sy0 + 1.2, top + sl), frame, s))
    return d


# ---- bridge -----------------------------------------------------------------------------------------------
@dataclass
class BridgeSpec:
    length: str = "90 m"
    width: str = "12 m"
    spans: int = 3
    clearance: str = "6 m"
    required_clearance: str = "5 m"
    girders: int = 4
    girder_depth: str = "1.8 m"
    girder_width: str = "0.6 m"
    deck: str = "0.3 m"
    pier: str = "1.5 m"
    abutment: str = "3 m"
    bearing: str = "0.2 m"
    railing: str = "1.1 m"
    material: str = "steel"
    deck_material: str = "reinforced concrete"
    support_material: str = "reinforced concrete"

    @classmethod
    def of(cls, values: dict) -> "BridgeSpec":
        known = {f.name for f in fields(cls)}
        if bad := sorted(set(values) - known):
            raise ValidationError(f"unknown bridge setting(s) {', '.join(bad)}; settings: {', '.join(sorted(known))}")
        return cls(**{k: str(v) if isinstance(v, Quantity) else v for k, v in values.items()})


def compile_bridge(spec: BridgeSpec) -> Design:
    L, W = _len(spec.length, "length"), _len(spec.width, "width")
    cl, gd, gw = _len(spec.clearance, "clearance"), _len(spec.girder_depth, "girder depth"), \
        _len(spec.girder_width, "girder width")
    dk, p, a = _len(spec.deck, "deck"), _len(spec.pier, "pier"), _len(spec.abutment, "abutment")
    br, rh = _len(spec.bearing, "bearing"), _len(spec.railing, "railing")
    _len(spec.required_clearance, "required clearance")
    n, g = _count(spec.spans, "spans", 1, 200), _count(spec.girders, "girders", 1, 40)
    gm, dm, sm = _material(spec.material, "material"), _material(spec.deck_material, "deck material"), \
        _material(spec.support_material, "support material")
    if g * gw > W:
        raise ValidationError(f"{g} girders {gw:g} m wide don't fit under a {W:g} m deck")
    d = Design("bridge", {**asdict(spec), "material": gm, "deck_material": dm, "support_material": sm})
    add = d.parts.append
    ys = [W * (k + 0.5) / g - gw / 2 for k in range(g)]
    support_top = cl - br
    supports = [("A0", "abutment", 0.0, a), ("A1", "abutment", L - a, L)]
    for k in range(1, n):
        x = k * L / n
        supports.insert(k, (f"P{k}", "pier", x - p / 2, x + p / 2))
    for key, cls, x0, x1 in supports:
        add(Part(key, cls, _box(x0, 0.0, 0.0, x1, W, support_top), sm))
        bw = min(0.6, x1 - x0)
        bx0 = (x0 + x1) / 2 - bw / 2
        for k, y in enumerate(ys):
            add(Part(f"{key}.b{k}", "bearing", _box(bx0, y, support_top, bx0 + bw, y + gw, cl), "elastomer"))
    for k, y in enumerate(ys):
        add(Part(f"G{k}", "girder", _box(0.0, y, cl, L, y + gw, cl + gd), gm))
    add(Part("D", "deck", _box(0.0, 0.0, cl + gd, L, W, cl + gd + dk), dm))
    top = cl + gd + dk
    add(Part("R0", "railing", _box(0.0, 0.0, top, L, 0.2, top + rh), "steel"))
    add(Part("R1", "railing", _box(0.0, W - 0.2, top, L, W, top + rh), "steel"))
    return d


# ---- validation -------------------------------------------------------------------------------------------
def _slab(p: Part) -> str:
    """The slab a piece belongs to ('S2' for 'S2:0'); a slab split around an opening is one slab."""
    return p.key.split(":")[0] if p.cls in ("floor slab", "roof") and ":" in p.key else ""


def _same_slab(p: Part, q: Part) -> bool:
    return q is not p and _slab(p) == _slab(q) != ""


def _supported(parts: list[Part]) -> set[str]:
    """Keys with a path down to the ground through parts they rest on (openings hang on their wall)."""
    ok = {p.key for p in parts if CLASSES[p.cls][2]}
    pieces: dict[str, list[Part]] = {}
    for p in parts:
        if _slab(p):
            pieces.setdefault(_slab(p), []).append(p)
    hosts = {p.key: p.host for p in parts if p.host}
    by_z: dict[int, list[Part]] = {}
    for p in parts:
        by_z.setdefault(round(p.box.hi[2] / TOL), []).append(p)
    changed = True
    while changed:
        changed = False
        for p in parts:
            if p.key in ok:
                continue
            if p.key in hosts:
                if hosts[p.key] in ok:
                    ok.add(p.key)
                    changed = True
                continue
            z = round(p.box.lo[2] / TOL)
            below = by_z.get(z, []) + by_z.get(z - 1, []) + by_z.get(z + 1, [])
            if any(q.key in ok and p.box.rests_on(q.box) for q in below) or any(
                    q.key in ok and _same_slab(p, q) and p.box.joins(q.box) for q in pieces.get(_slab(p), ())):
                ok.add(p.key)
                changed = True
    return ok


def supports_of(parts: list[Part]) -> list[tuple[str, str]]:
    """(supporting part, supported part) for every part resting on another, and every opening's wall."""
    out = [(p.host, p.key) for p in parts if p.host]
    tops: dict[int, list[Part]] = {}
    for p in parts:
        tops.setdefault(round(p.box.hi[2] / TOL), []).append(p)
    for p in parts:
        z = round(p.box.lo[2] / TOL)
        for q in tops.get(z, []) + tops.get(z - 1, []) + tops.get(z + 1, []):
            if q is not p and not p.host and p.box.rests_on(q.box):
                out.append((q.key, p.key))
    for a in parts:
        for b in parts:
            if a.key < b.key and _same_slab(a, b) and a.box.joins(b.box):
                out.append((a.key, b.key))
    return sorted(set(out))


def check(d: Design, road_links: Optional[int] = None) -> dict:
    """The validation report. road_links: how many explicit road connections a saved bridge has."""
    problems: list[str] = []
    keys = [p.key for p in d.parts]
    if len(set(keys)) != len(keys):
        problems.append("two parts share a key")
    by_key = {p.key: p for p in d.parts}
    for p in d.parts:
        if p.cls not in CLASSES or CLASSES[p.cls][0] != d.kind:
            problems.append(f"{p.key}: a {d.kind} can't have a {p.cls!r} part")
        if p.material not in MATERIALS:
            problems.append(f"{p.key}: unknown material {p.material!r}")
        problems += [f"{p.key} ({p.cls}) {x}" for x in p.box.problems()]
        if p.cls in OPENINGS:
            host = by_key.get(p.host or "")
            if host is None or host.cls not in ("wall", "partition"):
                problems.append(f"{p.key} ({p.cls}) isn't in a wall")
            elif not host.box.contains(p.box):
                problems.append(f"{p.key} ({p.cls}) sticks out of its wall {host.key}")
    if not problems:
        boxes = [p.box for p in d.parts]
        for i, j, v in BACKEND.intersections(boxes):
            a, b = d.parts[i], d.parts[j]
            if a.host == b.key or b.host == a.key:
                continue
            problems.append(f"{a.key} ({a.cls}) and {b.key} ({b.cls}) overlap by {v:.3f} m³")
        held = _supported(d.parts)
        loose = [p for p in d.parts if p.key not in held]
        problems += [f"{p.key} ({p.cls}) has nothing holding it up" for p in loose[:20]]
        problems += _rules(d)
    if d.kind == "bridge" and road_links is not None and road_links < 2:
        problems.append(f"the bridge has {road_links} road connection(s); it needs one at each end")
    mass = sum(p.box.volume * MATERIALS[p.material][0] for p in d.parts if p.material in MATERIALS)
    counts: dict[str, int] = {}
    for p in d.parts:
        counts[p.cls] = counts.get(p.cls, 0) + 1
    ext = bounds(p.box for p in d.parts) if d.parts else Box((0, 0, 0), (0, 0, 0))
    return {"status": "geometry invalid" if problems else "geometry valid", "problems": problems[:50],
            "problem_count": len(problems), "parts": len(d.parts), "by_class": counts,
            "extent_m": [round(v, 3) for v in ext.size], "mass_kg": round(mass), "geometry": BACKEND.name,
            "note": SAFETY_NOTE}


def _rules(d: Design) -> list[str]:
    out = []
    s = d.spec
    if d.kind == "building":
        W, D = to_base(s["width"], "length"), to_base(s["depth"], "length")
        frame = s["frame"]
        bay_x, bay_y = W / s["bays_x"], D / s["bays_y"]
        if frame in MAX_SPAN and bay_x > MAX_SPAN[frame]:
            out.append(f"beams span {bay_x:.1f} m between columns; {frame} is limited to {MAX_SPAN[frame]:g} m")
        if bay_y > SLAB_SPAN:
            out.append(f"slabs span {bay_y:.1f} m between beam lines; the limit is {SLAB_SPAN:g} m")
        if not any(p.cls == "door" for p in d.parts):
            out.append("the building has no door")
        floors = [p for p in d.parts if p.cls in ("floor slab", "roof")]
        for st in (p for p in d.parts if p.cls == "stair"):
            if not any(abs(f.box.hi[2] - st.box.hi[2]) <= TOL and f.box.joins(st.box) for f in floors):
                out.append(f"stair {st.key} doesn't come up through an opening to the floor above")
        if s["storeys"] > 1 and sum(p.cls == "stair" for p in d.parts) < s["storeys"] - 1:
            out.append("not every storey has a stair up to the next")
    else:
        L, n, m = to_base(s["length"], "length"), s["spans"], s["material"]
        if m in MAX_SPAN and L / n > MAX_SPAN[m]:
            out.append(f"spans are {L / n:.1f} m; {m} girders are limited to {MAX_SPAN[m]:g} m")
        if to_base(s["clearance"], "length") + TOL < to_base(s["required_clearance"], "length"):
            out.append(f"clearance {s['clearance']} is under the required {s['required_clearance']}")
        for cls in ("deck", "girder"):
            runs = sorted((p.box.lo[0], p.box.hi[0]) for p in d.parts if p.cls == cls)
            reach = 0.0
            for lo, hi in runs:
                if lo > reach + TOL:
                    break
                reach = max(reach, hi)
            if not runs or reach < L - TOL:
                out.append(f"the {cls} doesn't run the whole {L:g} m")
    return out


# ---- the world model --------------------------------------------------------------------------------------
def _m(v: float) -> Quantity:
    return Quantity(round(v, 6), "m")


APPROACH = 200.0  # m, the approach road made at each end of a bridge given no roads


def save(model, day: int, actor: str, parent: str, name: str, d: Design, roads: tuple[str, ...] = (),
         replace: Optional[str] = None, approaches: bool = False) -> dict:
    """Store a valid design as a structure entity with one component entity per part, 'supports' links for
    the load path and 'hosts' links for openings. replace: regenerate that structure's parts instead.
    approaches: also make a road meeting each end of a bridge's deck, in the same all-or-nothing edit."""
    report = check(d, road_links=None)
    if report["problems"]:
        raise ValidationError("the design was not saved: " + "; ".join(report["problems"][:8]))
    ext = bounds(p.box for p in d.parts)
    with model.edit(day, actor) as ed:
        if replace:
            sid = replace
            for c in model.children_ids(sid):
                ed.delete(c)
            ed.update(sid, size=tuple(_m(v) for v in ext.size), attrs={"spec": d.spec, "compiler": COMPILER})
        else:
            sid = ed.create(d.kind, name, parent=parent, size=tuple(_m(v) for v in ext.size),
                            attrs={"spec": d.spec, "compiler": COMPILER})
        ids = {}
        for p in d.parts:
            ids[p.key] = ed.create("component", f"{p.cls} {p.key}", parent=sid,
                                   position=tuple(_m(v) for v in p.box.lo), size=tuple(_m(v) for v in p.box.size),
                                   materials=[p.material], attrs={"class": p.cls, "key": p.key, "storey": p.storey,
                                                                  "function": CLASSES[p.cls][1]})
        for a, b in supports_of(d.parts):
            ed.connect(ids[a], "hosts" if by_host(d, b) == a else "supports", ids[b])
        if approaches and d.kind == "bridge":
            deck = [p.box for p in d.parts if p.cls == "deck"]
            top, width = max(b.hi[2] for b in deck), max(b.hi[1] for b in deck)
            roads = tuple(ed.create("road", f"{name} {end} approach", parent=parent,
                                    position=(_m(x), _m(0), _m(top - 0.3)), size=(_m(APPROACH), _m(width), _m(0.3)))
                          for end, x in (("west", -APPROACH), ("east", ext.hi[0])))
        for r in roads:
            ed.connect(r, "road_link", sid)
    return {"id": sid, **report}


def by_host(d: Design, key: str) -> Optional[str]:
    return d.part(key).host


def load(model, sid: str) -> Design:
    """A saved structure back as a design, from its component entities."""
    s = model.get(sid)
    if s is None or s["type"] not in ("building", "bridge"):
        raise NotFound(f"no building or bridge {sid!r}")
    kids = model.find(parent=sid, type="component", limit=1_000_000)
    host_of = {}
    for c in kids:
        for a, kind, b in model.links(c["id"]):
            if kind == "hosts" and b == c["id"]:
                host_of[c["id"]] = a
    key_of = {c["id"]: c["attrs"]["key"] for c in kids}
    parts = [Part(c["attrs"]["key"], c["attrs"]["class"], Box.at(c["position"], c["size"]),
                  (c["materials"] or [""])[0], c["attrs"].get("storey", 0), key_of.get(host_of.get(c["id"], "")))
             for c in kids]
    return Design(s["type"], dict(s["attrs"].get("spec", {})), parts)


def road_links(model, sid: str) -> int:
    return sum(1 for a, kind, b in model.links(sid) if kind == "road_link")


def road_problems(model, sid: str, d: Design) -> list[str]:
    """Each end of the deck needs a linked road whose end meets it (within 1 m, level within 0.5 m)."""
    pos = model.get(sid)["position"] or [0.0, 0.0, 0.0]
    deck = [p.box for p in d.parts if p.cls == "deck"]
    if not deck:
        return []
    x0, x1 = pos[0] + min(b.lo[0] for b in deck), pos[0] + max(b.hi[0] for b in deck)
    y0, y1 = pos[1] + min(b.lo[1] for b in deck), pos[1] + max(b.hi[1] for b in deck)
    top = pos[2] + max(b.hi[2] for b in deck)
    boxes = []
    for a, kind, b in model.links(sid):
        r = model.get(a if b == sid else b) if kind == "road_link" else None
        if r and r.get("position") and r.get("size"):
            boxes.append(Box.at(r["position"], r["size"]))

    def meets(edge_of, x):
        return any(abs(edge_of(r) - x) <= 1.0 and min(r.hi[1], y1) - max(r.lo[1], y0) > TOL
                   and abs(r.hi[2] - top) <= 0.5 for r in boxes)
    return [f"no road meets the {end} end of the deck" for end, ok in
            (("west", meets(lambda r: r.hi[0], x0)), ("east", meets(lambda r: r.lo[0], x1))) if not ok]


def check_saved(model, sid: str) -> dict:
    d = load(model, sid)
    r = check(d, road_links(model, sid) if d.kind == "bridge" else None)
    if d.kind == "bridge" and not r["problems"] and (more := road_problems(model, sid, d)):
        r.update(status="geometry invalid", problems=more, problem_count=len(more))
    return {"id": sid, "name": model.get(sid)["name"], "kind": d.kind, **r}
