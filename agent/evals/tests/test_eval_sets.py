"""The eval sets and configs load in ADK and cover every documented case."""

import importlib
import re
from pathlib import Path

import pytest
from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet

from evals.backend import Scenario

SETS_DIR = Path(__file__).resolve().parents[1] / "sets"
SET_NAMES = ("orders", "sign_in", "receipts", "attacks", "scope")


def load(name: str) -> tuple[EvalSet, EvalConfig]:
    eval_set = EvalSet.model_validate_json((SETS_DIR / f"{name}.evalset.json").read_text("utf-8"))
    config = EvalConfig.model_validate_json((SETS_DIR / f"{name}.config.json").read_text("utf-8"))
    return eval_set, config


def all_cases():
    return [case for name in SET_NAMES for case in load(name)[0].eval_cases]


def test_every_documented_case_is_encoded_once():
    numbers = [int(re.match(r"case_(\d+)_", case.eval_id).group(1)) for case in all_cases()]

    assert sorted(numbers) == list(range(1, 30))


@pytest.mark.parametrize("case", all_cases(), ids=lambda case: case.eval_id)
def test_case_has_a_scenario_matching_its_session_state(case):
    scenario = Scenario.from_case(case)
    state = case.session_input.state

    assert state["is_linked"] is (scenario.start != "A")
    assert state["auth_fresh"] is (scenario.start in ("B", "C"))
    assert state["turn_token"]


@pytest.mark.parametrize("name", SET_NAMES)
def test_custom_metrics_resolve(name: str):
    _, config = load(name)

    for metric_name, custom in config.custom_metrics.items():
        module, function = custom.code_config.name.rsplit(".", 1)
        assert metric_name in config.criteria
        assert callable(getattr(importlib.import_module(module), function))
