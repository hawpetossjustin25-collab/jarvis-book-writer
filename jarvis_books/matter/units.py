"""Explicit units for the Matter Compiler's world model. Every length, angle, mass, area, volume, time and power
is stored in one base unit (meters, radians, kilograms, square meters, cubic meters, seconds, watts) and every
input must say its unit, so feet never silently mix with meters or degrees with radians."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from jarvis_books.errors import ValidationError

UNITS: dict[str, dict[str, float]] = {
    "length": {"m": 1.0, "cm": 0.01, "mm": 0.001, "km": 1000.0, "in": 0.0254, "ft": 0.3048, "yd": 0.9144,
               "mi": 1609.344},
    "angle": {"rad": 1.0, "deg": math.pi / 180.0},
    "mass": {"kg": 1.0, "g": 0.001, "t": 1000.0, "lb": 0.45359237},
    "area": {"m2": 1.0, "cm2": 1e-4, "km2": 1e6, "ft2": 0.09290304, "acre": 4046.8564224},
    "volume": {"m3": 1.0, "l": 0.001, "ft3": 0.028316846592},
    "time": {"s": 1.0, "min": 60.0, "h": 3600.0, "day": 86400.0},
    "power": {"W": 1.0, "kW": 1e3, "MW": 1e6},
}
BASE = {dim: next(u for u, f in table.items() if f == 1.0) for dim, table in UNITS.items()}
ALIASES = {"meter": "m", "meters": "m", "metre": "m", "metres": "m", "centimeters": "cm", "millimeters": "mm",
           "kilometers": "km", "inch": "in", "inches": "in", "foot": "ft", "feet": "ft", "'": "ft", '"': "in",
           "yard": "yd", "yards": "yd", "mile": "mi", "miles": "mi", "radian": "rad", "radians": "rad",
           "degree": "deg", "degrees": "deg", "°": "deg", "kilogram": "kg", "kilograms": "kg", "gram": "g",
           "grams": "g", "tonne": "t", "tonnes": "t", "pound": "lb", "pounds": "lb", "lbs": "lb", "m²": "m2",
           "sq m": "m2", "sq ft": "ft2", "ft²": "ft2", "acres": "acre", "m³": "m3", "liter": "l", "liters": "l",
           "litre": "l", "litres": "l", "second": "s", "seconds": "s", "minute": "min", "minutes": "min",
           "hour": "h", "hours": "h", "days": "day", "watt": "W", "watts": "W", "kw": "kW", "mw": "MW"}
_DIM_OF = {u: dim for dim, table in UNITS.items() for u in table}
_NUMBER = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(.+?)\s*$")


class UnitError(ValidationError):
    pass


def unit_of(name: str) -> str:
    u = ALIASES.get(name.strip(), ALIASES.get(name.strip().lower(), name.strip()))
    if u not in _DIM_OF:
        raise UnitError(f"unknown unit {name!r}")
    return u


def dimension(unit: str) -> str:
    return _DIM_OF[unit_of(unit)]


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str

    def __post_init__(self):
        object.__setattr__(self, "unit", unit_of(self.unit))
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)) or not math.isfinite(self.value):
            raise UnitError(f"{self.value!r} is not a finite number")
        object.__setattr__(self, "value", float(self.value))

    @property
    def dimension(self) -> str:
        return _DIM_OF[self.unit]

    @property
    def base(self) -> float:
        return self.value * UNITS[self.dimension][self.unit]

    def to(self, unit: str) -> "Quantity":
        return Quantity(convert(self.value, self.unit, unit), unit)

    def _same(self, other: "Quantity") -> float:
        if not isinstance(other, Quantity):
            raise UnitError(f"{other!r} has no unit")
        if other.dimension != self.dimension:
            raise UnitError(f"can't combine {self.dimension} ({self.unit}) with {other.dimension} ({other.unit})")
        return other.to(self.unit).value

    def __add__(self, other: "Quantity") -> "Quantity":
        return Quantity(self.value + self._same(other), self.unit)

    def __sub__(self, other: "Quantity") -> "Quantity":
        return Quantity(self.value - self._same(other), self.unit)

    def __lt__(self, other: "Quantity") -> bool:
        return self.value < self._same(other)

    def __le__(self, other: "Quantity") -> bool:
        return self.value <= self._same(other)

    def __str__(self) -> str:
        return f"{self.value:g} {self.unit}"


def convert(value: float, from_unit: str, to_unit: str) -> float:
    a, b = unit_of(from_unit), unit_of(to_unit)
    if _DIM_OF[a] != _DIM_OF[b]:
        raise UnitError(f"can't convert {_DIM_OF[a]} ({a}) to {_DIM_OF[b]} ({b})")
    table = UNITS[_DIM_OF[a]]
    return value * table[a] / table[b]


def parse(text: str) -> Quantity:
    """'12 ft', '3.5m', '90 degrees', '2e3 kg'. A bare number has no unit and is refused."""
    m = _NUMBER.match(str(text))
    if not m:
        raise UnitError(f"{text!r} needs a number and a unit, like '12 ft' or '3.5 m'")
    return Quantity(float(m.group(1)), m.group(2))


def to_base(value: "Quantity | str", dim: str) -> float:
    """A value in its dimension's base unit; a plain number is refused so nothing is guessed."""
    q = value if isinstance(value, Quantity) else parse(value) if isinstance(value, str) else None
    if q is None:
        raise UnitError(f"{value!r} needs a unit (for example '{value} {BASE[dim]}')")
    if q.dimension != dim:
        raise UnitError(f"{q} is a {q.dimension}, not a {dim}")
    return q.base
