"""Every tool the runtime offers, by name. Workflow packs enable tools from here (ADR-0007)."""

from __future__ import annotations

from servicing.tools.base import ToolRegistry
from servicing.tools.cards import CARD_TOOLS
from servicing.tools.loans import LOAN_TOOLS
from servicing.tools.payments import PAYMENT_TOOLS
from servicing.tools.requests import REQUEST_TOOLS


def tool_catalog() -> ToolRegistry:
    return ToolRegistry(LOAN_TOOLS + PAYMENT_TOOLS + REQUEST_TOOLS + CARD_TOOLS)
