"""Sensor platform for the ELM327 OBD-II BLE integration."""

import logging
import math
from typing import Any, Final, override

from elm327_obdii import (
    CustomPid,
    PollingState,
    ProfileConfig,
    format_sensor_value,
    get_list_of_units,
    get_standard_command,
    propose_device_class,
    propose_icon,
    propose_state_class,
)

from homeassistant.components.sensor import (
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
    NON_NUMERIC_DEVICE_CLASSES,
    STATE_CLASS_UNITS,
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfElectricPotential
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import slugify
from homeassistant.util.enum import try_parse_enum

from .const import CONF_ATRV_SUPPORTED, CONF_PROFILE
from .coordinator import Elm327ObdiiConfigEntry, Elm327ObdiiCoordinator
from .entity import Elm327ObdiiEntity

PARALLEL_UPDATES: Final[int] = 0

_LOGGER = logging.getLogger(__name__)

_ADAPTER_STATE_OPTIONS = [
    PollingState.OUT_OF_RANGE.value,
    PollingState.CAR_OFF.value,
    PollingState.GRACE_PERIOD.value,
    PollingState.CAR_ON.value,
]

_VOLTAGE_UNIT_ALIASES = frozenset({"v", "volt", "volts"})


def _validated_sensor_classes(
    device_class: SensorDeviceClass | None,
    state_class: SensorStateClass | None,
    unit: str | None,
) -> tuple[SensorDeviceClass | None, SensorStateClass | None]:
    """Drop device_class or state_class values that violate HA sensor rules."""
    if (
        device_class is not None
        and (allowed_units := DEVICE_CLASS_UNITS.get(device_class)) is not None
        and unit not in allowed_units
    ):
        device_class = None

    if (
        device_class is not None
        and state_class is not None
        and (allowed_state_classes := DEVICE_CLASS_STATE_CLASSES.get(device_class))
        is not None
        and state_class not in allowed_state_classes
    ):
        state_class = None

    if (
        state_class is not None
        and (allowed_sc_units := STATE_CLASS_UNITS.get(state_class)) is not None
        and unit not in allowed_sc_units
    ):
        state_class = None

    return device_class, state_class


def _is_multi_value_command(command: Any, units: list[str]) -> bool:
    """Return True if a standard Mode 01 command returns multiple values."""
    resolver = getattr(command, "resolver", None)
    return len(units) > 1 or type(resolver).__name__ == "MultiFormula"


def _is_finite_number(value: Any) -> bool:
    """Return True if ``value`` is a finite int or float (excluding bool)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Elm327ObdiiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Instantiate sensors from the stored profile and clean up orphans."""
    coordinator = entry.runtime_data

    profile = ProfileConfig.from_dict(entry.options[CONF_PROFILE])
    uid_prefix = entry.unique_id or entry.entry_id
    atrv_supported = bool(entry.data.get(CONF_ATRV_SUPPORTED, True))

    active_standard_keys = {slugify(name) for name in profile.standard_pids}
    active_custom_ids = {pid.id for pid in profile.custom_pids}

    ent_reg = er.async_get(hass)
    existing_entries = er.async_entries_for_config_entry(ent_reg, entry.entry_id)

    prefix_std = f"{uid_prefix}-std-"
    prefix_custom = f"{uid_prefix}-custom-"
    voltage_uid = f"{uid_prefix}-battery-voltage"

    for reg_entry in existing_entries:
        if reg_entry.domain != "sensor":
            continue
        uid = reg_entry.unique_id
        if uid.startswith(prefix_std):
            key = uid[len(prefix_std) :]
            if key not in active_standard_keys:
                _LOGGER.info(
                    "Removing orphaned standard sensor: %s", reg_entry.entity_id
                )
                ent_reg.async_remove(reg_entry.entity_id)
        elif uid.startswith(prefix_custom):
            pid_id = uid[len(prefix_custom) :]
            if pid_id not in active_custom_ids:
                _LOGGER.info("Removing orphaned custom sensor: %s", reg_entry.entity_id)
                ent_reg.async_remove(reg_entry.entity_id)
        elif uid == voltage_uid and not atrv_supported:
            _LOGGER.info(
                "Removing unsupported battery voltage sensor: %s", reg_entry.entity_id
            )
            ent_reg.async_remove(reg_entry.entity_id)

    entities: list[SensorEntity] = []

    seen_std: set[str] = set()
    for name in profile.standard_pids:
        command = get_standard_command(name)
        if command is None:
            _LOGGER.warning(
                "Standard PID %s not in obdii registry - skipping entity", name
            )
            continue
        std_key = slugify(command.name)
        if std_key in seen_std:
            continue
        seen_std.add(std_key)
        entities.append(Elm327ObdiiStandardSensor(coordinator, name, command))

    seen_custom: set[str] = set()
    for pid in profile.custom_pids:
        if pid.id in seen_custom:
            continue
        seen_custom.add(pid.id)
        entities.append(Elm327ObdiiCustomSensor(coordinator, pid))

    entities.append(Elm327ObdiiStateSensor(coordinator))
    if atrv_supported:
        entities.append(Elm327ObdiiVoltageSensor(coordinator))

    async_add_entities(entities)


class _Elm327RestoredSensor(Elm327ObdiiEntity, RestoreSensor):
    """Base for OBD-II sensors that restore their last value across restarts."""

    def __init__(self, coordinator: Elm327ObdiiCoordinator) -> None:
        """Initialize restoration state."""
        super().__init__(coordinator)
        self._restored_value: StateType = None

    def _accept_restored_value(self, value: Any) -> StateType:
        """Validate a restored value against this entity's current metadata."""
        if value is None or isinstance(value, bool):
            return None
        if self.device_class is SensorDeviceClass.ENUM:
            if not isinstance(value, str):
                return None
            if self.options and value not in self.options:
                return None
            return value
        expects_numeric = (
            self.device_class is not None
            or self.state_class is not None
            or self.native_unit_of_measurement is not None
        )
        if expects_numeric:
            try:
                num = float(value)
            except TypeError, ValueError:
                return None
            return num if math.isfinite(num) else None
        if isinstance(value, (int, float)):
            return value if math.isfinite(value) else None
        if isinstance(value, str):
            return value
        return None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore last known sensor state when Home Assistant starts."""
        await super().async_added_to_hass()
        if (last_data := await self.async_get_last_sensor_data()) is not None:
            self._restored_value = self._accept_restored_value(last_data.native_value)


class Elm327ObdiiStandardSensor(_Elm327RestoredSensor):
    """Sensor for a standard Mode 01 PID."""

    def __init__(
        self,
        coordinator: Elm327ObdiiCoordinator,
        command_name: str,
        command: Any,
    ) -> None:
        """Initialize the standard sensor."""
        super().__init__(coordinator)
        uid_prefix = (
            coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        )
        self._command_name = command_name
        self._command = command
        self._attr_name = " ".join(command.name.replace("_", " ").split()).title()
        self._attr_unique_id = f"{uid_prefix}-std-{slugify(command.name)}"

        units = get_list_of_units(command)
        if _is_multi_value_command(command, units):
            # Multi-value Mode 01 PIDs are formatted as comma-separated strings;
            # HA forbids numeric unit/device_class/state_class on string states.
            self._attr_native_unit_of_measurement = None
            self._attr_device_class = None
            self._attr_state_class = None
            self._attr_icon = propose_icon(command) or "mdi:car"
        else:
            unit = units[0] if units else None
            self._attr_native_unit_of_measurement = unit

            dc = try_parse_enum(SensorDeviceClass, propose_device_class(command))
            sc = try_parse_enum(SensorStateClass, propose_state_class(command))
            dc, sc = _validated_sensor_classes(dc, sc, unit)

            self._attr_device_class = dc
            self._attr_state_class = sc

            # Only set a custom icon when no device_class is available -
            # HA auto-applies the correct icon based on device_class.
            if self._attr_device_class is None:
                self._attr_icon = propose_icon(command) or "mdi:car"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the coordinator's stored value, or the restored value."""
        data = self.coordinator.data_or_none
        if data is not None and (raw_value := data.get(self._command_name)) is not None:
            formatted = format_sensor_value(raw_value)
            if (
                isinstance(formatted, str)
                and self.device_class not in NON_NUMERIC_DEVICE_CLASSES
                and (
                    self.device_class is not None
                    or self.state_class is not None
                    or self.native_unit_of_measurement is not None
                )
            ):
                try:
                    num = float(formatted)
                except ValueError:
                    return None
                return num if math.isfinite(num) else None
            return formatted
        return self._restored_value


class Elm327ObdiiCustomSensor(_Elm327RestoredSensor):
    """Sensor for a custom PID."""

    def __init__(
        self,
        coordinator: Elm327ObdiiCoordinator,
        pid: CustomPid,
    ) -> None:
        """Initialize the custom sensor."""
        super().__init__(coordinator)
        uid_prefix = (
            coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        )
        self._pid = pid
        self._attr_name = pid.name
        self._attr_unique_id = f"{uid_prefix}-custom-{pid.id}"

        # Enumeration sensors (fmt.map) return strings, not numbers.
        is_enum = bool(pid.fmt.get("map")) if pid.fmt else False
        self._is_enum = is_enum

        raw_unit = pid.unit.strip() if isinstance(pid.unit, str) else ""
        unit: str | None = (
            None if (not raw_unit or raw_unit.lower() == "none") else raw_unit
        )

        if is_enum:
            self._attr_native_unit_of_measurement = None
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_state_class = None
            if pid.fmt and isinstance(pid.fmt.get("map"), dict):
                self._attr_options = sorted(
                    {str(val) for val in pid.fmt["map"].values()}
                )
        else:
            dc_name = pid.device_class
            if (
                dc_name == "battery"
                and unit is not None
                and unit.lower() in _VOLTAGE_UNIT_ALIASES
            ):
                dc: SensorDeviceClass | None = SensorDeviceClass.VOLTAGE
                unit = UnitOfElectricPotential.VOLT
            else:
                dc = try_parse_enum(SensorDeviceClass, dc_name)

            if dc in NON_NUMERIC_DEVICE_CLASSES:
                dc = None

            sc = try_parse_enum(SensorStateClass, pid.state_class)
            if sc is None and "ODOMETER" in pid.name.upper():
                sc = SensorStateClass.TOTAL_INCREASING

            dc, sc = _validated_sensor_classes(dc, sc, unit)

            self._attr_native_unit_of_measurement = unit
            self._attr_device_class = dc
            self._attr_state_class = sc

        extra_attrs: dict[str, float] = {}
        if pid.min_value is not None and _is_finite_number(pid.min_value):
            extra_attrs["min_value"] = pid.min_value
        if pid.max_value is not None and _is_finite_number(pid.max_value):
            extra_attrs["max_value"] = pid.max_value
        if extra_attrs:
            self._attr_extra_state_attributes = extra_attrs

    @property
    @override
    def native_value(self) -> StateType:
        """Return the value computed by the fmt evaluator, or the restored value."""
        data = self.coordinator.data_or_none
        if data is None or (value := data.get(self._pid.id)) is None:
            return self._restored_value

        if self._is_enum:
            if not isinstance(value, str):
                return None
            if self.options and value not in self.options:
                return None
            return value

        if isinstance(value, bool):
            return None
        try:
            num = float(value)
        except TypeError, ValueError:
            return None
        return num if math.isfinite(num) else None


class Elm327ObdiiStateSensor(Elm327ObdiiEntity, SensorEntity):
    """Diagnostic sensor tracking the adapter's polling state machine."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = _ADAPTER_STATE_OPTIONS
    _attr_translation_key = "adapter_state"
    _attr_icon = "mdi:car-connected"

    def __init__(self, coordinator: Elm327ObdiiCoordinator) -> None:
        """Initialize the state sensor."""
        super().__init__(coordinator)
        uid_prefix = (
            coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        )
        self._attr_unique_id = f"{uid_prefix}-adapter-state"

    @property
    @override
    def native_value(self) -> str:
        """Return the current polling state."""
        return self.coordinator.polling_state.value


class Elm327ObdiiVoltageSensor(Elm327ObdiiEntity, SensorEntity):
    """Diagnostic sensor for the 12V battery voltage (from AT RV)."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_translation_key = "battery_voltage"
    _attr_icon = "mdi:car-battery"

    def __init__(self, coordinator: Elm327ObdiiCoordinator) -> None:
        """Initialize the voltage sensor."""
        super().__init__(coordinator)
        uid_prefix = (
            coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        )
        self._attr_unique_id = f"{uid_prefix}-battery-voltage"

    @property
    @override
    def available(self) -> bool:
        """Go unavailable when there is no voltage reading."""
        return self.coordinator.voltage is not None

    @property
    @override
    def native_value(self) -> StateType:
        """Return the last measured battery voltage."""
        return self.coordinator.voltage
