"""The facts worked out about an entity, without Home Assistant."""

from datetime import UTC, datetime, time, timedelta

import pytest
import voluptuous as vol

from custom_components.decision_models import facts as f

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
CO2_BANDS = {"fresh": 800.0, "acceptable": 1000.0, "stale": 1400.0, "very stale": None}


def ago(minutes):
    return NOW - timedelta(minutes=minutes)


def facts_of(state, spec, history=(), **more):
    given = {
        "unit": "ppm",
        "domain": "sensor",
        "device_class": None,
        "last_changed": ago(4),
        "now": NOW,
    }
    return f.entity_facts(state=state, spec=spec, history=list(history), **{**given, **more})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (640, "fresh (below 800 ppm)"),
        (800, "acceptable (800 to 1000 ppm)"),
        (1250, "stale (1000 to 1400 ppm)"),
        (1400, "very stale (1400 ppm or more)"),
    ],
)
def test_a_reading_is_named_by_its_band(value, expected):
    assert f.band_of(value, CO2_BANDS, "ppm") == expected


def test_bands_work_without_a_unit_and_below_zero():
    bands = f.validate_bands({"frost": 0, "cold": 5.5, "mild": None})
    assert f.band_of(-3, bands, None) == "frost (below 0)"
    assert f.band_of(2, bands, None) == "cold (0 to 5.5)"


@pytest.mark.parametrize(
    "bands",
    [
        {"only": None},
        {"a": 10, "b": 10, "c": None},
        {"a": 10, "b": None, "c": None},
        {"a": 10, "b": 20},
        {"a": "low", "b": None},
        {"a": True, "b": None},
        ["a", "b"],
    ],
)
def test_bands_that_make_no_sense_are_refused(bands):
    with pytest.raises(vol.Invalid):
        f.validate_bands(bands)


def test_bands_are_ordered_by_their_limits_not_by_how_they_are_written():
    """Stored settings come back with their names sorted."""
    stored = {"acceptable": 1000, "fresh": 800, "stale": 1400, "very stale": None}
    assert list(f.validate_bands(stored).items()) == [
        ("fresh", 800.0),
        ("acceptable", 1000.0),
        ("stale", 1400.0),
        ("very stale", None),
    ]


def test_change_over_windows_with_a_word_for_it():
    history = [(ago(70), "1000"), (ago(40), "1100"), (ago(20), "1180"), (ago(5), "1250")]
    spec = {"bands": CO2_BANDS, "change": [30, 60], "quickly": 100}
    assert facts_of("1250", spec, history) == {
        "level": "stale (1000 to 1400 ppm)",
        "change_30_min": "+150 ppm",
        "change_1_h": "+250 ppm",
        "trend": "rising quickly",
    }


@pytest.mark.parametrize(
    ("changes", "quickly", "word"),
    [
        ({30: -120.0, 60: -300.0}, 100, "falling quickly"),
        ({30: 20.0, 60: 60.0}, 100, "rising slowly"),
        ({30: -10.0, 60: -55.0}, 100, "falling slowly"),
        ({30: 5.0, 60: -10.0}, 100, "steady"),
        ({30: 5.0, 60: 12.0}, None, "rising"),
        ({30: 5.0, 60: -12.0}, None, "falling"),
        ({60: 0.0}, None, "unchanged"),
        ({}, 100, None),
    ],
)
def test_the_word_for_a_trend(changes, quickly, word):
    assert f.trend_word(changes, quickly) == word


def test_quickly_is_never_said_without_a_limit():
    history = [(ago(40), "400")]
    assert facts_of("1250", {"change": [30]}, history)["trend"] == "rising"


def test_a_window_the_history_does_not_reach_is_left_out():
    history = [(ago(40), "1100")]
    found = facts_of("1250", {"change": [30, 60], "quickly": 100}, history)
    assert found == {"change_30_min": "+150 ppm", "trend": "rising quickly"}
    assert facts_of("1250", {"change": [30]}, []) == {}


def test_decimals_follow_the_reading():
    history = [(ago(40), "-18.0"), (ago(10), "-14.6")]
    found = facts_of("-13.8", {"change": [30], "low_high": 60}, history, unit="°C")
    assert found["change_30_min"] == "+4.2 °C"
    assert found["range_1_h"] == "-18.0 to -13.8 °C"


def test_low_and_high_include_the_reading_at_the_start_of_the_window():
    history = [(ago(200), "19.5"), (ago(50), "23.1"), (ago(10), "21.0")]
    found = facts_of("21.4", {"low_high": 120}, history, unit="°C")
    assert found == {"range_2_h": "19.5 to 23.1 °C"}
    assert facts_of("21.4", {"low_high": 120}, [], unit="°C") == {}


def test_something_that_is_not_a_number_gets_no_number_facts():
    spec = {"bands": CO2_BANDS, "change": [30], "low_high": 60}
    assert facts_of("unavailable", spec, [(ago(40), "1000")]) == {}
    assert f.value_at([(ago(40), "unknown")], NOW) is None
    assert f.as_number(True) is None


def test_how_long_a_door_has_been_open_and_how_often_it_opened():
    history = [
        (ago(30), "off"),
        (ago(9), "on"),
        (ago(8), "off"),
        (ago(7), "unavailable"),
        (ago(6), "on"),
        (ago(5), "off"),
        (ago(2), "on"),
    ]
    found = facts_of(
        "on",
        {"in_state": True, "changes": 10},
        history,
        unit=None,
        domain="binary_sensor",
        device_class="door",
        last_changed=ago(2),
    )
    assert found == {"in_state": "open for 2 minutes", "changes_10_min": "became open 3 times"}


def test_changes_of_something_that_is_not_on_or_off():
    history = [(ago(50), "idle"), (ago(20), "heating"), (ago(5), "idle")]
    found = facts_of(
        "idle", {"changes": 60, "in_state": True}, history, unit=None, domain="climate"
    )
    assert found == {"in_state": "idle for 4 minutes", "changes_1_h": "changed 2 times"}


@pytest.mark.parametrize(
    ("state", "device_class", "word"),
    [("on", "door", "open"), ("off", "lock", "locked"), ("on", None, "on"), ("off", "odd", "off")],
)
def test_on_and_off_read_as_the_kind_of_sensor(state, device_class, word):
    assert f.state_word(state, "binary_sensor", device_class) == word
    assert f.state_word(state, "switch", device_class) == state


@pytest.mark.parametrize(
    ("minutes", "words", "key"),
    [
        (1, "1 minute", "1_min"),
        (30, "30 minutes", "30_min"),
        (60, "1 hour", "1_h"),
        (90, "90 minutes", "90_min"),
        (120, "2 hours", "2_h"),
        (1440, "1 day", "1_d"),
        (4320, "3 days", "3_d"),
    ],
)
def test_windows_in_words(minutes, words, key):
    assert f.span(minutes) == words
    assert f.span_key(minutes) == key


@pytest.mark.parametrize(
    ("minutes", "words"),
    [
        (0, "less than a minute"),
        (1, "1 minute"),
        (12, "12 minutes"),
        (60, "1 hour"),
        (125, "2 hours 5 minutes"),
        (1440, "1 day"),
        (3000, "2 days 2 hours"),
    ],
)
def test_durations_in_words(minutes, words):
    assert f.duration(minutes) == words


def test_an_entity_as_a_sentence():
    spec = {"bands": CO2_BANDS, "change": [30, 60], "quickly": 100, "low_high": 1440}
    described = {
        "name": "Bedroom CO2",
        "area": "Bedroom",
        "state": "1250",
        "unit": "ppm",
        "changed_minutes_ago": 4,
        "level": "stale (1000 to 1400 ppm)",
        "change_30_min": "+150 ppm",
        "change_1_h": "+250 ppm",
        "trend": "rising quickly",
        "range_1_d": "600 to 1300 ppm",
    }
    assert f.sentence(described, spec) == (
        "Bedroom CO2 (Bedroom): 1250 ppm, stale (1000 to 1400 ppm). "
        "Change: +150 ppm in the last 30 minutes, +250 ppm in the last hour: rising quickly. "
        "Lowest and highest in the last day: 600 to 1300 ppm."
    )


def test_sentences_for_a_door_a_plain_reading_and_a_missing_one():
    door = {"name": "Front door", "state": "open", "in_state": "open for 12 minutes"}
    door["changes_10_min"] = "became open 1 time"
    assert f.sentence(door, {"in_state": True, "changes": 10}) == (
        "Front door: open for 12 minutes. Became open 1 time in the last 10 minutes."
    )
    plain = {"name": "Toner", "state": "8", "unit": "%", "changed_minutes_ago": 130}
    assert f.sentence(plain, {}) == "Toner: 8 %. Last changed 2 hours 10 minutes ago."
    assert f.sentence({"name": "Toner", "state": "unavailable"}, {}) == "Toner: unavailable."
    assert f.sentence({"name": "sensor.gone", "state": "unknown"}, {}) == "sensor.gone: unknown."


def test_named_periods_also_across_midnight():
    periods = [
        f.validate_period({"name": "quiet hours", "from": "23:00", "to": "7:00"}),
        f.validate_period({"name": "working hours", "from": "09:00", "to": "17:00"}),
    ]
    assert f.active_periods(periods, time(3, 10)) == ["quiet hours (23:00 to 07:00)"]
    assert f.active_periods(periods, time(23, 0)) == ["quiet hours (23:00 to 07:00)"]
    assert f.active_periods(periods, time(12, 0)) == ["working hours (09:00 to 17:00)"]
    assert f.active_periods(periods, time(7, 0)) == []
    assert f.active_periods(periods, time(17, 0)) == []


@pytest.mark.parametrize(
    "period",
    [
        "night",
        {"name": "night", "from": "23:00"},
        {"name": "night", "from": "11pm", "to": "07:00"},
        {"name": " ", "from": "23:00", "to": "07:00"},
    ],
)
def test_periods_that_make_no_sense_are_refused(period):
    with pytest.raises(vol.Invalid):
        f.validate_period(period)


def test_what_a_call_may_ask_for():
    schema = f.call_facts_schema(str)
    assert schema({"entity": "sensor.co2", "change": 30})["change"] == [30]
    assert schema({"entity": "sensor.co2", "change": [30, 60], "quickly": "100"})["quickly"] == 100
    for wrong in (
        {"entity": "sensor.co2", "change": [0]},
        {"entity": "sensor.co2", "low_high": 99999},
        {"entity": "sensor.co2", "quickly": 0},
        {"entity": "sensor.co2", "trend": True},
        {"change": [30]},
    ):
        with pytest.raises(vol.Invalid):
            schema(wrong)


def test_bands_can_be_written_as_rows_as_a_form_gives_them():
    rows = [
        {"name": "stale", "up_to": 1400},
        {"name": "very stale"},
        {"name": "fresh", "up_to": 800},
    ]
    assert list(f.validate_bands(rows).items()) == [
        ("fresh", 800.0),
        ("stale", 1400.0),
        ("very stale", None),
    ]
    assert f.bands_as_rows({"b": None, "a": 5}) == [{"name": "a", "up_to": 5.0}, {"name": "b"}]
    assert f.bands_as_rows("nonsense") == []


@pytest.mark.parametrize("rows", [[{"up_to": 5}, {"name": "b"}], [{"name": "a"}, {"name": "a"}]])
def test_band_rows_need_a_name_each_and_only_once(rows):
    with pytest.raises(vol.Invalid):
        f.validate_bands(rows)


def test_an_entry_from_a_form_loses_what_was_left_empty():
    schema = f.call_facts_schema(str)
    assert schema(
        {"entity": "sensor.co2", "bands": [], "change": ["30", "60"], "quickly": None, "step": ""}
    ) == {"entity": "sensor.co2", "change": [30, 60]}


def test_a_period_takes_a_time_with_seconds():
    assert f.validate_period({"name": "night", "from": "23:00:00", "to": "07:00"}) == {
        "name": "night",
        "from": "23:00",
        "to": "07:00",
    }


def test_ask_again_after_takes_minutes_or_a_duration():
    from custom_components.decision_models.services import DECIDE_SCHEMA

    def after(value):
        return DECIDE_SCHEMA({"questions": {"q": "Is it?"}, "ask_again_after": value})[
            "ask_again_after"
        ]

    assert after(180) == 180
    assert after({"days": 1, "hours": 2, "minutes": 30, "seconds": 0}) == 1590
    with pytest.raises(vol.Invalid):
        after({"hours": 0, "minutes": 0, "seconds": 20})
