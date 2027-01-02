"""Tests for the ELM327 OBD-II BLE config, reconfigure, and options flows."""

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.elm327_obdii_ble.config_flow import (
    SECTION_ADDRESSING,
    SECTION_DISPLAY,
    SECTION_STRUCTURED,
    Elm327ObdiiConfigFlow,
    Elm327ObdiiOptionsFlow,
    _has_forbidden_init_extra,
    _is_valid_map_text,
    _validate_custom_pid_input,
)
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
from elm327_obdii import (
    ConnectionTestResult,
    CustomPid,
    FmtValidationError,
    ProfileConfig,
)
import pytest

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import format_mac

from . import (
    OBD_SERVICE_INFO,
    OBD_SERVICE_INFO_2,
    SAMPLE_OBDB_REPO_DEFAULT,
    SAMPLE_OBDB_VEHICLES,
    SAMPLE_WICAN_PROFILES,
    TEST_ADDRESS,
    TEST_ADDRESS_2,
    TEST_UNIQUE_ID,
    TEST_UNIQUE_ID_2,
    make_service_info,
    setup_integration,
)

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    inject_bluetooth_service_info,
    inject_bluetooth_service_info_bleak,
)

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


@pytest.mark.usefixtures("mock_setup_entry")
async def test_bluetooth_discovery_happy_path(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
) -> None:
    """Bluetooth discovery probes fresh BLEDevice and creates an entry."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "bluetooth_confirm"

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "vehicle"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "none"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "standard_pids"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OBDII (EEFF)"
    assert result["data"] == {
        CONF_ADDRESS: TEST_ADDRESS,
        CONF_ATRV_SUPPORTED: True,
        CONF_UUID_READ: DEFAULT_UUID_READ,
        CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
    }
    assert result["options"][CONF_PROFILE] == {
        "standard_pids": ["FUEL_LEVEL"],
        "custom_pids": [],
    }


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("local_name", "expected_title"),
    [
        ("IOS-Vlink", "IOS-Vlink (EEFF)"),
        ("IOS-Vlink-1234", "IOS-Vlink-1234 (EEFF)"),
        ("vLinker MC-IOS", "vLinker MC-IOS (EEFF)"),
        ("vLinker MC-IOS1234", "vLinker MC-IOS1234 (EEFF)"),
        ("vLinker BM-IOS", "vLinker BM-IOS (EEFF)"),
        ("vLinker FD-IOS", "vLinker FD-IOS (EEFF)"),
        ("vLinker MC+", "vLinker MC+ (EEFF)"),
        ("vLinker MC+1234", "vLinker MC+1234 (EEFF)"),
        ("vLinker BM+", "vLinker BM+ (EEFF)"),
        ("vLinker FD+", "vLinker FD+ (EEFF)"),
        ("vLinker FD+1234", "vLinker FD+1234 (EEFF)"),
    ],
)
async def test_bluetooth_discovery_vgate_adapters(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
    local_name: str,
    expected_title: str,
) -> None:
    """Vgate iCar Pro and vLinker BLE local names auto-discover and complete setup."""
    inject_bluetooth_service_info_bleak(
        hass, make_service_info(TEST_ADDRESS, local_name)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "bluetooth_confirm"
    assert flows[0]["context"]["title_placeholders"] == {"name": expected_title}

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "vehicle"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "none"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "standard_pids"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == expected_title
    assert result["data"][CONF_ADDRESS] == TEST_ADDRESS


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("local_name", "connectable", "service_uuids"),
    [
        ("Android-Vlink", True, []),
        ("vLinker FS 1234", True, []),
        ("vLinker MS 1234", True, []),
        ("vLinker MC-Android", True, []),
        ("IOS-Vlink", False, []),
        ("HM-A400", True, ["000018f0-0000-1000-8000-00805f9b34fb"]),
        ("B1-1234", True, ["e7810a71-73ae-499d-8c15-faa9aef0c3f2"]),
        (
            "POS-Printer",
            True,
            [
                "000018f0-0000-1000-8000-00805f9b34fb",
                "e7810a71-73ae-499d-8c15-faa9aef0c3f2",
            ],
        ),
    ],
)
async def test_bluetooth_discovery_ignores_non_matching_devices(
    hass: HomeAssistant,
    local_name: str,
    connectable: bool,
    service_uuids: list[str],
) -> None:
    """Classic BT names, non-connectable adverts, and BLE printers do not auto-discover."""
    inject_bluetooth_service_info_bleak(
        hass,
        make_service_info(
            TEST_ADDRESS,
            local_name,
            connectable=connectable,
            service_uuids=service_uuids,
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


@pytest.mark.usefixtures("mock_setup_entry")
async def test_bluetooth_discovery_already_configured_and_stale_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Already-configured device aborts; disappeared device aborts on confirm."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=OBD_SERVICE_INFO
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    # Second device discovered but disappears before user confirms.
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=OBD_SERVICE_INFO_2
    )
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "device_not_found"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_no_devices_and_disappeared_device(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
) -> None:
    """User flow aborts when no devices exist and shows error if device vanishes."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"

    # Unnamed device formats cleanly as "ELM327 (EEFF)".
    inject_bluetooth_service_info(hass, make_service_info(TEST_ADDRESS, ""))
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    # Simulate device vanishing between listing and submit.
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.async_ble_device_from_address",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "device_not_found"}

    # Retry succeeds and uses clean formatted title.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )
    assert result["step_id"] == "vehicle"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "none"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ELM327 (EEFF)"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_manual_uuid_connection_step_validation_and_aborts(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
    mock_get_characteristics: AsyncMock,
) -> None:
    """Manual UUID step rejects failed probe, handles missing device/chars, and succeeds."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)

    # Case 1: no characteristics discovered -> abort.
    mock_probe_adapter.return_value = ConnectionTestResult(
        success=None,
        uuid_write=DEFAULT_UUID_WRITE,
        uuid_read=DEFAULT_UUID_READ,
        scanned_supported=None,
    )
    mock_get_characteristics.return_value = []
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_characteristics_found"

    # Case 2: characteristics discovered, failed manual probe shows cannot_connect,
    # then valid manual probe succeeds.
    char_read = MagicMock(
        uuid="0000ffe1-0000-1000-8000-00805f9b34fb",
        description="Custom RX",
        properties=["notify"],
    )
    char_write = MagicMock(
        uuid="0000ffe2-0000-1000-8000-00805f9b34fb",
        description="Custom TX",
        properties=["write"],
    )
    mock_get_characteristics.return_value = [char_read, char_write]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"

    # Failed probe MUST NOT advance to vehicle!
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_UUID_READ: char_read.uuid, CONF_UUID_WRITE: char_write.uuid},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connection"
    assert result["errors"] == {"base": "cannot_connect"}

    # Working probe advances to vehicle -> entry created with manual UUIDs.
    mock_probe_adapter.return_value = ConnectionTestResult(
        success=False,
        uuid_write=char_write.uuid,
        uuid_read=char_read.uuid,
        scanned_supported=None,
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_UUID_READ: char_read.uuid, CONF_UUID_WRITE: char_write.uuid},
    )
    assert result["step_id"] == "vehicle"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "none"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ATRV_SUPPORTED] is False
    assert result["data"][CONF_UUID_READ] == char_read.uuid
    assert result["data"][CONF_UUID_WRITE] == char_write.uuid

    # Case 3: device disappears before submitting manual UUIDs -> abort.
    mock_probe_adapter.return_value = ConnectionTestResult(
        success=None,
        uuid_write=DEFAULT_UUID_WRITE,
        uuid_read=DEFAULT_UUID_READ,
        scanned_supported=None,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO_2)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS_2}
    )
    assert result["step_id"] == "connection"
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.async_ble_device_from_address",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_UUID_READ: char_read.uuid,
                CONF_UUID_WRITE: char_write.uuid,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "device_not_found"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_wican_import_flow_errors_back_and_success(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
) -> None:
    """WiCAN import handles fetch error, back navigation, caching, and PID selection."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )
    assert result["step_id"] == "vehicle"

    # Fetch failure bounces back to vehicle with error.
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.fetch_wican_profiles",
        new=AsyncMock(return_value={}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_wican__"}
        )
    assert result["step_id"] == "vehicle"
    assert result["errors"] == {"base": "wican_fetch_failed"}

    # Fetch succeeds -> test Back button -> revisit uses cached profiles.
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.fetch_wican_profiles",
        new=AsyncMock(return_value=SAMPLE_WICAN_PROFILES),
    ) as mock_fetch:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_wican__"}
        )
        assert result["step_id"] == "wican"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__back__"}
        )
        assert result["step_id"] == "vehicle"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_wican__"}
        )
        assert result["step_id"] == "wican"
        assert mock_fetch.call_count == 1

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "VW: e-Golf"}
    )
    assert result["step_id"] == "standard_pids"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["step_id"] == "custom_pids_select"

    # Select imported custom PIDs and finish.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={"custom_pids": ["22:028C1:SOC BMS:0"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(result["options"][CONF_PROFILE]["custom_pids"]) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_obdb_import_flow_errors_navigation_and_success(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
) -> None:
    """OBDb flow handles catalog errors, back navigation, repo fetch failure, and year."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )

    # Empty vehicle catalog -> obdb_fetch_failed
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.fetch_obdb_vehicles",
        new=AsyncMock(return_value={}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_obdb__"}
        )
    assert result["step_id"] == "vehicle"
    assert result["errors"] == {"base": "obdb_fetch_failed"}

    with (
        patch(
            "custom_components.elm327_obdii_ble.config_flow.fetch_obdb_vehicles",
            new=AsyncMock(return_value=SAMPLE_OBDB_VEHICLES),
        ),
        patch(
            "custom_components.elm327_obdii_ble.config_flow.fetch_obdb_repo_default_json",
            new=AsyncMock(return_value=None),
        ) as mock_repo_fetch,
    ):
        # Enter obdb_make, go back to vehicle, re-enter
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_obdb__"}
        )
        assert result["step_id"] == "obdb_make"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"make": "__back__"}
        )
        assert result["step_id"] == "vehicle"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_obdb__"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"make": "Volkswagen"}
        )
        assert result["step_id"] == "obdb_model"

        # Back to make, then pick Volkswagen -> e-Golf
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"model": "__back__"}
        )
        assert result["step_id"] == "obdb_make"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"make": "Volkswagen"}
        )
        # Repo default.json fails -> returns to vehicle with error
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"model": "e-Golf"}
        )
        assert result["step_id"] == "vehicle"
        assert result["errors"] == {"base": "obdb_fetch_failed"}

        # Now repo default.json succeeds -> go back from year -> pick 2019 -> create entry
        mock_repo_fetch.return_value = SAMPLE_OBDB_REPO_DEFAULT
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_obdb__"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"make": "Volkswagen"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"model": "e-Golf"}
        )
        assert result["step_id"] == "obdb_year"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"year": "__back__"}
        )
        assert result["step_id"] == "obdb_model"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"model": "e-Golf"}
        )
        assert result["step_id"] == "obdb_year"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"year": "2019"}
        )
        assert result["step_id"] == "standard_pids"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    assert result["step_id"] == "custom_pids_select"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"custom_pids": ["EGOLF_SOC"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [p["id"] for p in result["options"][CONF_PROFILE]["custom_pids"]] == [
        "EGOLF_SOC"
    ]


async def test_reconfigure_flow_keep_and_replace_adapter(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_probe_adapter: MagicMock,
    mock_poller: MagicMock,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reconfigure preserves entities, customizations, and device across adapter swaps."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    garage = area_registry.async_create("Garage")
    driveway = area_registry.async_create("Driveway")

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    original_device_id = device.id
    device_registry.async_update_device(
        original_device_id,
        name_by_user="My e-Golf",
        area_id=garage.id,
    )

    # Customize entity_id, name, and area to verify user customizations survive swaps.
    entity_registry.async_update_entity(
        "sensor.obdii_eeff_fuel_level",
        new_entity_id="sensor.my_car_gas_tank",
        name="Gas Tank",
        area_id=driveway.id,
    )
    entity_registry.async_update_entity(
        "sensor.obdii_eeff_battery_soc",
        name="Traction Battery",
    )

    initial_entities = {
        ent.entity_id: ent.unique_id
        for ent in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    }
    assert initial_entities == {
        "sensor.my_car_gas_tank": f"{TEST_UNIQUE_ID}-std-fuel_level",
        "sensor.obdii_eeff_battery_soc": f"{TEST_UNIQUE_ID}-custom-egolf-soc",
        "sensor.obdii_eeff_charge_state": f"{TEST_UNIQUE_ID}-custom-charge-state",
        "sensor.obdii_eeff_adapter_state": f"{TEST_UNIQUE_ID}-adapter-state",
        "sensor.obdii_eeff_battery_voltage": f"{TEST_UNIQUE_ID}-battery-voltage",
    }

    # Case 1: Adapter temporarily out of range -> device_not_found error; then keep
    # same adapter + profile and verify registries remain untouched.
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with patch(
        "custom_components.elm327_obdii_ble.config_flow.async_ble_device_from_address",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "device_not_found"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
    )
    assert result["step_id"] == "vehicle"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "__keep__"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_ADDRESS] == TEST_ADDRESS
    assert len(mock_config_entry.options[CONF_PROFILE]["custom_pids"]) == 2
    assert {
        ent.entity_id: ent.unique_id
        for ent in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    } == initial_entities
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].id == original_device_id
    assert devices[0].connections == {(dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID)}

    # Case 2: Swap to a replacement adapter while keeping the current profile.
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO_2)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS_2}
    )
    assert result["step_id"] == "vehicle"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "__keep__"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == TEST_UNIQUE_ID_2
    assert mock_config_entry.data[CONF_ADDRESS] == TEST_ADDRESS_2
    # Battery options are preserved!
    assert mock_config_entry.options[CONF_VOLTAGE_ON] == DEFAULT_VOLTAGE_ON

    # Existing device moved in place — no orphan or duplicate device created.
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].id == original_device_id
    assert devices[0].name_by_user == "My e-Golf"
    assert devices[0].area_id == garage.id
    assert devices[0].connections == {(dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID_2)}
    assert devices[0].identifiers == set()
    assert (
        device_registry.async_get_device_by_connection(
            (dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID), mock_config_entry.entry_id
        )
        is None
    )

    # All 5 entities preserved in place with migrated unique IDs and zero orphans.
    migrated_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {ent.entity_id: ent.unique_id for ent in migrated_entities} == {
        "sensor.my_car_gas_tank": f"{TEST_UNIQUE_ID_2}-std-fuel_level",
        "sensor.obdii_eeff_battery_soc": f"{TEST_UNIQUE_ID_2}-custom-egolf-soc",
        "sensor.obdii_eeff_charge_state": f"{TEST_UNIQUE_ID_2}-custom-charge-state",
        "sensor.obdii_eeff_adapter_state": f"{TEST_UNIQUE_ID_2}-adapter-state",
        "sensor.obdii_eeff_battery_voltage": f"{TEST_UNIQUE_ID_2}-battery-voltage",
    }
    assert all(ent.device_id == original_device_id for ent in migrated_entities)

    gas_entry = entity_registry.async_get("sensor.my_car_gas_tank")
    assert gas_entry is not None
    assert gas_entry.name == "Gas Tank"
    assert gas_entry.area_id == driveway.id

    soc_entry = entity_registry.async_get("sensor.obdii_eeff_battery_soc")
    assert soc_entry is not None
    assert soc_entry.name == "Traction Battery"

    assert hass.states.get("sensor.my_car_gas_tank").state == "64.5"
    assert hass.states.get("sensor.obdii_eeff_battery_voltage").state == "14.2"

    # Case 3: Swap adapter again AND change profile to standard-only with ATRV
    # unsupported -> obsolete custom and voltage sensors are removed after migration.
    test_address_3 = "AA:11:22:33:44:55"
    test_unique_id_3 = format_mac(test_address_3)
    inject_bluetooth_service_info(hass, make_service_info(test_address_3, "ELM327-3"))
    mock_probe_adapter.return_value = ConnectionTestResult(
        success=False,
        uuid_write=DEFAULT_UUID_WRITE,
        uuid_read=DEFAULT_UUID_READ,
        scanned_supported=["FUEL_LEVEL", "ENGINE_SPEED"],
    )

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: test_address_3}
    )
    assert result["step_id"] == "vehicle"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "none"}
    )
    assert result["step_id"] == "standard_pids"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"standard_pids": ["FUEL_LEVEL"]}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == test_unique_id_3
    assert mock_config_entry.data[CONF_ADDRESS] == test_address_3
    assert mock_config_entry.data[CONF_ATRV_SUPPORTED] is False
    assert mock_config_entry.options[CONF_PROFILE]["custom_pids"] == []
    assert mock_config_entry.options[CONF_VOLTAGE_ON] == DEFAULT_VOLTAGE_ON

    remaining_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert {ent.entity_id: ent.unique_id for ent in remaining_entities} == {
        "sensor.my_car_gas_tank": f"{test_unique_id_3}-std-fuel_level",
        "sensor.obdii_eeff_adapter_state": f"{test_unique_id_3}-adapter-state",
    }
    assert all(ent.device_id == original_device_id for ent in remaining_entities)
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 1
    assert devices[0].id == original_device_id
    assert devices[0].name_by_user == "My e-Golf"
    assert devices[0].area_id == garage.id
    assert devices[0].connections == {(dr.CONNECTION_BLUETOOTH, test_unique_id_3)}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_registry_migration_edge_cases(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Reconfigure handles missing devices, unmatched prefixes, and collisions safely."""
    # Case 1: No device registered yet and config entry unique_id is None (legacy
    # fallback to entry_id prefix).
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="01TESTLEGACY00000000000001",
        title="OBDII (EEFF)",
        unique_id=None,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_ATRV_SUPPORTED: True,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: ProfileConfig(standard_pids=["FUEL_LEVEL"]).to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )
    legacy_entry.add_to_hass(hass)
    legacy_fuel = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{legacy_entry.entry_id}-std-fuel_level",
        config_entry=legacy_entry,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO_2)
    result = await legacy_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS_2}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "__keep__"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    migrated_legacy = entity_registry.async_get(legacy_fuel.entity_id)
    assert migrated_legacy is not None
    assert migrated_legacy.unique_id == f"{TEST_UNIQUE_ID_2}-std-fuel_level"
    assert (
        dr.async_entries_for_config_entry(device_registry, legacy_entry.entry_id) == []
    )

    # Remove legacy_entry so TEST_UNIQUE_ID_2 is free for Case 2.
    await hass.config_entries.async_remove(legacy_entry.entry_id)

    # Case 2: Unrelated entity prefix, entity unique_id collision, and device
    # connection collision on the same config entry are skipped without crashing.
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="01TESTCOLLIDE0000000000002",
        title="OBDII (EEFF)",
        unique_id=TEST_UNIQUE_ID,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_ATRV_SUPPORTED: True,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: ProfileConfig(standard_pids=["FUEL_LEVEL"]).to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )
    entry.add_to_hass(hass)

    normal_ent = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_UNIQUE_ID}-std-fuel_level",
        config_entry=entry,
    )
    unrelated_ent = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "other-prefix-sensor",
        config_entry=entry,
    )
    colliding_old = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_UNIQUE_ID}-adapter-state",
        config_entry=entry,
    )
    colliding_target = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_UNIQUE_ID_2}-adapter-state",
        config_entry=entry,
    )
    old_dev = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID)},
    )
    target_dev = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID_2)},
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS_2}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"profile": "__keep__"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    assert (
        entity_registry.async_get(normal_ent.entity_id).unique_id
        == f"{TEST_UNIQUE_ID_2}-std-fuel_level"
    )
    assert (
        entity_registry.async_get(unrelated_ent.entity_id).unique_id
        == "other-prefix-sensor"
    )
    assert (
        entity_registry.async_get(colliding_old.entity_id).unique_id
        == f"{TEST_UNIQUE_ID}-adapter-state"
    )
    assert (
        entity_registry.async_get(colliding_target.entity_id).unique_id
        == f"{TEST_UNIQUE_ID_2}-adapter-state"
    )
    assert device_registry.async_get(old_dev.id).connections == {
        (dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID)
    }
    assert device_registry.async_get(target_dev.id).connections == {
        (dr.CONNECTION_BLUETOOTH, TEST_UNIQUE_ID_2)
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_collision_aborts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfiguring to an address owned by another entry aborts."""
    mock_config_entry.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="OBDII 2",
        unique_id=TEST_UNIQUE_ID_2,
        data={
            CONF_ADDRESS: TEST_ADDRESS_2,
            CONF_ATRV_SUPPORTED: True,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: ProfileConfig().to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )
    other.add_to_hass(hass)
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO_2)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    # Bypass schema restriction to verify unique_id collision guard directly.
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    with pytest.raises(AbortFlow) as exc_info:
        await flow.async_step_reconfigure({CONF_ADDRESS: TEST_ADDRESS_2})
    assert exc_info.value.reason == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_battery_and_standard_pids(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Options flow validates battery thresholds and preserves enabled standard PIDs."""
    mock_config_entry.add_to_hass(hass)
    coordinator = MagicMock()
    coordinator.async_shutdown = AsyncMock()
    # ECU bitmap omits ENGINE_COOLANT_TEMP even though user enabled it previously.
    coordinator.async_scan_supported_standard_pids = AsyncMock(
        return_value=["FUEL_LEVEL", "ENGINE_SPEED"]
    )
    mock_config_entry.runtime_data = coordinator
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_PROFILE: ProfileConfig(
                standard_pids=["FUEL_LEVEL", "ENGINE_COOLANT_TEMP"],
                custom_pids=[],
            ).to_dict(),
        },
    )

    with patch.object(
        hass.config_entries, "async_reload", new=AsyncMock(return_value=True)
    ):
        # Battery invalid thresholds -> error, then valid -> saved with int grace_seconds.
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "battery"}
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_VOLTAGE_CHECK: True,
                CONF_VOLTAGE_ON: 12.5,
                CONF_VOLTAGE_OFF: 13.0,
                CONF_GRACE_PERIOD: 60.0,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "voltage_thresholds_invalid"}

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_VOLTAGE_CHECK: False,
                CONF_VOLTAGE_ON: 13.3,
                CONF_VOLTAGE_OFF: 12.9,
                CONF_GRACE_PERIOD: 60.0,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert isinstance(mock_config_entry.options[CONF_GRACE_PERIOD], int)
        assert mock_config_entry.options[CONF_GRACE_PERIOD] == 60

        # Standard PIDs: partial ECU scan still includes ENGINE_COOLANT_TEMP!
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "standard_pids"}
        )
        assert result["step_id"] == "standard_pids"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"standard_pids": ["FUEL_LEVEL", "ENGINE_COOLANT_TEMP", "ENGINE_SPEED"]},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert set(mock_config_entry.options[CONF_PROFILE]["standard_pids"]) == {
            "FUEL_LEVEL",
            "ENGINE_COOLANT_TEMP",
            "ENGINE_SPEED",
        }

        # Standard PIDs scan failure falls back to all known PIDs cleanly.
        coordinator.async_scan_supported_standard_pids.side_effect = HomeAssistantError(
            "car off"
        )
        result = await hass.config_entries.options.async_init(
            mock_config_entry.entry_id
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "standard_pids"}
        )
        assert result["step_id"] == "standard_pids"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"standard_pids": ["VEHICLE_SPEED"]}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert mock_config_entry.options[CONF_PROFILE]["standard_pids"] == [
            "VEHICLE_SPEED"
        ]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_custom_pids_add_edit_validate_discard_and_remove(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Custom PID editor validates fields, preserves nullmin/max, stages/discards, deletes."""
    mock_config_entry.add_to_hass(hass)

    with patch.object(
        hass.config_entries, "async_reload", new=AsyncMock(return_value=True)
    ):
        await _run_custom_pid_options_scenarios(hass, mock_config_entry)


async def _run_custom_pid_options_scenarios(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Exercise custom PID options flow staging, validation, add, edit, and remove."""

    # 1. Edit existing PID -> stage edit -> pick "< Back to menu" -> save Battery ->
    #    verify discarded custom PID edit was NOT persisted!
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "custom_pids"}
    )
    assert result["step_id"] == "custom_pids"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "egolf-soc"}
    )
    assert result["step_id"] == "custom_pid_edit"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "Should Be Discarded",
            "mode": "22",
            "query": "028C",
            "formula": "B(0)/2.5",
            SECTION_STRUCTURED: {"bix": 0, "len": 8, "mul": 1, "div": 2.5, "add": 0},
            SECTION_ADDRESSING: {"can_header": "7E5", "can_filter": "7ED"},
            SECTION_DISPLAY: {"unit": "%", "device_class": "battery"},
            "remove": False,
        },
    )
    assert result["step_id"] == "custom_pids"

    # Go back to menu (discards staged edits!), then save battery.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "__back__"}
    )
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "battery"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: 13.2,
            CONF_VOLTAGE_OFF: 12.9,
            CONF_GRACE_PERIOD: 30,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    names = [p["name"] for p in mock_config_entry.options[CONF_PROFILE]["custom_pids"]]
    assert "Should Be Discarded" not in names
    assert "Battery SOC" in names

    # 2. Validation errors + successful edit preserving nullmin/nullmax + add + remove + apply.
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "custom_pids"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "egolf-soc"}
    )

    # Submit invalid values across name, mode, query, addressing, map, formula
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "   ",
            "mode": "ZZZ",
            "query": "NOTHEX",
            "formula": "INVALID(??)",
            SECTION_STRUCTURED: {"bix": 0, "len": 8, "map_text": "bad_line_no_eq"},
            SECTION_ADDRESSING: {"can_header": "1", "can_filter": "7ED"},
            SECTION_DISPLAY: {},
            "remove": False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom_pid_edit"
    assert result["errors"]["pid_name"] == "invalid_name"
    assert result["errors"]["mode"] == "invalid_hex"
    assert result["errors"]["query"] == "invalid_hex"
    assert result["errors"][SECTION_ADDRESSING] == "invalid_hex"
    assert result["errors"][SECTION_STRUCTURED] == "invalid_map"
    assert result["errors"]["formula"] == "invalid_formula"

    # Submit forbidden init_extra (ATH0) -> invalid_init_extra on SECTION_ADDRESSING
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "Battery SOC Updated",
            "mode": "22",
            "query": "028C",
            "formula": "B(0)/2.5",
            SECTION_STRUCTURED: {
                "bix": 0,
                "len": 8,
                "mul": 1,
                "div": 2.5,
                "add": 0,
                "map_text": "",
            },
            SECTION_ADDRESSING: {
                "can_header": "7E5",
                "can_filter": "7ED",
                "init_extra": "ATH0",
            },
            SECTION_DISPLAY: {"unit": "%"},
            "remove": False,
        },
    )
    assert result["errors"] == {SECTION_ADDRESSING: "invalid_init_extra"}

    # Submit valid edit: preserves nullmin=-1, nullmax=105 from original PID!
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "Battery SOC Updated",
            "mode": "22",
            "query": "028C",
            "formula": "B(0)/2.5",
            SECTION_STRUCTURED: {
                "bix": 0,
                "len": 8,
                "mul": 1,
                "div": 2.5,
                "add": 0,
                "map_text": "",
            },
            SECTION_ADDRESSING: {
                "can_header": "7E5",
                "can_filter": "7ED",
                "init_extra": "ATST32",
            },
            SECTION_DISPLAY: {
                "unit": "%",
                "device_class": "battery",
                "state_class": "measurement",
                "expected_bytes": 4,
            },
            "remove": False,
        },
    )
    assert result["step_id"] == "custom_pids"

    # Add a brand new custom PID
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "__add__"}
    )
    assert result["step_id"] == "custom_pid_edit"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "Pack Voltage",
            "mode": "22",
            "query": "1E3B",
            "formula": "B(0,1)/4",
            SECTION_STRUCTURED: {"bix": 0, "len": 16, "mul": 1, "div": 4, "add": 0},
            SECTION_ADDRESSING: {"can_header": "7E5", "can_filter": "7ED"},
            SECTION_DISPLAY: {
                "unit": "V",
                "device_class": "voltage",
                "state_class": "measurement",
            },
            "remove": False,
        },
    )
    assert result["step_id"] == "custom_pids"

    # Delete charge-state PID
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "charge-state"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "pid_name": "Charge State",
            "mode": "22",
            "query": "1E3B",
            "remove": True,
        },
    )
    assert result["step_id"] == "custom_pids"

    # Apply changes and verify persisted profile
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "__apply__"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    saved_pids = {
        p["id"]: p for p in mock_config_entry.options[CONF_PROFILE]["custom_pids"]
    }
    assert "charge-state" not in saved_pids
    assert saved_pids["egolf-soc"]["name"] == "Battery SOC Updated"
    assert saved_pids["egolf-soc"]["fmt"]["nullmin"] == -1
    assert saved_pids["egolf-soc"]["fmt"]["nullmax"] == 105
    assert any(p["name"] == "Pack Voltage" for p in saved_pids.values())


@pytest.mark.usefixtures("mock_setup_entry")
async def test_custom_pids_select_deduplicates_ids(
    hass: HomeAssistant,
    mock_probe_adapter: MagicMock,
) -> None:
    """Duplicate CustomPid IDs from a profile are deduplicated in custom_pids_select."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    dup_pid = CustomPid(
        id="dup-1",
        name="SOC",
        mode="22",
        query="028C",
        fmt={"bix": 0, "len": 8},
    )
    dup_profile = ProfileConfig(standard_pids=[], custom_pids=[dup_pid, dup_pid])

    with (
        patch(
            "custom_components.elm327_obdii_ble.config_flow.fetch_wican_profiles",
            new=AsyncMock(return_value=SAMPLE_WICAN_PROFILES),
        ),
        patch(
            "custom_components.elm327_obdii_ble.config_flow.import_wican_profile",
            return_value=dup_profile,
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "__import_wican__"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"profile": "VW: e-Golf"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"standard_pids": []}
        )
        assert result["step_id"] == "custom_pids_select"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"custom_pids": ["dup-1"]}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(result["options"][CONF_PROFILE]["custom_pids"]) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_config_flow_helper_and_defensive_branches(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Cover remaining defensive validation and edge-case branches in config_flow."""
    # _is_valid_map_text: blank lines, valid lines, bad key, empty label
    assert _is_valid_map_text("\n0=Off\n\n1=On\n") is True
    assert _is_valid_map_text("abc=Off") is False
    assert _is_valid_map_text("0=   ") is False

    # _has_forbidden_init_extra: CR/LF injection & clean command
    assert _has_forbidden_init_extra("ATST32\nATH0") is True
    assert _has_forbidden_init_extra("ATST32;ATSP6") is False

    # FmtValidationError caught inside _validate_custom_pid_input
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.validate_fmt",
        side_effect=FmtValidationError("bad fmt"),
    ):
        errs, pid = _validate_custom_pid_input(
            {"pid_name": "X", "mode": "22", "query": "028C", "formula": "B(0)"},
            None,
        )
        assert errs == {"formula": "invalid_formula"}
        assert pid is None

    # ConfigFlow defensive branches: unknown vehicle choice, unknown WiCAN choice,
    # invalid year string, and retry repo fetch failure in obdb_year.
    flow = Elm327ObdiiConfigFlow()
    flow.hass = hass
    flow._address = TEST_ADDRESS

    res = await flow.async_step_vehicle({"profile": "unexpected_choice"})
    assert res["step_id"] == "standard_pids"

    res = await flow.async_step_wican({"profile": "missing_car_model"})
    assert res["step_id"] == "standard_pids"

    flow._obdb_selected_make = "Volkswagen"
    flow._obdb_selected_model = "e-Golf"
    flow._obdb_repo_default = None
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.fetch_obdb_repo_default_json",
        new=AsyncMock(return_value=None),
    ):
        res = await flow.async_step_obdb_year({"year": "not-an-int"})
    assert res["step_id"] == "vehicle"
    assert res["errors"] == {"base": "obdb_fetch_failed"}

    # Recover from error by selecting standard-only profile and completing flow.
    res = await flow.async_step_vehicle({"profile": "none"})
    assert res["step_id"] == "standard_pids"
    res = await flow.async_step_standard_pids({"standard_pids": ["FUEL_LEVEL"]})
    assert res["type"] is FlowResultType.CREATE_ENTRY

    # OptionsFlow defensive branches: entering custom_pid_edit directly with missing ID.
    mock_config_entry.add_to_hass(hass)
    opt_flow = Elm327ObdiiOptionsFlow()
    opt_flow.hass = hass
    opt_flow.handler = mock_config_entry.entry_id
    opt_flow._editing_pid_id = "nonexistent-id"
    res = await opt_flow.async_step_custom_pid_edit()
    assert res["step_id"] == "custom_pids"
