"""Recognising a customer's yes, no or one-time code in code, not by the model (ADR-0008)."""

import pytest

from servicing.runtime.actions import classify_reply, extract_otp


@pytest.mark.parametrize(
    "text",
    ["yes", "Yes.", "yes please", "Yes, go ahead", "go ahead", "sure", "okay", "do it", "confirm", "that's fine"],
)
def test_short_yes(text):
    assert classify_reply(text) == "yes"


@pytest.mark.parametrize("text", ["no", "No.", "nope", "cancel", "cancel it", "don't do it", "no thanks", "not now"])
def test_short_no(text):
    assert classify_reply(text) == "no"


@pytest.mark.parametrize(
    "text",
    [
        "yes, but what about reducing the EMI instead?",  # a question, not a confirmation
        "what are my options",
        "yes 50000",
        "no go ahead",  # contradictory: ask the model, don't guess
        "please",
        "",
    ],
)
def test_anything_else_is_not_an_answer(text):
    assert classify_reply(text) is None


@pytest.mark.parametrize(
    ("text", "code"), [("123456", "123456"), ("4 8 2 1 9 0", "482190"), ("482-190", "482190"), (" 000123 ", "000123")]
)
def test_otp_typed_or_transcribed(text, code):
    assert extract_otp(text) == code


@pytest.mark.parametrize("text", ["12345", "1234567", "my code is 123456", "yes", "₹50,000"])
def test_not_an_otp(text):
    assert extract_otp(text) is None
