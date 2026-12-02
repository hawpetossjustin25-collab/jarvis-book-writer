"""The Matter Compiler's building and bridge compiler: geometry, validation, the world model, exports, Game Tests
and Jarvis tools."""
from __future__ import annotations

import base64
import json
import random
import re
import struct

import pytest

from jarvis_books.assistant.permissions import READ, SAFE, PermissionGate, level_of
from jarvis_books.assistant.tools import ToolBox
from jarvis_books.errors import ValidationError
from jarvis_books.jobs import JobManager
from jarvis_books.matter import MatterGame
from jarvis_books.matter import construct as K
from jarvis_books.matter.export import ifc_guid, to_gltf, to_ifc
from jarvis_books.matter.geometry import TOL, Box, BoxBackend, box_mesh
from jarvis_books.matter.units import Quantity
from jarvis_books.quality import QualityEngine, QualityStore

T0 = 1_800_000_000.0


@pytest.fixture
def game(tmp_path):
    g = MatterGame(tmp_path / "game" / "matter.db", clock=lambda: T0, seed=5)
    g.start()
    yield g
    g.close()


def _part(d, cls):
    return [p for p in d.parts if p.cls == cls]


# ---- geometry ---------------------------------------------------------------------------------------------
def test_boxes_overlap_touch_contain_and_rest():
    a, b = Box.at((0, 0, 0), (2, 2, 2)), Box.at((1, 1, 1), (2, 2, 2))
    assert a.overlap(b) == pytest.approx(1.0)
    touching = Box.at((2, 0, 0), (1, 1, 1))
    assert a.overlap(touching) == 0.0  # faces that touch share no volume
    assert Box.at((0.5, 0.5, 2), (1, 1, 1)).rests_on(a)
    assert not Box.at((0.5, 0.5, 2.1), (1, 1, 1)).rests_on(a)  # 10 cm above isn't resting
    assert not Box.at((2, 0, 2), (1, 1, 1)).rests_on(a)  # only an edge touches
    assert a.contains(Box.at((0.2, 0, 0.2), (1, 2, 1))) and not a.contains(b)
    assert Box.at((0, 0, 0), (1, 0.0005, 1)).problems() and not a.problems()
    assert Box((0, 0, float("nan")), (1, 1, 1)).problems() == ["has a non-finite coordinate"]


def test_box_meshes_face_outward():
    pos, nor, idx = box_mesh(Box.at((1, 2, 3), (4, 5, 6)))
    assert len(pos) == 24 and len(idx) == 36
    for t in range(0, 36, 3):
        p0, p1, p2 = (pos[i] for i in idx[t:t + 3])
        u = [p1[k] - p0[k] for k in range(3)]
        v = [p2[k] - p0[k] for k in range(3)]
        n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        assert sum(n[k] * nor[idx[t]][k] for k in range(3)) > 0


def test_sweep_finds_exactly_the_pairs_a_brute_force_finds():
    rnd = random.Random(3)
    boxes = [Box.at([rnd.uniform(0, 30) for _ in range(3)], [rnd.uniform(0.5, 4) for _ in range(3)])
             for _ in range(250)]
    brute = sorted((i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes))
                   if boxes[i].overlap(boxes[j]) > 0)
    assert [(i, j) for i, j, _ in BoxBackend().intersections(boxes)] == brute and brute


# ---- buildings --------------------------------------------------------------------------------------------
def test_a_default_building_is_made_of_real_parts_and_is_geometry_valid():
    spec = K.BuildingSpec()
    d = K.compile_building(spec)
    r = K.check(d)
    assert r["status"] == "geometry valid" and r["problems"] == []
    grid = (spec.bays_x + 1) * (spec.bays_y + 1)
    c = r["by_class"]
    assert c["footing"] == grid and c["column"] == grid * spec.storeys and c["beam"] == (spec.bays_y + 1) * 3
    assert c["stair"] == spec.storeys - 1 and c["door"] == 1 and c["roof"] == 1
    assert c["floor slab"] == 8  # 2 floors, each in 4 pieces around its stair opening
    assert r["extent_m"][:2] == [20.0, 12.0] and r["mass_kg"] > 0 and "not a structural safety" in r["note"]
    for o in _part(d, "window") + _part(d, "door"):
        assert d.part(o.host).box.contains(o.box)
    assert K._supported(d.parts) == {p.key for p in d.parts}  # every part has a path to the ground


def test_feet_and_meters_give_the_same_building_and_bare_numbers_are_refused():
    a = K.compile_building(K.BuildingSpec(width="60 ft", depth="12 m"))
    b = K.compile_building(K.BuildingSpec(width="18.288 m", depth="12 m"))
    assert [p.box for p in a.parts] == [p.box for p in b.parts]
    with pytest.raises(ValidationError, match="needs a unit"):
        K.compile_building(K.BuildingSpec(width=20))
    with pytest.raises(ValidationError, match="not a length"):
        K.compile_building(K.BuildingSpec(width="20 kg"))
    with pytest.raises(ValidationError, match="unknown building setting"):
        K.BuildingSpec.of({"colour": "red"})
    with pytest.raises(ValidationError, match="materials are"):
        K.compile_building(K.BuildingSpec(frame="cheese"))
    with pytest.raises(ValidationError, match="storeys"):
        K.compile_building(K.BuildingSpec(storeys=0))
    with pytest.raises(ValidationError, match="2.1 m door"):
        K.compile_building(K.BuildingSpec(storey_height="2.5 m"))


def test_collisions_floating_parts_and_loose_openings_are_found():
    d = K.compile_building(K.BuildingSpec(storeys=2))
    col = d.part("C0.1.0")
    d.parts.append(K.Part("X0", "partition", Box.at((col.box.lo[0] - 1, 0.1, col.box.lo[2]), (2, 0.1, 1)),
                          "masonry", 0))  # through a column and the front wall
    probs = K.check(d)["problems"]
    assert any("C0.1.0 (column)" in p and "X0 (partition)" in p and "overlap" in p for p in probs)

    d = K.compile_building(K.BuildingSpec(storeys=2))
    d.parts.append(K.Part("X", "partition", Box.at((5, 5, 3), (2, 0.1, 1)), "masonry", 0))
    assert "X (partition) has nothing holding it up" in K.check(d)["problems"]

    d = K.compile_building(K.BuildingSpec(storeys=1))
    w = _part(d, "window")[0]
    w.box = Box(w.box.lo, (w.box.hi[0], w.box.hi[1] + 0.5, w.box.hi[2]))
    assert any("sticks out of its wall" in p for p in K.check(d)["problems"])
    w.host = None
    assert any("isn't in a wall" in p for p in K.check(d)["problems"])


def test_building_rules_spans_doors_and_stairs():
    assert any("slabs span 15.0 m" in p for p in K.check(K.compile_building(K.BuildingSpec(depth="30 m")))
               ["problems"])
    assert any("timber is limited to 15 m" in p for p in K.check(K.compile_building(
        K.BuildingSpec(width="40 m", bays_x=2, frame="timber")))["problems"])
    d = K.compile_building(K.BuildingSpec(storeys=3))
    d.parts = [p for p in d.parts if p.cls not in ("door", "stair")]
    assert {"the building has no door", "not every storey has a stair up to the next"} <= set(K.check(d)["problems"])
    no_stairs = K.compile_building(K.BuildingSpec(storeys=2, stairs=False))
    assert "not every storey has a stair up to the next" in K.check(no_stairs)["problems"]


# ---- bridges ----------------------------------------------------------------------------------------------
def test_a_bridge_has_supports_bearings_girders_deck_and_railings():
    d = K.compile_bridge(K.BridgeSpec())
    r = K.check(d)
    assert r["status"] == "geometry valid", r["problems"]
    assert r["by_class"] == {"abutment": 2, "pier": 2, "bearing": 16, "girder": 4, "deck": 1, "railing": 2}
    assert r["extent_m"] == [90.0, 12.0, 9.2]
    assert "the bridge has 1 road connection(s); it needs one at each end" in K.check(d, road_links=1)["problems"]


def test_bridge_rules_span_clearance_and_continuity():
    assert any("steel girders are limited to 60 m" in p for p in K.check(K.compile_bridge(K.BridgeSpec(spans=1)))
               ["problems"])
    low = K.compile_bridge(K.BridgeSpec(clearance="4 m"))
    assert "clearance 4 m is under the required 5 m" in K.check(low)["problems"]
    d = K.compile_bridge(K.BridgeSpec())
    deck = _part(d, "deck")[0]
    d.parts.remove(deck)
    lo, hi = deck.box.lo, deck.box.hi
    d.parts += [K.Part("D1", "deck", Box(lo, (40, hi[1], hi[2])), deck.material),
                K.Part("D2", "deck", Box((42, lo[1], lo[2]), hi), deck.material)]
    probs = K.check(d)["problems"]
    assert "the deck doesn't run the whole 90 m" in probs
    with pytest.raises(ValidationError, match="don't fit"):
        K.compile_bridge(K.BridgeSpec(girders=30))


# ---- the world model --------------------------------------------------------------------------------------
def test_a_valid_building_is_saved_as_components_with_its_load_path(game):
    r = game.design_building("India", "Science Hall", storeys=2, width="12 m", depth="8 m", bays_x=2, bays_y=1)
    sid = r["id"]
    assert sid.startswith("bld-") and r["status"] == "geometry valid"
    s = game.model.get(sid)
    assert s["parent"] == game.region_entity("India") and s["attrs"]["compiler"] == K.COMPILER
    kids = game.model.find(parent=sid, type="component", limit=10_000)
    assert len(kids) == r["parts"] and all(k["id"].startswith("cmp-") for k in kids)
    links = {(a, kind, b) for k in kids for a, kind, b in game.model.links(k["id"])}
    assert sum(kind == "hosts" for _, kind, _ in links) == r["by_class"]["door"] + r["by_class"].get("window", 0)
    assert sum(kind == "supports" for _, kind, _ in links) >= len(kids) - r["by_class"]["footing"]
    assert game.check_structure(sid)["status"] == "geometry valid"
    loaded = K.load(game.model, sid)

    def boxes(parts):
        return sorted((p.key, p.cls, p.host, [round(v, 6) for v in p.box.lo + p.box.hi]) for p in parts)
    assert boxes(loaded.parts) == boxes(K.compile_building(K.BuildingSpec.of(s["attrs"]["spec"])).parts)
    assert game.model.audit() == []


def test_an_invalid_design_is_not_saved(game):
    before = game.model.counts()
    with pytest.raises(ValidationError, match="was not saved"):
        game.design_building("India", "Too Deep", depth="40 m")
    assert game.model.counts() == before


def test_a_bridge_gets_approach_roads_and_a_missing_link_is_found(game):
    r = game.design_bridge("Brazil", "Harbor Bridge")
    sid = r["id"]
    roads = [a for a, kind, b in game.model.links(sid) if kind == "road_link"]
    assert len(roads) == 2 and all(game.model.get(x)["type"] == "road" for x in roads)
    assert game.check_structure(sid)["status"] == "geometry valid"
    with game.model.edit(game.state["day"], "you") as ed:
        ed.disconnect(roads[0], "road_link", sid)
    assert "it needs one at each end" in game.check_structure(sid)["problems"][0]
    with pytest.raises(ValidationError, match="a road at each end"):
        game.design_bridge("Brazil", "Half Bridge", roads=(roads[0],))


def test_redesign_regenerates_parts_with_new_ids_and_keeps_history(game):
    r = game.design_building("India", "Depot", storeys=1, width="10 m", depth="8 m", bays_x=1, bays_y=1)
    sid = r["id"]
    old = set(game.model.children_ids(sid))
    r2 = game.redesign(sid, storeys=2)
    new = set(game.model.children_ids(sid))
    assert r2["id"] == sid and r2["by_class"]["column"] == 8 and not old & new
    assert all(game.model.get(x) is None for x in old)
    assert game.model.get(sid)["attrs"]["spec"]["storeys"] == 2
    assert [h["op"] for h in game.model.history(sid)][:2] == ["update", "create"]
    with pytest.raises(ValidationError):
        game.redesign(sid, depth="40 m")
    assert set(game.model.children_ids(sid)) == new  # a failed redesign leaves the saved one alone
    assert game.model.audit() == []


# ---- exports ----------------------------------------------------------------------------------------------
def _refs_resolve(text: str) -> None:
    defined = {int(m) for m in re.findall(r"^#(\d+)=", text, re.M)}
    used = {int(m) for m in re.findall(r"#(\d+)", text)}
    assert used <= defined


@pytest.mark.parametrize("kind", ["building", "bridge"])
def test_ifc_export_is_schema_valid_ifc4x3(tmp_path, kind):
    d = K.compile_building(K.BuildingSpec()) if kind == "building" else K.compile_bridge(K.BridgeSpec())
    path = to_ifc(d, "Ridge Tower 'East'", "bld-000001", tmp_path / "x.ifc")
    text = path.read_text(encoding="ascii")
    assert "FILE_SCHEMA(('IFC4X3_ADD2'));" in text
    _refs_resolve(text)
    ifc = pytest.importorskip("ifcopenshell")
    import ifcopenshell.validate
    f = ifc.open(str(path))
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, log)
    assert log.statements == []
    assert len(f.by_type("IfcBuiltElement")) == len(d.parts)
    assert len(f.by_type("IfcBuilding" if kind == "building" else "IfcBridge")) == 1
    assert f.by_type("IfcProject")[0].Name == "Ridge Tower 'East'"
    if kind == "building":
        assert len(f.by_type("IfcBuildingStorey")) == 4 and len(f.by_type("IfcDoor")) == 1
        assert f.by_type("IfcSlab")[0].PredefinedType in ("BASESLAB", "FLOOR", "ROOF")
    else:
        assert {c.PredefinedType for c in f.by_type("IfcColumn")} == {"PIERSTEM"}
    tags = sorted(e.Tag for e in f.by_type("IfcBuiltElement"))
    assert tags == sorted(p.key for p in d.parts)


def test_ifc_ids_are_stable_and_unique():
    assert ifc_guid("bld-1/C0") == ifc_guid("bld-1/C0") != ifc_guid("bld-1/C1")
    ids = {ifc_guid(f"k{i}") for i in range(5000)}
    assert len(ids) == 5000 and all(len(g) == 22 and g[0] in "0123" for g in ids)


def test_gltf_export_is_one_mesh_per_material_with_valid_buffers(tmp_path):
    d = K.compile_building(K.BuildingSpec(storeys=2))
    doc = json.loads(to_gltf(d, "Hall", "bld-000002", tmp_path / "h.gltf").read_text())
    blob = base64.b64decode(doc["buffers"][0]["uri"].split(",", 1)[1])
    assert doc["asset"]["version"] == "2.0" and len(blob) == doc["buffers"][0]["byteLength"]
    mats = sorted({p.material for p in d.parts})
    assert [m["name"] for m in doc["materials"]] == mats and len(doc["meshes"]) == len(mats)
    held = [k for n in doc["nodes"][:-1] for k in n["extras"]["parts"]]
    assert sorted(held) == sorted(p.key for p in d.parts)
    for mesh in doc["meshes"]:
        prim = mesh["primitives"][0]
        pa, ia = doc["accessors"][prim["attributes"]["POSITION"]], doc["accessors"][prim["indices"]]
        pv, iv = doc["bufferViews"][pa["bufferView"]], doc["bufferViews"][ia["bufferView"]]
        assert pv["byteOffset"] % 4 == 0 and pv["byteOffset"] + pv["byteLength"] <= len(blob)
        pts = struct.unpack_from(f"<{pa['count'] * 3}f", blob, pv["byteOffset"])
        idx = struct.unpack_from(f"<{ia['count']}I", blob, iv["byteOffset"])
        assert max(idx) < pa["count"] and ia["count"] % 36 == 0
        ys = pts[1::3]
        assert min(ys) == pytest.approx(pa["min"][1], abs=TOL) and max(ys) == pytest.approx(pa["max"][1], abs=TOL)
    assert doc["accessors"][0]["max"][1] > 0  # z up became glTF's y up


def test_exports_from_a_saved_structure_land_in_the_game_folder(game):
    sid = game.design_bridge("Brazil", "Old Mill Crossing", length="40 m", spans=2)["id"]
    for fmt in ("ifc", "gltf"):
        out = game.export_structure(sid, fmt)
        assert out["file"].endswith(f"{sid}.{fmt}") and out["bytes"] > 1000 and out["parts"] > 10
    with pytest.raises(ValidationError):
        game.export_structure(sid, "dwg")


# ---- Game Tests and Jarvis --------------------------------------------------------------------------------
def test_game_tests_check_every_structure_and_dark_rsi_rebuilds_damage(game, tmp_path):
    sid = game.design_building("India", "North Depot", storeys=1, width="10 m", depth="8 m", bays_x=1, bays_y=1)["id"]
    game.design_bridge("India", "River Bridge", length="40 m", spans=2)
    q = QualityEngine(QualityStore(tmp_path / "quality.db"), game, clock=lambda: T0)
    r = q.run("structures")
    assert r["complete"] and r["counts"] == {"PASSED": 2}
    col = next(c for c in game.model.find(parent=sid, type="component", limit=100) if c["attrs"]["class"] == "column")
    data = {k: col[k] for k in ("position", "rotation", "size", "materials", "attrs", "state")}
    data["position"] = [0.0, 3.0, 0.25]  # moved outside the API into the left wall
    game.store.db.execute("UPDATE entities SET data=? WHERE id=?", (json.dumps(data), col["id"]))
    r = q.run("structures")
    assert not r["complete"] and r["failed"][0]["object"] == "matter.buildings"
    assert "overlap" in r["failed"][0]["found"]
    assert r["repairs"][0]["action"] == "rebuild" and r["repairs"][0]["outcome"] == "rebuilt"  # Dark RSI
    assert game.check_structure(sid)["status"] == "geometry valid"
    assert {"building", "bridge"} <= {p.object_type for p in q.profiles_for("everything")}


def test_jarvis_designs_checks_and_exports_behind_the_right_permissions(library, game):
    assert level_of("matter_design_building") == SAFE and level_of("matter_design_bridge") == SAFE
    assert level_of("matter_structures") == READ and level_of("matter_check_structure") == READ
    assert level_of("matter_export_structure") == SAFE
    box = ToolBox(library, writer=None, index=None, jobs=JobManager(library, workers=1), gate=PermissionGate(library))
    box.matter = game
    made = box.call("matter_design_building", {"region": "India", "name": "Ridge Tower", "storeys": 2})
    assert made["status"] == "geometry valid"
    assert game.model.history(made["id"])[0]["actor"] == "Jarvis"
    assert "was not saved" in box.call("matter_design_building", {"region": "India", "name": "X",
                                                                  "depth": "50 m"})["error"]
    bridge = box.call("matter_design_bridge", {"region": "India", "name": "Harbor Bridge", "length": "60 m"})
    assert {s["id"] for s in box.call("matter_structures", {})["structures"]} == {made["id"], bridge["id"]}
    assert box.call("matter_check_structure", {"id": bridge["id"]})["status"] == "geometry valid"
    assert box.call("matter_export_structure", {"id": made["id"], "format": "gltf"})["format"] == "gltf"
    assert "error" in box.call("matter_check_structure", {"id": "bld-999999"})
    assert "matter_design_bridge" in {d["name"] for d in box.select("design a bridge in India called Harbor Bridge")}
    assert "matter_export_structure" in {d["name"] for d in box.select("export bld-000120 to ifc")}


def test_quantities_work_as_settings():
    d = K.compile_building(K.BuildingSpec.of({"width": Quantity(20, "m")}))
    assert K.check(d)["extent_m"][0] == 20.0


def test_stairs_come_up_through_an_opening_in_the_floor_above():
    d = K.compile_building(K.BuildingSpec(storeys=3))
    assert K.check(d)["status"] == "geometry valid"
    for st in _part(d, "stair"):
        above = [p for p in d.parts if p.cls == "floor slab" and p.storey == st.storey + 1]
        assert any(abs(p.box.hi[2] - st.box.hi[2]) <= TOL for p in above)  # it reaches the floor level
        assert all(p.box.overlap(st.box) == 0 for p in above)  # through the opening, not into the slab
    solid = K.compile_building(K.BuildingSpec(storeys=2))
    pieces = [p for p in solid.parts if p.key.startswith("S1:")]
    solid.parts = [p for p in solid.parts if p not in pieces]
    solid.parts.append(K.Part("S1", "floor slab", Box(pieces[0].box.lo, (20.0, 12.0, pieces[0].box.hi[2])),
                              "reinforced concrete", 1))
    assert any("ST0 (stair) and S1 (floor slab) overlap" in p for p in K.check(solid)["problems"])
    st = _part(solid, "stair")[0]
    st.box = Box(st.box.lo, (st.box.hi[0], st.box.hi[1], pieces[0].box.lo[2]))  # stops under a solid floor
    assert "stair ST0 doesn't come up through an opening to the floor above" in K.check(solid)["problems"]


def test_capitalised_materials_get_their_span_limits():
    assert any("steel girders are limited to 60 m" in p
               for p in K.check(K.compile_bridge(K.BridgeSpec(spans=1, material="Steel")))["problems"])
    d = K.compile_building(K.BuildingSpec(width="40 m", bays_x=2, frame="Timber", walls=" Masonry "))
    assert d.spec["frame"] == "timber" and d.spec["walls"] == "masonry"
    assert any("timber is limited to 15 m" in p for p in K.check(d)["problems"])


def test_a_rejected_bridge_leaves_no_roads_behind(game):
    before = game.model.counts()
    with pytest.raises(ValidationError, match="was not saved"):
        game.design_bridge("Brazil", "Too Long", spans=1)
    assert game.model.counts() == before


def test_approach_roads_meet_the_deck_ends_and_a_moved_road_is_found(game):
    sid = game.design_bridge("Brazil", "Ridge Crossing", length="60 m", spans=2)["id"]
    roads = {game.model.get(a)["name"]: game.model.get(a) for a, kind, b in game.model.links(sid)
             if kind == "road_link"}
    west, east = roads["Ridge Crossing west approach"], roads["Ridge Crossing east approach"]
    assert west["position"][0] + west["size"][0] == pytest.approx(0.0) and east["position"][0] == pytest.approx(60.0)
    deck_top = max(p.box.hi[2] for p in K.load(game.model, sid).parts if p.cls == "deck")
    assert west["position"][2] + west["size"][2] == pytest.approx(deck_top)
    assert game.check_structure(sid)["status"] == "geometry valid"
    with game.model.edit(game.state["day"], "you") as ed:
        ed.update(east["id"], position=("500 m", "0 m", "0 m"))
    r = game.check_structure(sid)
    assert r["status"] == "geometry invalid" and r["problems"] == ["no road meets the east end of the deck"]


def test_a_new_world_does_not_overwrite_the_last_worlds_exports(tmp_path):
    now = {"t": T0}
    g = MatterGame(tmp_path / "game" / "matter.db", clock=lambda: now["t"], seed=5)
    g.start()
    try:
        sid = g.design_building("India", "First", storeys=1, width="10 m", depth="8 m", bays_x=1, bays_y=1)["id"]
        first = g.export_structure(sid, "ifc")["file"]
        now["t"] += 3600
        g.start(reset=True)
        sid2 = g.design_bridge("India", "Second", length="40 m", spans=2)["id"]
        second = g.export_structure(sid2, "ifc")["file"]
        assert first != second and "First" in open(first).read() and "IFCBRIDGE" not in open(first).read()
    finally:
        g.close()
