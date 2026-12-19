"""Polling coordinator for the ELM327 OBD-II BLE integration.

Thin wrapper around :class:`elm327_obdii.Poller`. Uses
:class:`DataUpdateCoordinator` with a dynamic ``update_interval`` that
adjusts based on the polling state machine (5s when driving, 300s when
parked, 3600s when out of range). A bluetooth callback registered in
``__init__.py`` triggers an immediate refresh when an out-of-range adapter
advertises, so polling resumes instantly when the device comes back in
range.
"""

from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any, override

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from elm327_obdii import Poller, PollerConfig, PollingState, PollResult, ProfileConfig

from homeassistant.components.bluetooth import (
    BluetoothReachabilityIntent,
    async_address_present,
    async_address_reachability_diagnostics,
    async_ble_device_from_address,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ATRV_SUPPORTED,
    CONF_GRACE_PERIOD,
    CONF_PROFILE,
    CONF_UUID_READ,
    CONF_UUID_WRITE,
    CONF_VOLTAGE_CHECK,
    CONF_VOLTAGE_OFF,
    CONF_VOLTAGE_ON,
    DEBOUNCE_COOLDOWN,
    DOMAIN,
    FAST_POLL_SECONDS,
    OUT_OF_RANGE_POLL_SECONDS,
    SLOW_POLL_SECONDS,
)

type Elm327ObdiiConfigEntry = ConfigEntry[Elm327ObdiiCoordinator]

_LOGGER = logging.getLogger(__name__)


class Elm327ObdiiCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Drives the library :class:`Poller` from HA's polling scheduler."""

    config_entry: Elm327ObdiiConfigEntry

    def __init__(self, hass: HomeAssistant, entry: Elm327ObdiiConfigEntry) -> None:
        """Initialize the coordinator and build the Poller from the config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=FAST_POLL_SECONDS),
        )
        self._poller = Poller(self._build_poller_config(entry))
        self._last_state: PollingState = PollingState.OUT_OF_RANGE
        self._voltage: float | None = None
        self._was_unavailable: bool = False
        self.last_rediscovery_attempt: float = -DEBOUNCE_COOLDOWN
        self._unsub_bluetooth: Callable[[], None] | None = None

    @staticmethod
    def _build_poller_config(entry: Elm327ObdiiConfigEntry) -> PollerConfig:
        """Map a config entry's data + options to a :class:`PollerConfig`."""
        opts = entry.options
        data = entry.data
        return PollerConfig(
            profile=ProfileConfig.from_dict(opts[CONF_PROFILE]),
            atrv_supported=data[CONF_ATRV_SUPPORTED],
            voltage_check_enabled=opts[CONF_VOLTAGE_CHECK],
            voltage_on=opts[CONF_VOLTAGE_ON],
            voltage_off=opts[CONF_VOLTAGE_OFF],
            grace_seconds=int(opts[CONF_GRACE_PERIOD]),
        )

    @property
    def polling_state(self) -> PollingState:
        """Last known vehicle polling state."""
        return self._last_state

    @property
    def voltage(self) -> float | None:
        """Last measured 12V battery voltage (from AT RV), or None."""
        return self._voltage

    @property
    def address(self) -> str:
        """The BLE address of the adapter."""
        return str(self.config_entry.data[CONF_ADDRESS])

    @property
    def is_connected(self) -> bool:
        """Return True if the underlying BLE transport is connected."""
        return self._poller.is_connected

    def register_bluetooth_unsub(self, unsub: Callable[[], None]) -> None:
        """Store the Bluetooth callback unsubscribe handle for clean shutdown."""
        self._unsub_bluetooth = unsub

    @override
    async def async_shutdown(self) -> None:
        """Unsubscribe Bluetooth callbacks, cancel refreshes, and disconnect BLE."""
        if self._unsub_bluetooth is not None:
            self._unsub_bluetooth()
            self._unsub_bluetooth = None
        await super().async_shutdown()
        await self.hass.async_add_executor_job(self.disconnect)

    def disconnect(self) -> None:
        """Close the BLE connection from an executor pool thread."""
        self._poller.disconnect()

    def _reset_out_of_range(self) -> None:
        """Executor-thread helper: disconnect and clear state when out of range."""
        self._poller.disconnect()
        self._poller.reset_state()

    def _mark_out_of_range(self, address: str, message: str) -> None:
        """Update state, interval, and availability log when adapter is unreachable."""
        self._last_state = PollingState.OUT_OF_RANGE
        self._voltage = None
        self._update_interval_for(PollingState.OUT_OF_RANGE)
        if not self._was_unavailable:
            _LOGGER.warning("ELM327 adapter at %s %s", address, message)
            self._was_unavailable = True

    async def async_scan_supported_standard_pids(self) -> list[str]:
        """Live-scan the ECU for supported Mode 01 PIDs.

        Used by the options flow's standard-PID picker. Raises
        :class:`HomeAssistantError` with a translation key if the adapter is
        out of range or cannot connect.
        """
        address = self.address
        if not self._poller.is_connected:
            ble_device = async_ble_device_from_address(self.hass, address)
            if ble_device is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="adapter_out_of_range"
                )
            connected = await self.hass.async_add_executor_job(
                self._connect, ble_device
            )
            if not connected:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="connect_failed_scan"
                )
        try:
            return await self.hass.async_add_executor_job(
                self._poller.scan_supported_standard_pids
            )
        except RuntimeError, BleakError, TimeoutError, OSError, ConnectionError:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="connect_failed_scan"
            ) from None

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Run one polling cycle."""
        address = self.address
        ble_device: BLEDevice | None = None

        # Only query Bluetooth advertisement presence when disconnected;
        # BLE adapters stop advertising while actively connected.
        if not self._poller.is_connected:
            if not async_address_present(self.hass, address, connectable=True):
                await self.hass.async_add_executor_job(self._reset_out_of_range)
                self._mark_out_of_range(address, "is out of range")
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="device_out_of_range"
                )

            ble_device = async_ble_device_from_address(self.hass, address)
            if ble_device is None:
                await self.hass.async_add_executor_job(self._reset_out_of_range)
                self._mark_out_of_range(address, "was not found")
                reason = async_address_reachability_diagnostics(
                    self.hass, address, BluetoothReachabilityIntent.CONNECTION
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="device_not_found",
                    translation_placeholders={"address": address, "reason": reason},
                )

        result: PollResult | None = await self.hass.async_add_executor_job(
            self._polled_cycle, ble_device
        )

        if result is None or (not result.any_success and not self._poller.is_connected):
            await self.hass.async_add_executor_job(self._reset_out_of_range)
            self._mark_out_of_range(address, "became unavailable")
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="polling_failed"
            )

        if self._was_unavailable:
            _LOGGER.info("ELM327 adapter at %s is back online", address)
            self._was_unavailable = False

        self._last_state = result.state
        if result.voltage is not None:
            self._voltage = result.voltage
        elif not (
            self.config_entry.data[CONF_ATRV_SUPPORTED]
            and self.config_entry.options[CONF_VOLTAGE_CHECK]
        ):
            self._voltage = None

        _LOGGER.debug(
            "%s: Poll result — state=%s, voltage=%s, any_success=%s, data_keys=%s",
            address,
            result.state.value,
            result.voltage,
            result.any_success,
            list(result.data.keys()) if result.data else [],
        )

        self._update_interval_for(result.state)

        # Free BLE proxy slots and let the adapter sleep while parked.
        if result.state == PollingState.CAR_OFF:
            await self.hass.async_add_executor_job(self.disconnect)

        existing_data = self.data_or_none or {}
        if not result.any_success and result.state in (
            PollingState.CAR_OFF,
            PollingState.GRACE_PERIOD,
        ):
            return existing_data
        return {**existing_data, **result.data}

    def _update_interval_for(self, state: PollingState) -> None:
        """Map the polling state to the matching ``update_interval``."""
        if state == PollingState.CAR_OFF:
            self.update_interval = timedelta(seconds=SLOW_POLL_SECONDS)
        elif state == PollingState.OUT_OF_RANGE:
            self.update_interval = timedelta(seconds=OUT_OF_RANGE_POLL_SECONDS)
        else:
            self.update_interval = timedelta(seconds=FAST_POLL_SECONDS)

    def _connect(self, ble_dev: BLEDevice) -> bool:
        """Executor-thread helper: open the BLE connection if not already."""
        uuid_write = self.config_entry.data[CONF_UUID_WRITE]
        uuid_read = self.config_entry.data[CONF_UUID_READ]
        _LOGGER.debug(
            "%s: Connecting (uuid_write=%s, uuid_read=%s)",
            self.address,
            uuid_write,
            uuid_read,
        )
        connected = self._poller.connect(ble_dev, self.hass.loop, uuid_write, uuid_read)
        _LOGGER.debug("%s: Connect result=%s", self.address, connected)
        return connected

    def _polled_cycle(self, ble_dev: BLEDevice | None) -> PollResult | None:
        """Executor-thread helper: ensure connected, then run one poll."""
        if not self._poller.is_connected:
            if ble_dev is None or not self._connect(ble_dev):
                _LOGGER.debug(
                    "%s: Poll cycle skipped — connect failed",
                    self.address,
                )
                return None
        return self._poller.poll_once()
