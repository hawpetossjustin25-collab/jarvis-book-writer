"""Geometry for the Matter Compiler's construction compiler, behind one small interface so the compiler isn't tied
to a geometry library. Authoritative geometry is a set of axis-aligned solids in a structure's own frame (meters,
z up); display meshes are made from it separately and never fed back.

The built-in box backend covers what the building and bridge compilers produce today. Open CASCADE (LGPL 2.1 with
an exception; Python bindings mainly via conda) and CGAL (GPL or commercial) were evaluated for curved and boolean
solids; neither installs cleanly with pip on the laptop's Python 3.12, so they stay candidates behind `Backend`."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Protocol

TOL = 0.001  # 1 mm: closer than this counts as touching, thinner than this counts as degenerate
MIN_AREA = 1e-4  # m², the least footprint overlap that counts as one part resting on another


@dataclass(frozen=True)
class Box:
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    @staticmethod
    def at(origin, size) -> "Box":
        return Box(tuple(float(v) for v in origin), tuple(float(o) + float(s) for o, s in zip(origin, size)))

    @property
    def size(self) -> tuple[float, float, float]:
        return tuple(h - lo for lo, h in zip(self.lo, self.hi))

    @property
    def volume(self) -> float:
        x, y, z = self.size
        return x * y * z

    def problems(self) -> list[str]:
        if not all(math.isfinite(v) for v in self.lo + self.hi):
            return ["has a non-finite coordinate"]
        thin = [a for a, s in zip("xyz", self.size) if s < TOL]
        return [f"is degenerate (thinner than 1 mm along {', '.join(thin)})"] if thin else []

    def overlap(self, other: "Box") -> float:
        """Volume shared with `other`; faces that only touch share none."""
        v = 1.0
        for a in range(3):
            d = min(self.hi[a], other.hi[a]) - max(self.lo[a], other.lo[a])
            if d <= TOL:
                return 0.0
            v *= d
        return v

    def contains(self, other: "Box") -> bool:
        return all(self.lo[a] - TOL <= other.lo[a] and other.hi[a] <= self.hi[a] + TOL for a in range(3))

    def rests_on(self, other: "Box") -> bool:
        """This box's bottom face sits on `other`'s top face over a real area."""
        if abs(self.lo[2] - other.hi[2]) > TOL:
            return False
        dx = min(self.hi[0], other.hi[0]) - max(self.lo[0], other.lo[0])
        dy = min(self.hi[1], other.hi[1]) - max(self.lo[1], other.lo[1])
        return dx > 0 and dy > 0 and dx * dy >= MIN_AREA

    def joins(self, other: "Box") -> bool:
        """Side by side: one face against one of `other`'s over a real area (not just an edge)."""
        for a in range(3):
            if abs(self.hi[a] - other.lo[a]) <= TOL or abs(other.hi[a] - self.lo[a]) <= TOL:
                b, c = [k for k in range(3) if k != a]
                db = min(self.hi[b], other.hi[b]) - max(self.lo[b], other.lo[b])
                dc = min(self.hi[c], other.hi[c]) - max(self.lo[c], other.lo[c])
                if db > TOL and dc > TOL and db * dc >= MIN_AREA:
                    return True
        return False

    def corners(self) -> list[tuple[float, float, float]]:
        return [(x, y, z) for z in (self.lo[2], self.hi[2]) for y in (self.lo[1], self.hi[1])
                for x in (self.lo[0], self.hi[0])]


def bounds(boxes: Iterable[Box]) -> Box:
    boxes = list(boxes)
    return Box(tuple(min(b.lo[a] for b in boxes) for a in range(3)),
               tuple(max(b.hi[a] for b in boxes) for a in range(3)))


# face -> (axis, side, the 4 corner indices in counter-clockwise order seen from outside)
_FACES = ((0, 0, (0, 4, 6, 2)), (0, 1, (1, 3, 7, 5)), (1, 0, (0, 1, 5, 4)), (1, 1, (2, 6, 7, 3)),
          (2, 0, (0, 2, 3, 1)), (2, 1, (4, 5, 7, 6)))


def box_mesh(b: Box) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]], list[int]]:
    """24 vertices (flat normals), 12 outward-facing triangles."""
    c = b.corners()
    pos, nor, idx = [], [], []
    for axis, side, quad in _FACES:
        n = [0.0, 0.0, 0.0]
        n[axis] = 1.0 if side else -1.0
        base = len(pos)
        pos += [c[i] for i in quad]
        nor += [tuple(n)] * 4
        idx += [base, base + 1, base + 2, base, base + 2, base + 3]
    return pos, nor, idx


class Backend(Protocol):
    name: str

    def intersections(self, boxes: list[Box]) -> list[tuple[int, int, float]]: ...


class BoxBackend:
    """Exact axis-aligned solids; intersections by a sweep along x (n log n plus the pairs that touch in x)."""
    name = "built-in boxes"

    def intersections(self, boxes: list[Box]) -> list[tuple[int, int, float]]:
        order = sorted(range(len(boxes)), key=lambda i: boxes[i].lo[0])
        active: list[int] = []
        out = []
        for i in order:
            b = boxes[i]
            active = [j for j in active if boxes[j].hi[0] - TOL > b.lo[0]]
            for j in active:
                v = b.overlap(boxes[j])
                if v > 0:
                    out.append((min(i, j), max(i, j), v))
            active.append(i)
        return sorted(out)


BACKEND: Backend = BoxBackend()
