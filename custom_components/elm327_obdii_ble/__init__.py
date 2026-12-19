"""Set up the ELM327 OBD-II BLE integration."""

from typing import Final

from bluetooth_data_tools import monotonic_time_coarse
from elm327_obdii import PollingState

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothReachabilityIntent,
    BluetoothScanningMode,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DEBOUNCE_COOLDOWN, DOMAIN, PLATFORMS
from .coordinator import Elm327ObdiiConfigEntry, Elm327ObdiiCoordinator

__all__ = ["Elm327ObdiiConfigEntry", "async_setup_entry", "async_unload_entry"]


async def async_setup_entry(hass: HomeAssistant, entry: Elm327ObdiiConfigEntry) -> bool:
    """Set up this integration from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    ble_device = bluetooth.async_ble_device_from_address(hass, address)
    if not ble_device:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={
                "address": address,
                "reason": bluetooth.async_address_reachability_diagnostics(
                    hass, address, BluetoothReachabilityIntent.CONNECTION
                ),
            },
        )

    coordinator = Elm327ObdiiCoordinator(hass, entry)
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _async_device_found(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: BluetoothChange,
    ) -> None:
        """Trigger an immediate refresh when an out-of-range adapter advertises."""
        if coordinator.polling_state != PollingState.OUT_OF_RANGE:
            return
        now = monotonic_time_coarse()
        if (now - coordinator.last_rediscovery_attempt) >= DEBOUNCE_COOLDOWN:
            coordinator.last_rediscovery_attempt = now
            entry.async_create_background_task(
                hass,
                coordinator.async_request_refresh(),
                "elm327_obdii_ble_rediscovery_refresh",
            )

    coordinator.register_bluetooth_unsub(
        bluetooth.async_register_callback(
            hass,
            _async_device_found,
            {"address": address},
            BluetoothScanningMode.ACTIVE,
        )
    )

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: Elm327ObdiiConfigEntry
) -> bool:
    """Handle removal of a config entry."""
    unloaded: Final = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded
