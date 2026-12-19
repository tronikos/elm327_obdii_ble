"""Tests for ELM327 OBD-II BLE sensor entities, restoration, and cleanup."""

import math
from typing import Any
from unittest.mock import MagicMock

from custom_components.elm327_obdii_ble.const import (
    CONF_ATRV_SUPPORTED,
    CONF_GRACE_PERIOD,
    CONF_PROFILE,
    CONF_UUID_READ,
    CONF_UUID_WRITE,
    CONF_VOLTAGE_CHECK,
    CONF_VOLTAGE_OFF,
    CONF_VOLTAGE_ON,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_UUID_READ,
    DEFAULT_UUID_WRITE,
    DEFAULT_VOLTAGE_OFF,
    DEFAULT_VOLTAGE_ON,
    DOMAIN,
)
from custom_components.elm327_obdii_ble.sensor import Elm327ObdiiCustomSensor
from elm327_obdii import CustomPid, PollingState, PollResult, ProfileConfig
import pytest

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import CONF_ADDRESS, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import OBD_SERVICE_INFO, TEST_ADDRESS, TEST_UNIQUE_ID, setup_integration

from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


def _make_entry(
    profile: ProfileConfig,
    *,
    atrv_supported: bool = True,
    unique_id: str | None = TEST_UNIQUE_ID,
) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="01TESTENTRY000000000000099",
        title="OBDII (EEFF)",
        unique_id=unique_id,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_ATRV_SUPPORTED: atrv_supported,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: profile.to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )


async def test_standard_custom_and_diagnostic_sensors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Verify entity states, attributes, classes, and BLE-only device connections."""
    # Device links ONLY via CONNECTION_BLUETOOTH (never CONNECTION_NETWORK_MAC).
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID),
        init_integration.entry_id,
    )
    assert device is not None
    assert device.connections == {(dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID)}

    # Standard sensor: FUEL_LEVEL must NOT use SensorDeviceClass.BATTERY.
    fuel = hass.states.get("sensor.obdii_eeff_fuel_level")
    assert fuel is not None
    assert fuel.state == "64.5"
    assert fuel.attributes.get("device_class") is None
    assert fuel.attributes.get("unit_of_measurement") == "%"
    assert fuel.attributes.get("state_class") == SensorStateClass.MEASUREMENT
    assert fuel.attributes.get("icon") == "mdi:gas-station"

    # Custom numeric sensor
    soc = hass.states.get("sensor.obdii_eeff_battery_soc")
    assert soc is not None
    assert soc.state == "82.0"
    assert soc.attributes["device_class"] == SensorDeviceClass.BATTERY
    assert soc.attributes["min_value"] == 0.0
    assert soc.attributes["max_value"] == 100.0

    # Custom enum sensor (duplicate map values deduplicated)
    charge = hass.states.get("sensor.obdii_eeff_charge_state")
    assert charge is not None
    assert charge.state == "Charging"
    assert charge.attributes["device_class"] == SensorDeviceClass.ENUM
    assert charge.attributes["options"] == ["Charging", "Idle"]
    assert "state_class" not in charge.attributes

    # Diagnostic sensors
    state_sensor = hass.states.get("sensor.obdii_eeff_adapter_state")
    assert state_sensor is not None
    assert state_sensor.state == PollingState.CAR_ON.value
    state_entry = entity_registry.async_get(state_sensor.entity_id)
    assert state_entry is not None
    assert state_entry.entity_category is EntityCategory.DIAGNOSTIC

    voltage_sensor = hass.states.get("sensor.obdii_eeff_battery_voltage")
    assert voltage_sensor is not None
    assert voltage_sensor.state == "14.2"
    assert voltage_sensor.attributes["device_class"] == SensorDeviceClass.VOLTAGE

    # When voltage disappears, voltage sensor goes unavailable while others stay available.
    coordinator = init_integration.runtime_data
    coordinator._voltage = None
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.obdii_eeff_battery_voltage").state == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.obdii_eeff_fuel_level").state == "64.5"


async def test_multi_value_and_edge_case_standard_sensors(
    hass: HomeAssistant,
    mock_poller: MagicMock,
) -> None:
    """MultiFormula, unitless, unknown, duplicate, and non-finite Mode 01 PIDs are safe."""
    profile = ProfileConfig(
        standard_pids=[
            "OXYGEN_SENSOR_1",  # MultiFormula -> list[float] -> comma string
            "OXYGEN_SENSOR_1_LAMBDA_VOLTAGE",  # MultiFormula with ratio/V
            "EGR_TEMP",  # Unitless with temperature heuristic
            "ENGINE_COOLANT_TEMP",  # Normal numeric with device_class
            "ENGINE_COOLANT_TEMP",  # Duplicate -> deduplicated
            "NONEXISTENT_PID",  # Unknown -> skipped
        ],
        custom_pids=[],
    )
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_ON,
        data={
            "OXYGEN_SENSOR_1": [0.45, 1.2],
            "OXYGEN_SENSOR_1_LAMBDA_VOLTAGE": [1.0, 2.5],
            "ENGINE_COOLANT_TEMP": 88.0,
        },
        any_success=True,
        voltage=14.0,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    entry = _make_entry(profile)
    await setup_integration(hass, entry)

    o2 = hass.states.get("sensor.obdii_eeff_oxygen_sensor_1")
    assert o2 is not None
    assert o2.state == "0.45, 1.2"
    assert o2.attributes.get("device_class") is None
    assert o2.attributes.get("state_class") is None
    assert o2.attributes.get("unit_of_measurement") is None

    egr = hass.states.get("sensor.obdii_eeff_egr_temp")
    assert egr is not None
    assert egr.attributes.get("device_class") is None

    coolant = hass.states.get("sensor.obdii_eeff_engine_coolant_temp")
    assert coolant is not None
    assert coolant.state == "88.0"
    assert coolant.attributes["device_class"] == SensorDeviceClass.TEMPERATURE

    # Non-finite float or non-numeric string on numeric standard sensor -> unknown (no crash).
    coordinator = entry.runtime_data
    coordinator.async_set_updated_data({"ENGINE_COOLANT_TEMP": math.nan})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.obdii_eeff_engine_coolant_temp").state == "unknown"

    coordinator.async_set_updated_data({"ENGINE_COOLANT_TEMP": "not-a-number"})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.obdii_eeff_engine_coolant_temp").state == "unknown"

    coordinator.async_set_updated_data({"ENGINE_COOLANT_TEMP": "91.5"})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.obdii_eeff_engine_coolant_temp").state == "91.5"


async def test_custom_sensor_class_unit_validation_and_edge_cases(
    hass: HomeAssistant,
    mock_poller: MagicMock,
) -> None:
    """Validate all custom sensor class/unit promotions, drops, and value edge cases."""
    pids = [
        # battery + Volts -> promoted to VOLTAGE + normalized to "V"
        CustomPid(
            id="batt-v",
            name="Aux Voltage",
            mode="22",
            query="0001",
            fmt={"bix": 0, "len": 8},
            unit="Volts",
            device_class="battery",
            state_class="measurement",
        ),
        # Previously unmapped SensorDeviceClass.FREQUENCY + SensorStateClass.TOTAL
        CustomPid(
            id="freq",
            name="Inverter Frequency",
            mode="22",
            query="0002",
            fmt={"bix": 0, "len": 8},
            unit="Hz",
            device_class="frequency",
            state_class="measurement",
        ),
        # Empty unit "" -> normalized to None; invalid device_class dropped
        CustomPid(
            id="empty-u",
            name="Raw Counter",
            mode="22",
            query="0003",
            fmt={"bix": 0, "len": 8},
            unit="",
            device_class="voltage",
            state_class="total",
        ),
        # VOLUME + measurement -> state_class cleared to None; non-numeric dc cleared
        CustomPid(
            id="vol-meas",
            name="Tank Volume",
            mode="22",
            query="0004",
            fmt={"bix": 0, "len": 8},
            unit="L",
            device_class="volume",
            state_class="measurement",
        ),
        # Odometer heuristic -> TOTAL_INCREASING
        CustomPid(
            id="odo",
            name="Vehicle Odometer",
            mode="22",
            query="0005",
            fmt={"bix": 0, "len": 24},
            unit="km",
            device_class="distance",
        ),
        # Non-numeric device_class without map -> dropped; measurement_angle w/o ° -> dropped
        CustomPid(
            id="bad-meta",
            name="Steering Angle",
            mode="22",
            query="0006",
            fmt={"bix": 0, "len": 16},
            unit="rad",
            device_class="enum",
            state_class="measurement_angle",
        ),
        # Duplicate custom PID id -> deduplicated
        CustomPid(
            id="odo",
            name="Duplicate Odometer",
            mode="22",
            query="0005",
            fmt={"bix": 0, "len": 24},
            unit="km",
        ),
        # Enum PID for bad-value tests
        CustomPid(
            id="mode-enum",
            name="Drive Mode",
            mode="22",
            query="0007",
            fmt={"bix": 0, "len": 8, "map": {"0": "Eco", "1": "Sport"}},
        ),
    ]
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_ON,
        data={
            "batt-v": 12.6,
            "freq": 50.0,
            "empty-u": 12,
            "vol-meas": 42.0,
            "odo": 12345.0,
            "bad-meta": math.inf,
            "mode-enum": "Eco",
        },
        any_success=True,
        voltage=14.1,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    entry = _make_entry(ProfileConfig(standard_pids=[], custom_pids=pids))
    await setup_integration(hass, entry)

    batt_v = hass.states.get("sensor.obdii_eeff_aux_voltage")
    assert batt_v is not None
    assert batt_v.attributes["device_class"] == SensorDeviceClass.VOLTAGE
    assert batt_v.attributes["unit_of_measurement"] == "V"

    freq = hass.states.get("sensor.obdii_eeff_inverter_frequency")
    assert freq is not None
    assert freq.attributes["device_class"] == SensorDeviceClass.FREQUENCY
    assert freq.attributes["unit_of_measurement"] == "Hz"

    raw_cnt = hass.states.get("sensor.obdii_eeff_raw_counter")
    assert raw_cnt is not None
    assert raw_cnt.attributes.get("device_class") is None
    assert raw_cnt.attributes.get("unit_of_measurement") is None
    assert raw_cnt.attributes["state_class"] == SensorStateClass.TOTAL

    vol = hass.states.get("sensor.obdii_eeff_tank_volume")
    assert vol is not None
    assert vol.attributes["device_class"] == SensorDeviceClass.VOLUME
    assert vol.attributes.get("state_class") is None

    odo = hass.states.get("sensor.obdii_eeff_vehicle_odometer")
    assert odo is not None
    assert odo.attributes["state_class"] == SensorStateClass.TOTAL_INCREASING

    bad = hass.states.get("sensor.obdii_eeff_steering_angle")
    assert bad is not None
    assert bad.state == "unknown"  # inf rejected
    assert bad.attributes.get("device_class") is None
    assert bad.attributes.get("state_class") is None

    # Test invalid runtime types for numeric and enum custom sensors.
    coordinator = entry.runtime_data
    coordinator.async_set_updated_data(
        {
            "batt-v": True,  # bool rejected
            "freq": "not-float",  # ValueError rejected
            "mode-enum": 123,  # non-str rejected on enum
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.obdii_eeff_aux_voltage").state == "unknown"
    assert hass.states.get("sensor.obdii_eeff_inverter_frequency").state == "unknown"
    assert hass.states.get("sensor.obdii_eeff_drive_mode").state == "unknown"

    coordinator.async_set_updated_data({"mode-enum": "UnknownMode"})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.obdii_eeff_drive_mode").state == "unknown"


async def test_orphan_cleanup_and_atrv_unsupported(
    hass: HomeAssistant,
    mock_poller: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Orphaned standard, custom, and unsupported voltage sensors are removed."""
    entry = _make_entry(
        ProfileConfig(standard_pids=["FUEL_LEVEL"]), atrv_supported=False
    )
    entry.add_to_hass(hass)

    # Pre-register stale entities + a non-sensor entity that must be left alone.
    orphan_std = entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{TEST_UNIQUE_ID}-std-engine_speed", config_entry=entry
    )
    orphan_custom = entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{TEST_UNIQUE_ID}-custom-old-pid", config_entry=entry
    )
    orphan_voltage = entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{TEST_UNIQUE_ID}-battery-voltage", config_entry=entry
    )
    other_domain = entity_registry.async_get_or_create(
        "binary_sensor", DOMAIN, f"{TEST_UNIQUE_ID}-std-other", config_entry=entry
    )

    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(orphan_std.entity_id) is None
    assert entity_registry.async_get(orphan_custom.entity_id) is None
    assert entity_registry.async_get(orphan_voltage.entity_id) is None
    assert entity_registry.async_get(other_domain.entity_id) is not None
    assert hass.states.get("sensor.obdii_eeff_battery_voltage") is None


async def test_restore_sensor_across_restart(
    hass: HomeAssistant,
    mock_poller: MagicMock,
) -> None:
    """Standard and custom sensors restore last known values when coordinator has no data."""
    # Prevent first poll from returning data so restored values are observed.
    mock_poller.connect.side_effect = None
    mock_poller.connect.return_value = False

    profile = ProfileConfig(
        standard_pids=["FUEL_LEVEL", "OXYGEN_SENSOR_1"],
        custom_pids=[
            CustomPid(
                id="soc",
                name="SOC",
                mode="22",
                query="028C",
                fmt={"bix": 0, "len": 8},
                unit="%",
                device_class="battery",
                state_class="measurement",
            ),
            CustomPid(
                id="mode",
                name="Charge Mode",
                mode="22",
                query="1E3B",
                fmt={"bix": 0, "len": 8, "map": {"0": "Idle", "1": "Charging"}},
            ),
            CustomPid(
                id="bad-enum",
                name="Old Enum",
                mode="22",
                query="1E3C",
                fmt={"bix": 0, "len": 8, "map": {"0": "Idle"}},
            ),
            CustomPid(
                id="bad-num",
                name="Bad Num",
                mode="22",
                query="1E3D",
                fmt={"bix": 0, "len": 8},
                unit="V",
                device_class="voltage",
            ),
            CustomPid(
                id="raw-text",
                name="Raw Note",
                mode="22",
                query="1E3E",
                fmt={"bix": 0, "len": 8},
            ),
        ],
    )

    def _extra(val: Any, unit: str | None = None) -> dict[str, Any]:
        return {"native_value": val, "native_unit_of_measurement": unit}

    mock_restore_cache_with_extra_data(
        hass,
        [
            (State("sensor.obdii_eeff_fuel_level", "73.5"), _extra(73.5, "%")),
            (
                State("sensor.obdii_eeff_oxygen_sensor_1", "0.5, 1.0"),
                _extra("0.5, 1.0", None),
            ),
            (State("sensor.obdii_eeff_soc", "88.0"), _extra(88.0, "%")),
            (State("sensor.obdii_eeff_charge_mode", "Charging"), _extra("Charging")),
            # Removed enum option -> rejected cleanly
            (
                State("sensor.obdii_eeff_old_enum", "RemovedOption"),
                _extra("RemovedOption"),
            ),
            # Non-numeric string on numeric sensor -> rejected cleanly
            (State("sensor.obdii_eeff_bad_num", "oops"), _extra("oops", "V")),
            # Plain numeric/non-numeric without classes
            (State("sensor.obdii_eeff_raw_note", "42"), _extra(42)),
        ],
    )

    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    entry = _make_entry(profile)
    await setup_integration(hass, entry)

    assert hass.states.get("sensor.obdii_eeff_fuel_level").state == "73.5"
    assert hass.states.get("sensor.obdii_eeff_oxygen_sensor_1").state == "0.5, 1.0"
    assert hass.states.get("sensor.obdii_eeff_soc").state == "88.0"
    assert hass.states.get("sensor.obdii_eeff_charge_mode").state == "Charging"
    assert hass.states.get("sensor.obdii_eeff_old_enum").state == "unknown"
    assert hass.states.get("sensor.obdii_eeff_bad_num").state == "unknown"
    assert hass.states.get("sensor.obdii_eeff_raw_note").state == "42"

    # Exercise remaining defensive branches in _accept_restored_value directly.
    coordinator = entry.runtime_data
    enum_sensor = Elm327ObdiiCustomSensor(coordinator, profile.custom_pids[1])
    assert enum_sensor._accept_restored_value(None) is None
    assert enum_sensor._accept_restored_value(True) is None
    assert enum_sensor._accept_restored_value(123) is None

    plain_sensor = Elm327ObdiiCustomSensor(coordinator, profile.custom_pids[4])
    assert plain_sensor._accept_restored_value(["unsupported"]) is None
