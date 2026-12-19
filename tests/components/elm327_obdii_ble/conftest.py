"""Fixtures for the ELM327 OBD-II BLE integration tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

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
from elm327_obdii import ConnectionTestResult, PollingState, PollResult
import pytest

from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_bluetooth

from . import (
    OBD_SERVICE_INFO,
    SAMPLE_PROFILE,
    TEST_ADDRESS,
    TEST_UNIQUE_ID,
    setup_integration,
)

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info


@pytest.fixture(autouse=True, scope="module")
def only_discover_this_domain() -> Generator[None]:
    """Only match Bluetooth discovery for elm327_obdii_ble during tests."""

    async def _filtered_matches(hass: HomeAssistant) -> list[Any]:
        matchers = await async_get_bluetooth(hass)
        return [matcher for matcher in matchers if matcher["domain"] == DOMAIN]

    with patch(
        "homeassistant.components.bluetooth.async_get_bluetooth",
        new=_filtered_matches,
    ):
        yield


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "custom_components.elm327_obdii_ble.async_setup_entry",
        return_value=True,
    ) as mock:
        yield mock


@pytest.fixture
def mock_poller() -> Generator[MagicMock]:
    """Mock the elm327_obdii Poller class used by the coordinator."""
    with patch(
        "custom_components.elm327_obdii_ble.coordinator.Poller",
    ) as poller_cls:
        poller = MagicMock()
        poller.is_connected = False

        def _connect(*_args: Any, **_kwargs: Any) -> bool:
            poller.is_connected = True
            return True

        def _disconnect() -> None:
            poller.is_connected = False

        poller.connect.side_effect = _connect
        poller.disconnect.side_effect = _disconnect
        poller.reset_state = MagicMock()
        poller.poll_once.return_value = PollResult(
            state=PollingState.CAR_ON,
            data={"FUEL_LEVEL": 64.5, "egolf-soc": 82.0, "charge-state": "Charging"},
            any_success=True,
            voltage=14.2,
        )
        poller.scan_supported_standard_pids.return_value = [
            "ENGINE_SPEED",
            "FUEL_LEVEL",
            "VEHICLE_SPEED",
        ]
        poller_cls.return_value = poller
        yield poller


@pytest.fixture
def mock_probe_adapter() -> Generator[MagicMock]:
    """Mock probe_adapter in the config flow."""
    with patch(
        "custom_components.elm327_obdii_ble.config_flow.probe_adapter",
        return_value=ConnectionTestResult(
            success=True,
            uuid_write=DEFAULT_UUID_WRITE,
            uuid_read=DEFAULT_UUID_READ,
            scanned_supported=["FUEL_LEVEL", "ENGINE_SPEED"],
        ),
    ) as mock:
        yield mock


@pytest.fixture
def mock_get_characteristics() -> Generator[AsyncMock]:
    """Mock async_get_characteristics in the config flow."""
    char_read = MagicMock()
    char_read.uuid = "0000ffe1-0000-1000-8000-00805f9b34fb"
    char_read.description = "Custom RX"
    char_read.properties = ["notify"]

    char_write = MagicMock()
    char_write.uuid = "0000ffe2-0000-1000-8000-00805f9b34fb"
    char_write.description = "Custom TX"
    char_write.properties = ["write"]

    with patch(
        "custom_components.elm327_obdii_ble.config_flow.async_get_characteristics",
        new=AsyncMock(return_value=[char_read, char_write]),
    ) as mock:
        yield mock


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a default ELM327 OBD-II BLE config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id="01TESTENTRY000000000000001",
        title="OBDII (EEFF)",
        unique_id=TEST_UNIQUE_ID,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_ATRV_SUPPORTED: True,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: SAMPLE_PROFILE.to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    enable_bluetooth: None,
    mock_config_entry: MockConfigEntry,
    mock_poller: MagicMock,
) -> MockConfigEntry:
    """Inject BLE service info and set up the config entry."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    await setup_integration(hass, mock_config_entry)
    return mock_config_entry
