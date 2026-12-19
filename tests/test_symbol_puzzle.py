"""Reader picture check instructions seen in both language settings."""

from noveldb.core.external.symbol_puzzle import _request


def test_symbol_order_instructions():
    assert _request("Please press in the order of Flower → Fish → Moon") == (
        "order", ["flower", "fish", "moon"])
    assert _request("\ubb3c\uace0\uae30 → \uc5f4\uc1e0 → \uc790\ub3d9\ucc28 \uc21c\uc11c\ub85c \ub20c\ub7ec \uc8fc\uc138\uc694") == (
        "order", ["fish", "key", "car"])


def test_symbol_grid_instructions():
    assert _request("\ubcc4\uc774 \uc788\ub294 \uce78\uc744 \ubaa8\ub450 \uace0\ub978 \ub4a4 \ud655\uc778\uc744 \ub20c\ub7ec \uc8fc\uc138\uc694") == (
        "grid", ["star"])
    assert _request("Select all squares containing flowers") == (
        "grid", ["flower"])
