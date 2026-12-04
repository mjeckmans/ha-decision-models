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
from datetime import date, datetime, time, timedelta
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
SPEC_ATTRIBUTES = "attributes"
# The row is about this attribute, read as the reading in place of the state.
SPEC_ATTRIBUTE = "attribute"
SPEC_UNIT = "unit"

# What may be stored with an entity, and what a call may add for itself.
STORED_KEYS = (SPEC_BANDS, SPEC_QUICKLY, SPEC_STEP)
FACT_KEYS = (
    SPEC_BANDS,
    SPEC_QUICKLY,
    SPEC_CHANGE,
    SPEC_RANGE,
    SPEC_IN_STATE,
    SPEC_CHANGES,
    SPEC_ATTRIBUTES,
    SPEC_ATTRIBUTE,
)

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
    "battery_charging": ("charging", "not charging"),
    "carbon_monoxide": ("carbon monoxide", "no carbon monoxide"),
    "cold": ("cold", "not cold"),
    "heat": ("hot", "not hot"),
    "light": ("light", "no light"),
    "moving": ("moving", "not moving"),
    "power": ("power", "no power"),
    "safety": ("unsafe", "safe"),
    "sound": ("sound", "no sound"),
    "tamper": ("tampered with", "not tampered with"),
    "update": ("update available", "up to date"),
    "vibration": ("vibration", "no vibration"),
}

# States that read badly as they are stored.
STATE_WORDS = {"not_home": "away", "partlycloudy": "partly cloudy"}

# A moment in time, given as one: "in 2 hours 15 minutes".
MOMENT_CLASSES = ("timestamp", "date")

# How long something has lasted is watched in these brackets (minutes): a door
# open for 4 minutes and one open for 3 hours are different facts, one open
# for 61 and for 62 minutes are not.
DURATION_BRACKETS = (5, 15, 60, 180, 720, 1440)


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
    if isinstance(value, list):
        value = _bands_from_rows(value)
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


BAND_NAME = "name"
BAND_UP_TO = "up_to"


def _bands_from_rows(rows: list[Any]) -> dict[str, Any]:
    """Bands written as rows, as a form gives them: [{name: fresh, up_to: 800}, {name: stale}]."""
    bands: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, Mapping) or not str(row.get(BAND_NAME) or "").strip():
            raise vol.Invalid("each band needs a name")
        name = str(row[BAND_NAME]).strip()
        if name in bands:
            raise vol.Invalid(f"band '{name}' is there twice")
        limit = row.get(BAND_UP_TO)
        bands[name] = None if limit in (None, "") else limit
    return bands


def bands_as_rows(bands: Any) -> list[dict[str, Any]]:
    """Bands for a form, lowest first; what cannot be read is left out."""
    try:
        checked = validate_bands(bands)
    except vol.Invalid:
        return []
    return [
        {BAND_NAME: name} if limit is None else {BAND_NAME: name, BAND_UP_TO: limit}
        for name, limit in checked.items()
    ]


def _given(value: Any) -> dict[str, Any]:
    """An entry without what a form left empty."""
    if not isinstance(value, Mapping):
        raise vol.Invalid("an entity entry is an id or a mapping with 'entity'")
    return {key: item for key, item in value.items() if item not in (None, "", [], {})}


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
    vol.Optional(SPEC_ATTRIBUTE): vol.All(str, vol.Length(min=1)),
    vol.Optional(SPEC_UNIT): str,
    vol.Optional(SPEC_ATTRIBUTES): vol.All(
        lambda value: value if isinstance(value, list) else [value],
        [vol.All(str, vol.Length(min=1))],
        vol.Length(max=6),
    ),
}


def spec_key(spec: Mapping[str, Any]) -> str:
    """What one row of a call is known by: the entity, or one of its attributes.

    An entity can be sent as itself and, in further rows, as an attribute
    read as a reading ("climate.living:current_temperature").
    """
    attribute = spec.get(SPEC_ATTRIBUTE)
    return f"{spec[SPEC_ENTITY]}:{attribute}" if attribute else spec[SPEC_ENTITY]


def reading(value: Any) -> str:
    """An attribute's value as a state would give it."""
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return str(value)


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
        text = value.strip()
        # A time picker gives seconds too.
        return datetime.strptime(text, "%H:%M:%S" if text.count(":") == 2 else "%H:%M").time()
    except ValueError as err:
        raise vol.Invalid(f"'{value}' is not a time like 23:00") from err


def call_facts_schema(entity_validator: Any) -> vol.Schema:
    """One entry of a call's entity list given with facts of its own."""
    return vol.All(_given, vol.Schema({vol.Required(SPEC_ENTITY): entity_validator, **_CALL_FACTS}))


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
    """A state in words: on/off as fits the kind of sensor, "not_home" as "away"."""
    if domain == "binary_sensor" and state in ("on", "off"):
        on_word, off_word = BINARY_WORDS.get(device_class, ("on", "off"))
        return on_word if state == "on" else off_word
    if state in NOT_A_READING or as_number(state) is not None or device_class in MOMENT_CLASSES:
        return state
    if state in STATE_WORDS:
        return STATE_WORDS[state]
    # Stored states are written with underscores (armed_away, below_horizon).
    return state.replace("_", " ") if state == state.lower() else state


def same_word(one: Any, other: Any) -> bool:
    """Whether two state words mean the same, however they are spelled."""

    def plain(value: Any) -> str:
        return str(value).strip().lower().replace("_", " ")

    return plain(one) == plain(other)


def bracket(minutes: float) -> str:
    """The bracket a length of time falls in, as it is watched."""
    lower = 0
    for upper in DURATION_BRACKETS:
        if minutes < upper:
            return f"{span(lower)} to {span(upper)}" if lower else f"under {span(upper)}"
        lower = upper
    return f"{int(minutes // 1440)} day{'' if minutes < 2880 else 's'} or more"


def moment_words(state: str, now: datetime) -> tuple[str, str] | None:
    """A moment as it reads from now, and the bracket it is watched in.

    "in 2 hours 15 minutes (today 19:52)", "1 day 2 hours ago (yesterday
    15:37)". None when the state is not a moment.
    """
    text = str(state)
    day_only = len(text) == 10
    try:
        if day_only:
            moment = datetime.combine(date.fromisoformat(text), time(), tzinfo=now.tzinfo)
        else:
            moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)
    local = moment.astimezone(now.tzinfo)
    days = (local.date() - now.date()).days
    if days in (-1, 0, 1):
        day = ("yesterday", "today", "tomorrow")[days + 1]
    else:
        day = local.strftime("%A %Y-%m-%d")
    if day_only:
        words = day if abs(days) <= 1 else (f"in {days} days" if days > 0 else f"{-days} days ago")
        return (words if abs(days) <= 1 else f"{words} ({day})"), words
    minutes = int((local - now).total_seconds() // 60)
    clock = f"{day} {local.strftime('%H:%M')}"
    if minutes >= 0:
        return f"in {duration(minutes)} ({clock})", f"ahead, {bracket(minutes)}"
    return f"{duration(-minutes)} ago ({clock})", f"past, {bracket(-minutes)}"


def watched_bracket(
    *,
    state: str,
    device_class: str | None,
    last_changed: datetime,
    now: datetime,
    spec: Mapping[str, Any],
) -> str | None:
    """The bracket of time that is watched for an entity, if any.

    For a moment how far off it is, otherwise how long the state has lasted
    when that is among the facts asked for.
    """
    if device_class in MOMENT_CLASSES:
        moment = moment_words(state, now)
        return moment[1] if moment else None
    if spec.get(SPEC_IN_STATE) and state not in NOT_A_READING:
        return bracket(max((now - last_changed).total_seconds() // 60, 0))
    return None


def attribute_words(attributes: Mapping[str, Any], names: Sequence[str]) -> dict[str, str]:
    """The named attributes that have a plain value, as words."""
    found: dict[str, str] = {}
    for name in names:
        value = attributes.get(name)
        if isinstance(value, bool):
            found[name] = "yes" if value else "no"
        elif isinstance(value, (int, float)):
            found[name] = f"{value:g}"
        elif isinstance(value, datetime):
            found[name] = value.isoformat()
        elif isinstance(value, str) and value.strip():
            found[name] = value.strip() if len(value) <= 200 else value[:200].strip() + "…"
        elif (
            isinstance(value, (list, tuple))
            and value
            and all(isinstance(item, (str, int, float)) for item in value)
        ):
            found[name] = ", ".join(str(item) for item in value[:10])
    return found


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


def _number_facts(
    value: float,
    *,
    unit: str | None,
    decimals: int,
    now: datetime,
    spec: Mapping[str, Any],
    history: History,
) -> dict[str, Any]:
    """The facts about a reading: its band, its changes, its lowest and highest."""
    facts: dict[str, Any] = {}
    suffix = f" {unit}" if unit else ""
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
    return facts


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
    attributes: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The facts asked for about one entity, as fields.

    A fact that cannot be worked out (no history that far back, not a number)
    is left out; nothing is ever filled in with a guess.
    """
    facts: dict[str, Any] = {}
    value = as_number(state)
    decimals = decimals_of(state)

    if value is not None:
        facts.update(
            _number_facts(value, unit=unit, decimals=decimals, now=now, spec=spec, history=history)
        )

    word = state_word(state, domain, device_class)
    if device_class in MOMENT_CLASSES and (moment := moment_words(state, now)):
        facts["when"] = moment[0]
    elif spec.get(SPEC_IN_STATE) and state not in NOT_A_READING:
        lasted = max(int((now - last_changed).total_seconds() // 60), 0)
        facts["in_state"] = f"{word} for {duration(lasted)}"
    if found := attribute_words(attributes or {}, spec.get(SPEC_ATTRIBUTES, ())):
        facts["attributes"] = found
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
    if "when" in described:
        head = f"{name}: {described['when']}"
    elif "in_state" in described:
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
    for attribute, value in (described.get("attributes") or {}).items():
        label = attribute.replace("_", " ")
        parts.append(f"{label[0].upper()}{label[1:]}: {value}.")
    if len(parts) == 1 and not any(key in described for key in ("in_state", "level", "when")):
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
