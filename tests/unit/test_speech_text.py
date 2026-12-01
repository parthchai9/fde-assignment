import pytest

from servicing.voice.speech_text import spoken_rupees, to_speech


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (0, "zero rupees"),
        (575, "575 rupees"),
        (50_000, "50 thousand rupees"),
        (25_575, "25 thousand 575 rupees"),
        (1_44_174, "1 lakh 44 thousand 174 rupees"),
        (24_85_000, "24 lakh 85 thousand rupees"),
        (1_23_45_679, "1 crore 23 lakh 45 thousand 679 rupees"),
    ],
)
def test_spoken_rupees_uses_lakh_and_crore(amount, expected):
    assert spoken_rupees(amount) == expected


def test_to_speech_rewrites_amounts_percentages_and_arrows():
    text = "Your EMI changed from ₹24,471 to ₹25,575 as the rate went 8.50% → 9.25%."
    assert to_speech(text) == (
        "Your EMI changed from 24 thousand 471 rupees to 25 thousand 575 rupees "
        "as the rate went 8.5 percent  to  9.25 percent."
    )


def test_to_speech_leaves_plain_text_alone():
    assert to_speech("Let me check your rate history.") == "Let me check your rate history."
