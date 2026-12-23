"""Behaviour of the control loop on bad input, outages and limits."""

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)
from homeassistant.core import State

from custom_components.simple_pid_controller.const import DOMAIN

INPUT = "sensor.test_input"
OUTPUT = "sensor.pid2_pid_output"

pytestmark = pytest.mark.usefixtures("setup_integration")


async def _set_number(hass, key, value):
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": f"number.pid2_{key}", "value": value},
        blocking=True,
    )


async def _switch(hass, key, on):
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": f"switch.pid2_{key}"},
        blocking=True,
    )


async def _refresh(hass, entry):
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    return coordinator


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
async def test_non_finite_input_does_not_poison_the_integral(hass, config_entry, bad):
    await _refresh(hass, config_entry)
    hass.states.async_set(INPUT, bad)
    coordinator = await _refresh(hass, config_entry)
    assert not coordinator.last_update_success

    hass.states.async_set(INPUT, "25.0")
    coordinator = await _refresh(hass, config_entry)
    assert coordinator.last_update_success
    assert 0 <= coordinator.data <= 100


async def test_outage_does_not_wind_up_the_integral(hass, config_entry):
    """After an outage the integral grows by one interval, not by the outage."""
    pid = config_entry.runtime_data.handle.pid
    clock = [1000.0]
    pid.time_fn = lambda: clock[0]
    await _set_number(hass, "setpoint", 50.0)
    await _set_number(hass, "kd", 1.0)
    await _refresh(hass, config_entry)
    clock[0] += 10
    await _refresh(hass, config_entry)
    before = pid.components[1]
    assert before == pytest.approx(0.1 * 25 * 10)

    hass.states.async_set(INPUT, "unavailable")
    await _refresh(hass, config_entry)
    clock[0] += 7200
    hass.states.async_set(INPUT, "20.0")
    await _refresh(hass, config_entry)
    assert pid.components[1] - before == pytest.approx(0.1 * 30 * 10)
    assert pid.components[2] == 0, "no derivative kick"


async def test_missing_limit_stops_instead_of_running_unlimited(hass, config_entry):
    hass.states.async_set("number.pid2_output_max", "unavailable")
    coordinator = await _refresh(hass, config_entry)
    assert not coordinator.last_update_success


async def test_output_stays_within_limits_without_windup_protection(hass, config_entry):
    await _switch(hass, "windup_protection", False)
    await _set_number(hass, "setpoint", 50.0)
    await _set_number(hass, "kp", 100.0)
    coordinator = await _refresh(hass, config_entry)
    assert coordinator.data == 100.0
    assert config_entry.runtime_data.handle.last_known_output == 100.0


async def test_missing_switches_use_their_own_default(hass, config_entry):
    handle = config_entry.runtime_data.handle
    for key in ("proportional_on_measurement", "windup_protection", "auto_mode"):
        hass.states.async_set(f"switch.pid2_{key}", "unavailable")
    assert handle.get_switch("proportional_on_measurement") is False
    assert handle.get_switch("windup_protection") is True
    assert handle.get_switch("auto_mode") is True


async def _set_output(hass, entity_id=OUTPUT, **data):
    await hass.services.async_call(
        DOMAIN, "set_output", {"entity_id": entity_id, **data}, blocking=True
    )


async def test_set_output_preset_respects_the_limits(hass, config_entry):
    """Zero start must not send 0 A to a charger with a minimum of 6 A."""
    await _switch(hass, "auto_mode", False)
    await _set_number(hass, "output_min", 6.0)
    await _refresh(hass, config_entry)
    await _set_output(hass, preset="zero_start")
    assert config_entry.runtime_data.coordinator.data == 6.0


@pytest.mark.parametrize(
    "data", [{"value": "nan"}, {"value": 101}, {}, {"value": 1, "preset": "zero_start"}]
)
async def test_set_output_rejects_bad_values(hass, config_entry, data):
    before = config_entry.runtime_data.handle.last_known_output
    with pytest.raises(HomeAssistantError):
        await _set_output(hass, **data)
    assert config_entry.runtime_data.handle.last_known_output == before


async def test_set_output_rejects_entities_of_other_integrations(hass):
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    entity = er.async_get(hass).async_get_or_create(
        "sensor", "other", "x", config_entry=other
    )
    with pytest.raises(HomeAssistantError, match="not a PID controller"):
        await _set_output(hass, entity.entity_id, value=1)


async def test_set_output_rejects_a_controller_that_is_not_loaded(hass, config_entry):
    second = MockConfigEntry(
        domain=DOMAIN,
        data={"name": "Second", "sensor_entity_id": "sensor.not_there"},
    )
    second.add_to_hass(hass)
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "second_pid_output", config_entry=second
    )
    with pytest.raises(HomeAssistantError, match="not loaded"):
        await _set_output(hass, entity.entity_id, value=1)


async def test_last_output_survives_a_shutdown_while_unavailable(hass, config_entry):
    await hass.config_entries.async_unload(config_entry.entry_id)
    mock_restore_cache_with_extra_data(
        hass, [(State(OUTPUT, "unavailable"), {"last_known_output": 42.5})]
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.runtime_data.handle.last_known_output == 42.5


async def test_options_start_with_the_ranges_entered_at_setup(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "name": "Heating",
            "sensor_entity_id": INPUT,
            "input_range_min": 5.0,
            "input_range_max": 30.0,
            "output_range_min": -10.0,
            "output_range_max": 10.0,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    defaults = {
        str(key): key.default() for key in result["data_schema"].schema if key.default
    }
    assert defaults["input_range_max"] == 30.0
    assert defaults["output_range_min"] == -10.0
