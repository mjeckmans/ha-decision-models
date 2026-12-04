"""Whether what would be sent differs enough from last time to ask again.

A reading that moves from 681 to 682 changes the text that is sent, but not
anything a model could weigh. What counts as a change here is a change in
what the facts say: another band, another trend word, another state, another
period of the day, or a number that moved by at least the step given for it.
A number with neither bands nor a step is not watched at all; nothing here
guesses what a meaningful step is for a sensor.

Plain computation on values handed in, like facts.py.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from .facts import SPEC_BANDS, SPEC_QUICKLY, SPEC_STEP, spec_key

FIRST_TIME = "first time asked"


def _number(state: Any) -> float | None:
    try:
        return float(state)
    except (TypeError, ValueError):
        return None


def digest(value: Any) -> str:
    """A short, stable mark for something whose content is not kept."""
    text = json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def snapshot(
    specs: Sequence[Mapping[str, Any]],
    described: Sequence[Mapping[str, Any]],
    *,
    periods: Sequence[str] = (),
    context: Any = None,
    questions: Any = None,
    model: str | None = None,
) -> dict[str, Any]:
    """What is watched in one call: enough to compare, not the readings' history."""
    entities: dict[str, dict[str, Any]] = {}
    for spec, one in zip(specs, described, strict=True):
        state = one.get("state")
        entities[spec_key(spec)] = {
            "name": one.get("name") or spec_key(spec),
            "state": state,
            "unit": one.get("unit"),
            "value": _number(state),
            "level": one.get("level") if spec.get(SPEC_BANDS) else None,
            # Without a limit for "quickly" the word is only a direction,
            # which flips with every small move.
            "trend": one.get("trend") if spec.get(SPEC_QUICKLY) else None,
            "counts": {key: value for key, value in one.items() if key.startswith("changes_")},
            # How long, or how far off, in coarse brackets (facts.DURATION_BRACKETS).
            "bracket": one.get("_bracket"),
            # Attributes that are words; a number among them is not watched.
            "words": {
                key: value
                for key, value in (one.get("attributes") or {}).items()
                if _number(value) is None
            },
        }
    return {
        "entities": entities,
        "periods": list(periods),
        "context": digest(context),
        "questions": digest(questions),
        "model": model,
    }


def _reading(one: Mapping[str, Any]) -> str:
    unit = one.get("unit")
    return f"{one['state']}{' ' + unit if unit else ''}"


def reasons(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any],
    specs: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Why to ask again, in words. Empty when nothing meaningful changed."""
    if previous is None:
        return [FIRST_TIME]
    found: list[str] = []
    for key in ("model", "questions", "context"):
        if previous[key] != current[key]:
            found.append(f"{key} changed")
    if previous["periods"] != current["periods"]:
        before = ", ".join(previous["periods"]) or "none"
        after = ", ".join(current["periods"]) or "none"
        found.append(f"periods: {before} → {after}")
    if set(previous["entities"]) != set(current["entities"]):
        found.append("entities changed")
        return found
    steps = {spec_key(spec): spec.get(SPEC_STEP) for spec in specs}
    for entity_id, now in current["entities"].items():
        found.extend(_entity_reasons(previous["entities"][entity_id], now, steps.get(entity_id)))
    return found


def _entity_reasons(
    before: Mapping[str, Any], now: Mapping[str, Any], step: float | None
) -> list[str]:
    """What changed about one entity, in words."""
    found: list[str] = []
    name = now["name"]
    if before["value"] is None or now["value"] is None:
        if before["state"] != now["state"]:
            found.append(f"{name}: {before['state']} → {now['state']}")
    elif before["level"] != now["level"]:
        found.append(f"{name}: {before['level']} → {now['level']}")
    elif step and abs(now["value"] - before["value"]) >= step:
        found.append(f"{name}: {_reading(before)} → {_reading(now)} (step {step:g})")
    if before["trend"] != now["trend"]:
        found.append(f"{name}: {before['trend'] or 'no trend'} → {now['trend'] or 'no trend'}")
    if before["counts"] != now["counts"]:
        found.append(f"{name}: number of changes differs")
    if before.get("bracket") != now.get("bracket") and now.get("bracket"):
        found.append(f"{name}: {before.get('bracket') or 'no time'} → {now['bracket']}")
    for key, value in (now.get("words") or {}).items():
        if (old := (before.get("words") or {}).get(key)) != value:
            found.append(f"{name} {key.replace('_', ' ')}: {old} → {value}")
    return found


def watching(specs: Sequence[Mapping[str, Any]], current: Mapping[str, Any]) -> dict[str, str]:
    """Per entity, what would count as a change. Shown in a preview."""
    told: dict[str, str] = {}
    for spec in specs:
        one = current["entities"][spec_key(spec)]
        parts: list[str] = []
        if one["value"] is None:
            parts.append("state")
        else:
            if spec.get(SPEC_BANDS):
                parts.append("band")
            if step := spec.get(SPEC_STEP):
                unit = one.get("unit")
                parts.append(f"step of {step:g}{' ' + unit if unit else ''}")
        if spec.get(SPEC_QUICKLY) and one["trend"] is not None:
            parts.append("trend")
        if one["counts"]:
            parts.append("number of changes")
        if one.get("bracket"):
            parts.append("how long, in brackets")
        if one.get("words"):
            parts.append("attributes: " + ", ".join(key.replace("_", " ") for key in one["words"]))
        told[one["name"]] = (
            ", ".join(parts) if parts else "not watched: a number needs bands or a step"
        )
    return told
