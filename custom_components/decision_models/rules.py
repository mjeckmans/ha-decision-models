"""Clear cases, settled by a rule before any model is asked.

A decision that one or two limits settle is a rule, not a judgement: "the
air is fresh, so it needs no airing" should not cost a call, and a model can
get it wrong. Rules here answer questions outright from the same facts the
model would get. Whatever they leave open goes to the model.

Plain computation on values handed in, like facts.py.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import voluptuous as vol

from .facts import SPEC_BANDS, SPEC_ENTITY

WHEN_ENTITY = "entity"
WHEN_BAND = "band"
WHEN_ABOVE = "above"
WHEN_BELOW = "below"
WHEN_STATE = "state"
WHEN_TREND = "trend"
WHEN_PERIOD = "period"


class RuleProblem(Exception):
    """A rule that cannot be applied to this call, with the reason."""


def _words(value: Any) -> list[str]:
    return [str(one) for one in (value if isinstance(value, list) else [value])]


def _condition(value: Any) -> dict[str, Any]:
    condition = vol.Schema(
        {
            vol.Optional(WHEN_ENTITY): str,
            vol.Optional(WHEN_BAND): _words,
            vol.Optional(WHEN_ABOVE): vol.Coerce(float),
            vol.Optional(WHEN_BELOW): vol.Coerce(float),
            vol.Optional(WHEN_STATE): _words,
            vol.Optional(WHEN_TREND): _words,
            vol.Optional(WHEN_PERIOD): _words,
        }
    )(value)
    about_entity = [key for key in condition if key not in (WHEN_ENTITY, WHEN_PERIOD)]
    if about_entity and WHEN_ENTITY not in condition:
        raise vol.Invalid(f"'{about_entity[0]}' needs an 'entity'")
    if not about_entity and WHEN_PERIOD not in condition:
        raise vol.Invalid("a condition needs band, above, below, state, trend or period")
    return condition


RULE_SCHEMA = vol.Schema(
    {
        vol.Optional("name"): str,
        vol.Required("when"): vol.All(
            lambda value: value if isinstance(value, list) else [value],
            [_condition],
            vol.Length(min=1),
        ),
        vol.Required("answers"): vol.All({str: vol.Any(bool, int, str)}, vol.Length(min=1)),
    }
)
RULES_SCHEMA = vol.All(lambda value: value if isinstance(value, list) else [value], [RULE_SCHEMA])


def _number(state: Any) -> float | None:
    try:
        return float(state)
    except (TypeError, ValueError):
        return None


def band_name(value: float, bands: Mapping[str, float | None]) -> str:
    """The bare name of the band a value falls in."""
    for name, upper in bands.items():
        if upper is None or value < upper:
            return name
    return next(reversed(bands))  # pragma: no cover (the last band has no limit)


def _holds(
    condition: Mapping[str, Any],
    entities: Mapping[str, tuple[Mapping[str, Any], Mapping[str, Any]]],
    periods: Sequence[str],
) -> bool:
    if (wanted := condition.get(WHEN_PERIOD)) and not any(
        active == name or active.startswith(f"{name} (") for name in wanted for active in periods
    ):
        return False
    if WHEN_ENTITY not in condition:
        return True
    spec, described = entities[condition[WHEN_ENTITY]]
    state = described.get("state")
    words_fit = (WHEN_STATE not in condition or str(state) in condition[WHEN_STATE]) and (
        WHEN_TREND not in condition or described.get("trend") in condition[WHEN_TREND]
    )
    if not any(key in condition for key in (WHEN_BAND, WHEN_ABOVE, WHEN_BELOW)):
        return words_fit
    # A reading that is missing settles nothing: the model, or the
    # automation's own fallback, has to deal with it.
    value = _number(state)
    return (
        words_fit
        and value is not None
        and (
            WHEN_BAND not in condition or band_name(value, spec[SPEC_BANDS]) in condition[WHEN_BAND]
        )
        and (WHEN_ABOVE not in condition or value > condition[WHEN_ABOVE])
        and (WHEN_BELOW not in condition or value < condition[WHEN_BELOW])
    )


_YES_NO = {"yes": True, "true": True, "no": False, "false": False}


def _answer(name: str, question: Mapping[str, Any], given: Any, rule: str) -> dict[str, Any]:
    kind = question["type"]
    answer: dict[str, Any] = {"type": kind, "uncertain": False, "by_rule": rule}
    if kind == "noul":
        # YAML turns yes and no into booleans; a caller sending JSON writes the words.
        if isinstance(given, str):
            given = _YES_NO.get(given.strip().lower(), given)
        if not isinstance(given, bool):
            raise RuleProblem(f"'{name}' is a yes/no question: answer it with yes or no")
        return {**answer, "probability": 1.0 if given else 0.0, "yes": given}
    criteria = question.get("criteria")
    if kind == "choice":
        if str(given) not in criteria:
            raise RuleProblem(f"'{name}' has no option '{given}'")
        return {**answer, "choice": str(given)}
    if isinstance(given, bool) or not isinstance(given, int) or not 0 <= given < len(criteria):
        raise RuleProblem(f"'{name}' is scored from 0 to {len(criteria) - 1}")
    return {**answer, "score": given}


def check(
    rules: Sequence[Mapping[str, Any]],
    specs: Sequence[Mapping[str, Any]],
    questions: Mapping[str, Mapping[str, Any]],
) -> None:
    """Refuse rules that name things this call does not have."""
    by_id = {spec[SPEC_ENTITY]: spec for spec in specs}
    for index, rule in enumerate(rules, start=1):
        title = rule.get("name") or f"rule {index}"
        for condition in rule["when"]:
            entity_id = condition.get(WHEN_ENTITY)
            if entity_id is None:
                continue
            if entity_id not in by_id:
                raise RuleProblem(f"{title}: {entity_id} is not among this call's entities")
            if WHEN_BAND in condition:
                bands = by_id[entity_id].get(SPEC_BANDS)
                if not bands:
                    raise RuleProblem(f"{title}: {entity_id} has no bands")
                if unknown := [name for name in condition[WHEN_BAND] if name not in bands]:
                    raise RuleProblem(f"{title}: {entity_id} has no band '{unknown[0]}'")
        for name, given in rule["answers"].items():
            if name not in questions:
                raise RuleProblem(f"{title}: there is no question '{name}'")
            _answer(name, questions[name], given, title)


def settle(
    rules: Sequence[Mapping[str, Any]],
    specs: Sequence[Mapping[str, Any]],
    described: Sequence[Mapping[str, Any]],
    periods: Sequence[str],
    questions: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """The questions the rules answer, by the first rule that holds for each."""
    entities = {spec[SPEC_ENTITY]: (spec, one) for spec, one in zip(specs, described, strict=True)}
    settled: dict[str, dict[str, Any]] = {}
    for index, rule in enumerate(rules, start=1):
        if not all(_holds(condition, entities, periods) for condition in rule["when"]):
            continue
        title = rule.get("name") or f"rule {index}"
        for name, given in rule["answers"].items():
            if name not in settled:
                settled[name] = _answer(name, questions[name], given, title)
    return settled
