"""Number-grounding check (ADR-0005): which figures count as coming from a tool."""

from datetime import date

from servicing.runtime.grounding import Grounding, SentenceBuffer, figures
from servicing.runtime.messages import ToolResultMsg, UserMsg
from servicing.tools.base import Card, ToolResult, ToolStatus


def grounded(data: dict, *, said: str = "", card_rows=None) -> Grounding:
    card = Card(kind="kv", title="t", rows=card_rows) if card_rows else None
    result = ToolResult(status=ToolStatus.OK, data=data, card=card)
    return Grounding.from_history([UserMsg(text=said), ToolResultMsg(call_id="1", name="t", args={}, result=result)])


def test_figures_are_numbers_and_dates_but_not_identifiers():
    numbers, dates = figures("Loan HL-20931: ₹24,85,000 at 9.25% under clause PP-1, due 5 December 2026 (SR-10001).")
    assert numbers == [2_485_000, 9.25]
    assert dates == [date(2026, 12, 5)]


def test_indian_amount_words_are_normalised():
    assert figures("about ₹1.5 lakh or 2 crore")[0] == [150_000, 20_000_000]


def test_amounts_may_be_rounded_to_the_rupee():
    g = grounded({"interest_saved": 144_173.62})
    assert g.unsupported("You save about ₹1,44,174.") == []
    assert g.unsupported("You save ₹1,44,173.62.") == []


def test_small_values_must_match_exactly():
    g = grounded({"rate": 9.25})
    assert g.unsupported("Your rate is 9.25%.") == []
    assert g.unsupported("Your rate is 9%.") == ["9"]


def test_an_invented_figure_is_reported():
    g = grounded({"emi": 25_575.0})
    assert g.unsupported("Your EMI is ₹25,575, and you'd save ₹9,99,999.") == ["999999"]


def test_dates_must_be_returned_dates():
    g = grounded({"next_emi_date": "2026-12-05"})
    assert g.unsupported("Next due 5 December 2026.") == []
    assert g.unsupported("Next due 6 December 2026.") == ["2026-12-06"]
    assert g.unsupported("That's in 2026.") == []


def test_counts_of_returned_items_and_the_customers_own_numbers_are_grounded():
    g = grounded({"failed": [{"id": "a"}, {"id": "b"}]}, said="Did anything fail in the last 6 months?")
    assert g.unsupported("You had 2 failed payments in the last 6 months.") == []


def test_card_cells_and_numbers_inside_returned_text_are_grounded():
    g = grounded({"reason": "within 180 days"}, card_rows=[["Tenure", "180 → 173 months"]])
    assert g.unsupported("It finishes in 173 months; disputes within 180 days.") == []


def test_sentence_buffer_splits_on_sentence_ends_only_and_keeps_spacing():
    buf = SentenceBuffer()
    parts = buf.feed("Your rate is 9.25% now. It was ₹24,471.50 before") + buf.feed("! And then?") + [buf.flush()]
    assert parts == ["Your rate is 9.25% now.", " It was ₹24,471.50 before!", " And then?"]
    assert "".join(parts) == "Your rate is 9.25% now. It was ₹24,471.50 before! And then?"
