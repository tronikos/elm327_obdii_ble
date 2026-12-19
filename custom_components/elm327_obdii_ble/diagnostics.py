"""Diagnostics support for the ELM327 OBD-II BLE integration."""

from typing import Any

from elm327_obdii import ProfileConfig

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_PROFILE
from .coordinator import Elm327ObdiiConfigEntry, Elm327ObdiiCoordinator

ENTRY_TO_REDACT = frozenset({"address", "discovery_keys", "title", "unique_id"})
SERVICE_INFO_TO_REDACT = frozenset(
    {"address", "advertisement", "device", "name", "source"}
)
_SENSITIVE_DATA_TOKENS = (
    "gps",
    "imei",
    "latitude",
    "location",
    "longitude",
    "serial",
    "vehicle_id",
    "vin",
)


def _is_sensitive_label(label: str) -> bool:
    """Return True if a PID key or display name likely contains PII."""
    lower = label.lower()
    return any(token in lower for token in _SENSITIVE_DATA_TOKENS)


def _sensitive_data_keys(
    entry: Elm327ObdiiConfigEntry, data: dict[str, Any] | None
) -> set[str]:
    """Identify coordinator data keys that may hold VINs or other sensitive info."""
    keys: set[str] = set()
    if data:
        keys.update(key for key in data if _is_sensitive_label(key))
    raw_profile = entry.options.get(CONF_PROFILE)
    if isinstance(raw_profile, dict):
        profile = ProfileConfig.from_dict(raw_profile)
        for pid in profile.custom_pids:
            if _is_sensitive_label(pid.id) or _is_sensitive_label(pid.name):
                keys.add(pid.id)
    return keys


def _coordinator_diagnostics(
    entry: Elm327ObdiiConfigEntry, coordinator: Elm327ObdiiCoordinator
) -> dict[str, Any]:
    """Snapshot coordinator state for diagnostics with sensitive values redacted."""
    data = coordinator.data_or_none
    redact_keys = _sensitive_data_keys(entry, data)
    return {
        "polling_state": coordinator.polling_state.value,
        "is_connected": coordinator.is_connected,
        "voltage": coordinator.voltage,
        "last_update_success": coordinator.last_update_success,
        "last_exception": (
            repr(coordinator.last_exception) if coordinator.last_exception else None
        ),
        "update_interval_seconds": (
            coordinator.update_interval.total_seconds()
            if coordinator.update_interval
            else None
        ),
        "data": async_redact_data(data, redact_keys) if data is not None else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: Elm327ObdiiConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    service_info = bluetooth.async_last_service_info(
        hass, coordinator.address, connectable=True
    )
    return {
        "entry": async_redact_data(entry.as_dict(), ENTRY_TO_REDACT),
        "service_info": async_redact_data(
            service_info.as_dict() if service_info else None,
            SERVICE_INFO_TO_REDACT,
        ),
        "coordinator": _coordinator_diagnostics(entry, coordinator),
    }
