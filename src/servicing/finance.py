"""Deterministic calculators and formats. Figures shown to customers come from here, never from the LLM."""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass
from datetime import date
from typing import Literal

PrepaymentMode = Literal["reduce_tenure", "reduce_emi"]


def add_months(d: date, months: int) -> date:
    """Calendar months forward (or back, if negative), clamped to the month's last day."""
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def emi(principal: float, annual_rate_pct: float, months: int) -> float:
    """Standard amortising EMI: P·r·(1+r)^n / ((1+r)^n − 1), r = monthly rate."""
    if principal <= 0 or months <= 0:
        raise ValueError("principal and months must be positive")
    r = annual_rate_pct / 1200
    if r == 0:
        return principal / months
    growth = (1 + r) ** months
    return principal * r * growth / (growth - 1)


@dataclass(frozen=True)
class PrepaymentResult:
    mode: PrepaymentMode
    amount: float
    current_emi: float
    new_emi: float
    current_months: int
    new_months: int
    interest_saved: float


def simulate_prepayment(
    principal: float, annual_rate_pct: float, months: int, amount: float, mode: PrepaymentMode
) -> PrepaymentResult:
    """Interest saved by a part-prepayment made today.

    reduce_tenure keeps the EMI and shortens the loan (last instalment may be partial);
    reduce_emi keeps the tenure and recomputes the EMI on the lower principal.
    """
    if not 0 < amount < principal:
        raise ValueError("prepayment must be positive and less than the outstanding principal")
    current = emi(principal, annual_rate_pct, months)
    total_before = current * months
    remaining = principal - amount
    r = annual_rate_pct / 1200

    if mode == "reduce_tenure":
        exact_months = remaining / current if r == 0 else -math.log(1 - remaining * r / current) / math.log(1 + r)
        total_after = amount + current * exact_months
        return PrepaymentResult(
            mode, amount, current, current, months, math.ceil(exact_months), total_before - total_after
        )

    new = emi(remaining, annual_rate_pct, months)
    total_after = amount + new * months
    return PrepaymentResult(mode, amount, current, new, months, months, total_before - total_after)


def format_inr(amount: float) -> str:
    """₹ with Indian digit grouping, rounded to the rupee: 2485000 -> ₹24,85,000."""
    n = round(amount)
    sign = "-" if n < 0 else ""
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}₹{s}"


def format_date(value: date | str) -> str:
    """Long form for customers and speech: 2026-11-01 -> 1 November 2026."""
    d = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{d.day} {d.strftime('%B %Y')}"
