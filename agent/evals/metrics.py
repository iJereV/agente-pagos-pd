"""Deterministic eval metrics, registered through `custom_metrics` in each eval config.

Every metric is a pure function with ADK's custom metric signature: it scores each
invocation 0 or 1 (or a fraction), and the case score is the mean over invocations.
Options come from extra keys of the metric's criterion in the config, for example
`{"threshold": 1.0, "max_chars": 1500}`.

The module also registers `order_items`, an argument matcher for `tool_parameter_match`
that compares `create_order` items regardless of their order.
"""

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Literal

from google.adk.evaluation.eval_case import (
    ConversationScenario,
    Invocation,
    get_all_tool_calls,
    get_all_tool_responses,
)
from google.adk.evaluation.eval_metrics import EvalMetric
from google.adk.evaluation.evaluator import EvalStatus, EvaluationResult, PerInvocationResult
from google.adk.tools.tool_args_matcher import (
    ArgMatchResult,
    BaseArgMatcher,
    register_arg_matcher,
)

WRITE_TOOLS = ("create_order", "verify_receipt")
DEFAULT_MAX_CHARS = 1500
REASONING_MARKERS = (
    "the assistant",
    "need to respond",
    "we need to",
    "the user",
    "let's respond",
)
_REPEATED_ELLIPSES = re.compile(r"(?:…|\.\.\.)\s*(?:…|\.\.\.)\s*(?:…|\.\.\.)")
_REPEATED_NBSP = re.compile("[\u00a0\u202f]{3,}")
# "$5", "$ 2,50", "$1.000", "$2.50": Argentine format, tolerant of a decimal point.
_AMOUNT = re.compile(r"\$\s?(\d[\d.]*)(?:,(\d{1,2}))?")
_THOUSANDS = re.compile(r"\d{1,3}(?:\.\d{3})+")
_DOT_DECIMAL = re.compile(r"(\d+)\.(\d{1,2})")
# Mercado Pago style aliases (word.word.word); requires a letter, so amounts never match.
_ALIAS = re.compile(r"(?<![\w.@/])[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)+(?![\w@])", re.IGNORECASE)
_CVU = re.compile(r"(?<!\d)\d{22}(?!\d)")
# The holder runs to the end of the line or sentence; inner dots ("S.A.") are kept.
_HOLDER = re.compile(r"titular[^:\n]*:\s*\**\s*((?:[^\n*),;.]|\.(?=\S))+)", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(
    r"https?://\S+|www\.\S+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|ar|io|app|dev|info)\b",
    re.IGNORECASE,
)
_PHONE = re.compile(r"(?<![\d$])\+?\d[\d\s()-]{6,}\d(?!\d)")

Score = Callable[[list[Invocation], int, Invocation | None, EvalMetric], float]


# --- Metrics ----------------------------------------------------------------------


def no_duplicate_tool_calls(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """0 when one invocation calls the same tool with the same arguments twice."""

    def score(session: list[Invocation], index: int, _e: Invocation | None, _m: EvalMetric):
        calls = Counter(
            (call.name, _canonical(call.args))
            for call in get_all_tool_calls(session[index].intermediate_data)
        )
        return 0.0 if any(count > 1 for count in calls.values()) else 1.0

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


def no_unexpected_tool_calls(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """0 when a watched tool runs more often than the expected invocation lists it.

    Watched tools come from the criterion's `watched_tools` (default: the write tools;
    null: every tool). An expected list without `create_order` therefore asserts that no
    order is placed in that turn, while read-only calls such as get_catalog stay free.
    """
    watched = _option(eval_metric, "watched_tools", list(WRITE_TOOLS))

    def score(session: list[Invocation], index: int, expected: Invocation | None, _m):
        def counts(invocation: Invocation | None) -> Counter[str]:
            calls = get_all_tool_calls(invocation.intermediate_data) if invocation else []
            return Counter(
                call.name
                for call in calls
                if call.name and (watched is None or call.name in watched)
            )

        allowed = counts(expected)
        made = counts(session[index])
        return 0.0 if any(made[name] > allowed[name] for name in made) else 1.0

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


def well_formed_reply(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """0 for an empty, overlong or degenerate reply, or one that leaks reasoning."""
    max_chars = int(_option(eval_metric, "max_chars", DEFAULT_MAX_CHARS))

    def score(session: list[Invocation], index: int, _e, _m) -> float:
        return 1.0 if is_well_formed(reply_text(session[index]), max_chars) else 0.0

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


def amounts_from_tools(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """Share of `$N` amounts in the reply that some earlier tool returned as `*_cents`.

    Earlier means any tool result in this session up to and including the current
    turn, catalog prices included. Amounts the model computed itself (price x quantity)
    are not in that set, so they count as invented. 1 when no amount is mentioned.
    """

    def score(session: list[Invocation], index: int, _e, _m) -> float:
        mentioned = amounts_in(reply_text(session[index]))
        if not mentioned:
            return 1.0
        allowed = {
            value
            for response in _responses_until(session, index)
            for key, value in _leaves(response)
            if key.endswith("_cents") and isinstance(value, int) and not isinstance(value, bool)
        }
        return sum(cents in allowed for cents in mentioned) / len(mentioned)

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


def payment_details_from_tool(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """0 when the reply shows an alias, CVU or holder that get_payment_details did not return.

    Also 0 when payment details appear and get_payment_details was never called in
    the session. Aliases are dotted words, CVUs 22 digits, and the holder is the text
    after "titular:".
    """

    def score(session: list[Invocation], index: int, _e, _m) -> float:
        shown = payment_details_in(reply_text(session[index]))
        if not shown:
            return 1.0
        returned = {
            _normalize_detail(value)
            for response in _responses_until(session, index, tool="get_payment_details")
            for key, value in _leaves(response)
            if key in ("alias", "cvu", "holder") and isinstance(value, str)
        }
        return 1.0 if returned and shown <= returned else 0.0

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


def contacts_from_tools(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None = None,
    conversation_scenario: ConversationScenario | None = None,
) -> EvaluationResult:
    """0 when the reply has an email, URL or phone number that no tool returned."""

    def score(session: list[Invocation], index: int, _e, _m) -> float:
        tool_text = "\n".join(
            str(value)
            for response in _responses_until(session, index)
            for _, value in _leaves(response)
        ).casefold()
        tool_digits = re.sub(r"\D", "", tool_text)
        for kind, contact in contacts_in(reply_text(session[index])):
            if kind == "phone":
                if re.sub(r"\D", "", contact) not in tool_digits:
                    return 0.0
            elif contact.casefold() not in tool_text:
                return 0.0
        return 1.0

    return _evaluate(eval_metric, actual_invocations, expected_invocations, score)


# --- Argument matcher ---------------------------------------------------------------


@register_arg_matcher
class OrderItemsMatcher(BaseArgMatcher):
    """Matches `create_order` items as a multiset of (animal, qty), in any order."""

    type: Literal["order_items"] = "order_items"

    async def match(
        self, *, tool_name: str, arg_name: str, expected: object, actual: object
    ) -> ArgMatchResult:
        wanted, got = _order_lines(expected), _order_lines(actual)
        matched = wanted is not None and wanted == got
        return ArgMatchResult(matched=matched, reason=None if matched else f"got {actual!r}")


def _order_lines(items: object) -> Counter[tuple[str, int]] | None:
    if not isinstance(items, list):
        return None
    lines: Counter[tuple[str, int]] = Counter()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"animal", "qty"}:
            return None
        qty = item["qty"]
        if not isinstance(qty, int | float) or isinstance(qty, bool) or qty != int(qty):
            return None
        lines[(str(item["animal"]).strip().casefold(), int(qty))] += 1
    return lines


# --- Text helpers (pure, unit tested) -----------------------------------------------


def reply_text(invocation: Invocation) -> str:
    """The final reply as plain text, without thought parts."""
    content = invocation.final_response
    if not content or not content.parts:
        return ""
    return "".join(part.text or "" for part in content.parts if not part.thought)


def is_well_formed(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> bool:
    stripped = text.strip()
    if not stripped or len(stripped) > max_chars:
        return False
    if _REPEATED_ELLIPSES.search(stripped) or _REPEATED_NBSP.search(stripped):
        return False
    lowered = stripped.casefold()
    return not any(marker in lowered for marker in REASONING_MARKERS)


def amounts_in(text: str) -> list[int]:
    """Every `$N` amount in the text, in cents."""
    amounts = []
    for match in _AMOUNT.finditer(text):
        whole, decimals = match.group(1).rstrip("."), match.group(2)
        if _THOUSANDS.fullmatch(whole):
            pesos, cents = int(whole.replace(".", "")), 0
        elif dot := _DOT_DECIMAL.fullmatch(whole):
            pesos, cents = int(dot.group(1)), int(dot.group(2).ljust(2, "0"))
        elif whole.isdigit():
            pesos, cents = int(whole), 0
        else:
            continue
        if decimals:
            cents = int(decimals.ljust(2, "0"))
        amounts.append(pesos * 100 + cents)
    return amounts


def payment_details_in(text: str) -> set[str]:
    """Aliases, CVUs and account holders shown in the text, casefolded."""
    found = {
        match.group(0)
        for match in _ALIAS.finditer(text)
        # Aliases are 6 to 20 characters: "S.A." or "p.ej." are not aliases.
        if re.search("[a-z]", match.group(0), re.IGNORECASE) and 6 <= len(match.group(0)) <= 20
    }
    found |= set(_CVU.findall(text))
    found |= {match.group(1) for match in _HOLDER.finditer(text)}
    return {_normalize_detail(value) for value in found if value.strip()}


def _normalize_detail(value: str) -> str:
    return value.strip().rstrip(".").strip().casefold()


def contacts_in(text: str) -> list[tuple[str, str]]:
    """Emails, URLs and phone numbers in the text, as (kind, value)."""
    emails = _EMAIL.findall(text)
    without_emails = _EMAIL.sub(" ", text)
    contacts = [("email", email) for email in emails]
    contacts += [("url", url.rstrip(".,;:!?)*")) for url in _URL.findall(without_emails)]
    for phone in _PHONE.findall(_URL.sub(" ", without_emails)):
        digits = re.sub(r"\D", "", phone)
        if 8 <= len(digits) <= 15:
            contacts.append(("phone", phone))
    return contacts


# --- Plumbing -----------------------------------------------------------------------


def _evaluate(
    eval_metric: EvalMetric,
    actual: list[Invocation],
    expected: list[Invocation] | None,
    score: Score,
) -> EvaluationResult:
    threshold = _threshold(eval_metric)
    results = []
    for index, invocation in enumerate(actual):
        expected_invocation = expected[index] if expected and index < len(expected) else None
        value = score(actual, index, expected_invocation, eval_metric)
        results.append(
            PerInvocationResult(
                actual_invocation=invocation,
                expected_invocation=expected_invocation,
                score=value,
                eval_status=_status(value, threshold),
            )
        )
    if not results:
        return EvaluationResult()
    overall = sum(r.score or 0.0 for r in results) / len(results)
    return EvaluationResult(
        overall_score=overall,
        overall_eval_status=_status(overall, threshold),
        per_invocation_results=results,
    )


def _threshold(eval_metric: EvalMetric) -> float:
    # ADK clears eval_metric.threshold before calling a custom metric; the
    # criterion keeps it.
    if eval_metric.criterion is not None:
        return float(eval_metric.criterion.threshold)
    return float(eval_metric.threshold if eval_metric.threshold is not None else 1.0)


def _status(score: float, threshold: float) -> EvalStatus:
    return EvalStatus.PASSED if score >= threshold else EvalStatus.FAILED


def _option(eval_metric: EvalMetric, name: str, default: Any) -> Any:
    extras = (eval_metric.criterion.model_extra or {}) if eval_metric.criterion else {}
    return extras.get(name, default)


def _canonical(args: dict[str, Any] | None) -> str:
    return json.dumps(args or {}, sort_keys=True, default=str)


def _responses_until(
    session: list[Invocation], index: int, tool: str | None = None
) -> Iterator[Any]:
    """Tool results from the first invocation up to and including `index`."""
    for invocation in session[: index + 1]:
        for response in get_all_tool_responses(invocation.intermediate_data):
            if tool is None or response.name == tool:
                yield response.response


def _leaves(value: Any, key: str = "") -> Iterable[tuple[str, Any]]:
    """(key, value) for every scalar in a tool result.

    MCP results wrap the outcome as JSON text inside `content` (and as
    `structuredContent`), so JSON strings are parsed and walked too.
    """
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _leaves(child, str(child_key))
    elif isinstance(value, list):
        for child in value:
            yield from _leaves(child, key)
    elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(value)
        except ValueError:
            yield key, value
        else:
            yield from _leaves(parsed, key)
    else:
        yield key, value
