"""Simple PID Controller integration."""

from __future__ import annotations

import logging
import math
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    MAJOR_VERSION,
    MINOR_VERSION,
    Platform,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from collections import deque
from dataclasses import dataclass
from simple_pid import PID
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

# Home Assistant 2026.10 replaced voluptuous with probatio, an API-compatible
# successor, and from then on expects probatio schemas. 2026.9 already ships
# probatio but still expects voluptuous ones, so the version decides, not
# whether probatio happens to be importable.
if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 10):
    import probatio as vol
else:
    import voluptuous as vol  # type: ignore[no-redef]

from .coordinator import PIDDataCoordinator

from .const import (
    DOMAIN,
    CONF_NAME,
    CONF_SENSOR_ENTITY_ID,
    CONF_INPUT_RANGE_MIN,
    CONF_INPUT_RANGE_MAX,
    CONF_OUTPUT_RANGE_MIN,
    CONF_OUTPUT_RANGE_MAX,
    DEFAULT_INPUT_RANGE_MIN,
    DEFAULT_INPUT_RANGE_MAX,
    DEFAULT_OUTPUT_RANGE_MIN,
    DEFAULT_OUTPUT_RANGE_MAX,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.SELECT,
]

SERVICE_SET_OUTPUT = "set_output"
ATTR_VALUE = "value"
ATTR_PRESET = "preset"
PRESET_OPTIONS = ["zero_start", "last_known_value", "startup_value"]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SET_OUTPUT_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_VALUE): vol.Coerce(float),
        vol.Optional(ATTR_PRESET): vol.In(PRESET_OPTIONS),
    }
)


# What a switch counts as while its entity is missing or unavailable.
SWITCH_DEFAULTS = {"proportional_on_measurement": False}


def _to_float(state: str) -> float | None:
    """Return a state as a finite number, or None.

    float() also accepts "nan" and "inf". One such value in the integral
    makes every following output nan, until the entry is reloaded.
    """
    try:
        value = float(state)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


@dataclass
class MyData:
    handle: PIDDeviceHandle
    # The coordinator is created by the sensor platform, which is set up after
    # this object exists, so None is a real state rather than a placeholder.
    coordinator: PIDDataCoordinator | None = None


class PIDDeviceHandle:
    """Shared device handle for a PID controller config entry."""

    # Assigned by the sensor platform during async_setup_entry, not here.
    pid: PID

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.name: str = entry.data[CONF_NAME]
        self.input_range_min = entry.options.get(
            CONF_INPUT_RANGE_MIN,
            entry.data.get(CONF_INPUT_RANGE_MIN, DEFAULT_INPUT_RANGE_MIN),
        )
        self.input_range_max = entry.options.get(
            CONF_INPUT_RANGE_MAX,
            entry.data.get(CONF_INPUT_RANGE_MAX, DEFAULT_INPUT_RANGE_MAX),
        )
        self.output_range_min = entry.options.get(
            CONF_OUTPUT_RANGE_MIN,
            entry.data.get(CONF_OUTPUT_RANGE_MIN, DEFAULT_OUTPUT_RANGE_MIN),
        )
        self.output_range_max = entry.options.get(
            CONF_OUTPUT_RANGE_MAX,
            entry.data.get(CONF_OUTPUT_RANGE_MAX, DEFAULT_OUTPUT_RANGE_MAX),
        )
        self.sensor_entity_id: str = entry.options.get(
            CONF_SENSOR_ENTITY_ID, entry.data.get(CONF_SENSOR_ENTITY_ID)
        )
        # (P, I, D) until the first PID run replaces it with (P, I, D, I delta).
        self.last_contributions: tuple[float | None, ...] = (None, None, None)
        self.last_known_output: float | None = None
        self._input_invalid = False

        self.input_history: deque[float] = deque(maxlen=10)
        self.output_history: deque[float | None] = deque(maxlen=10)
        self.pid_parameter_history: deque[dict[str, float | None]] = deque(maxlen=10)
        self.pid_contribution_history: deque[dict[str, float | None]] = deque(maxlen=10)
        self.sample_time_history: deque[float | None] = deque(maxlen=10)
        self.last_update_timestamp: float | None = None
        self.last_measured_sample_time: float | None = None
        # The previous update failed, so time has passed without control.
        self.interrupted: bool = False

    def _get_entity_id(self, platform: str, key: str) -> str | None:
        """Lookup the real entity_id in the registry by unique_id == '<entry_id>_<key>'."""
        registry = er.async_get(self.hass)
        unique = f"{self.entry.entry_id}_{key}"
        entity_id = registry.async_get_entity_id(platform, DOMAIN, unique)
        if not entity_id:
            _LOGGER.debug("No %s entity found for unique_id '%s'", platform, unique)
        return entity_id

    def get_number(self, key: str) -> float | None:
        """Return the current value of the number entity, or None."""
        entity_id = self._get_entity_id("number", key)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        _LOGGER.debug("get_number(%s) → %s = %s", key, entity_id, state and state.state)
        if state and state.state not in ("unknown", "unavailable"):
            value = _to_float(state.state)
            if value is None:
                _LOGGER.error(
                    "Could not parse state '%s' of %s as float", state.state, entity_id
                )
            return value
        return None

    def get_select(self, key: str) -> str | None:
        """Return the current value of the select entity, or None."""
        entity_id = self._get_entity_id("select", key)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        _LOGGER.debug("get_select(%s) → %s = %s", key, entity_id, state and state.state)

        if state and state.state not in ("unknown", "unavailable"):
            return str(state.state)

        return None

    def get_switch(self, key: str) -> bool:
        """Return the state of a switch entity, or its default if missing."""
        default = SWITCH_DEFAULTS.get(key, True)
        entity_id = self._get_entity_id("switch", key)
        if not entity_id:
            return default
        state = self.hass.states.get(entity_id)
        _LOGGER.debug("get_switch(%s) → %s = %s", key, entity_id, state and state.state)
        if state and state.state not in ("unknown", "unavailable"):
            return bool(state.state == "on")
        return default

    def get_input_sensor_value(self) -> float | None:
        """Return the input value from configured sensor."""
        state = self.hass.states.get(self.sensor_entity_id)
        if state and state.state not in ("unknown", "unavailable"):
            value = _to_float(state.state)
            if value is None and not self._input_invalid:
                # Once per outage; this runs every sample.
                _LOGGER.warning(
                    "Sensor %s has the invalid value '%s'. PID calculation skipped",
                    self.sensor_entity_id,
                    state.state,
                )
            self._input_invalid = value is None
            return value
        return None


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the action; it must exist while no controller is loaded."""

    async def async_set_output(call: ServiceCall) -> None:
        entity_id: str | list[str] | None = call.data.get(ATTR_ENTITY_ID)
        if entity_id is None:
            raise HomeAssistantError("entity_id is required")
        if isinstance(entity_id, list):
            if len(entity_id) != 1:
                raise HomeAssistantError("Exactly one entity_id is required")
            entity_id = entity_id[0]
        preset: str | None = call.data.get(ATTR_PRESET)
        value: float | None = call.data.get(ATTR_VALUE)

        ent = er.async_get(hass).async_get(entity_id)
        if ent is None or ent.config_entry_id is None or ent.platform != DOMAIN:
            raise HomeAssistantError(f"{entity_id} is not a PID controller output")
        config_entry = hass.config_entries.async_get_entry(ent.config_entry_id)
        # Not every unloaded entry has the attribute at all.
        data: MyData | None = getattr(config_entry, "runtime_data", None)
        if data is None or data.coordinator is None:
            raise HomeAssistantError("PID controller not loaded")
        dev_handle = data.handle
        coordinator = data.coordinator
        out_min = dev_handle.get_number("output_min")
        out_max = dev_handle.get_number("output_max")
        if out_min is None or out_max is None:
            raise HomeAssistantError("Output Min or Output Max not available")

        target: float
        if value is not None and preset is None:
            # Written this way round so that NaN is rejected as well.
            if not out_min <= value <= out_max:
                raise HomeAssistantError(
                    f"Value {value} out of range {out_min}-{out_max}"
                )
            target = value
        elif preset is not None and value is None:
            if preset == "zero_start":
                target = 0.0
            elif preset == "last_known_value":
                target = dev_handle.last_known_output or 0.0
            else:
                target = dev_handle.get_number("starting_output") or 0.0
            target = max(out_min, min(out_max, target))
        else:
            raise HomeAssistantError("Either preset or value required")

        dev_handle.last_known_output = target
        if dev_handle.pid.auto_mode:
            dev_handle.pid.set_auto_mode(False)
            dev_handle.pid.set_auto_mode(True, target)
            coordinator.async_set_updated_data(target)
            await coordinator.async_request_refresh()
        else:
            coordinator.async_set_updated_data(target)
            # Update the internal PID output when in manual mode so that
            # future calls to the controller return the newly set target.
            # simple_pid exposes no public setter for this, hence the
            # private attribute.
            dev_handle.pid._last_output = target  # type: ignore[attr-defined]

    hass.services.async_register(
        DOMAIN, SERVICE_SET_OUTPUT, async_set_output, schema=SET_OUTPUT_SCHEMA
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Simple PID Controller from a config entry."""

    sensor_entity_id = entry.options.get(
        CONF_SENSOR_ENTITY_ID, entry.data.get(CONF_SENSOR_ENTITY_ID)
    )
    state = hass.states.get(sensor_entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        _LOGGER.warning("Sensor %s not ready; delaying setup", sensor_entity_id)
        raise ConfigEntryNotReady(f"Sensor {sensor_entity_id} not ready")

    handle = PIDDeviceHandle(hass, entry)
    entry.runtime_data = MyData(handle=handle)

    # Reload when the options change
    entry.async_on_unload(entry.add_update_listener(_async_update_options_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        entry.runtime_data = None
    return unload_ok


async def _async_update_options_listener(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Update after options are changed in optionsflow"""
    await hass.config_entries.async_reload(entry.entry_id)
