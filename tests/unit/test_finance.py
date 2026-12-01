import pytest

from servicing.finance import emi, format_inr, simulate_prepayment


def test_emi_matches_textbook_value():
    # ₹1,00,000 at 12% p.a. over 12 months: standard published EMI is ₹8,884.88.
    assert emi(100_000, 12, 12) == pytest.approx(8884.88, abs=0.01)


def test_emi_zero_rate_is_straight_line():
    assert emi(120_000, 0, 12) == 10_000


@pytest.mark.parametrize("mode", ["reduce_tenure", "reduce_emi"])
def test_prepayment_saves_interest(mode):
    sim = simulate_prepayment(2_485_000, 9.25, 180, 50_000, mode)
    assert sim.interest_saved > 0
    if mode == "reduce_tenure":
        assert sim.new_emi == sim.current_emi
        assert sim.new_months < sim.current_months
    else:
        assert sim.new_emi < sim.current_emi
        assert sim.new_months == sim.current_months


def test_reduce_tenure_saves_more_than_reduce_emi():
    tenure = simulate_prepayment(2_485_000, 9.25, 180, 50_000, "reduce_tenure")
    lower_emi = simulate_prepayment(2_485_000, 9.25, 180, 50_000, "reduce_emi")
    assert tenure.interest_saved > lower_emi.interest_saved


@pytest.mark.parametrize("amount", [0, -1, 2_485_000, 3_000_000])
def test_prepayment_rejects_out_of_range_amounts(amount):
    with pytest.raises(ValueError):
        simulate_prepayment(2_485_000, 9.25, 180, amount, "reduce_tenure")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "₹0"),
        (999, "₹999"),
        (1000, "₹1,000"),
        (50_000, "₹50,000"),
        (2_485_000, "₹24,85,000"),
        (12_345_678.6, "₹1,23,45,679"),
        (-1500, "-₹1,500"),
    ],
)
def test_format_inr_uses_indian_grouping(value, expected):
    assert format_inr(value) == expected
