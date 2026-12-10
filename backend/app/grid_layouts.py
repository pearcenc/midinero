"""Saved grid column layouts (#0437): what a layout may hold, checked once.

A layout is presentation only: which of a grid's columns are shown, in what
order, and at what widths. It lives in the open database's ``grid_layouts``
table, one row per grid, so each set of books keeps its own arrangement
(``docs/architecture.md`` § Configuration). It never changes what the books
mean, and it is outside the agent's reporting surface.

The backend does not know any grid's columns; the frontend owns them and drops
an id it no longer has (``frontend/src/utils/gridColumns.ts``). What is checked
here is everything that can be checked without them: the grid id is one the app
has, column ids are short tokens, widths are clamped to a sane range, and the
stored document is bounded.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Final, Literal, TypedDict, get_args

#: Every grid with column controls. Adding a grid is adding its id here and in
#: ``frontend/src/components/grid/useGridColumns.ts``.
GridId = Literal[
    "ledger",
    "ledger-search",
    "bills",
    "accounts",
    "forecast",
    "chat-history",
]
GRID_IDS: Final[frozenset[str]] = frozenset(get_args(GridId))

#: Column widths are whole pixels in this range; the frontend also applies
#: each column's own minimum.
MIN_COLUMN_WIDTH: Final = 24
MAX_COLUMN_WIDTH: Final = 2000
#: No grid has more than a dozen columns; this bounds a hostile request.
MAX_COLUMNS: Final = 64
#: The stored document, as compact JSON, in bytes.
MAX_LAYOUT_BYTES: Final = 8192

_COLUMN_ID: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")


class GridLayout(TypedDict):
    order: list[str]
    hidden: list[str]
    widths: dict[str, int]


class GridLayoutError(ValueError):
    """A layout or grid id the app refuses to store."""


def check_grid_id(grid_id: str) -> str:
    if grid_id not in GRID_IDS:
        raise GridLayoutError(f"unknown grid: {grid_id!r}")
    return grid_id


def _column_ids(name: str, value: object) -> list[str]:
    if not isinstance(value, list):
        raise GridLayoutError(f"{name} must be a list of column ids")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not _COLUMN_ID.fullmatch(item):
            raise GridLayoutError(f"{name} holds an invalid column id: {item!r}")
        if item not in out:
            out.append(item)
    if len(out) > MAX_COLUMNS:
        raise GridLayoutError(f"{name} names more than {MAX_COLUMNS} columns")
    return out


def clamp_width(width: float) -> int:
    return min(MAX_COLUMN_WIDTH, max(MIN_COLUMN_WIDTH, round(width)))


def _widths(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise GridLayoutError("widths must map column ids to pixels")
    if len(value) > MAX_COLUMNS:
        raise GridLayoutError(f"widths names more than {MAX_COLUMNS} columns")
    out: dict[str, int] = {}
    for key, width in value.items():
        if not isinstance(key, str) or not _COLUMN_ID.fullmatch(key):
            raise GridLayoutError(f"widths holds an invalid column id: {key!r}")
        # bool is an int subclass; a width of `true` is a client bug.
        if isinstance(width, bool) or not isinstance(width, int | float):
            raise GridLayoutError(f"width of {key!r} must be a number")
        if width != width or width in (float("inf"), float("-inf")):
            raise GridLayoutError(f"width of {key!r} must be finite")
        out[key] = clamp_width(width)
    return out


def normalize_layout(raw: Mapping[str, object]) -> GridLayout:
    """The layout to store: validated, deduplicated, widths clamped.

    Raises :class:`GridLayoutError` for anything that is not a layout, rather
    than storing a document the frontend would have to second-guess.
    """
    unknown = set(raw) - {"order", "hidden", "widths"}
    if unknown:
        raise GridLayoutError(f"unknown layout keys: {sorted(unknown)}")
    layout: GridLayout = {
        "order": _column_ids("order", raw.get("order", [])),
        "hidden": _column_ids("hidden", raw.get("hidden", [])),
        "widths": _widths(raw.get("widths", {})),
    }
    size = len(json.dumps(layout, separators=(",", ":")).encode())
    if size > MAX_LAYOUT_BYTES:
        raise GridLayoutError(
            f"layout is {size} bytes; the limit is {MAX_LAYOUT_BYTES}"
        )
    return layout
