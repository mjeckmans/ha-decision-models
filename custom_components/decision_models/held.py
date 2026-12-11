"""Held alerts that outlive a restart of Home Assistant.

The alert triage blueprint holds a message inside its automation run, and a
restart ends that run. So the integration also writes each held message down:
it listens to the blueprint's decision_models_triage events, notes a message
when it is held and forgets it when it is delivered or ends otherwise. Only
what is still written down when Home Assistant starts again is looked after
here: at its time it goes back to its automation with the event
decision_models_held_due, and one whose time passed while Home Assistant was
down goes back ten seconds after Home Assistant has started. Messages held since the
start are delivered by their own run, so nothing goes out twice.

The blueprint also writes down when it means to ask about a dropped alert
again (`again`); that goes back the same way, marked as such.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

EVENT_TRIAGE = "decision_models_triage"
EVENT_HELD_DUE = "decision_models_held_due"
DATA_HELD = f"{DOMAIN}_held"
STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.held"
START_GRACE = timedelta(seconds=10)


def next_time(at: str, now: datetime) -> datetime:
    """The next moment the clock shows this time (HH:MM or HH:MM:SS), in UTC."""
    clock = time.fromisoformat(at)
    local = dt_util.as_local(now)
    due = local.replace(hour=clock.hour, minute=clock.minute, second=clock.second, microsecond=0)
    if due <= local:
        due += timedelta(days=1)
    return dt_util.as_utc(due)


class HeldAlerts:
    """Held messages, one per automation, kept in Home Assistant's storage."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, STORE_KEY)
        self.held: dict[str, dict[str, Any]] = {}
        self._timers: dict[str, Callable[[], None]] = {}

    async def async_start(self) -> None:
        self.held = await self._store.async_load() or {}
        from_before = dict(self.held)
        self.hass.bus.async_listen(EVENT_TRIAGE, self._triage)

        @callback
        def look_after(_: Event | None = None) -> None:
            for automation, item in from_before.items():
                if self.held.get(automation) is item:
                    self._schedule(automation, item)

        if self.hass.state is CoreState.running:
            look_after()
        else:
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, look_after)

    @callback
    def _triage(self, event: Event) -> None:
        automation = event.data.get("automation")
        what = event.data.get("what")
        if not automation:
            return
        if what == "hold" and event.data.get("until"):
            try:
                due = next_time(str(event.data["until"]), dt_util.utcnow())
            except ValueError:
                return
            self._cancel(automation)
            self.held[automation] = {
                "message": str(event.data.get("message") or ""),
                "label": event.data.get("label"),
                "due": due.isoformat(),
                "held_at": dt_util.utcnow().isoformat(),
                "again": bool(event.data.get("again")),
            }
            self._save()
        elif what in ("delivered", "ended") and automation in self.held:
            self._cancel(automation)
            del self.held[automation]
            self._save()

    @callback
    def _schedule(self, automation: str, item: dict[str, Any]) -> None:
        due = dt_util.parse_datetime(item.get("due", ""))

        @callback
        def back(_: datetime | None = None) -> None:
            self._timers.pop(automation, None)
            if self.held.get(automation) is not item:
                return
            del self.held[automation]
            self._save()
            self.hass.bus.async_fire(
                EVENT_HELD_DUE,
                {
                    "automation": automation,
                    "message": item.get("message", ""),
                    "label": item.get("label"),
                    "held_at": item.get("held_at"),
                    "again": bool(item.get("again")),
                },
            )

        # Automations start listening when Home Assistant has started, in no
        # fixed order with this; a message whose time has passed goes back a
        # little later, so its automation is surely listening by then.
        soonest = dt_util.utcnow() + START_GRACE
        if due is None or due < soonest:
            due = soonest
        self._timers[automation] = async_track_point_in_utc_time(self.hass, back, due)

    @callback
    def _cancel(self, automation: str) -> None:
        if cancel := self._timers.pop(automation, None):
            cancel()

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.held, 1)


async def async_start_held_alerts(hass: HomeAssistant) -> None:
    if DATA_HELD not in hass.data:
        hass.data[DATA_HELD] = held = HeldAlerts(hass)
        await held.async_start()
