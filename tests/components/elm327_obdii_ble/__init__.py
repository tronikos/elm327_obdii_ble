"""Test helpers and shared constants for ELM327 OBD-II BLE."""

from time import monotonic
from typing import Any

from elm327_obdii import CustomPid, ProfileConfig

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
)

TEST_ADDRESS = "AA:BB:CC:DD:EE:FF"
TEST_UNIQUE_ID = format_mac(TEST_ADDRESS)
TEST_ADDRESS_2 = "11:22:33:44:55:66"
TEST_UNIQUE_ID_2 = format_mac(TEST_ADDRESS_2)


def make_service_info(
    address: str = TEST_ADDRESS,
    name: str = "OBDII",
    *,
    connectable: bool = True,
    service_uuids: list[str] | None = None,
) -> BluetoothServiceInfoBleak:
    """Build a BluetoothServiceInfoBleak for tests."""
    device = generate_ble_device(address, name)
    advertisement = generate_advertisement_data(
        local_name=name, service_uuids=service_uuids or []
    )
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-60,
        manufacturer_data=advertisement.manufacturer_data,
        service_data=advertisement.service_data,
        service_uuids=advertisement.service_uuids,
        source="local",
        device=device,
        advertisement=advertisement,
        connectable=connectable,
        time=monotonic(),
        tx_power=advertisement.tx_power,
    )


OBD_SERVICE_INFO = make_service_info(TEST_ADDRESS, "OBDII")
OBD_SERVICE_INFO_2 = make_service_info(TEST_ADDRESS_2, "ELM327-2")

SAMPLE_CUSTOM_PID = CustomPid(
    id="egolf-soc",
    name="Battery SOC",
    mode="22",
    query="028C",
    fmt={"bix": 0, "len": 8, "div": 2.5, "nullmin": -1, "nullmax": 105},
    can_header="7E5",
    can_filter="7ED",
    unit="%",
    device_class="battery",
    state_class="measurement",
    min_value=0.0,
    max_value=100.0,
    source="import:obdb:Volkswagen:e-Golf",
)

SAMPLE_ENUM_PID = CustomPid(
    id="charge-state",
    name="Charge State",
    mode="22",
    query="1E3B",
    fmt={"bix": 0, "len": 8, "map": {"0": "Idle", "1": "Charging", "2": "Idle"}},
    can_header="7E5",
    can_filter="7ED",
    source="manual",
)

SAMPLE_PROFILE = ProfileConfig(
    standard_pids=["FUEL_LEVEL"],
    custom_pids=[SAMPLE_CUSTOM_PID, SAMPLE_ENUM_PID],
)

SAMPLE_WICAN_PROFILES: dict[str, dict[str, Any]] = {
    "VW: e-Golf": {
        "car_model": "VW: e-Golf",
        "init": "ATSP6;",
        "pids": [
            {
                "pid": "22028C1",
                "pid_init": "ATSH7E5;ATCRA7ED;",
                "parameters": [
                    {
                        "name": "SOC BMS",
                        "expression": "B4/2.5",
                        "unit": "%",
                        "class": "battery",
                    }
                ],
            }
        ],
    }
}

SAMPLE_OBDB_VEHICLES: dict[tuple[str, str], str] = {
    ("Volkswagen", "e-Golf"): "Volkswagen-e-Golf",
    ("Hyundai", "IONIQ 5"): "Hyundai-IONIQ-5",
}

SAMPLE_OBDB_REPO_DEFAULT: dict[str, Any] = {
    "commands": [
        {
            "hdr": "7E5",
            "rax": "7ED",
            "cmd": {"22": "028C"},
            "filter": {"years": [2019, 2020]},
            "signals": [
                {
                    "id": "EGOLF_SOC",
                    "name": "Battery SOC",
                    "suggestedMetric": "stateOfCharge",
                    "fmt": {"bix": 0, "len": 8, "div": 2.5, "unit": "percent"},
                }
            ],
        }
    ]
}


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add the config entry to Home Assistant and set it up."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
