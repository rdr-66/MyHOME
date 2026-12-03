"""Support for MyHome burglar alarm systems (WHO 5)."""
from homeassistant.components.alarm_control_panel import (
    DOMAIN as PLATFORM,
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.const import CONF_NAME, CONF_MAC, CONF_ENTITIES

from .const import (
    CONF_PLATFORMS,
    CONF_ENTITY,
    CONF_WHO,
    CONF_WHERE,
    CONF_MANUFACTURER,
    CONF_DEVICE_MODEL,
    CONF_ZONES,
    CONF_ARM_AWAY_SCRIPT,
    CONF_ARM_HOME_SCRIPT,
    CONF_DISARM_SCRIPT,
    DOMAIN,
    LOGGER,
)
from .alarm import ARMABLE_ZONES, MyHOMEAlarmState, status_request, zone_label
from .myhome_device import MyHOMEEntity
from .gateway import MyHOMEGatewayHandler


async def async_setup_entry(hass, config_entry, async_add_entities):
    if PLATFORM not in hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_PLATFORMS]:
        return True

    _alarms = []
    _configured_alarms = hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_PLATFORMS][PLATFORM]

    for _alarm in _configured_alarms.keys():
        _alarms.append(
            MyHOMEAlarmControlPanel(
                hass=hass,
                device_id=_alarm,
                who=_configured_alarms[_alarm][CONF_WHO],
                where=_configured_alarms[_alarm][CONF_WHERE],
                name=_configured_alarms[_alarm][CONF_NAME],
                zones=_configured_alarms[_alarm][CONF_ZONES],
                arm_away_script=_configured_alarms[_alarm].get(CONF_ARM_AWAY_SCRIPT),
                arm_home_script=_configured_alarms[_alarm].get(CONF_ARM_HOME_SCRIPT),
                disarm_script=_configured_alarms[_alarm].get(CONF_DISARM_SCRIPT),
                manufacturer=_configured_alarms[_alarm][CONF_MANUFACTURER],
                model=_configured_alarms[_alarm][CONF_DEVICE_MODEL],
                gateway=hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_ENTITY],
            )
        )

    async_add_entities(_alarms)


async def async_unload_entry(hass, config_entry):
    if PLATFORM not in hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_PLATFORMS]:
        return True

    _configured_alarms = hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_PLATFORMS][PLATFORM]

    for _alarm in _configured_alarms.keys():
        del hass.data[DOMAIN][config_entry.data[CONF_MAC]][CONF_PLATFORMS][PLATFORM][_alarm]


class MyHOMEAlarmControlPanel(MyHOMEEntity, AlarmControlPanelEntity):
    """The alarm system's control panel.

    OpenWebNet only reports the alarm system, it cannot arm or disarm it. Those
    commands run the scripts configured for them, which drive the control panel
    the way the installation allows (an auxiliary channel, for instance).

    The bus says whether the system is armed and which zones are engaged, not
    which arming mode was chosen: with every configured zone engaged the panel
    shows 'armed away', with some of them excluded 'armed home'.
    """

    _attr_code_arm_required = False

    def __init__(
        self,
        hass,
        name: str,
        device_id: str,
        who: str,
        where: str,
        zones: dict,
        arm_away_script: str | None,
        arm_home_script: str | None,
        disarm_script: str | None,
        manufacturer: str,
        model: str,
        gateway: MyHOMEGatewayHandler,
    ):
        super().__init__(
            hass=hass,
            name=name,
            platform=PLATFORM,
            device_id=device_id,
            who=who,
            where=where,
            manufacturer=manufacturer,
            model=model,
            gateway=gateway,
        )
        self._zones = zones
        self._arm_away_script = arm_away_script
        self._arm_home_script = arm_home_script
        self._disarm_script = disarm_script

        self._attr_supported_features = AlarmControlPanelEntityFeature(0)
        if arm_away_script:
            self._attr_supported_features |= AlarmControlPanelEntityFeature.ARM_AWAY
        if arm_home_script:
            self._attr_supported_features |= AlarmControlPanelEntityFeature.ARM_HOME

    @property
    def _alarm(self) -> MyHOMEAlarmState:
        return self._gateway_handler.alarm

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        alarm = self._alarm
        if alarm.armed is None:
            return None
        if not alarm.armed:
            return AlarmControlPanelState.DISARMED
        if alarm.is_triggered:
            return AlarmControlPanelState.TRIGGERED
        if all(alarm.zone_engaged.get(zone, True) for zone in self._zones if zone in ARMABLE_ZONES):
            return AlarmControlPanelState.ARMED_AWAY
        return AlarmControlPanelState.ARMED_HOME

    @property
    def extra_state_attributes(self) -> dict:
        alarm = self._alarm
        return {
            "zone_escluse": [
                name for zone, name in self._zones.items() if alarm.zone_engaged.get(zone) is False
            ],
            "zone_in_allarme": {
                self._zones.get(zone, f"Zona {zone_label(zone)}"): kind
                for zone, kind in alarm.zone_alarm.items()
            },
            "allarmi_silenziosi": sorted(alarm.silent_alarms),
            "allarmi_tecnici": sorted(alarm.technical_alarms),
            "centrale": alarm.system_state,
            "batteria": alarm.battery,
            "alimentazione_di_rete": alarm.network,
        }

    async def async_added_to_hass(self):
        """Register with the device; the gateway asks for the state once connected."""
        self._hass.data[DOMAIN][self._gateway_handler.mac][CONF_PLATFORMS][self._platform][self._device_id][CONF_ENTITIES][self._platform] = self

    async def async_update(self):
        """Update the entity.

        Only used by the generic entity update service.
        """
        await self._gateway_handler.send_status_request(status_request())

    def handle_alarm_update(self):
        """Publish the gateway's latest view of the alarm system."""
        self.async_write_ha_state()

    async def _run_script(self, script: str | None, command: str) -> None:
        if not script:
            LOGGER.warning(
                "%s No script configured to %s the alarm system.",
                self._gateway_handler.log_id,
                command,
            )
            return
        LOGGER.info(
            "%s Running %s to %s the alarm system.",
            self._gateway_handler.log_id,
            script,
            command,
        )
        # Not blocking: the scripts may wait before sending the command, and
        # the panel follows the control panel's own messages anyway.
        await self._hass.services.async_call("script", "turn_on", {"entity_id": script})

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._run_script(self._disarm_script, "disarm")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._run_script(self._arm_away_script, "arm away")

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._run_script(self._arm_home_script, "arm home")
