"""Rule types a workflow pack's rules.yaml may use, each with the typed parameters it reads.

A clause names its rule type; the pack loader checks the clause's parameters against that
type's model at startup, so a bad value stops the app instead of a customer's answer (ADR-0007).
A new rule type is a function in this package plus one line here.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from servicing.rules.charges import BounceChargeParams
from servicing.rules.foreclosure import ForeclosureParams
from servicing.rules.prepayment import PrepaymentParams
from servicing.rules.waiver import FeeWaiverParams


class NoParams(BaseModel):
    """For clauses that are cited, not evaluated (their text explains; nothing is computed)."""

    model_config = ConfigDict(extra="forbid")


RULE_TYPES: dict[str, type[BaseModel]] = {
    "rate_reset": NoParams,
    "part_prepayment": PrepaymentParams,
    "foreclosure": ForeclosureParams,
    "bounce_charge": BounceChargeParams,
    "fee_waiver": FeeWaiverParams,
}
