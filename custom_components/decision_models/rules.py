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

from .facts import SPEC_ATTRIBUTES, SPEC_BANDS, same_word, spec_key

WHEN_ENTITY = "entity"
# The condition is about this attribute of the entity, not about its state.
WHEN_ATTRIBUTE = "attribute"
WHEN_BAND = "band"
WHEN_ABOVE = "above"
WHEN_BELOW = "below"
WHEN_STATE = "state"
WHEN_TREND = "trend"
WHEN_PERIOD = "period"
# The entity has been in its state for at least this many minutes.
WHEN_FOR = "for_at_least"
# A rule's `answer` goes to the question of this name, or to the only question.
ANSWER = "answer"


class RuleProblem(Exception):
    """A rule that cannot be applied to this call, with the reason."""


def _words(value: Any) -> list[str]:
    """One word or several. In one text, several are written with " or " between them."""
    if isinstance(value, str):
        return [word.strip() for word in value.split(" or ") if word.strip()]
    return [str(one) for one in value]


def _filled(value: Any) -> Any:
    """Without what a form left empty."""
    if not isinstance(value, Mapping):
        return value
    return {key: one for key, one in value.items() if one not in (None, "", [], {})}


def _condition(value: Any) -> dict[str, Any]:
    condition = vol.Schema(
        {
            vol.Optional(WHEN_ENTITY): str,
            vol.Optional(WHEN_ATTRIBUTE): str,
            vol.Optional(WHEN_BAND): _words,
            vol.Optional(WHEN_ABOVE): vol.Coerce(float),
            vol.Optional(WHEN_BELOW): vol.Coerce(float),
            vol.Optional(WHEN_STATE): _words,
            vol.Optional(WHEN_TREND): _words,
            vol.Optional(WHEN_PERIOD): _words,
            vol.Optional(WHEN_FOR): vol.All(vol.Coerce(float), vol.Range(min=0)),
        }
    )(_filled(value))
    about_entity = [
        key for key in condition if key not in (WHEN_ENTITY, WHEN_ATTRIBUTE, WHEN_PERIOD)
    ]
    if (about_entity or WHEN_ATTRIBUTE in condition) and WHEN_ENTITY not in condition:
        raise vol.Invalid(f"'{[*about_entity, WHEN_ATTRIBUTE][0]}' needs an 'entity'")
    if WHEN_ATTRIBUTE in condition and WHEN_FOR in condition:
        raise vol.Invalid("how long an attribute has had its value is not known")
    if not about_entity and WHEN_PERIOD not in condition:
        raise vol.Invalid(
            "a condition needs band, above, below, state, trend, for_at_least or period"
        )
    return condition


_GIVEN = vol.Any(bool, int, float, str)


def _rule(value: Any) -> dict[str, Any]:
    """One rule. `answer` is short for the answer to the call's one question."""
    rule = vol.Schema(
        {
            vol.Optional("name"): str,
            vol.Required("when"): vol.All(
                lambda value: value if isinstance(value, list) else [value],
                [_condition],
                vol.Length(min=1),
            ),
            vol.Optional("answers"): vol.All({str: _GIVEN}, vol.Length(min=1)),
            vol.Optional(ANSWER): _GIVEN,
        }
    )(_filled(value))
    if "answers" not in rule and ANSWER not in rule:
        raise vol.Invalid("a rule needs an answer")
    return rule


RULE_SCHEMA = _rule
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


Row = tuple[Mapping[str, Any], Mapping[str, Any]]


def _row(condition: Mapping[str, Any], rows: Mapping[str, Row]) -> tuple[Row | None, bool]:
    """The row a condition is about, and whether that row is a reading of its own.

    An attribute is found in a row that reads it as the reading (bands and
    trend apply), or else among the attributes its entity's row sends along
    (then only its value is known).
    """
    entity_id = condition[WHEN_ENTITY]
    attribute = condition.get(WHEN_ATTRIBUTE)
    if not attribute:
        return rows.get(entity_id), True
    if (own := rows.get(f"{entity_id}:{attribute}")) is not None:
        return own, True
    if (row := rows.get(entity_id)) is None or attribute not in row[0].get(SPEC_ATTRIBUTES, ()):
        return None, False
    described = row[1]
    if described.get("state") in (None, "unknown", "unavailable"):
        return ({}, {"state": None}), False
    return ({}, {"state": (described.get("attributes") or {}).get(attribute)}), False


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
    row, _ = _row(condition, entities)
    spec, described = row
    state = described.get("state")
    if state is None:
        return False
    words_fit = (
        (
            WHEN_STATE not in condition
            or any(same_word(state, word) for word in condition[WHEN_STATE])
        )
        and (WHEN_TREND not in condition or described.get("trend") in condition[WHEN_TREND])
        and (
            WHEN_FOR not in condition
            or (described.get("changed_minutes_ago") or 0) >= condition[WHEN_FOR]
        )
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


def answers_of(
    rule: Mapping[str, Any], questions: Mapping[str, Mapping[str, Any]], title: str
) -> dict[str, Any]:
    """What a rule answers, by question."""
    answers = dict(rule.get("answers") or {})
    if ANSWER in rule:
        alone = len(questions) == 1 and ANSWER not in questions
        name = next(iter(questions)) if alone else ANSWER
        answers.setdefault(name, rule[ANSWER])
    return answers


_YES_NO = {"yes": True, "true": True, "no": False, "false": False}


def _answer(name: str, question: Mapping[str, Any], given: Any, rule: str) -> dict[str, Any]:
    """A rule's answer in the shape a model's has, so nothing downstream differs."""
    kind = question["type"]
    answer: dict[str, Any] = {"type": kind, "uncertain": False, "certainty": 1.0, "by_rule": rule}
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
            options = ", ".join(str(option) for option in criteria)
            raise RuleProblem(f"'{name}' has no option '{given}' (its options: {options})")
        probabilities = {str(option): float(str(option) == str(given)) for option in criteria}
        return {**answer, "choice": str(given), "probabilities": probabilities}
    level = _level(given, criteria)
    if level is None:
        raise RuleProblem(
            f"'{name}' is scored from 0 to {len(criteria) - 1}: "
            "answer it with a level's number or its text"
        )
    probabilities = {str(index): float(index == level) for index in range(len(criteria))}
    return {
        **answer,
        "score": level,
        "level": level,
        "level_name": str(criteria[level]),
        "probabilities": probabilities,
    }


def _level(given: Any, criteria: Sequence[Any]) -> int | None:
    """A level given as its number (2, 2.0, "2") or as its text."""
    if isinstance(given, bool):
        return None
    if isinstance(given, str):
        text = given.strip()
        matches = [index for index, level in enumerate(criteria) if str(level) == text]
        if matches:
            return matches[0]
        try:
            given = float(text)
        except ValueError:
            return None
    if isinstance(given, float):
        if not given.is_integer():
            return None
        given = int(given)
    return given if isinstance(given, int) and 0 <= given < len(criteria) else None


def check(
    rules: Sequence[Mapping[str, Any]],
    specs: Sequence[Mapping[str, Any]],
    questions: Mapping[str, Mapping[str, Any]],
) -> None:
    """Refuse rules that name things this call does not have."""
    rows: dict[str, Row] = {spec_key(spec): (spec, {}) for spec in specs}
    for index, rule in enumerate(rules, start=1):
        title = rule.get("name") or f"rule {index}"
        for condition in rule["when"]:
            entity_id = condition.get(WHEN_ENTITY)
            if entity_id is None:
                continue
            if not any(key.split(":")[0] == entity_id for key in rows):
                raise RuleProblem(f"{title}: {entity_id} is not among this call's entities")
            attribute = condition.get(WHEN_ATTRIBUTE)
            what = f"{entity_id}'s {attribute}" if attribute else entity_id
            row, own = _row(condition, rows)
            if row is None:
                raise RuleProblem(f"{title}: {what} is not among what this call sends")
            if not own and (WHEN_BAND in condition or WHEN_TREND in condition):
                raise RuleProblem(
                    f"{title}: a band or a trend of {what} needs a row that reads "
                    "this attribute in place of the state"
                )
            if WHEN_BAND in condition:
                bands = row[0].get(SPEC_BANDS)
                if not bands:
                    raise RuleProblem(f"{title}: {what} has no bands")
                if unknown := [name for name in condition[WHEN_BAND] if name not in bands]:
                    raise RuleProblem(f"{title}: {what} has no band '{unknown[0]}'")
        for name, given in answers_of(rule, questions, title).items():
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
    entities = {spec_key(spec): (spec, one) for spec, one in zip(specs, described, strict=True)}
    settled: dict[str, dict[str, Any]] = {}
    for index, rule in enumerate(rules, start=1):
        if not all(_holds(condition, entities, periods) for condition in rule["when"]):
            continue
        title = rule.get("name") or f"rule {index}"
        for name, given in answers_of(rule, questions, title).items():
            if name not in settled:
                settled[name] = _answer(name, questions[name], given, title)
    return settled
