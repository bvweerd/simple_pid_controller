import pytest
from datetime import timedelta
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import is_callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from custom_components.simple_pid_controller.sensor import (
    PIDContributionSensor,
    PIDOutputSensor,
)
from custom_components.simple_pid_controller.coordinator import PIDDataCoordinator
from custom_components.simple_pid_controller.sensor import async_setup_entry
from custom_components.simple_pid_controller import async_unload_entry
from custom_components.simple_pid_controller import sensor as sensor_module


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_pid_output_and_contributions_update(hass, config_entry):
    """Test that PID output and contribution sensors update on Home Assistant start."""
    sample_time = 5

    handle = config_entry.runtime_data.handle

    handle.get_input_sensor_value = lambda: 10.0
    handle.get_select = lambda key: {
        "start_mode": "Startup value",
    }[key]
    handle.get_number = lambda key: {
        "kp": 1.0,
        "ki": 0.1,
        "kd": 0.01,
        "setpoint": 20.0,
        "starting_output": 50.0,
        "sample_time": sample_time,
        "output_min": 0.0,
        "output_max": 100.0,
    }[key]
    handle.get_switch = lambda key: True

    # 1) trigger initial update
    hass.bus.async_fire("homeassistant_started")
    await hass.async_block_till_done()

    # 2) fake time advancement to trigger scheduled update
    future = utcnow() + timedelta(seconds=sample_time)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    # Check PID output sensor
    out_entity = f"sensor.{config_entry.entry_id}_pid_output"
    state = hass.states.get(out_entity)
    assert state is not None
    assert float(state.state) != 0


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_pid_contribution_native_value_rounding_and_none(hass, config_entry):
    """Test that PIDContributionSensor.native_value rounds correctly and returns None for unknown key."""
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": f"number.{config_entry.entry_id.lower()}_setpoint", "value": 50},
        blocking=True,
    )
    await hass.async_block_till_done()
    handle = config_entry.runtime_data.handle
    # Provide known contributions
    handle.last_contributions = (0.1234, 1.9876, 2.5555, 3.3789)
    coordinator = PIDDataCoordinator(hass, "test", lambda: 0, interval=1)

    # Map contribution keys to expected values
    mapping = [
        ("pid_p_contrib", round(0.1234, 3)),
        ("pid_i_contrib", round(1.9876, 3)),
        ("pid_d_contrib", round(2.5555, 3)),
        ("error", -25),
        ("pid_i_delta", round(3.3789, 3)),
        ("unknown_key", None),  # Should return None
    ]

    for key, expected in mapping:
        sensor = PIDContributionSensor(
            hass,
            config_entry,
            key,
            f"sensor.{config_entry.entry_id}_{key}",
            coordinator,
        )
        sensor.entity_id = f"sensor.{config_entry.entry_id.lower()}_{key}"
        await sensor.async_added_to_hass()
        await sensor.async_update_ha_state(force_refresh=True)

        assert sensor._handle is handle
        assert sensor.native_value == expected

    # Unknown key should return None
    sensor_none = PIDContributionSensor(
        hass,
        config_entry,
        "x",
        "sensor.{config_entry.entry_id}_pid_x_contrib",
        coordinator,
    )
    sensor_none.entity_id = "sensor.pid_x_contrib"
    await sensor_none.async_added_to_hass()
    await sensor_none.async_update_ha_state(force_refresh=True)

    assert sensor_none._handle is handle
    assert sensor_none.native_value is None

    await coordinator.async_shutdown()


def _count_refreshes(config_entry, monkeypatch) -> list[bool]:
    """Replace the coordinator refresh with a coroutine that records each call."""
    called: list[bool] = []

    # A coroutine function, so the test proves the scheduled refresh is awaited.
    async def _fake_refresh():
        called.append(True)

    monkeypatch.setattr(
        config_entry.runtime_data.coordinator, "async_request_refresh", _fake_refresh
    )
    return called


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("domain", "service", "key", "data"),
    [
        ("number", "set_value", "kp", {"value": 2.0}),
        ("switch", "turn_off", "auto_mode", {}),
        ("select", "select_option", "start_mode", {"option": "Last known value"}),
    ],
)
async def test_input_change_requests_refresh(
    hass, config_entry, monkeypatch, domain, service, key, data
):
    """Changing one of the controller's own inputs requests a refresh."""
    called = _count_refreshes(config_entry, monkeypatch)
    entity_id = config_entry.runtime_data.handle._get_entity_id(domain, key)
    assert entity_id is not None

    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()

    assert called


@pytest.mark.usefixtures("setup_integration")
async def test_unrelated_state_change_does_not_refresh(hass, config_entry, monkeypatch):
    """State changes of other entities, and of this entry's outputs, are ignored."""
    output = config_entry.runtime_data.handle._get_entity_id("sensor", "pid_output")
    assert output is not None

    # Give both entities a real value first. A change from no state or from
    # unknown is already filtered out before the unique_id check, so without
    # this the test passes even if every entity counted as an input.
    hass.states.async_set("sensor.unrelated", "1")
    hass.states.async_set(output, "2.0")
    await hass.async_block_till_done()
    called = _count_refreshes(config_entry, monkeypatch)

    hass.states.async_set("sensor.unrelated", "2")
    hass.states.async_set(output, "3.0")
    await hass.async_block_till_done()

    assert not called


@pytest.mark.usefixtures("setup_integration")
async def test_renamed_input_still_requests_refresh(hass, config_entry, monkeypatch):
    """Inputs are matched by unique_id, so a renamed entity_id keeps working."""
    called = _count_refreshes(config_entry, monkeypatch)
    registry = er.async_get(hass)
    old = config_entry.runtime_data.handle._get_entity_id("number", "kp")
    registry.async_update_entity(old, new_entity_id="number.renamed_kp")
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.renamed_kp", "value": 3.0},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert called


async def test_setup_and_unload_do_not_request_refresh(hass, config_entry, monkeypatch):
    """Inputs being added, restored or unloaded do not request a refresh."""
    called = []

    async def _fake_refresh(self):
        called.append(True)

    monkeypatch.setattr(PIDDataCoordinator, "async_request_refresh", _fake_refresh)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert not called


async def test_input_listener_runs_in_event_loop(hass, config_entry, monkeypatch):
    """The state_changed listener and its filter are callbacks, not executor jobs."""
    captured = []
    original = type(hass.bus).async_listen

    def _spy(self, event_type, listener, event_filter=None, **kwargs):
        if event_type == EVENT_STATE_CHANGED and listener.__module__ == (
            sensor_module.__name__
        ):
            captured.append((listener, event_filter))
        return original(self, event_type, listener, event_filter, **kwargs)

    monkeypatch.setattr(type(hass.bus), "async_listen", _spy)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert len(captured) == 1
    listener, event_filter = captured[0]
    assert is_callback(listener)
    assert event_filter is not None and is_callback(event_filter)

    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_update_pid_raises_on_missing_input(hass, config_entry):
    """Line 47: update_pid should raise ValueError when input sensor unavailable."""
    handle = config_entry.runtime_data.handle
    # Force no input value
    handle.get_input_sensor_value = lambda: None
    # Provide defaults for numbers and switches
    handle.get_number = lambda key: 0.0
    handle.get_switch = lambda key: True
    # Setup entry to get coordinator with update_method
    entities: list = []
    await async_setup_entry(hass, config_entry, lambda e: entities.extend(e))
    coordinator = entities[0].coordinator
    with pytest.raises(ValueError) as excinfo:
        await coordinator.update_method()
    assert "Input sensor not available" in str(excinfo.value)

    await async_unload_entry(hass, config_entry)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_update_pid_output_limits_none_when_windup_protection_disabled(
    monkeypatch, hass, config_entry, dummy_pid_class
):
    """Test output_limits (None, None)"""

    # Patch the PID in sensor-module
    monkeypatch.setattr(sensor_module, "PID", dummy_pid_class)

    # init handle
    handle = config_entry.runtime_data.handle
    handle.last_contributions = (0.0, 0.0, 0.0, 0.0)
    handle.last_known_output = 0.0
    handle.get_input_sensor_value = lambda: 10.0
    handle.get_number = lambda key: {
        "kp": 1.0,
        "ki": 0.1,
        "kd": 0.01,
        "setpoint": 5.0,
        "starting_output": 0.0,
        "sample_time": 5.0,
        "output_min": 0.0,
        "output_max": 100.0,
    }.get(key, 0.0)
    handle.get_switch = lambda key: False if key == "windup_protection" else True
    handle.get_select = lambda key: "Zero start" if key == "start_mode" else None

    coordinator = config_entry.runtime_data.coordinator
    await coordinator.update_method()

    # Extract thee DummyPID from closure of update_method
    closure_vars = {
        var: cell.cell_contents
        for var, cell in zip(
            coordinator.update_method.__code__.co_freevars,
            coordinator.update_method.__closure__,
        )
    }
    pid = closure_vars["handle"].pid

    # check output_limits
    assert pid.output_limits == (None, None)

    await coordinator.async_shutdown()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "restored_state, expected_last_known",
    [
        ("12.34", 12.34),
        ("not_a_number", 0.0),
        (None, None),
    ],
)
async def test_async_added_to_hass_restores_last_known_output(
    hass, config_entry, monkeypatch, restored_state, expected_last_known
):
    """Test that async_added_to_hass sets handle.last_known_output from a saved state or falls back to 0.0."""
    handle = config_entry.runtime_data.handle

    # Disable the coordinator's periodic scheduling to avoid lingering timers in the test
    monkeypatch.setattr(PIDDataCoordinator, "_schedule_refresh", lambda self, *_: None)

    # Create a coordinator (its update interval does not matter for this test)
    coordinator = PIDDataCoordinator(
        hass, config_entry.entry_id, lambda: None, interval=1
    )
    sensor = PIDOutputSensor(hass, config_entry, coordinator)
    sensor.handle = handle

    # Simulate restoring the last known state
    async def fake_get_last_state():
        if restored_state is None:
            return None
        return type("State", (), {"state": restored_state})

    monkeypatch.setattr(sensor, "async_get_last_state", fake_get_last_state)

    # Act: call the restore hook
    await sensor.async_added_to_hass()

    # Assert: handle.last_known_output is set correctly
    assert handle.last_known_output == expected_last_known


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_update_pid_invalid_start_mode_defaults(
    monkeypatch, hass, config_entry, dummy_pid_class
):
    """Line 86: invalid start_mode calls set_auto_mode(True) without changing output."""

    # Patch the PID class in the sensor module
    monkeypatch.setattr(sensor_module, "PID", dummy_pid_class)

    # Prepare the handle
    handle = config_entry.runtime_data.handle
    handle.last_contributions = (0.0, 0.0, 0.0, 0.0)
    handle.last_known_output = 99.9  # some non‐zero initial
    handle.get_input_sensor_value = lambda: 10.0
    handle.get_number = lambda key: {
        "kp": 1.0,
        "ki": 0.1,
        "kd": 0.01,
        "setpoint": 5.0,
        "starting_output": 0.0,
        "sample_time": 5.0,
        "output_min": 0.0,
        "output_max": 100.0,
    }[key]
    handle.get_switch = lambda key: True
    handle.get_select = lambda key: "Invalid Mode" if key == "start_mode" else None

    # Run setup and trigger one PID update
    entities = []
    await sensor_module.async_setup_entry(
        hass, config_entry, lambda e: entities.extend(e)
    )
    coordinator = entities[0].coordinator
    await coordinator.update_method()

    # Extract the PID instance from the closure
    closure_vars = {
        var: cell.cell_contents
        for var, cell in zip(
            coordinator.update_method.__code__.co_freevars,
            coordinator.update_method.__closure__,
        )
    }
    pid = closure_vars["handle"].pid

    # Assert that auto_mode turned True and output stayed at the DummyPID default
    assert pid.auto_mode is True
    assert pid._output == 42.0

    await async_unload_entry(hass, config_entry)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_update_pid_uses_last_known_value(
    monkeypatch, hass, config_entry, dummy_pid_class
):
    """Line 78: start_mode 'Last known value' uses handle.last_known_output."""

    monkeypatch.setattr(sensor_module, "PID", dummy_pid_class)

    handle = config_entry.runtime_data.handle
    handle.last_known_output = 73.5
    handle.last_contributions = (0.0, 0.0, 0.0, 0.0)
    handle.get_input_sensor_value = lambda: 10.0
    handle.get_number = lambda key: {
        "kp": 1.0,
        "ki": 0.1,
        "kd": 0.01,
        "setpoint": 5.0,
        "starting_output": 0.0,
        "sample_time": 5.0,
        "output_min": 0.0,
        "output_max": 100.0,
    }[key]
    handle.get_switch = lambda key: True
    handle.get_select = lambda key: "Last known value" if key == "start_mode" else None

    entities = []
    await sensor_module.async_setup_entry(
        hass, config_entry, lambda e: entities.extend(e)
    )
    coordinator = entities[0].coordinator
    await coordinator.update_method()

    pid = handle.pid
    assert pid.auto_mode is True
    assert pid._output == handle.last_known_output

    await async_unload_entry(hass, config_entry)


@pytest.mark.usefixtures("setup_integration")
def test_pid_contribution_error_when_input_or_setpoint_none(hass, config_entry):
    """Line 258: native_value for 'error' should be 0 when input or setpoint is None."""
    handle = config_entry.runtime_data.handle
    handle.last_contributions = (1.0, 2.0, 3.0, 4.0)
    coordinator = PIDDataCoordinator(hass, "test", lambda: 0, interval=1)

    # Case 1: input_value is None → error = 0
    handle.get_input_sensor_value = lambda: None
    handle.get_number = lambda key: 5.0
    sensor = PIDContributionSensor(
        hass, config_entry, "error", "Error Sensor", coordinator
    )
    assert sensor._handle is handle
    assert sensor.native_value == 0

    # Case 2: setpoint is None → error = 0
    handle.get_input_sensor_value = lambda: 10.0
    handle.get_number = lambda key: None
    sensor = PIDContributionSensor(
        hass, config_entry, "error", "Error Sensor", coordinator
    )
    assert sensor._handle is handle
    assert sensor.native_value == 0


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.asyncio
async def test_update_pid_adjusts_update_interval(hass, config_entry, monkeypatch):
    """Ensure coordinator.update_interval updates when sample_time changes."""

    monkeypatch.setattr(PIDDataCoordinator, "_schedule_refresh", lambda self, *_: None)

    handle = config_entry.runtime_data.handle

    sample_time = 5

    handle.get_input_sensor_value = lambda: 10.0
    handle.get_select = lambda key: {"start_mode": "Startup value"}[key]
    handle.get_number = lambda key: {
        "kp": 1.0,
        "ki": 0.1,
        "kd": 0.01,
        "setpoint": 20.0,
        "starting_output": 0.0,
        "sample_time": sample_time,
        "output_min": 0.0,
        "output_max": 100.0,
    }[key]
    handle.get_switch = lambda key: True

    entities = []
    await async_setup_entry(hass, config_entry, lambda e: entities.extend(e))
    coordinator = entities[0].coordinator

    assert coordinator.update_interval.total_seconds() == 10

    await coordinator.update_method()
    assert coordinator.update_interval == timedelta(seconds=sample_time)

    sample_time = 15
    await coordinator.update_method()
    assert coordinator.update_interval == timedelta(seconds=sample_time)

    # Long sample times for slow (inertial) systems, see issue #155
    sample_time = 6000
    await coordinator.update_method()
    assert coordinator.update_interval == timedelta(seconds=sample_time)

    await async_unload_entry(hass, config_entry)
