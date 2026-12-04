"""A decision that is kept current: what stands behind a decision entity.

One decision is one question about a set of facts. It is set up in the
interface (a subentry of its provider) and shows up as entities that hold
the model's answer. It asks through the Decide action, so everything that
holds for the action holds here: the allow-list, the daily limit, the rules
for clear cases, and asking only when what the facts say has changed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    ATTR_ASK_AGAIN_AFTER,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_CONTEXT,
    ATTR_ENTITIES,
    ATTR_LABEL,
    ATTR_ON_ERROR,
    ATTR_ONLY_WHEN_CHANGED,
    ATTR_PREVIEW,
    ATTR_QUESTIONS,
    ATTR_RULES,
    CONF_ASK_AGAIN_AFTER,
    CONF_CONTEXT,
    CONF_CRITERIA,
    CONF_ENTITIES,
    CONF_MIN_GAP,
    CONF_OFF_BELOW,
    CONF_ON_ABOVE,
    CONF_ON_FAILURE,
    CONF_PERIODS,
    CONF_QUESTION,
    CONF_QUESTION_TYPE,
    CONF_RULES,
    CONF_SWITCH_MARGIN,
    CONF_TRIAL,
    CONF_WATCH,
    DEFAULT_ASK_AGAIN_AFTER,
    DEFAULT_MIN_GAP,
    DEFAULT_OFF_BELOW,
    DEFAULT_ON_ABOVE,
    DEFAULT_SWITCH_MARGIN,
    DOMAIN,
    ON_ERROR_RETURN,
    ON_FAILURE_KEEP,
    ON_FAILURE_UNAVAILABLE,
    TYPE_CHOICE,
    TYPE_NOUL,
    TYPE_SCORE,
)
from .facts import SPEC_ENTITY

_LOGGER = logging.getLogger(__name__)

SERVICE_DECIDE = "decide"
# The one question a decision asks is sent under this name.
ANSWER = "answer"
# How often a decision looks without any of its entities changing, so that a
# new period of the day and "ask again after" take effect. A look sends
# nothing unless what the facts say has changed.
LOOK_EVERY = timedelta(minutes=15)


def label_of(title: str) -> str:
    """What a decision is remembered and announced under."""
    return slugify(title)


def question_of(data: Mapping[str, Any]) -> dict[str, Any]:
    """The decision's one question as the Decide action takes it."""
    question: dict[str, Any] = {"type": data[CONF_QUESTION_TYPE]}
    if data.get(CONF_QUESTION):
        question["instructions"] = data[CONF_QUESTION]
    if data[CONF_QUESTION_TYPE] != TYPE_NOUL:
        question["criteria"] = data.get(CONF_CRITERIA)
    return question


def entity_ids(data: Mapping[str, Any]) -> list[str]:
    """Every entity whose change makes the decision look again."""
    sent = [
        item[SPEC_ENTITY] if isinstance(item, Mapping) else item
        for item in data.get(CONF_ENTITIES) or []
    ]
    return list(dict.fromkeys([*sent, *(data.get(CONF_WATCH) or [])]))


def call_data(
    hass: HomeAssistant, entry_id: str, title: str, data: Mapping[str, Any]
) -> dict[str, Any]:
    """What the Decide action is called with for this decision."""
    call: dict[str, Any] = {
        ATTR_CONFIG_ENTRY_ID: entry_id,
        ATTR_LABEL: label_of(title),
        ATTR_ON_ERROR: ON_ERROR_RETURN,
        ATTR_ENTITIES: list(data.get(CONF_ENTITIES) or []),
        ATTR_QUESTIONS: {ANSWER: question_of(data)},
        ATTR_RULES: list(data.get(CONF_RULES) or []),
    }
    if data.get(CONF_PERIODS):
        call[CONF_PERIODS] = list(data[CONF_PERIODS])
    if context := data.get(CONF_CONTEXT):
        # Background may be a template, as in an automation.
        call[ATTR_CONTEXT] = Template(context, hass).async_render(parse_result=False)
    return call


async def async_preview(
    hass: HomeAssistant, entry_id: str, title: str, data: Mapping[str, Any]
) -> dict[str, Any]:
    """What a decision would send right now. Sends nothing; raises when the settings do not work."""
    return await hass.services.async_call(
        DOMAIN,
        SERVICE_DECIDE,
        {**call_data(hass, entry_id, title, data), ATTR_PREVIEW: True},
        blocking=True,
        return_response=True,
    )


class Decision:
    """Asks one question whenever its facts change, and keeps the answer."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, subentry: ConfigSubentry) -> None:
        self.hass = hass
        self.entry = entry
        self.subentry_id = subentry.subentry_id
        self.title = subentry.title
        self.data = subentry.data
        self.kind: str = subentry.data[CONF_QUESTION_TYPE]
        self.trial: bool = bool(subentry.data.get(CONF_TRIAL, True))
        self.answer: dict[str, Any] | None = None
        self.yes: bool | None = None
        self.choice: str | None = None
        self.asked_at: datetime | None = None
        self.model: str | None = None
        self.error: str | None = None
        self.failed = False
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: list[CALLBACK_TYPE] = []
        self._last_call: datetime | None = None
        self._pending: CALLBACK_TYPE | None = None
        self._started: CALLBACK_TYPE | None = None
        self._running = False
        self._again = False

    # ------------------------------------------------------------ lifecycle

    @callback
    def async_start(self) -> None:
        """Watch the facts; ask once Home Assistant is running."""
        if watched := entity_ids(self.data):
            self._unsubscribe.append(
                async_track_state_change_event(self.hass, watched, self._changed)
            )
        self._unsubscribe.append(async_track_time_interval(self.hass, self._look, LOOK_EVERY))
        if self.hass.state is CoreState.running:
            # The actions answer for a provider only once its setup is done.
            self._unsubscribe.append(self.entry.async_on_state_change(self._set_up))
        else:
            # Entities are not all there yet while Home Assistant starts.
            self._started = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, self._on_started
            )

    @callback
    def _on_started(self, _: Event) -> None:
        # A listener that has fired is gone; removing it again is an error.
        self._started = None
        self._schedule()

    @callback
    def _set_up(self) -> None:
        if self.entry.state is ConfigEntryState.LOADED and self._last_call is None:
            self._schedule()

    @callback
    def async_stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        if self._started:
            self._started()
            self._started = None
        if self._pending:
            self._pending()
            self._pending = None

    @callback
    def async_listen(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    # --------------------------------------------------------------- asking

    @callback
    def _changed(self, event: Event) -> None:
        self._schedule()

    async def _look(self, _: Any = None) -> None:
        self._schedule()

    @callback
    def _schedule(self) -> None:
        """Ask now, or once the minimum gap since the last call has passed."""
        if self._pending:
            return
        gap = float(self.data.get(CONF_MIN_GAP, DEFAULT_MIN_GAP))
        wait = 0.0
        if self._last_call is not None:
            wait = gap - (dt_util.utcnow() - self._last_call).total_seconds()
        if wait <= 0:
            self.entry.async_create_background_task(
                self.hass, self.async_ask(), f"{DOMAIN} ask {self.title}"
            )
            return

        async def later(_: datetime) -> None:
            self._pending = None
            await self.async_ask()

        self._pending = async_call_later(self.hass, wait, later)

    async def async_ask(self, *, force: bool = False) -> None:
        """Ask through the Decide action and take over the answer.

        Unless forced, nothing is sent while the facts say what they said
        when the last answer was given.
        """
        if self._running:
            self._again = True
            return
        self._running = True
        try:
            await self._async_ask(force)
        finally:
            self._running = False
        if self._again:
            self._again = False
            self._schedule()

    async def _async_ask(self, force: bool) -> None:
        self._last_call = dt_util.utcnow()
        try:
            call = call_data(self.hass, self.entry.entry_id, self.title, self.data)
            if not force:
                call[ATTR_ONLY_WHEN_CHANGED] = True
                call[ATTR_ASK_AGAIN_AFTER] = int(
                    self.data.get(CONF_ASK_AGAIN_AFTER, DEFAULT_ASK_AGAIN_AFTER)
                )
            result = await self.hass.services.async_call(
                DOMAIN, SERVICE_DECIDE, call, blocking=True, return_response=True
            )
        except (vol.Invalid, HomeAssistantError) as err:
            # Settings that no longer fit, for example an entity that left the allow-list.
            result = {"ok": False, "error": str(err)}
        self._take(result or {"ok": False, "error": "no answer"})
        for listener in list(self._listeners):
            listener()

    def _take(self, result: Mapping[str, Any]) -> None:
        answer = (result.get("answers") or {}).get(ANSWER)
        if not result.get("ok") or not isinstance(answer, Mapping):
            error = str(result.get("error") or "no answer")
            if error != self.error:
                # Said once per problem; an entity without an answer shows nothing.
                _LOGGER.warning("Decision '%s' got no answer: %s", self.title, error)
            self.failed = True
            self.error = error
            return
        self.failed = False
        self.error = None
        self.answer = dict(answer)
        self.model = result.get("model")
        asked_at = result.get("asked_at")
        self.asked_at = dt_util.parse_datetime(asked_at) if asked_at else dt_util.utcnow()
        if self.kind == TYPE_NOUL:
            self.yes = self._steady(float(answer["probability"]))
        elif self.kind == TYPE_CHOICE:
            self.choice = self._steady_choice(answer)

    def _steady_choice(self, answer: Mapping[str, Any]) -> str | None:
        """The option to show: the held one, unless another clearly leads.

        Two options the model rates almost alike would otherwise swap places
        on every call. A rule's answer always stands.
        """
        chosen = answer.get("choice")
        held = self.choice
        probabilities = answer.get("probabilities") or {}
        if (
            held is None
            or chosen == held
            or answer.get("by_rule")
            or held not in probabilities
            or chosen not in probabilities
        ):
            return chosen
        margin = float(self.data.get(CONF_SWITCH_MARGIN, DEFAULT_SWITCH_MARGIN))
        lead = float(probabilities[chosen]) - float(probabilities[held])
        return chosen if lead >= margin else held

    def _steady(self, probability: float) -> bool:
        """Yes and no with a gap between them, so the state does not flap."""
        on_above = float(self.data.get(CONF_ON_ABOVE, DEFAULT_ON_ABOVE))
        off_below = float(self.data.get(CONF_OFF_BELOW, DEFAULT_OFF_BELOW))
        if probability >= on_above:
            return True
        if probability <= off_below:
            return False
        if self.yes is None:
            return probability >= 0.5
        return self.yes

    # ---------------------------------------------------------------- state

    @property
    def available(self) -> bool:
        if (
            self.failed
            and self.data.get(CONF_ON_FAILURE, ON_FAILURE_KEEP) == ON_FAILURE_UNAVAILABLE
        ):
            return False
        return self.answer is not None

    @property
    def decided_by(self) -> str | None:
        if self.answer is None:
            return None
        rule = self.answer.get("by_rule")
        return f"rule: {rule}" if rule else "model"

    @property
    def attributes(self) -> dict[str, Any]:
        """What every entity of a decision says about its answer."""
        attributes: dict[str, Any] = {
            "trial": self.trial,
            "decided_by": self.decided_by,
            "asked_at": self.asked_at.isoformat() if self.asked_at else None,
            "model": self.model,
        }
        if self.answer is not None:
            attributes["uncertain"] = bool(self.answer.get("uncertain", False))
            if self.kind == TYPE_CHOICE:
                # What the last answer picked; the state may still hold another.
                attributes["latest_choice"] = self.answer.get("choice")
            for key in (
                "probability",
                "probabilities",
                "legend",
                "certainty",
                "level",
                "level_name",
            ):
                if key in self.answer:
                    attributes[key] = self.answer[key]
        if self.error:
            attributes["error"] = self.error
        return attributes

    @property
    def options(self) -> list[str]:
        """The options of a choice."""
        return [str(option) for option in (self.data.get(CONF_CRITERIA) or {})]

    @property
    def value(self) -> Any:
        """The answer as one value: yes/no, the chosen option, or the score."""
        if self.answer is None:
            return None
        if self.kind == TYPE_NOUL:
            return self.yes
        if self.kind == TYPE_CHOICE:
            return self.choice
        if self.kind == TYPE_SCORE:
            score = self.answer.get("score")
            return round(float(score), 2) if score is not None else None
        return None
