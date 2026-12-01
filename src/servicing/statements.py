"""Card bill comparison: what changed between two statements, by category. A deterministic
calculator like finance.py: the model explains these figures and never works them out."""

from __future__ import annotations

from dataclasses import dataclass

from servicing.gateway.adapters.cards import Statement

CATEGORIES = ("purchases", "fees", "interest", "taxes")


@dataclass(frozen=True)
class CategoryChange:
    category: str
    previous: float
    current: float

    @property
    def change(self) -> float:
        return round(self.current - self.previous, 2)


@dataclass(frozen=True)
class BillComparison:
    previous_total: float
    current_total: float
    categories: list[CategoryChange]

    @property
    def change(self) -> float:
        return round(self.current_total - self.previous_total, 2)


def category_totals(statement: Statement) -> dict[str, float]:
    totals = dict.fromkeys(CATEGORIES, 0.0)
    for line in statement.lines:
        totals[line.category] = round(totals[line.category] + line.amount, 2)
    return totals


def compare_statements(previous: Statement, current: Statement) -> BillComparison:
    before, after = category_totals(previous), category_totals(current)
    for statement, totals in ((previous, before), (current, after)):
        if abs(sum(totals.values()) - statement.total_due) > 0.01:
            # The bill's own total must be explained by its lines, or the comparison would mislead.
            raise ValueError("statement lines don't add up to its total")
    return BillComparison(
        previous_total=previous.total_due,
        current_total=current.total_due,
        categories=[CategoryChange(c, before[c], after[c]) for c in CATEGORIES],
    )
