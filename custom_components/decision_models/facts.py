"""Facts about an entity, worked out before the model is asked.

Decision models do not reason: they cannot compare a reading with a limit,
see a trend in a list of numbers or tell how long something has lasted. This
module does that work, and only that. It states facts ("stale (1000 to 1400
ppm)", "+120 ppm in the last 30 minutes", "open for 12 minutes"); it never
says what follows from them.

Everything here is plain computation on values handed in, so it can be tested
without Home Assistant. Reading the history is in history.py.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, time, timedelta
from typing import Any

import voluptuous as vol

# A fact may look back at most this far (the recorder keeps about ten days).
MAX_WINDOW_MINUTES = 7 * 24 * 60

SPEC_ENTITY = "entity"
SPEC_BANDS = "bands"
SPEC_QUICKLY = "quickly"
SPEC_CHANGE = "change"
SPEC_RANGE = "low_high"
SPEC_IN_STATE = "in_state"
SPEC_CHANGES = "changes"
# Not a fact: how far a number must move before a call counts as changed.
SPEC_STEP = "step"

# What may be stored with an entity, and what a call may add for itself.
STORED_KEYS = (SPEC_BANDS, SPEC_QUICKLY, SPEC_STEP)
FACT_KEYS = (SPEC_BANDS, SPEC_QUICKLY, SPEC_CHANGE, SPEC_RANGE, SPEC_IN_STATE, SPEC_CHANGES)

NOT_A_READING = ("unknown", "unavailable", "", None)

# How an on/off entity's state reads, by device class.
BINARY_WORDS: dict[str | None, tuple[str, str]] = {
    "door": ("open", "closed"),
    "garage_door": ("open", "closed"),
    "window": ("open", "closed"),
    "opening": ("open", "closed"),
    "lock": ("unlocked", "locked"),
    "motion": ("motion", "no motion"),
    "occupancy": ("occupied", "not occupied"),
    "presence": ("home", "away"),
    "moisture": ("wet", "dry"),
    "smoke": ("smoke", "no smoke"),
    "gas": ("gas", "no gas"),
    "problem": ("problem", "no problem"),
    "plug": ("plugged in", "unplugged"),
    "connectivity": ("connected", "disconnected"),
    "battery": ("low", "normal"),
    "running": ("running", "not running"),
}


# --------------------------------------------------------------- validation


def _window(value: Any) -> int:
    minutes = vol.Coerce(int)(value)
    if not 1 <= minutes <= MAX_WINDOW_MINUTES:
        raise vol.Invalid(f"a window is between 1 and {MAX_WINDOW_MINUTES} minutes")
    return minutes


def validate_bands(value: Any) -> dict[str, float | None]:
    """Bands as names with their upper limit; the highest band has none.

    {"fresh": 800, "acceptable": 1000, "stale": 1400, "very stale": null}

    The result is ordered by limit, lowest first. The order they are written
    in does not count: stored settings do not keep it (Home Assistant saves
    them with their names sorted).
    """
    if not isinstance(value, Mapping) or len(value) < 2:
        raise vol.Invalid("bands are at least two names, each with its upper limit")
    limits: dict[str, float] = {}
    top: list[str] = []
    for name, limit in value.items():
        if limit is None:
            top.append(str(name))
        elif isinstance(limit, bool) or not isinstance(limit, (int, float)):
            raise vol.Invalid(f"band '{name}' needs a number as its upper limit")
        else:
            limits[str(name)] = float(limit)
    if len(top) != 1:
        raise vol.Invalid("exactly one band, the highest, has no upper limit: give it null")
    if len(set(limits.values())) != len(limits):
        raise vol.Invalid("two bands have the same upper limit")
    bands: dict[str, float | None] = dict(sorted(limits.items(), key=lambda item: item[1]))
    bands[top[0]] = None
    return bands


def _positive(value: Any) -> float:
    number = vol.Coerce(float)(value)
    if number <= 0:
        raise vol.Invalid("must be above zero")
    return number


STORED_FACTS_SCHEMA = vol.Schema(
    {
        vol.Optional(SPEC_BANDS): validate_bands,
        vol.Optional(SPEC_QUICKLY): _positive,
        vol.Optional(SPEC_STEP): _positive,
    }
)

_CALL_FACTS = {
    vol.Optional(SPEC_BANDS): validate_bands,
    vol.Optional(SPEC_QUICKLY): _positive,
    vol.Optional(SPEC_STEP): _positive,
    vol.Optional(SPEC_CHANGE): vol.All(
        lambda value: value if isinstance(value, list) else [value],
        [_window],
        vol.Length(min=1, max=3),
    ),
    vol.Optional(SPEC_RANGE): _window,
    vol.Optional(SPEC_IN_STATE): bool,
    vol.Optional(SPEC_CHANGES): _window,
}


def validate_period(value: Any) -> dict[str, str]:
    """A named stretch of the day: {"name": "quiet hours", "from": "23:00", "to": "07:00"}."""
    if not isinstance(value, Mapping):
        raise vol.Invalid("a period has a name, 'from' and 'to'")
    period = vol.Schema(
        {vol.Required("name"): str, vol.Required("from"): str, vol.Required("to"): str}
    )(dict(value))
    for key in ("from", "to"):
        period[key] = _clock(period[key]).strftime("%H:%M")
    if not period["name"].strip():
        raise vol.Invalid("a period needs a name")
    return period


def _clock(value: str) -> time:
    try:
        return datetime.strptime(value.strip(), "%H:%M").time()
    except ValueError as err:
        raise vol.Invalid(f"'{value}' is not a time like 23:00") from err


def call_facts_schema(entity_validator: Any) -> vol.Schema:
    """One entry of a call's entity list given with facts of its own."""
    return vol.Schema({vol.Required(SPEC_ENTITY): entity_validator, **_CALL_FACTS})


# ------------------------------------------------------------------ wording


def span(minutes: int) -> str:
    """A length of time in words: 30 minutes, 2 hours, 1 day."""
    for size, word in ((1440, "day"), (60, "hour")):
        if (minutes >= size * 2 and minutes % size == 0) or minutes == size:
            count = minutes // size
            return f"{count} {word}{'' if count == 1 else 's'}"
    return f"{minutes} minute{'' if minutes == 1 else 's'}"


def last(minutes: int) -> str:
    """A window in a sentence: the last 30 minutes, the last hour."""
    words = span(minutes)
    return f"the last {words[2:] if words.startswith('1 ') else words}"


def span_key(minutes: int) -> str:
    """The same for a field name: 30_min, 2_h, 1_d."""
    for size, word in ((1440, "d"), (60, "h")):
        if (minutes >= size * 2 and minutes % size == 0) or minutes == size:
            return f"{minutes // size}_{word}"
    return f"{minutes}_min"


def duration(minutes: int) -> str:
    """How long something has lasted: under a minute, 12 minutes, 2 hours 5 minutes."""
    if minutes < 1:
        return "less than a minute"
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'' if days == 1 else 's'}")
    if hours:
        parts.append(f"{hours} hour{'' if hours == 1 else 's'}")
    if mins and not days:
        parts.append(f"{mins} minute{'' if mins == 1 else 's'}")
    return " ".join(parts)


def number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _limit(value: float) -> str:
    return f"{value:g}"


def decimals_of(state: str) -> int:
    """How many decimals a reading is given with (at most 2)."""
    return min(len(state.partition(".")[2]), 2) if "." in state else 0


def as_number(state: Any) -> float | None:
    if state in NOT_A_READING or isinstance(state, bool):
        return None
    try:
        return float(state)
    except (TypeError, ValueError):
        return None


def band_of(value: float, bands: Mapping[str, float | None], unit: str | None) -> str:
    """The band a value falls in, with its limits: "stale (1000 to 1400 ppm)"."""
    suffix = f" {unit}" if unit else ""
    lower: float | None = None
    for name, upper in bands.items():
        if upper is None or value < upper:
            if lower is None and upper is not None:
                return f"{name} (below {_limit(upper)}{suffix})"
            if upper is None:
                return f"{name} ({_limit(lower)}{suffix} or more)" if lower is not None else name
            return f"{name} ({_limit(lower)} to {_limit(upper)}{suffix})"
        lower = upper
    return next(reversed(bands))  # pragma: no cover (the last band has no limit)


def state_word(state: str, domain: str, device_class: str | None) -> str:
    """An on/off state in words that fit the kind of sensor."""
    if domain != "binary_sensor" or state not in ("on", "off"):
        return state
    on_word, off_word = BINARY_WORDS.get(device_class, ("on", "off"))
    return on_word if state == "on" else off_word


# ------------------------------------------------------------------ history

History = Sequence[tuple[datetime, str]]


def value_at(history: History, moment: datetime) -> float | None:
    """The reading that was current at a moment, or None when none is known."""
    found: float | None = None
    for changed, state in history:
        if changed > moment:
            break
        value = as_number(state)
        if value is not None:
            found = value
    return found


def trend_word(changes: Mapping[int, float], quickly: float | None) -> str | None:
    """A word for the changes over the given windows (minutes to difference).

    With a limit for "quickly" (per the shortest window): quickly, slowly or
    steady. Without one only the direction, because what counts as quick
    differs per sensor and is not ours to guess.
    """
    if not changes:
        return None
    shortest, longest = min(changes), max(changes)
    if quickly is None:
        difference = changes[longest]
        return "rising" if difference > 0 else "falling" if difference < 0 else "unchanged"
    short = changes[shortest]
    if abs(short) >= quickly:
        return "rising quickly" if short > 0 else "falling quickly"
    # Half the limit over the longest window still counts as moving.
    long = changes[longest]
    if abs(long) >= quickly / 2:
        return "rising slowly" if long > 0 else "falling slowly"
    return "steady"


def count_changes(history: History, since: datetime, to_state: str | None) -> int:
    """How often the state changed after a moment (to one state, or at all)."""
    count = 0
    previous: str | None = None
    for changed, state in history:
        if state in NOT_A_READING:
            continue
        if changed > since and previous is not None and state != previous:
            count += to_state is None or state == to_state
        previous = state
    return count


# ---------------------------------------------------------------- the facts


def entity_facts(
    *,
    state: str,
    unit: str | None,
    domain: str,
    device_class: str | None,
    last_changed: datetime,
    now: datetime,
    spec: Mapping[str, Any],
    history: History,
) -> dict[str, Any]:
    """The facts asked for about one entity, as fields.

    A fact that cannot be worked out (no history that far back, not a number)
    is left out; nothing is ever filled in with a guess.
    """
    facts: dict[str, Any] = {}
    value = as_number(state)
    suffix = f" {unit}" if unit else ""
    decimals = decimals_of(state)

    if value is not None:
        if bands := spec.get(SPEC_BANDS):
            facts["level"] = band_of(value, bands, unit)
        changes: dict[int, float] = {}
        for minutes in spec.get(SPEC_CHANGE, ()):
            before = value_at(history, now - timedelta(minutes=minutes))
            if before is None:
                continue
            changes[minutes] = value - before
            facts[f"change_{span_key(minutes)}"] = f"{changes[minutes]:+.{decimals}f}{suffix}"
        if word := trend_word(changes, spec.get(SPEC_QUICKLY)):
            facts["trend"] = word
        if minutes := spec.get(SPEC_RANGE):
            since = now - timedelta(minutes=minutes)
            readings = [as_number(s) for changed, s in history if changed >= since]
            if (start := value_at(history, since)) is not None:
                readings.append(start)
            numbers = [reading for reading in readings if reading is not None] + [value]
            if len(numbers) > 1:
                facts[f"range_{span_key(minutes)}"] = (
                    f"{number(min(numbers), decimals)} to {number(max(numbers), decimals)}{suffix}"
                )

    word = state_word(state, domain, device_class)
    if spec.get(SPEC_IN_STATE) and state not in NOT_A_READING:
        lasted = max(int((now - last_changed).total_seconds() // 60), 0)
        facts["in_state"] = f"{word} for {duration(lasted)}"
    if (minutes := spec.get(SPEC_CHANGES)) and history:
        binary = domain == "binary_sensor"
        times = count_changes(history, now - timedelta(minutes=minutes), "on" if binary else None)
        key = f"changes_{span_key(minutes)}"
        if binary:
            on_word = state_word("on", domain, device_class)
            facts[key] = f"became {on_word} {times} time{'' if times == 1 else 's'}"
        else:
            facts[key] = f"changed {times} time{'' if times == 1 else 's'}"
    return facts


def sentence(described: Mapping[str, Any], spec: Mapping[str, Any]) -> str:
    """One entity with its facts as a sentence or two."""
    name = described["name"]
    if area := described.get("area"):
        name = f"{name} ({area})"
    state = described["state"]
    if state in NOT_A_READING:
        return f"{name}: {state or 'unknown'}."
    unit = described.get("unit")
    parts: list[str] = []
    if "in_state" in described:
        head = f"{name}: {described['in_state']}"
    else:
        head = f"{name}: {state}{' ' + unit if unit else ''}"
        if "level" in described:
            head += f", {described['level']}"
    parts.append(head + ".")

    changes = [
        f"{described[f'change_{span_key(minutes)}']} in {last(minutes)}"
        for minutes in spec.get(SPEC_CHANGE, ())
        if f"change_{span_key(minutes)}" in described
    ]
    if changes:
        trend = f": {described['trend']}" if "trend" in described else ""
        parts.append(f"Change: {', '.join(changes)}{trend}.")
    if (minutes := spec.get(SPEC_RANGE)) and (
        low_high := described.get(f"range_{span_key(minutes)}")
    ):
        parts.append(f"Lowest and highest in {last(minutes)}: {low_high}.")
    if (minutes := spec.get(SPEC_CHANGES)) and (
        times := described.get(f"changes_{span_key(minutes)}")
    ):
        parts.append(f"{times[0].upper()}{times[1:]} in {last(minutes)}.")
    if len(parts) == 1 and "in_state" not in described and "level" not in described:
        ago = described.get("changed_minutes_ago")
        if ago is not None:
            parts.append(f"Last changed {duration(ago)} ago.")
    return " ".join(parts)


def active_periods(periods: Sequence[Mapping[str, str]], now: time) -> list[str]:
    """The named periods the time falls in: "quiet hours (23:00 to 07:00)"."""
    active = []
    for period in periods:
        start, end = _clock(period["from"]), _clock(period["to"])
        inside = start <= now < end if start <= end else now >= start or now < end
        if inside:
            active.append(f"{period['name']} ({period['from']} to {period['to']})")
    return active
