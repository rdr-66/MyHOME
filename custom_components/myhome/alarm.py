"""State of a burglar alarm system (WHO 5) as seen on the MyHOME bus.

Reference: BTicino "OpenWebNet - Burglar alarm" v1.0.0 (WHO_5.pdf on
developer.legrand.com).

The gateway relays the control panel's messages on the event session, both
spontaneously and in reply to a ``*#5*0##`` status request. The control panel's
own replies carry an empty WHERE (``*5*9**##``), which OWNd's parser rejects and
hands over as a plain string, so the messages are decoded here from their raw
form rather than through ``OWNAlarmEvent``.

WHERE depends on what is reported:

- the system as a whole: empty, ``*``, ``0`` or ``1`` (the control panel);
- a zone: ``#N``, with N in 0-8 (zone 0 holds the inputs and the three internal
  sirens), ``#12`` for zone C (power feeder, external sirens, mechanical key,
  communicator) and ``#15`` for zone F;
- a sensor: ``ZN`` (zone Z, sensor N). Spontaneous intrusion, tampering and
  anti-panic alarms name the sensor as ``#ZN``, while the replies to a status
  request name the zone as ``#N``;
- technical and silent alarms: ``#x``, the auxiliary channel that raised them
  (1-9, 12 for C, 15 for F), not a zone;
- a failed interconnection (WHAT 14): ``ZN`` (sensor N of zone Z) or ``D``.

The system cannot be armed or disarmed over OpenWebNet; this only reads it.
"""
from __future__ import annotations

from datetime import datetime
import re

from homeassistant.util import dt as dt_util

from OWNd.message import OWNCommand

ALARM_WHO = "5"

_ALARM_MESSAGE = re.compile(r"^\*5\*(?P<what>\d+)\*(?P<where>\*|#?\d+)?##$")

# WHAT values reported for the system as a whole.
SYSTEM_MAINTENANCE = 0
SYSTEM_ACTIVE = 1
SYSTEM_INACTIVE = 2
DELAY_END = 3
BATTERY_FAULT = 4
BATTERY_OK = 5
NETWORK_ERROR = 6
NETWORK_OK = 7
ENGAGED = 8
DISENGAGED = 9
BATTERY_UNLOADED = 10
START_PROGRAMMING = 26
STOP_PROGRAMMING = 27

# WHAT values reported for a zone or one of its sensors.
ZONE_ENGAGED = 11
ZONE_DISENGAGED = 18
ZONE_ALARMS = {
    15: "intrusione",
    16: "manomissione",
    17: "antipanico",
}

# WHAT values reported for an auxiliary channel.
AUX_TECHNICAL_ALARM = 12
AUX_TECHNICAL_RESET = 13
AUX_SILENT_ALARM = 31

INTERCONNECTION_FAILED = 14

# Special zones, numbered as the protocol addresses them.
ZONE_C = 12
ZONE_F = 15
ZONE_LABELS = {ZONE_C: "C", ZONE_F: "F"}
# Zones a status request reports as engaged or not; the others only ever
# report alarms.
ARMABLE_ZONES = range(1, 9)

SYSTEM_STATES = {
    SYSTEM_MAINTENANCE: "manutenzione",
    SYSTEM_ACTIVE: "attiva",
    SYSTEM_INACTIVE: "non attiva",
}
BATTERY_STATES = {
    BATTERY_OK: "ok",
    BATTERY_FAULT: "guasto",
    BATTERY_UNLOADED: "scarica",
}


def status_request() -> OWNCommand:
    """Ask the control panel for the state of the system and of every zone."""
    return OWNCommand.parse("*#5*0##")


def zone_label(zone: int) -> str:
    """How a zone is called on the control panel: 0-8, C or F."""
    return ZONE_LABELS.get(zone, str(zone))


def parse_alarm_message(message) -> tuple[int, str] | None:
    """Return ``(what, where)`` for a WHO 5 message, ``None`` for anything else.

    ``where`` is the raw address, empty when the message carries none.
    """
    match = _ALARM_MESSAGE.match(str(message))
    if match is None:
        return None
    return int(match.group("what")), match.group("where") or ""


def _zone_and_sensor(where: str) -> tuple[int, int | None] | None:
    """Decode a zone (``#N``, ``#12``, ``#15``) or a sensor (``ZN``, ``#ZN``)."""
    digits = where.lstrip("#")
    if not digits.isdigit():
        return None
    if where.startswith("#"):
        if len(digits) == 1 or int(digits) in ZONE_LABELS:
            return int(digits), None
        if digits[:2] in ("12", "15") and len(digits) == 3:
            return int(digits[:2]), int(digits[2])
    if len(digits) >= 2:
        return int(digits[0]), int(digits[1:])
    return None


def _aux_channel(where: str) -> str:
    digits = where.lstrip("#")
    return zone_label(int(digits)) if digits.isdigit() else where


class MyHOMEAlarmState:
    """Last known state of the alarm system, fed by the gateway's listener."""

    def __init__(self) -> None:
        self.armed: bool | None = None
        self.system_state: str | None = None
        self.network: bool | None = None
        self.battery: str | None = None
        self.programming = False
        self.zone_engaged: dict[int, bool] = {}
        # Zone -> kind of alarm, and the sensor that raised it when known.
        self.zone_alarm: dict[int, str] = {}
        self.zone_alarm_sensor: dict[int, int | None] = {}
        # Auxiliary channel (1-9, C, F) -> kind of alarm.
        self.technical_alarms: set[str] = set()
        self.silent_alarms: set[str] = set()
        self.last_interconnection_failure: str | None = None
        self.last_interconnection_failure_at: datetime | None = None

    @property
    def is_triggered(self) -> bool:
        """An intrusion, tampering, anti-panic or silent alarm is under way."""
        return bool(self.zone_alarm or self.silent_alarms)

    def update(self, what: int, where: str) -> str:
        """Apply a message and return a description of it for the log."""
        if what == AUX_TECHNICAL_ALARM:
            self.technical_alarms.add(_aux_channel(where))
            return f"technical alarm on auxiliary {_aux_channel(where)}"
        if what == AUX_TECHNICAL_RESET:
            self.technical_alarms.discard(_aux_channel(where))
            return f"technical alarm reset on auxiliary {_aux_channel(where)}"
        if what == AUX_SILENT_ALARM:
            self.silent_alarms.add(_aux_channel(where))
            return f"silent alarm from auxiliary {_aux_channel(where)}"
        if what == INTERCONNECTION_FAILED:
            decoded = _zone_and_sensor(where)
            self.last_interconnection_failure = (
                f"zona {zone_label(decoded[0])} dispositivo {decoded[1]}"
                if decoded is not None and decoded[1] is not None
                else f"dispositivo {where.lstrip('#')}"
            )
            self.last_interconnection_failure_at = dt_util.now()
            return f"failed interconnection: {self.last_interconnection_failure}"

        if what in (ZONE_ENGAGED, ZONE_DISENGAGED, *ZONE_ALARMS):
            decoded = _zone_and_sensor(where)
            if decoded is None:
                return f"unexpected address `{where}` for state {what}"
            zone, sensor = decoded
            if what in ZONE_ALARMS:
                self.zone_alarm[zone] = ZONE_ALARMS[what]
                self.zone_alarm_sensor[zone] = sensor
                origin = f" sensor {sensor}" if sensor is not None else ""
                return f"zone {zone_label(zone)}{origin} alarm: {ZONE_ALARMS[what]}"
            self.zone_engaged[zone] = what == ZONE_ENGAGED
            return f"zone {zone_label(zone)} {'engaged' if self.zone_engaged[zone] else 'disengaged'}"

        if what in SYSTEM_STATES:
            self.system_state = SYSTEM_STATES[what]
            return f"system {self.system_state}"
        if what in (ENGAGED, DISENGAGED):
            was_armed = self.armed
            self.armed = what == ENGAGED
            # Alarms belong to the arming period that raised them. The panel
            # repeats its state in every status reply, so only an actual
            # change clears them.
            if self.armed != was_armed and was_armed is not None:
                self._reset_alarms()
            return "system armed" if self.armed else "system disarmed"
        if what == DELAY_END:
            return "delay end"
        if what in BATTERY_STATES:
            self.battery = BATTERY_STATES[what]
            return f"battery {self.battery}"
        if what in (NETWORK_OK, NETWORK_ERROR):
            self.network = what == NETWORK_OK
            return "mains power present" if self.network else "mains power missing"
        if what in (START_PROGRAMMING, STOP_PROGRAMMING):
            self.programming = what == START_PROGRAMMING
            return "programming started" if self.programming else "programming stopped"
        return f"unhandled state {what} at `{where}`"

    def _reset_alarms(self) -> None:
        self.zone_alarm.clear()
        self.zone_alarm_sensor.clear()
        self.silent_alarms.clear()


# Keys of the entities an alarm device carries, in its ``entities`` dict. The
# panel itself is keyed by its platform like every single-entity device; the
# unique_id of the others is ``<mac>-5-0-<key>``.
SYSTEM_SENSOR_KEYS = ("inserito", "centrale", "rete", "batteria", "allarme-tecnico")


def zone_sensor_keys(zone: int) -> tuple[str, ...]:
    """Keys of a zone's sensors: 'engaged' (zones 1-8 only) and 'alarm'."""
    label = zone_label(zone).lower()
    if zone in ARMABLE_ZONES:
        return f"zona-{label}-inserita", f"zona-{label}-allarme"
    return (f"zona-{label}-allarme",)
