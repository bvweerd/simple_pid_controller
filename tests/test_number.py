import pytest
import logging
from custom_components.simple_pid_controller.number import (
    PID_NUMBER_ENTITIES,
    CONTROL_NUMBER_ENTITIES,
    PIDParameterNumber,
    ControlParameterNumber,
)
from custom_components.simple_pid_controller.const import (
    CONF_STEP_PREFIX,
    DEFAULT_INPUT_RANGE_MIN,
    DEFAULT_INPUT_RANGE_MAX,
    DEFAULT_OUTPUT_RANGE_MIN,
    DEFAULT_OUTPUT_RANGE_MAX,
    DEFAULT_STEPS,
    DOMAIN,
)


@pytest.mark.usefixtures("setup_integration")
async def test_number_platform(hass, config_entry):
    """Check that all Number entities from PID_NUMBER_ENTITIES are created."""

    numbers = hass.states.async_entity_ids("number")
    assert len(numbers) == len(PID_NUMBER_ENTITIES) + len(CONTROL_NUMBER_ENTITIES)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("desc", PID_NUMBER_ENTITIES)
async def test_number_entity_attributes(hass, config_entry, desc):
    entity_id = f"number.{config_entry.entry_id}_{desc['key']}"
    state = hass.states.get(entity_id)

    attrs = state.attributes

    # Verify base attributes
    assert attrs["min"] == desc["min"]
    assert attrs["max"] == desc["max"]
    assert attrs["step"] == desc["step"]
    assert attrs.get("unit_of_measurement", "") == desc.get("unit", "")

    # Default value in the state
    assert state.state == str(desc.get("default", 0))

    ## Unique ID and name
    # assert state.object_id == f"{config_entry.entry_id}_{desc['key']}"
    # assert state.name == desc.get("name", state.name)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "last_value, expected",
    [
        (PID_NUMBER_ENTITIES[0]["min"] - 1, PID_NUMBER_ENTITIES[0]["min"]),
        (PID_NUMBER_ENTITIES[0]["max"] + 1, PID_NUMBER_ENTITIES[0]["max"]),
        (
            (PID_NUMBER_ENTITIES[0]["min"] + PID_NUMBER_ENTITIES[0]["max"]) / 2,
            (PID_NUMBER_ENTITIES[0]["min"] + PID_NUMBER_ENTITIES[0]["max"]) / 2,
        ),
    ],
)
async def test_async_added_to_hass_clamps_pid_value(
    hass, config_entry, monkeypatch, last_value, expected
):
    """Test that restored PIDParameterNumber clamps values outside range to min/max."""
    desc = PID_NUMBER_ENTITIES[0]
    num = PIDParameterNumber(hass, config_entry, desc)

    async def fake_get_last_number_data():
        return type("Last", (), {"native_value": last_value})

    monkeypatch.setattr(num, "async_get_last_number_data", fake_get_last_number_data)

    await num.async_added_to_hass()
    assert num.native_value == expected


@pytest.mark.usefixtures("setup_integration")
async def test_async_added_to_hass_clamps_control_value(
    hass, config_entry, monkeypatch
):
    """Test that restored ControlParameterNumber clamps values outside dynamic range to min/max."""
    for desc in CONTROL_NUMBER_ENTITIES:
        num = ControlParameterNumber(hass, config_entry, desc)
        min_val = num._attr_native_min_value
        max_val = num._attr_native_max_value

        # Below minimum should clamp to min_val
        async def fake_last_below():
            return type("Last", (), {"native_value": min_val - 1})

        monkeypatch.setattr(num, "async_get_last_number_data", fake_last_below)
        await num.async_added_to_hass()
        assert num.native_value == min_val

        # Above maximum should clamp to max_val
        async def fake_last_above():
            return type("Last", (), {"native_value": max_val + 1})

        monkeypatch.setattr(num, "async_get_last_number_data", fake_last_above)
        await num.async_added_to_hass()
        assert num.native_value == max_val

        # Value within range should be set as is
        mid = (min_val + max_val) / 2

        async def fake_last_within():
            return type("Last", (), {"native_value": mid})

        monkeypatch.setattr(num, "async_get_last_number_data", fake_last_within)
        await num.async_added_to_hass()
        assert num.native_value == mid


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "clazz, desc, sample_value",
    [
        (PIDParameterNumber, PID_NUMBER_ENTITIES[0], PID_NUMBER_ENTITIES[0]["default"]),
        (
            ControlParameterNumber,
            CONTROL_NUMBER_ENTITIES[0],
            CONTROL_NUMBER_ENTITIES[0]["default"],
        ),
    ],
)
async def test_async_set_native_value_triggers_write(
    hass, config_entry, monkeypatch, clazz, desc, sample_value
):
    """Test that async_set_native_value sets value and calls async_write_ha_state."""
    num = clazz(hass, config_entry, desc)
    write_calls = []

    def fake_write_state():
        write_calls.append(True)

    monkeypatch.setattr(num, "async_write_ha_state", fake_write_state)

    await num.async_set_native_value(sample_value)
    assert num.native_value == sample_value
    assert write_calls, "async_write_ha_state was not called"


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "invalid_key, expected_min, expected_max",
    [
        ("input_invalid", DEFAULT_INPUT_RANGE_MIN, DEFAULT_INPUT_RANGE_MAX),
        ("output_invalid", DEFAULT_OUTPUT_RANGE_MIN, DEFAULT_OUTPUT_RANGE_MAX),
    ],
)
async def test_controlparameter_number_unexpected_key(
    hass, config_entry, caplog, invalid_key, expected_min, expected_max
):
    """Test that ControlParameterNumber logs error and uses default range for unexpected key."""
    desc = {
        "name": "Invalid",
        "key": invalid_key,
        "unit": "",
        "step": 1.0,
        "default": 0.0,
        "entity_category": None,
    }
    caplog.set_level(logging.ERROR)
    num = ControlParameterNumber(hass, config_entry, desc)
    assert f"Unknown PID key '{invalid_key}'. Using default values:" in caplog.text
    assert num._attr_native_min_value == expected_min
    assert num._attr_native_max_value == expected_max


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("desc", PID_NUMBER_ENTITIES)
async def test_pid_number_step_from_options(hass, config_entry, desc):
    """Test that PIDParameterNumber reads step from CONF_STEP_PREFIX+key in options."""
    from types import SimpleNamespace
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    custom_step = 0.5
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=f"step_test_{desc['key']}",
        data=config_entry.data,
        options={f"{CONF_STEP_PREFIX}{desc['key']}": custom_step},
    )
    entry.runtime_data = SimpleNamespace(handle=config_entry.runtime_data.handle)

    num = PIDParameterNumber(hass, entry, desc)
    assert num._attr_native_step == custom_step


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("desc", PID_NUMBER_ENTITIES)
async def test_pid_number_step_defaults(hass, config_entry, desc):
    """Test that PIDParameterNumber falls back to DEFAULT_STEPS when no option is set."""
    num = PIDParameterNumber(hass, config_entry, desc)
    assert num._attr_native_step == DEFAULT_STEPS[desc["key"]]


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("desc", CONTROL_NUMBER_ENTITIES)
async def test_control_number_step_from_options(hass, config_entry, desc):
    """Test that ControlParameterNumber reads step from CONF_STEP_PREFIX+key in options."""
    from types import SimpleNamespace
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    custom_step = 2.0
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=f"step_test_{desc['key']}",
        data=config_entry.data,
        options={f"{CONF_STEP_PREFIX}{desc['key']}": custom_step},
    )
    entry.runtime_data = SimpleNamespace(handle=config_entry.runtime_data.handle)

    num = ControlParameterNumber(hass, entry, desc)
    assert num._attr_native_step == custom_step


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("desc", CONTROL_NUMBER_ENTITIES)
async def test_control_number_step_defaults(hass, config_entry, desc):
    """Test that ControlParameterNumber falls back to DEFAULT_STEPS when no option is set."""
    num = ControlParameterNumber(hass, config_entry, desc)
    assert num._attr_native_step == DEFAULT_STEPS[desc["key"]]


@pytest.mark.usefixtures("setup_integration")
async def test_sample_time_allows_long_intervals(hass, config_entry):
    """Sample time must allow long intervals for slow systems (issue #155)."""
    desc = next(d for d in PID_NUMBER_ENTITIES if d["key"] == "sample_time")
    assert desc["max"] >= 6000.0

    num = PIDParameterNumber(hass, config_entry, desc)
    num.async_write_ha_state = lambda: None
    await num.async_set_native_value(6000.0)
    assert num.native_value == 6000.0


@pytest.mark.parametrize(
    "measured, expected", [("20.5", 20.5), ("-7", 0.0), ("250", 100.0)]
)
async def test_new_controller_targets_what_it_measures(
    hass, config_entry, measured, expected
):
    """Without a stored setpoint the controller has no error to act on."""
    hass.states.async_set("sensor.test_input", measured)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"number.{config_entry.entry_id}_setpoint")
    assert float(state.state) == expected


async def test_stored_setpoint_wins_over_the_measurement(
    hass, config_entry, monkeypatch
):
    """An existing controller keeps the setpoint of its user."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    desc = next(d for d in CONTROL_NUMBER_ENTITIES if d["key"] == "setpoint")
    num = ControlParameterNumber(hass, config_entry, desc)

    async def stored():
        return type("Last", (), {"native_value": 60.0})

    monkeypatch.setattr(num, "async_get_last_number_data", stored)
    await num.async_added_to_hass()
    assert num.native_value == 60.0
