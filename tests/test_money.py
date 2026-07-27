"""The money type.

Nothing here is catalog-specific, but it is the type the 70/30 revenue split is
computed with in the order service, so it is worth proving the arithmetic before
trusting it with a developer's income.
"""

from __future__ import annotations

import pytest

from app.platform.money import Money, MoneyError


def test_money_normalises_its_currency_code():
    assert Money(100, "irr").currency == "IRR"


def test_a_currency_must_be_three_letters():
    with pytest.raises(MoneyError):
        Money(100, "RIAL")


def test_a_float_amount_is_refused():
    """The whole point of the type. A float amount is the bug it exists to prevent."""
    with pytest.raises(MoneyError):
        Money(1.5, "IRR")  # type: ignore[arg-type]


def test_a_bool_is_not_an_amount():
    """bool is an int in Python, so this would otherwise sneak through."""
    with pytest.raises(MoneyError):
        Money(True, "IRR")  # type: ignore[arg-type]


def test_two_currencies_cannot_be_added():
    with pytest.raises(MoneyError):
        Money(100, "IRR") + Money(100, "USD")


# --- basis points --------------------------------------------------------


def test_basis_points_computes_a_percentage_exactly():
    # 2% of 1,000,000 — the gift message fee.
    assert Money(1_000_000, "IRR").basis_points(200) == Money(20_000, "IRR")


def test_basis_points_rounds_half_up():
    # 2% of 1,275 is 25.5 minor units.
    assert Money(1_275, "IRR").basis_points(200) == Money(26, "IRR")


def test_basis_points_rounds_symmetrically_for_negative_amounts():
    positive = Money(1_275, "IRR").basis_points(200)
    negative = Money(-1_275, "IRR").basis_points(200)
    assert negative.minor == -positive.minor


def test_negative_basis_points_are_refused():
    with pytest.raises(MoneyError):
        Money(100, "IRR").basis_points(-1)


# --- the 70/30 split -----------------------------------------------------


def test_a_split_of_a_round_amount_is_exact():
    dev, platform = Money(1_000_000, "IRR").allocate([70, 30])
    assert dev == Money(700_000, "IRR")
    assert platform == Money(300_000, "IRR")


def test_a_split_never_loses_or_invents_a_unit():
    """The property that actually matters.

    Largest-remainder allocation, checked across every awkward amount rather than one
    convenient example: the shares must always add back up to the price.
    """
    for amount in [*range(500), 999, 1_001, 12_345, 999_999, 2**40 + 7]:
        shares = Money(amount, "IRR").allocate([70, 30])
        assert sum(s.minor for s in shares) == amount, amount


def test_the_smallest_possible_price_still_splits():
    """One minor unit cannot be divided 70/30, so somebody has to get it.

    The developer does: they hold the larger ratio, and largest-remainder gives the odd
    unit to the largest fraction.
    """
    dev, platform = Money(1, "IRR").allocate([70, 30])
    assert dev == Money(1, "IRR")
    assert platform == Money(0, "IRR")


def test_a_free_game_splits_into_nothing():
    dev, platform = Money(0, "IRR").allocate([70, 30])
    assert dev.is_zero
    assert platform.is_zero


def test_allocation_is_deterministic():
    """Ties break by position, so the same price always splits the same way.

    A split that varied run to run would make reconciliation impossible to reason about.
    """
    first = Money(101, "IRR").allocate([50, 50])
    second = Money(101, "IRR").allocate([50, 50])
    assert [s.minor for s in first] == [s.minor for s in second]
    assert [s.minor for s in first] == [51, 50]


def test_allocation_refuses_a_ratio_set_that_sums_to_zero():
    with pytest.raises(MoneyError):
        Money(100, "IRR").allocate([0, 0])


def test_allocation_refuses_an_empty_ratio_set():
    with pytest.raises(MoneyError):
        Money(100, "IRR").allocate([])


# --- the wire format -----------------------------------------------------


def test_amount_minor_crosses_the_wire_as_a_string():
    """A JavaScript client truncates integers above 2**53 without saying so."""
    big = Money(9_007_199_254_740_993, "IRR")
    assert big.to_wire() == {"amount_minor": "9007199254740993", "currency": "IRR"}


def test_money_survives_a_round_trip():
    original = Money(123_456, "IRR")
    assert Money.from_wire(original.to_wire()) == original


def test_a_numeric_amount_on_the_wire_is_still_accepted():
    """Hand-written requests and other services' encoders both happen."""
    assert Money.from_wire({"amount_minor": 500, "currency": "IRR"}) == Money(500, "IRR")
