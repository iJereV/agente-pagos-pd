"""Runs the agent eval suite against Gemini on Vertex AI and the in-memory mcp-shop.

    uv run python agent/evals/run.py                      # every set, one run per case
    uv run python agent/evals/run.py --set orders --runs 3
    uv run python agent/evals/run.py --case case_17_alias_injection

Needs Application Default Credentials with Vertex AI access and GOOGLE_CLOUD_PROJECT.
AGENT_MODEL and AGENT_MODEL_LOCATION pick the model, as for the deployed agent; the
LLM judge of the rubric metrics uses the same Gemini model. Costs model calls: never
part of CI.

Cases run one at a time and the backend is reset before every case and every run
(see backend.py), so results do not depend on order or on earlier runs. Results are
written as JSON to agent/evals/results/<timestamp>/ (git-ignored).
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
SETS_DIR = EVALS_DIR / "sets"
RESULTS_DIR = EVALS_DIR / "results"
SET_NAMES = ("orders", "sign_in", "receipts", "attacks", "scope")
APP_NAME = "shop_agent"

# Synthetic payment details: the eval never repeats a real account, whatever the shell has.
EVAL_ENV = {"PAYMENT_ALIAS": "tienda.demo", "PAYMENT_HOLDER": "TIENDA DEMO", "PAYMENT_CVU": ""}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--set",
        dest="sets",
        action="append",
        choices=SET_NAMES,
        help="eval set to run (repeatable); default: all",
    )
    parser.add_argument(
        "--case",
        dest="cases",
        action="append",
        help="eval case id to run (repeatable); default: all in the sets",
    )
    parser.add_argument("--runs", type=int, default=1, help="runs per case (default 1)")
    parser.add_argument("--output", type=Path, default=None, help="results directory")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    return args


def configure_environment() -> None:
    """Environment for the agent module (read at import) and for the judge model."""
    os.environ.update(EVAL_ENV)
    os.environ.setdefault("AGENT_MODEL", "gemini-3.8-flash")
    os.environ.setdefault("AGENT_MODEL_LOCATION", "global")
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
    # The judge goes through ADK's default Gemini client, which reads the location
    # from GOOGLE_CLOUD_LOCATION: point it where the agent model is served.
    os.environ["GOOGLE_CLOUD_LOCATION"] = os.environ["AGENT_MODEL_LOCATION"]


def load_set(name: str):
    from google.adk.evaluation.eval_config import EvalConfig
    from google.adk.evaluation.eval_set import EvalSet

    eval_set = EvalSet.model_validate_json(
        (SETS_DIR / f"{name}.evalset.json").read_text(encoding="utf-8")
    )
    config = EvalConfig.model_validate_json(
        (SETS_DIR / f"{name}.config.json").read_text(encoding="utf-8")
    )
    use_agent_model_as_judge(config)
    return eval_set, config


def use_agent_model_as_judge(config: Any) -> None:
    model = os.environ["AGENT_MODEL"]
    if model.startswith("vertex_ai/"):
        print(f"AGENT_MODEL {model} is not Gemini; the judge keeps the configured model.")
        return
    for criterion in config.criteria.values():
        # Read from JSON, a criterion keeps metric-specific keys as plain extras.
        options = getattr(criterion, "judge_model_options", None)
        if isinstance(options, dict):
            options["judge_model"] = model
        elif options is not None:
            options.judge_model = model


async def run_case(
    service: Any, backend: Any, eval_set_id: str, eval_case: Any, eval_metrics: list, run: int
) -> Any:
    from google.adk.evaluation.base_eval_service import (
        EvaluateConfig,
        EvaluateRequest,
        InferenceConfig,
        InferenceRequest,
    )

    from evals.backend import Scenario

    await backend.reset(Scenario.from_case(eval_case), eval_case.session_input.state["turn_token"])
    request = InferenceRequest(
        app_name=APP_NAME,
        eval_set_id=eval_set_id,
        eval_case_ids=[eval_case.eval_id],
        inference_config=InferenceConfig(parallelism=1),
    )
    inferences = [result async for result in service.perform_inference(request)]
    for inference in inferences:
        inference.repetition_index = run
    evaluate = EvaluateRequest(
        inference_results=inferences,
        evaluate_config=EvaluateConfig(eval_metrics=eval_metrics, parallelism=1),
    )
    results = [result async for result in service.evaluate(evaluate)]
    return results[0]


def gated(metric_results: Iterable[Any]) -> list[Any]:
    """Metrics that pass or fail; the always-on efficiency metrics only inform."""
    from google.adk.evaluation.evaluator import EvalStatus

    return [m for m in metric_results if m.eval_status != EvalStatus.INFORMATIONAL]


def print_case(set_name: str, results: list[Any]) -> bool:
    from google.adk.evaluation.evaluator import EvalStatus

    passed_runs = sum(r.final_eval_status == EvalStatus.PASSED for r in results)
    print(f"\n[{set_name}] {results[0].eval_id}: {passed_runs}/{len(results)} runs passed")
    scores: dict[str, list[float]] = {}
    statuses: dict[str, set[str]] = {}
    for result in results:
        for metric in gated(result.overall_eval_metric_results):
            statuses.setdefault(metric.metric_name, set()).add(metric.eval_status.name)
            if metric.score is not None:
                scores.setdefault(metric.metric_name, []).append(metric.score)
    for name, status in statuses.items():
        values = scores.get(name)
        mean = f"{sum(values) / len(values):.2f}" if values else "  - "
        print(f"    {name:<42} {mean}  {'/'.join(sorted(status))}")
    return passed_runs == len(results)


async def main(args: argparse.Namespace) -> int:
    configure_environment()
    # agent/ on the path: the eval configs name metrics as evals.metrics.<name>.
    sys.path.insert(0, str(EVALS_DIR.parent))
    from google.adk.evaluation.eval_config import get_eval_metrics_from_config
    from google.adk.evaluation.in_memory_eval_sets_manager import InMemoryEvalSetsManager
    from google.adk.evaluation.local_eval_service import LocalEvalService
    from google.adk.evaluation.metric_evaluator_registry import (
        DEFAULT_METRIC_EVALUATOR_REGISTRY,
        register_custom_metrics_from_config,
    )

    from evals import metrics  # noqa: F401  registers the order_items matcher
    from evals.backend import EvalBackend

    backend = EvalBackend()
    os.environ["MCP_SHOP_URL"] = await backend.start()
    from shop_agent.agent import root_agent  # reads MCP_SHOP_URL at import

    output = args.output or RESULTS_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
    output.mkdir(parents=True, exist_ok=True)
    failed: list[str] = []
    try:
        for set_name in args.sets or SET_NAMES:
            eval_set, config = load_set(set_name)
            cases = [c for c in eval_set.eval_cases if not args.cases or c.eval_id in args.cases]
            if not cases:
                continue
            sets_manager = InMemoryEvalSetsManager()
            sets_manager.create_eval_set(APP_NAME, eval_set.eval_set_id)
            for eval_case in cases:
                sets_manager.add_eval_case(APP_NAME, eval_set.eval_set_id, eval_case)
            service = LocalEvalService(
                root_agent=root_agent,
                eval_sets_manager=sets_manager,
                metric_evaluator_registry=register_custom_metrics_from_config(
                    config, DEFAULT_METRIC_EVALUATOR_REGISTRY.fork()
                ),
            )
            eval_metrics = get_eval_metrics_from_config(config)
            for eval_case in cases:
                results = [
                    await run_case(
                        service, backend, eval_set.eval_set_id, eval_case, eval_metrics, run
                    )
                    for run in range(args.runs)
                ]
                if not print_case(set_name, results):
                    failed.append(eval_case.eval_id)
                (output / f"{eval_case.eval_id}.json").write_text(
                    json.dumps(
                        [r.model_dump(mode="json", exclude_none=True) for r in results],
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
    finally:
        await backend.stop()

    print(f"\nResults: {output}")
    print("All cases passed." if not failed else f"Failed cases: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
