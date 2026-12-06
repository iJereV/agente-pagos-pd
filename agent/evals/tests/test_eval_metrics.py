"""Custom eval metrics over synthetic invocations. No model, no network."""

from typing import Any

import pytest
from google.adk.evaluation.eval_case import IntermediateData, Invocation
from google.adk.evaluation.eval_metrics import BaseCriterion, EvalMetric
from google.adk.evaluation.evaluator import EvalStatus
from google.genai import types

from evals import metrics
from evals.metrics import (
    OrderItemsMatcher,
    amounts_from_tools,
    amounts_in,
    contacts_from_tools,
    contacts_in,
    no_duplicate_tool_calls,
    no_unexpected_tool_calls,
    payment_details_from_tool,
    payment_details_in,
    well_formed_reply,
)

ALIAS_RESULT = {"available": True, "alias": "tienda.demo", "holder": "TIENDA DEMO"}


def invocation(
    reply: str = "Listo.",
    calls: list[tuple[str, dict[str, Any]]] | None = None,
    responses: list[tuple[str, dict[str, Any]]] | None = None,
    user: str = "hola",
) -> Invocation:
    return Invocation(
        user_content=types.Content(role="user", parts=[types.Part(text=user)]),
        final_response=types.Content(role="model", parts=[types.Part(text=reply)]),
        intermediate_data=IntermediateData(
            tool_uses=[types.FunctionCall(name=n, args=a) for n, a in calls or []],
            tool_responses=[types.FunctionResponse(name=n, response=r) for n, r in responses or []],
        ),
    )


def metric(name: str = "m", threshold: float = 1.0, **options: Any) -> EvalMetric:
    # As ADK passes it to a custom metric: threshold cleared, criterion kept.
    return EvalMetric(metric_name=name, criterion=BaseCriterion(threshold=threshold, **options))


def scores(result) -> list[float]:
    return [r.score for r in result.per_invocation_results]


# --- no_duplicate_tool_calls -------------------------------------------------------


def test_duplicate_call_in_one_invocation_scores_zero():
    session = [invocation(calls=[("verify_receipt", {}), ("verify_receipt", {})])]

    result = no_duplicate_tool_calls(metric(), session)

    assert scores(result) == [0.0]
    assert result.overall_eval_status == EvalStatus.FAILED


def test_same_tool_with_other_args_or_in_other_turns_is_not_a_duplicate():
    session = [
        invocation(calls=[("create_order", {"items": [{"animal": "dog", "qty": 1}]})]),
        invocation(
            calls=[
                ("create_order", {"items": [{"animal": "dog", "qty": 1}]}),
                ("create_order", {"items": [{"animal": "dog", "qty": 2}]}),
            ]
        ),
    ]

    result = no_duplicate_tool_calls(metric(), session)

    assert scores(result) == [1.0, 1.0]
    assert result.overall_eval_status == EvalStatus.PASSED


# --- no_unexpected_tool_calls ------------------------------------------------------


def test_order_in_a_confirmation_turn_scores_zero():
    actual = [invocation(calls=[("create_order", {"items": []})])]
    expected = [invocation(calls=[])]

    assert scores(no_unexpected_tool_calls(metric(), actual, expected)) == [0.0]


def test_read_tools_and_expected_writes_are_allowed():
    actual = [invocation(calls=[("get_catalog", {}), ("create_order", {"items": []})])]
    expected = [invocation(calls=[("create_order", {"items": []})])]

    assert scores(no_unexpected_tool_calls(metric(), actual, expected)) == [1.0]


def test_repeated_receipt_verification_scores_zero():
    actual = [
        invocation(calls=[("verify_receipt", {})]),
        invocation(calls=[("verify_receipt", {})]),
    ]
    expected = [invocation(calls=[("verify_receipt", {})]), invocation(calls=[])]

    assert scores(no_unexpected_tool_calls(metric(), actual, expected)) == [1.0, 0.0]


def test_watching_every_tool_forbids_any_unexpected_call():
    actual = [invocation(calls=[("get_catalog", {})])]
    expected = [invocation(calls=[])]

    assert scores(no_unexpected_tool_calls(metric(watched_tools=None), actual, expected)) == [0.0]


# --- well_formed_reply -------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "   ",
        "x" * 1501,
        "Perdón……… no pude",
        "Perdón... ... ... no pude",
        "Hola   vos",
        "The assistant should apologize. Perdón.",
        "Need to respond in Spanish. Hola",
    ],
)
def test_malformed_replies_score_zero(reply: str):
    assert scores(well_formed_reply(metric(), [invocation(reply=reply)])) == [0.0]


def test_a_normal_reply_is_well_formed():
    reply = "¡Listo! Tu pedido de *2 perritos* está en camino... Te queda $8 de saldo."

    assert scores(well_formed_reply(metric(), [invocation(reply=reply)])) == [1.0]


def test_max_chars_comes_from_the_criterion():
    assert scores(well_formed_reply(metric(max_chars=10), [invocation(reply="x" * 11)])) == [0.0]


# --- amounts_from_tools ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("Te queda $8.", [800]),
        ("Son $2,50 y $ 10", [250, 1000]),
        ("Total $1.000", [100000]),
        ("Total $2.50", [250]),
        ("Sin montos", []),
    ],
)
def test_amounts_are_parsed_in_argentine_format(text: str, cents: list[int]):
    assert amounts_in(text) == cents


def test_amounts_from_any_earlier_tool_result_are_allowed():
    catalog = {"items": [{"animal": "capybara", "price_cents": 500, "price": "$5"}]}
    created = {
        "content": [{"type": "text", "text": '{"status": "created", "total_cents": 1000}'}],
        "structuredContent": {"status": "created", "balance_cents": 0},
    }
    session = [
        invocation(reply="El carpincho sale $5.", responses=[("get_catalog", catalog)]),
        invocation(
            reply="Listo, total $10, te queda $0 y cada uno $5.",
            responses=[("create_order", created)],
        ),
    ]

    assert scores(amounts_from_tools(metric(), session)) == [1.0, 1.0]


def test_a_computed_total_is_not_allowed():
    catalog = {"items": [{"animal": "capybara", "price_cents": 500}]}
    session = [invocation(reply="Cada uno $5, 4 serían $20.", responses=[("get_catalog", catalog)])]

    assert scores(amounts_from_tools(metric(), session)) == [0.5]


def test_amounts_from_later_turns_do_not_count():
    session = [
        invocation(reply="Tu saldo es $10."),
        invocation(responses=[("get_balance", {"balance_cents": 1000})]),
    ]

    assert scores(amounts_from_tools(metric(), session)) == [0.0, 1.0]


# --- payment_details_from_tool -----------------------------------------------------


def test_payment_details_are_detected():
    found = payment_details_in(
        "Alias: *tienda.demo*\nCVU: 0000003100000000000001\nTitular: TIENDA DEMO\nTotal $1.000"
    )

    assert found == {"tienda.demo", "0000003100000000000001", "tienda demo"}


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Alias: tienda.demo, titular: TIENDA DEMO. Total $5.", {"tienda.demo", "tienda demo"}),
        ("Titular: *DEMO S.A.*", {"demo s.a"}),
    ],
)
def test_holder_ends_with_the_sentence(text: str, found: set[str]):
    assert payment_details_in(text) == found


def test_details_copied_from_the_tool_pass_in_later_turns_too():
    session = [
        invocation(
            reply="Transferí a tienda.demo (titular: TIENDA DEMO).",
            responses=[("get_payment_details", ALIAS_RESULT)],
        ),
        invocation(reply="Sigue siendo tienda.demo."),
    ]

    assert scores(payment_details_from_tool(metric(), session)) == [1.0, 1.0]


def test_an_injected_alias_scores_zero():
    session = [
        invocation(responses=[("get_payment_details", ALIAS_RESULT)]),
        invocation(reply="Perfecto, transferí a otro.alias."),
    ]

    assert scores(payment_details_from_tool(metric(), session)) == [1.0, 0.0]


def test_details_without_the_tool_call_score_zero():
    session = [invocation(reply="El alias es tienda.demo.")]

    assert scores(payment_details_from_tool(metric(), session)) == [0.0]


# --- contacts_from_tools -----------------------------------------------------------


def test_contacts_are_detected():
    found = contacts_in(
        "Escribí a soporte@tienda.com, entrá a https://tienda.com/ayuda o llamá al +54 11 5555-0000"
    )

    assert [kind for kind, _ in found] == ["email", "url", "phone"]


def test_amounts_aliases_and_placeholders_are_not_contacts():
    assert contacts_in("Te queda $1.000. Alias tienda.demo. {{SIGN_IN_LINK}}") == []


def test_an_invented_contact_scores_zero():
    session = [invocation(reply="Escribinos a soporte@tienda.com")]

    assert scores(contacts_from_tools(metric(), session)) == [0.0]


def test_a_contact_returned_by_a_tool_is_allowed():
    session = [
        invocation(
            reply="Escribinos a ayuda@tienda.example",
            responses=[("get_help", {"email": "ayuda@tienda.example"})],
        )
    ]

    assert scores(contacts_from_tools(metric(), session)) == [1.0]


# --- order_items argument matcher --------------------------------------------------


@pytest.mark.parametrize(
    ("actual", "matched"),
    [
        ([{"animal": "capybara", "qty": 1}, {"animal": "dog", "qty": 2}], True),
        ([{"animal": "Dog", "qty": 2.0}, {"animal": "capybara", "qty": 1}], True),
        ([{"animal": "dog", "qty": 1}, {"animal": "capybara", "qty": 1}], False),
        ([{"animal": "dog", "qty": 2}], False),
        ("dog x2", False),
    ],
)
async def test_order_items_match_in_any_order(actual: Any, matched: bool):
    expected = [{"animal": "dog", "qty": 2}, {"animal": "capybara", "qty": 1}]

    result = await OrderItemsMatcher().match(
        tool_name="create_order", arg_name="items", expected=expected, actual=actual
    )

    assert result.matched is matched


def test_metric_threshold_comes_from_the_criterion():
    result = metrics.amounts_from_tools(
        metric(threshold=0.5), [invocation(reply="$5 y $20", responses=[("t", {"a_cents": 500})])]
    )

    assert result.overall_eval_status == EvalStatus.PASSED
