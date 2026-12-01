"""Loads workflow packs from folders and validates them against the runtime's catalogs at
startup (ADR-0007). Every problem is reported at once, and any problem stops the start: a
broken pack should fail on deploy, not in a customer's conversation.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from servicing.packs.model import EvalsFile, Pack, PackConfig, RulesFile
from servicing.rules.registry import RULE_TYPES
from servicing.runtime.actions import ActionSpec
from servicing.tools.actions import ACTIONS
from servicing.tools.base import PackPolicy, ToolRegistry
from servicing.tools.catalog import tool_catalog

log = logging.getLogger("servicing.packs")


class PackError(Exception):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("invalid workflow packs:\n  - " + "\n  - ".join(problems))


def _read[M: BaseModel](path: Path, model: type[M], problems: list[str]) -> M | None:
    try:
        return model.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except FileNotFoundError:
        problems.append(f"{path}: missing")
    except yaml.YAMLError as exc:
        problems.append(f"{path}: not valid YAML ({exc})")
    except ValidationError as exc:
        for err in exc.errors():
            where = ".".join(str(p) for p in err["loc"]) or "(top level)"
            problems.append(f"{path}: {where}: {err['msg']}")
    return None


def _check_pack(
    folder: Path,
    config: PackConfig,
    rules: RulesFile,
    evals: EvalsFile,
    catalog: ToolRegistry,
    actions: Mapping[str, ActionSpec],
    rule_types: Mapping[str, type[BaseModel]],
) -> list[str]:
    problems = []
    where = f"{folder.name}"
    if config.id != folder.name:
        problems.append(f"{where}: id {config.id!r} must match its folder name")

    clauses_by_rule: dict[str, str] = {}
    for clause in rules.clauses:
        model = rule_types.get(clause.rule)
        if model is None:
            problems.append(f"{where}/rules.yaml: clause {clause.id}: unknown rule type {clause.rule!r}")
            continue
        try:
            model.model_validate(clause.params)
        except ValidationError as exc:
            for err in exc.errors():
                field = ".".join(str(p) for p in err["loc"])
                problems.append(f"{where}/rules.yaml: clause {clause.id}: params.{field}: {err['msg']}")
        if clause.rule in clauses_by_rule:
            problems.append(f"{where}/rules.yaml: two clauses for rule {clause.rule!r}")
        clauses_by_rule[clause.rule] = clause.id

    proposable: set[str] = set()
    for name in config.tools:
        spec = catalog.get(name)
        if spec is None:
            problems.append(f"{where}/pack.yaml: unknown tool {name!r}")
            continue
        for rule in spec.rules:
            if rule not in clauses_by_rule:
                problems.append(f"{where}: tool {name!r} needs a clause for rule {rule!r} in rules.yaml")
        for action in spec.actions:
            proposable.add(action)
            if action not in config.actions:
                problems.append(f"{where}: tool {name!r} proposes {action!r}, which pack.yaml doesn't allow")
    if len(set(config.tools)) != len(config.tools):
        problems.append(f"{where}/pack.yaml: a tool is listed twice")
    for action in config.actions:
        if action not in actions:
            problems.append(f"{where}/pack.yaml: unknown action {action!r}")
        elif action not in proposable:
            problems.append(f"{where}/pack.yaml: action {action!r} is allowed but no enabled tool proposes it")
    for tool in config.fillers:
        if tool not in config.tools:
            problems.append(f"{where}/pack.yaml: filler for {tool!r}, which isn't an enabled tool")
    for case in evals.cases:
        for tool in case.expect_tools:
            if tool not in config.tools:
                problems.append(f"{where}/evals.yaml: case {case.id}: expects tool {tool!r}, which isn't enabled")
    return problems


def load_packs(
    root: Path,
    *,
    catalog: ToolRegistry,
    actions: Mapping[str, ActionSpec],
    rule_types: Mapping[str, type[BaseModel]],
) -> dict[str, Pack]:
    """Every pack under root, by ID."""
    problems: list[str] = []
    folders = sorted(p for p in root.iterdir() if p.is_dir() and (p / "pack.yaml").exists()) if root.is_dir() else []
    if not folders:
        raise PackError([f"{root}: no packs found (each pack is a folder with a pack.yaml)"])

    packs: dict[str, Pack] = {}
    product_owner: dict[str, str] = {}
    clause_owner: dict[str, str] = {}
    for folder in folders:
        config = _read(folder / "pack.yaml", PackConfig, problems)
        rules = _read(folder / "rules.yaml", RulesFile, problems)
        evals = _read(folder / "evals.yaml", EvalsFile, problems)
        if config is None or rules is None or evals is None:
            continue
        found = _check_pack(folder, config, rules, evals, catalog, actions, rule_types)
        # Packs share the CRM's product types and the Policy system's clause IDs.
        for product in config.products:
            if product in product_owner:
                found.append(f"{folder.name}: product {product!r} is already served by {product_owner[product]}")
            product_owner[product] = config.id
        for clause in rules.clauses:
            if clause.id in clause_owner:
                found.append(f"{folder.name}: clause {clause.id} is already defined by {clause_owner[clause.id]}")
            clause_owner[clause.id] = config.id
        problems += found
        if found:
            continue
        packs[config.id] = Pack(
            config=config,
            registry=ToolRegistry(catalog.get(name) for name in config.tools),
            policy=PackPolicy(
                clauses={c.rule: c.id for c in rules.clauses},
                otp_actions=frozenset(name for name, a in config.actions.items() if a.otp),
            ),
            clauses=rules.clauses,
            evals=evals.cases,
        )
    if problems:
        raise PackError(problems)
    log.info("workflow packs: %s", ", ".join(f"{p.id} ({len(p.registry.specs())} tools)" for p in packs.values()))
    return packs


def load_default_packs(root: Path) -> dict[str, Pack]:
    """Packs checked against the runtime's own catalogs."""
    return load_packs(root, catalog=tool_catalog(), actions=ACTIONS, rule_types=RULE_TYPES)
