import pytest

from servicing.runtime.scripted_llm import parse_amount


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("prepay ₹50,000 today", 50_000),
        ("prepay 50000", 50_000),
        ("what if I prepay fifty thousand", 50_000),
        ("pay an extra 1.5 lakh", 150_000),
        ("prepay a lakh", 100_000),
        ("twenty five thousand please", 25_000),
        ("reduce it by 12 months", None),
        ("why did my EMI go up", None),
    ],
)
def test_parse_amount(text, expected):
    assert parse_amount(text) == expected
