"""Workflow pack loading and startup validation (ADR-0007): the real packs load, and each kind
of mistake stops the start with a message that names the file and the problem."""

import shutil
from pathlib import Path

import pytest
import yaml

from servicing.packs.loader import PackError, load_default_packs

PACKS = Path(__file__).parents[2] / "packs"


@pytest.fixture
def packs(tmp_path: Path) -> Path:
    shutil.copytree(PACKS, tmp_path / "packs")
    return tmp_path / "packs"


def edit(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True))


def problems(root: Path) -> str:
    with pytest.raises(PackError) as exc:
        load_default_packs(root)
    return "\n".join(exc.value.problems)


def test_the_real_packs_load():
    packs = load_default_packs(PACKS)
    loans = packs["loans"]
    assert "propose_part_prepayment" in [s.name for s in loans.registry.specs()]
    assert loans.policy.clause_id("part_prepayment") == "PP-1"
    assert loans.policy.requires_otp("part_prepayment")
    assert not loans.policy.requires_otp("payment_dispute")


def test_unknown_tool(packs):
    edit(packs / "loans/pack.yaml", lambda d: d["tools"].append("get_crypto_prices"))
    assert "loans/pack.yaml: unknown tool 'get_crypto_prices'" in problems(packs)


def test_bad_rule_parameters_name_the_clause_and_field(packs):
    edit(packs / "loans/rules.yaml", lambda d: d["clauses"][1]["params"].update(min_amount="ten thousand"))
    assert "loans/rules.yaml: clause PP-1: params.min_amount:" in problems(packs)


def test_unknown_rule_type(packs):
    edit(packs / "loans/rules.yaml", lambda d: d["clauses"][1].update(rule="vibes"))
    assert "clause PP-1: unknown rule type 'vibes'" in problems(packs)


def test_a_tool_needs_a_clause_for_each_rule_it_reads(packs):
    edit(packs / "loans/rules.yaml", lambda d: d.update(clauses=[c for c in d["clauses"] if c["id"] != "BC-1"]))
    assert "tool 'get_failed_payments' needs a clause for rule 'bounce_charge'" in problems(packs)


def test_a_proposing_tool_needs_its_action_allowed(packs):
    edit(packs / "loans/pack.yaml", lambda d: d["actions"].pop("payment_dispute"))
    assert "tool 'propose_payment_dispute' proposes 'payment_dispute', which pack.yaml doesn't allow" in problems(packs)


def test_an_allowed_action_needs_a_tool_that_proposes_it(packs):
    edit(packs / "loans/pack.yaml", lambda d: d["tools"].remove("propose_payment_dispute"))
    assert "action 'payment_dispute' is allowed but no enabled tool proposes it" in problems(packs)


def test_fillers_and_evals_may_only_name_enabled_tools(packs):
    edit(packs / "loans/pack.yaml", lambda d: d["fillers"].update(get_crypto_prices="One moment."))
    edit(packs / "loans/evals.yaml", lambda d: d["cases"][0].update(expect_tools=["get_crypto_prices"]))
    found = problems(packs)
    assert "filler for 'get_crypto_prices', which isn't an enabled tool" in found
    assert "expects tool 'get_crypto_prices', which isn't enabled" in found


def test_packs_cant_share_a_product_or_a_clause_id(packs):
    shutil.copytree(packs / "loans", packs / "loans_copy")
    edit(packs / "loans_copy/pack.yaml", lambda d: d.update(id="loans_copy"))
    found = problems(packs)
    assert "product 'home_loan' is already served by loans" in found
    assert "clause PP-1 is already defined by loans" in found


def test_rules_must_be_labelled_synthetic_and_unknown_keys_are_refused(packs):
    edit(packs / "loans/rules.yaml", lambda d: d.pop("synthetic"))
    edit(packs / "loans/pack.yaml", lambda d: d.update(colour="blue"))
    found = problems(packs)
    assert "loans/rules.yaml: synthetic: Field required" in found
    assert "loans/pack.yaml: colour: Extra inputs are not permitted" in found


def test_all_problems_are_reported_at_once(packs):
    edit(packs / "loans/pack.yaml", lambda d: d["tools"].append("nope"))
    edit(packs / "loans/rules.yaml", lambda d: d["clauses"][0].update(rule="nope_either"))
    found = problems(packs)
    assert "'nope'" in found and "'nope_either'" in found
