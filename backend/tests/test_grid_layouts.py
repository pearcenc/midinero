"""What a saved grid layout may hold (#0437): the pure checks."""

from __future__ import annotations

import pytest

from app import grid_layouts
from app.grid_layouts import GridLayoutError, normalize_layout


def test_every_frontend_grid_has_an_id() -> None:
    assert {
        "ledger",
        "ledger-search",
        "bills",
        "accounts",
        "forecast",
        "chat-history",
    } == grid_layouts.GRID_IDS


def test_an_empty_layout_is_the_defaults() -> None:
    assert normalize_layout({}) == {"order": [], "hidden": [], "widths": {}}


def test_ids_are_deduplicated_in_order() -> None:
    layout = normalize_layout({"order": ["b", "a", "b"], "hidden": ["c", "c"]})
    assert layout["order"] == ["b", "a"]
    assert layout["hidden"] == ["c"]


@pytest.mark.parametrize(
    ("width", "stored"),
    [(10, 24), (24, 24), (180.6, 181), (2000, 2000), (5000, 2000)],
)
def test_widths_are_whole_pixels_in_range(width: float, stored: int) -> None:
    assert normalize_layout({"widths": {"payee": width}})["widths"] == {"payee": stored}


@pytest.mark.parametrize(
    "raw",
    [
        {"order": "payee"},
        {"order": [1]},
        {"order": ["Payee"]},
        {"order": ["has space"]},
        {"order": ["x" * 41]},
        {"hidden": [None]},
        {"widths": []},
        {"widths": {"payee": "wide"}},
        {"widths": {"payee": True}},
        {"widths": {"payee": float("nan")}},
        {"widths": {"payee": float("inf")}},
        {"widths": {"Bad": 100}},
        {"colour": "red"},
        {"order": [f"c{i}" for i in range(grid_layouts.MAX_COLUMNS + 1)]},
        {"widths": {f"c{i}": 100 for i in range(grid_layouts.MAX_COLUMNS + 1)}},
    ],
)
def test_anything_else_is_refused(raw: dict[str, object]) -> None:
    with pytest.raises(GridLayoutError):
        normalize_layout(raw)


def test_the_stored_document_is_bounded() -> None:
    long_ids = [f"c{i:02d}{'x' * 36}" for i in range(grid_layouts.MAX_COLUMNS)]
    with pytest.raises(GridLayoutError, match="bytes"):
        normalize_layout(
            {
                "order": long_ids,
                "hidden": long_ids,
                "widths": dict.fromkeys(long_ids, 100),
            }
        )


def test_an_unknown_grid_is_refused() -> None:
    assert grid_layouts.check_grid_id("ledger") == "ledger"
    with pytest.raises(GridLayoutError):
        grid_layouts.check_grid_id("ledger-sidebar")
