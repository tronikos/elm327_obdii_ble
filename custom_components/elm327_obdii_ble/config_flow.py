"""Config flow for the ELM327 OBD-II BLE integration."""

import copy
import logging
import re
from typing import Any, override
import uuid

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bluetooth_data_tools import human_readable_name
from elm327_obdii import (
    RECOMMENDED_DEFAULTS,
    ConnectionTestResult,
    CustomPid,
    FmtValidationError,
    ProfileConfig,
    all_known_standard_pid_names,
    as_float,
    async_get_characteristics,
    empty_form_defaults,
    extract_obdb_model_years,
    fetch_obdb_repo_default_json,
    fetch_obdb_vehicles,
    fetch_wican_profiles,
    form_input_to_fmt_from_hybrid,
    get_standard_command,
    import_obdb_profile,
    import_wican_profile,
    is_hex,
    pid_to_form_defaults,
    probe_adapter,
    standard_pid_options,
    user_input_to_form_defaults,
    validate_fmt,
)
import probatio

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import SectionConfig, section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import SelectOptionDict

from .const import (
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
from .coordinator import Elm327ObdiiConfigEntry

_LOGGER = logging.getLogger(__name__)

_KEEP_PROFILE = "__keep__"
_NO_PROFILE = "none"
_IMPORT_WICAN = "__import_wican__"
_IMPORT_OBDB = "__import_obdb__"
_ACTION_BACK = "__back__"
_ACTION_ADD = "__add__"
_ACTION_APPLY = "__apply__"

SECTION_STRUCTURED = "structured"
SECTION_ADDRESSING = "addressing"
SECTION_DISPLAY = "display"

_FORBIDDEN_INIT_CMDS = frozenset({"ATH0", "ATS0"})
_INT_KEY_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")


def _format_device_name(name: str | None, address: str) -> str:
    """Format a BLE device name safely without crashing on None or empty names."""
    clean_name = (name or "").strip()
    if clean_name and clean_name.upper() != address.upper():
        return human_readable_name(None, clean_name, address)
    return human_readable_name(None, "ELM327", address)


def _device_class_options() -> list[SelectOptionDict]:
    """Build the device_class dropdown options, with a leading 'None'."""
    return [SelectOptionDict(value="", label="None")] + [
        SelectOptionDict(
            value=dc.value,
            label=dc.name.replace("_", " ").title(),
        )
        for dc in SensorDeviceClass
    ]


def _state_class_options() -> list[SelectOptionDict]:
    """Build the state_class dropdown options, with a leading 'None'."""
    return [SelectOptionDict(value="", label="None")] + [
        SelectOptionDict(
            value=sc.value,
            label=sc.name.replace("_", " ").title(),
        )
        for sc in SensorStateClass
    ]


def _build_standard_pids_schema(
    candidate_names: list[str], preselect: list[str]
) -> probatio.Schema:
    """Build the shared standard Mode 01 PID multiselect schema."""
    options = [
        SelectOptionDict(value=opt["value"], label=opt["label"])
        for opt in standard_pid_options(candidate_names)
    ]
    return probatio.Schema(
        {
            probatio.Required(
                "standard_pids", default=preselect
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    multiple=True,
                )
            )
        }
    )


def _select_characteristic_defaults(
    characteristics: list[BleakGATTCharacteristic],
    current_read: str,
    current_write: str,
) -> tuple[str, str]:
    """Choose valid default RX/TX UUIDs that exist in ``characteristics``."""
    uuids = [char.uuid for char in characteristics]
    lower_map = {u.lower(): u for u in uuids}

    read_default = lower_map.get(current_read.lower())
    if read_default is None:
        read_default = next(
            (
                char.uuid
                for char in characteristics
                if "notify" in char.properties or "indicate" in char.properties
            ),
            uuids[0],
        )

    write_default = lower_map.get(current_write.lower())
    if write_default is None:
        write_default = next(
            (
                char.uuid
                for char in characteristics
                if "write" in char.properties
                or "write-without-response" in char.properties
            ),
            uuids[0],
        )

    return read_default, write_default


def _flatten_pid_input(user_input: dict[str, Any]) -> dict[str, Any]:
    """Flatten sectioned custom PID form input into a single dict."""
    flat: dict[str, Any] = {}
    for key, val in user_input.items():
        if isinstance(val, dict):
            flat.update(val)
        else:
            flat[key] = val
    return flat


def _is_valid_map_text(map_text: str) -> bool:
    """Return True if every non-blank line in ``map_text`` has ``int=label`` syntax."""
    for raw_line in map_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" not in line:
            return False
        key, _, value = line.partition("=")
        if not _INT_KEY_RE.fullmatch(key.strip()) or not value.strip():
            return False
    return True


def _has_forbidden_init_extra(init_extra: str) -> bool:
    """Return True if ``init_extra`` contains unsafe control chars or ATH0/ATS0."""
    if "\r" in init_extra or "\n" in init_extra:
        return True
    for raw_cmd in init_extra.split(";"):
        norm = "".join(raw_cmd.split()).upper()
        if norm in _FORBIDDEN_INIT_CMDS:
            return True
    return False


def _validate_custom_pid_input(
    flat_input: dict[str, Any],
    existing: CustomPid | None,
) -> tuple[dict[str, str], CustomPid | None]:
    """Validate flattened custom PID form input and construct a :class:`CustomPid`."""
    errors: dict[str, str] = {}

    pid_name = (flat_input.get("pid_name") or "").strip()
    if not pid_name:
        errors["pid_name"] = "invalid_name"

    mode = (flat_input.get("mode") or "").strip().upper()
    query = (flat_input.get("query") or "").strip().upper()
    if not is_hex(mode) or len(mode) != 2:
        errors["mode"] = "invalid_hex"
    if not is_hex(query):
        errors["query"] = "invalid_hex"

    can_header = (flat_input.get("can_header") or "").strip().upper()
    can_filter = (flat_input.get("can_filter") or "").strip().upper()
    init_extra = (flat_input.get("init_extra") or "").strip()
    if (can_header and (not is_hex(can_header) or not 3 <= len(can_header) <= 8)) or (
        can_filter and (not is_hex(can_filter) or not 3 <= len(can_filter) <= 8)
    ):
        errors[SECTION_ADDRESSING] = "invalid_hex"
    elif init_extra and _has_forbidden_init_extra(init_extra):
        errors[SECTION_ADDRESSING] = "invalid_init_extra"

    map_text = (flat_input.get("map_text") or "").strip()
    if map_text and not _is_valid_map_text(map_text):
        errors[SECTION_STRUCTURED] = "invalid_map"

    fmt = form_input_to_fmt_from_hybrid(
        flat_input, existing_fmt=existing.fmt if existing is not None else None
    )
    if fmt is None:
        errors["formula"] = "invalid_formula"
    else:
        try:
            validate_fmt(fmt)
        except FmtValidationError as err:
            errors["formula"] = "invalid_formula"
            _LOGGER.debug("fmt validation failed: %s", err)

    if errors or fmt is None:
        return errors, None

    pid_id = existing.id if existing is not None else uuid.uuid4().hex
    pid = CustomPid(
        id=pid_id,
        name=pid_name,
        mode=mode,
        query=query,
        fmt=fmt,
        can_header=can_header or None,
        can_filter=can_filter or None,
        init_extra=init_extra or None,
        unit=(flat_input.get("unit") or "").strip() or None,
        device_class=flat_input.get("device_class") or None,
        state_class=flat_input.get("state_class") or None,
        min_value=as_float(flat_input.get("min_value")),
        max_value=as_float(flat_input.get("max_value")),
        expected_bytes=int(flat_input.get("expected_bytes") or 0),
        model_years=existing.model_years if existing is not None else None,
        source=existing.source if existing is not None else "manual",
    )
    return errors, pid


def _build_custom_pid_schema(
    defaults: dict[str, Any],
    *,
    expand_structured: bool = False,
    expand_addressing: bool = False,
) -> probatio.Schema:
    """Build the sectioned schema for adding or editing a custom PID."""
    return probatio.Schema(
        {
            probatio.Required(
                "pid_name", default=defaults["pid_name"]
            ): selector.TextSelector(),
            probatio.Required(
                "mode", default=defaults["mode"]
            ): selector.TextSelector(),
            probatio.Required(
                "query", default=defaults["query"]
            ): selector.TextSelector(),
            probatio.Optional(
                "formula", default=defaults["formula"]
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            probatio.Optional(SECTION_STRUCTURED): section(
                probatio.Schema(
                    {
                        probatio.Optional(
                            "bix", default=defaults["bix"]
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0,
                                max=512,
                                step=1,
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "len", default=defaults["len"]
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=1,
                                max=64,
                                step=1,
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional("sign", default=defaults["sign"]): bool,
                        probatio.Optional("blsb", default=defaults["blsb"]): bool,
                        probatio.Optional(
                            "mul", default=defaults["mul"]
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "div", default=defaults["div"]
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "add", default=defaults["add"]
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "min",
                            description={"suggested_value": defaults["min"]},
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "max",
                            description={"suggested_value": defaults["max"]},
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "map_text", default=defaults["map_text"]
                        ): selector.TextSelector(
                            selector.TextSelectorConfig(multiline=True)
                        ),
                    }
                ),
                SectionConfig(collapsed=not expand_structured),
            ),
            probatio.Optional(SECTION_ADDRESSING): section(
                probatio.Schema(
                    {
                        probatio.Optional(
                            "can_header", default=defaults["can_header"]
                        ): selector.TextSelector(),
                        probatio.Optional(
                            "can_filter", default=defaults["can_filter"]
                        ): selector.TextSelector(),
                        probatio.Optional(
                            "init_extra", default=defaults["init_extra"]
                        ): selector.TextSelector(
                            selector.TextSelectorConfig(multiline=True)
                        ),
                    }
                ),
                SectionConfig(collapsed=not expand_addressing),
            ),
            probatio.Optional(SECTION_DISPLAY): section(
                probatio.Schema(
                    {
                        probatio.Optional(
                            "unit", default=defaults["unit"]
                        ): selector.TextSelector(),
                        probatio.Optional(
                            "device_class", default=defaults["device_class"] or ""
                        ): probatio.Any(
                            None,
                            selector.SelectSelector(
                                selector.SelectSelectorConfig(
                                    options=_device_class_options(),
                                    mode=selector.SelectSelectorMode.DROPDOWN,
                                )
                            ),
                        ),
                        probatio.Optional(
                            "state_class", default=defaults["state_class"] or ""
                        ): probatio.Any(
                            None,
                            selector.SelectSelector(
                                selector.SelectSelectorConfig(
                                    options=_state_class_options(),
                                    mode=selector.SelectSelectorMode.DROPDOWN,
                                )
                            ),
                        ),
                        probatio.Optional(
                            "min_value",
                            description={"suggested_value": defaults.get("min_value")},
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "max_value",
                            description={"suggested_value": defaults.get("max_value")},
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        probatio.Optional(
                            "expected_bytes",
                            default=defaults.get("expected_bytes", 0),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0,
                                max=64,
                                step=1,
                                mode=selector.NumberSelectorMode.BOX,
                                unit_of_measurement="bytes",
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=True),
            ),
            probatio.Optional("remove", default=False): bool,
        }
    )


class Elm327ObdiiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup and reconfiguration flows."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow state."""
        self._address: str | None = None
        self._title: str = "ELM327 OBD-II BLE"
        self.atrv_supported: bool = True
        self._uuid_read: str = DEFAULT_UUID_READ
        self._uuid_write: str = DEFAULT_UUID_WRITE
        self._discovered_characteristics: list[BleakGATTCharacteristic] = []
        self._profile_config: ProfileConfig = ProfileConfig()
        self._existing_profile: ProfileConfig | None = None
        self._selected_standard_pids: list[str] = []
        self._scanned_supported: list[str] | None = None
        self._wican_profiles: dict[str, dict[str, Any]] = {}
        self._obdb_vehicles: dict[tuple[str, str], str] = {}
        self._obdb_repo_default: dict[str, Any] | None = None
        self._obdb_selected_make: str = ""
        self._obdb_selected_model: str = ""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._wican_fetch_failed: bool = False
        self._obdb_fetch_failed: bool = False

    async def _test_connection(
        self,
        ble_device: BLEDevice,
        uuid_write: str | None = None,
        uuid_read: str | None = None,
    ) -> ConnectionTestResult:
        """Run the connection test in the executor pool."""
        return await self.hass.async_add_executor_job(
            probe_adapter,
            ble_device,
            self.hass.loop,
            uuid_write or DEFAULT_UUID_WRITE,
            uuid_read or DEFAULT_UUID_READ,
            5.0,
        )

    async def _probe_and_route(self, ble_device: BLEDevice) -> ConfigFlowResult:
        """Probe ``ble_device`` and route to manual UUID selection or vehicle setup."""
        result = await self._test_connection(
            ble_device, self._uuid_write, self._uuid_read
        )
        self._uuid_write = result.uuid_write
        self._uuid_read = result.uuid_read
        self._scanned_supported = result.scanned_supported

        if result.success is None:
            self._discovered_characteristics = await async_get_characteristics(
                ble_device
            )
            return await self.async_step_connection()

        self.atrv_supported = result.success
        return await self.async_step_vehicle()

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle bluetooth discovery and ask the user to confirm."""
        await self.async_set_unique_id(format_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self._title = _format_device_name(discovery_info.name, discovery_info.address)
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": self._title}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered ELM327 adapter and probe it on submit."""
        assert self._discovery_info is not None
        assert self._address is not None
        if user_input is None:
            self._set_confirm_only()
            return self.async_show_form(
                step_id="bluetooth_confirm",
                description_placeholders=self.context["title_placeholders"],
            )

        ble_device = async_ble_device_from_address(self.hass, self._address)
        if ble_device is None:
            return self.async_abort(reason="device_not_found")

        return await self._probe_and_route(ble_device)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Standard user setup step - pick a discovered BLE device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            # raise_on_progress=False: let explicit user setup override
            # an in-flight bluetooth discovery flow for the same device.
            await self.async_set_unique_id(
                format_mac(self._address), raise_on_progress=False
            )
            self._abort_if_unique_id_configured()
            ble_device = async_ble_device_from_address(self.hass, self._address)
            if not ble_device:
                errors["base"] = "device_not_found"
            else:
                self._title = _format_device_name(ble_device.name, self._address)
                return await self._probe_and_route(ble_device)

        current_ids = self._async_current_ids(include_ignore=False)
        devices = {
            dev.address: _format_device_name(dev.name, dev.address)
            for dev in async_discovered_service_info(self.hass)
            if format_mac(dev.address) not in current_ids
        }
        if not devices:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(devices)}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of adapter, GATT UUIDs, or vehicle profile."""
        reconfigure_entry = self._get_reconfigure_entry()
        current_address: str = reconfigure_entry.data[CONF_ADDRESS]
        if self._existing_profile is None:
            self._existing_profile = ProfileConfig.from_dict(
                reconfigure_entry.options[CONF_PROFILE]
            )
            self._address = current_address
            self._title = reconfigure_entry.title
            self._uuid_read = reconfigure_entry.data[CONF_UUID_READ]
            self._uuid_write = reconfigure_entry.data[CONF_UUID_WRITE]
            self.atrv_supported = reconfigure_entry.data[CONF_ATRV_SUPPORTED]

        errors: dict[str, str] = {}
        if user_input is not None:
            selected_address: str = user_input[CONF_ADDRESS]
            selected_uid = format_mac(selected_address)
            if selected_uid != reconfigure_entry.unique_id:
                await self.async_set_unique_id(selected_uid, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._uuid_read = DEFAULT_UUID_READ
                self._uuid_write = DEFAULT_UUID_WRITE
            ble_device = async_ble_device_from_address(self.hass, selected_address)
            if ble_device is None:
                errors["base"] = "device_not_found"
            else:
                self._address = selected_address
                if selected_uid != reconfigure_entry.unique_id:
                    self._title = _format_device_name(ble_device.name, selected_address)
                return await self._probe_and_route(ble_device)

        other_ids = {
            uid
            for uid in self._async_current_ids(include_ignore=False)
            if uid != reconfigure_entry.unique_id
        }
        devices: dict[str, str] = {current_address: reconfigure_entry.title}
        for dev in async_discovered_service_info(self.hass):
            if format_mac(dev.address) not in other_ids:
                devices[dev.address] = _format_device_name(dev.name, dev.address)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ADDRESS, default=current_address
                    ): probatio.In(devices)
                }
            ),
            errors=errors,
        )

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual UUID selection when auto-detection fails."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._uuid_write = user_input[CONF_UUID_WRITE]
            self._uuid_read = user_input[CONF_UUID_READ]

            assert self._address is not None
            ble_device = async_ble_device_from_address(self.hass, self._address)
            if ble_device is None:
                return self.async_abort(reason="device_not_found")

            result = await self._test_connection(
                ble_device, self._uuid_write, self._uuid_read
            )
            if result.success is None:
                errors["base"] = "cannot_connect"
            else:
                self.atrv_supported = result.success
                self._uuid_write = result.uuid_write
                self._uuid_read = result.uuid_read
                self._scanned_supported = result.scanned_supported
                return await self.async_step_vehicle()

        if not self._discovered_characteristics:
            return self.async_abort(reason="no_characteristics_found")

        read_default, write_default = _select_characteristic_defaults(
            self._discovered_characteristics, self._uuid_read, self._uuid_write
        )
        options: list[SelectOptionDict] = [
            SelectOptionDict(
                value=char.uuid,
                label=(
                    f"{char.description or 'Unknown Characteristic'} "
                    f"({char.uuid.split('-')[0]})"
                ),
            )
            for char in self._discovered_characteristics
        ]

        return self.async_show_form(
            step_id="connection",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_UUID_READ, default=read_default
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    ),
                    probatio.Required(
                        CONF_UUID_WRITE, default=write_default
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_vehicle(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose: keep existing (reconfigure), standard only, WiCAN, or OBDb."""
        errors: dict[str, str] = {}
        is_reconfigure = self.source == SOURCE_RECONFIGURE
        if user_input is not None:
            choice = user_input["profile"]

            if choice == _KEEP_PROFILE and self._existing_profile is not None:
                return await self._async_finish_entry(self._existing_profile)

            if choice == _NO_PROFILE:
                self._profile_config = ProfileConfig()
                return await self.async_step_standard_pids()

            if choice == _IMPORT_WICAN:
                return await self.async_step_wican()

            if choice == _IMPORT_OBDB:
                return await self.async_step_obdb_make()

            # Unknown choice — fall through to standard PIDs.
            self._profile_config = ProfileConfig()
            return await self.async_step_standard_pids()

        if self._wican_fetch_failed:
            errors["base"] = "wican_fetch_failed"
            self._wican_fetch_failed = False
        if self._obdb_fetch_failed:
            errors["base"] = "obdb_fetch_failed"
            self._obdb_fetch_failed = False

        options: list[SelectOptionDict] = []
        if is_reconfigure:
            options.append(
                SelectOptionDict(
                    value=_KEEP_PROFILE, label="Keep current vehicle profile"
                )
            )
        options.extend(
            [
                SelectOptionDict(
                    value=_NO_PROFILE, label="None / Standard OBD-II Only"
                ),
                SelectOptionDict(
                    value=_IMPORT_OBDB, label="Import from OBDb community..."
                ),
                SelectOptionDict(
                    value=_IMPORT_WICAN, label="Import from WiCAN repository..."
                ),
            ]
        )
        default_choice = _KEEP_PROFILE if is_reconfigure else _NO_PROFILE

        return self.async_show_form(
            step_id="vehicle",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "profile", default=default_choice
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_wican(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fetch WiCAN profiles and let the user pick one to import."""
        if user_input is not None:
            choice = user_input["profile"]
            if choice == _ACTION_BACK:
                return await self.async_step_vehicle()
            if choice in self._wican_profiles:
                self._profile_config = import_wican_profile(
                    self._wican_profiles[choice]
                )
            else:
                self._profile_config = ProfileConfig()
            return await self.async_step_standard_pids()

        if not self._wican_profiles:
            session = async_get_clientsession(self.hass)
            self._wican_profiles = await fetch_wican_profiles(session)

        if not self._wican_profiles:
            self._wican_fetch_failed = True
            return await self.async_step_vehicle()

        options: list[SelectOptionDict] = [
            SelectOptionDict(value=_ACTION_BACK, label="< Back to vehicle")
        ]
        profile_options = [
            SelectOptionDict(value=car_model, label=car_model)
            for car_model in sorted(self._wican_profiles)
        ]
        options.extend(profile_options)

        return self.async_show_form(
            step_id="wican",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "profile", default=profile_options[0]["value"]
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_obdb_make(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fetch OBDb vehicle catalog from GitHub and let the user pick a make."""
        if user_input is not None:
            if user_input["make"] == _ACTION_BACK:
                return await self.async_step_vehicle()
            self._obdb_selected_make = user_input["make"]
            return await self.async_step_obdb_model()

        if not self._obdb_vehicles:
            session = async_get_clientsession(self.hass)
            self._obdb_vehicles = await fetch_obdb_vehicles(session)

        if not self._obdb_vehicles:
            self._obdb_fetch_failed = True
            return await self.async_step_vehicle()

        makes = sorted({make for make, _ in self._obdb_vehicles})
        options: list[SelectOptionDict] = [
            SelectOptionDict(value=_ACTION_BACK, label="< Back to vehicle")
        ]
        make_options = [SelectOptionDict(value=m, label=m) for m in makes]
        options.extend(make_options)

        return self.async_show_form(
            step_id="obdb_make",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "make", default=make_options[0]["value"]
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_obdb_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a model within the selected make."""
        if user_input is not None:
            if user_input["model"] == _ACTION_BACK:
                return await self.async_step_obdb_make()
            self._obdb_selected_model = user_input["model"]
            return await self.async_step_obdb_year()

        make = self._obdb_selected_make
        models = sorted({m for (mk, m) in self._obdb_vehicles if mk == make})
        options: list[SelectOptionDict] = [
            SelectOptionDict(value=_ACTION_BACK, label="< Back to make")
        ]
        model_options = [SelectOptionDict(value=m, label=m) for m in models]
        options.extend(model_options)

        return self.async_show_form(
            step_id="obdb_model",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "model",
                        default=(
                            model_options[0]["value"] if model_options else _ACTION_BACK
                        ),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_obdb_year(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fetch vehicle signalset and let the user pick a model year."""
        make = self._obdb_selected_make
        model = self._obdb_selected_model
        repo = self._obdb_vehicles.get((make, model))

        if user_input is not None:
            year_str = user_input.get("year", "all")
            if year_str == _ACTION_BACK:
                self._obdb_repo_default = None
                return await self.async_step_obdb_model()
            try:
                selected_year = int(year_str) if year_str != "all" else None
            except ValueError:
                selected_year = None

            if self._obdb_repo_default is None:
                session = async_get_clientsession(self.hass)
                self._obdb_repo_default = await fetch_obdb_repo_default_json(
                    session, make, model, repo=repo
                )
            if self._obdb_repo_default is None:
                self._obdb_fetch_failed = True
                return await self.async_step_vehicle()

            self._profile_config = import_obdb_profile(
                repo_default=self._obdb_repo_default,
                selected_year=selected_year,
                make=make,
                model=model,
            )
            return await self.async_step_standard_pids()

        session = async_get_clientsession(self.hass)
        self._obdb_repo_default = await fetch_obdb_repo_default_json(
            session, make, model, repo=repo
        )
        if self._obdb_repo_default is None:
            self._obdb_fetch_failed = True
            return await self.async_step_vehicle()

        years = extract_obdb_model_years(self._obdb_repo_default)

        options: list[SelectOptionDict] = [
            SelectOptionDict(value=_ACTION_BACK, label="< Back to model"),
            SelectOptionDict(value="all", label="All years"),
            *(SelectOptionDict(value=str(y), label=str(y)) for y in years),
        ]

        return self.async_show_form(
            step_id="obdb_year",
            data_schema=probatio.Schema(
                {
                    probatio.Required("year", default="all"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
            description_placeholders={"vehicle": f"{make} {model}"},
        )

    async def async_step_standard_pids(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Multiselect standard Mode 01 PIDs."""
        if user_input is not None:
            self._selected_standard_pids = list(user_input["standard_pids"])
            return await self.async_step_custom_pids_select()

        candidate_names = self._scanned_supported or all_known_standard_pid_names()

        preselect_set = set(RECOMMENDED_DEFAULTS) | set(
            self._profile_config.standard_pids
        )
        preselect = [n for n in candidate_names if n in preselect_set]

        return self.async_show_form(
            step_id="standard_pids",
            data_schema=_build_standard_pids_schema(candidate_names, preselect),
        )

    async def async_step_custom_pids_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Multiselect which custom PIDs from the profile to enable."""
        if not self._profile_config.custom_pids:
            profile = ProfileConfig(
                standard_pids=list(self._selected_standard_pids),
                custom_pids=[],
            )
            return await self._async_finish_entry(profile)

        # Deduplicate imported custom PIDs by id to guarantee unique options/entities.
        unique_pids: list[CustomPid] = []
        seen_ids: set[str] = set()
        for pid in self._profile_config.custom_pids:
            if pid.id not in seen_ids:
                seen_ids.add(pid.id)
                unique_pids.append(pid)

        if user_input is not None:
            selected_ids = set(user_input["custom_pids"])
            selected_custom = [pid for pid in unique_pids if pid.id in selected_ids]
            profile = ProfileConfig(
                standard_pids=list(self._selected_standard_pids),
                custom_pids=selected_custom,
            )
            return await self._async_finish_entry(profile)

        sorted_pids = sorted(unique_pids, key=lambda p: p.name)
        options = [
            SelectOptionDict(
                value=pid.id,
                label=f"{pid.name} ({pid.mode} {pid.query})",
            )
            for pid in sorted_pids
        ]
        preselect = [pid.id for pid in sorted_pids]

        return self.async_show_form(
            step_id="custom_pids_select",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "custom_pids", default=preselect
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                            multiple=True,
                        )
                    )
                }
            ),
        )

    async def _async_migrate_reconfigure_registries(
        self,
        reconfigure_entry: ConfigEntry,
        new_unique_id: str,
    ) -> None:
        """Migrate entity unique IDs and device Bluetooth connection on adapter swap."""
        old_prefix = reconfigure_entry.unique_id or reconfigure_entry.entry_id
        if old_prefix != new_unique_id:
            ent_reg = er.async_get(self.hass)
            old_uid_prefix = f"{old_prefix}-"
            new_uid_prefix = f"{new_unique_id}-"

            @callback
            def _async_migrate_entity(
                entity_entry: er.RegistryEntry,
            ) -> dict[str, Any] | None:
                if not entity_entry.unique_id.startswith(old_uid_prefix):
                    return None
                new_uid = (
                    f"{new_uid_prefix}"
                    f"{entity_entry.unique_id.removeprefix(old_uid_prefix)}"
                )
                if (
                    ent_reg.async_get_entity_id(
                        entity_entry.domain, entity_entry.platform, new_uid
                    )
                    is not None
                ):
                    _LOGGER.warning(
                        "Skipping entity migration for %s: unique ID %s is already registered",
                        entity_entry.entity_id,
                        new_uid,
                    )
                    return None
                return {"new_unique_id": new_uid}

            await er.async_migrate_entries(
                self.hass, reconfigure_entry.entry_id, _async_migrate_entity
            )

        old_mac = format_mac(reconfigure_entry.data[CONF_ADDRESS])
        if old_mac != new_unique_id:
            dev_reg = dr.async_get(self.hass)
            old_device = dev_reg.async_get_device_by_connection(
                (dr.CONNECTION_BLUETOOTH, old_mac), reconfigure_entry.entry_id
            )
            if old_device is not None:
                if (
                    dev_reg.async_get_device_by_connection(
                        (dr.CONNECTION_BLUETOOTH, new_unique_id),
                        reconfigure_entry.entry_id,
                    )
                    is not None
                ):
                    _LOGGER.warning(
                        "Skipping device migration for %s: Bluetooth connection %s is already registered",
                        old_device.id,
                        new_unique_id,
                    )
                else:
                    dev_reg.async_update_device(
                        old_device.id,
                        new_connections={(dr.CONNECTION_BLUETOOTH, new_unique_id)},
                    )

    async def _async_finish_entry(self, profile: ProfileConfig) -> ConfigFlowResult:
        """Create or reconfigure the config entry with device data and profile."""
        assert self._address is not None
        data = {
            CONF_ADDRESS: self._address,
            CONF_ATRV_SUPPORTED: self.atrv_supported,
            CONF_UUID_READ: self._uuid_read,
            CONF_UUID_WRITE: self._uuid_write,
        }
        if self.source == SOURCE_RECONFIGURE:
            reconfigure_entry = self._get_reconfigure_entry()
            new_unique_id = format_mac(self._address)
            await self._async_migrate_reconfigure_registries(
                reconfigure_entry, new_unique_id
            )
            return self.async_update_reload_and_abort(
                reconfigure_entry,
                unique_id=new_unique_id,
                title=self._title,
                data=data,
                options={
                    **reconfigure_entry.options,
                    CONF_PROFILE: profile.to_dict(),
                },
            )

        return self.async_create_entry(
            title=self._title,
            data=data,
            options={
                CONF_PROFILE: profile.to_dict(),
                CONF_VOLTAGE_CHECK: True,
                CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
                CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
                CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
            },
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: Elm327ObdiiConfigEntry,
    ) -> OptionsFlowWithReload:
        """Create the options flow."""
        return Elm327ObdiiOptionsFlow()


class Elm327ObdiiOptionsFlow(OptionsFlowWithReload):
    """Handle options adjustment post-setup."""

    def __init__(self) -> None:
        """Initialize options flow state lazily from ``self.config_entry``."""
        self._initialized: bool = False
        self._options: dict[str, Any] = {}
        self._profile: ProfileConfig = ProfileConfig()
        self._staged_custom_pids: list[CustomPid] | None = None
        self._editing_pid_id: str | None = None
        self._dirty: bool = False

    def _ensure_initialized(self) -> None:
        """Load a deep copy of current options once ``self.config_entry`` is ready."""
        if not self._initialized:
            self._options = copy.deepcopy(dict(self.config_entry.options))
            self._profile = ProfileConfig.from_dict(self._options[CONF_PROFILE])
            self._initialized = True

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the main options menu."""
        self._ensure_initialized()
        return self.async_show_menu(
            step_id="init",
            menu_options=["battery", "standard_pids", "custom_pids"],
        )

    async def async_step_battery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the 12V auxiliary battery guard (voltage check + thresholds)."""
        self._ensure_initialized()
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_VOLTAGE_ON] <= user_input[CONF_VOLTAGE_OFF]:
                errors["base"] = "voltage_thresholds_invalid"
            if not errors:
                self._options.update(
                    {
                        CONF_VOLTAGE_CHECK: user_input[CONF_VOLTAGE_CHECK],
                        CONF_VOLTAGE_ON: user_input[CONF_VOLTAGE_ON],
                        CONF_VOLTAGE_OFF: user_input[CONF_VOLTAGE_OFF],
                        CONF_GRACE_PERIOD: int(user_input[CONF_GRACE_PERIOD]),
                    }
                )
                return self._async_save_options()

        source = user_input or self._options
        return self.async_show_form(
            step_id="battery",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_VOLTAGE_CHECK,
                        default=source.get(
                            CONF_VOLTAGE_CHECK, self._options[CONF_VOLTAGE_CHECK]
                        ),
                    ): selector.BooleanSelector(),
                    probatio.Required(
                        CONF_VOLTAGE_ON,
                        default=source.get(
                            CONF_VOLTAGE_ON, self._options[CONF_VOLTAGE_ON]
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=10.0, max=15.0, step=0.1, unit_of_measurement="V"
                        )
                    ),
                    probatio.Required(
                        CONF_VOLTAGE_OFF,
                        default=source.get(
                            CONF_VOLTAGE_OFF, self._options[CONF_VOLTAGE_OFF]
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=10.0, max=15.0, step=0.1, unit_of_measurement="V"
                        )
                    ),
                    probatio.Required(
                        CONF_GRACE_PERIOD,
                        default=source.get(
                            CONF_GRACE_PERIOD, self._options[CONF_GRACE_PERIOD]
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0, max=600, step=1, unit_of_measurement="s"
                        )
                    ),
                }
            ),
        )

    async def async_step_standard_pids(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Multiselect standard PIDs, with live ECU re-scan for supported ones."""
        self._ensure_initialized()
        if user_input is not None:
            self._profile.standard_pids = list(user_input["standard_pids"])
            return self._async_save_options()

        scanned: list[str] | None = None
        coordinator = getattr(self.config_entry, "runtime_data", None)
        if coordinator is not None:
            try:
                scanned = await coordinator.async_scan_supported_standard_pids()
            except HomeAssistantError as err:
                _LOGGER.warning(
                    "Could not scan supported PIDs (car might be off): %s", err
                )
                scanned = None

        if scanned:
            # Preserve any currently enabled standard PIDs even if the ECU
            # bitmap scan omitted them.
            existing_valid = [
                name
                for name in self._profile.standard_pids
                if get_standard_command(name) is not None
            ]
            candidate_names = sorted(set(scanned) | set(existing_valid))
        else:
            candidate_names = all_known_standard_pid_names()

        preselect = [n for n in self._profile.standard_pids if n in candidate_names]

        return self.async_show_form(
            step_id="standard_pids",
            data_schema=_build_standard_pids_schema(candidate_names, preselect),
        )

    async def async_step_custom_pids(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List existing custom PIDs and route to add/edit/delete."""
        self._ensure_initialized()
        if self._staged_custom_pids is None:
            self._staged_custom_pids = copy.deepcopy(self._profile.custom_pids)
            self._dirty = False

        if user_input is not None:
            action = user_input["action"]
            if action == _ACTION_APPLY:
                self._profile.custom_pids = self._staged_custom_pids
                self._staged_custom_pids = None
                self._dirty = False
                return self._async_save_options()
            if action == _ACTION_BACK:
                # Explicitly discard staged custom PID changes.
                self._staged_custom_pids = None
                self._dirty = False
                return await self.async_step_init()
            if action == _ACTION_ADD:
                self._editing_pid_id = None
                return await self.async_step_custom_pid_edit()
            self._editing_pid_id = action
            return await self.async_step_custom_pid_edit()

        options: list[SelectOptionDict] = []
        if self._dirty:
            options.append(
                SelectOptionDict(value=_ACTION_APPLY, label="✓ Apply changes and close")
            )
        options.append(
            SelectOptionDict(value=_ACTION_ADD, label="+ Add new custom PID")
        )
        for pid in sorted(
            self._staged_custom_pids,
            key=lambda p: (p.can_header or "", p.can_filter or "", p.name),
        ):
            header_str = f" [{pid.can_header}]" if pid.can_header else ""
            options.append(
                SelectOptionDict(value=pid.id, label=f"Edit: {pid.name}{header_str}")
            )
        options.append(SelectOptionDict(value=_ACTION_BACK, label="< Back to menu"))

        return self.async_show_form(
            step_id="custom_pids",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        "action",
                        default=_ACTION_APPLY if self._dirty else _ACTION_ADD,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_custom_pid_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add or edit a single custom PID using the hybrid fmt editor."""
        self._ensure_initialized()
        if self._staged_custom_pids is None:
            self._staged_custom_pids = copy.deepcopy(self._profile.custom_pids)

        errors: dict[str, str] = {}
        existing: CustomPid | None = None
        if self._editing_pid_id is not None:
            existing = next(
                (p for p in self._staged_custom_pids if p.id == self._editing_pid_id),
                None,
            )
            if existing is None:
                return await self.async_step_custom_pids()

        flat_input: dict[str, Any] = {}
        if user_input is not None:
            flat_input = _flatten_pid_input(user_input)
            if flat_input.get("remove"):
                if existing is not None:
                    self._staged_custom_pids = [
                        p for p in self._staged_custom_pids if p.id != existing.id
                    ]
                    self._dirty = True
                return await self.async_step_custom_pids()

            errors, pid = _validate_custom_pid_input(flat_input, existing)
            if not errors and pid is not None:
                if existing is not None:
                    self._staged_custom_pids = [
                        pid if p.id == existing.id else p
                        for p in self._staged_custom_pids
                    ]
                else:
                    self._staged_custom_pids.append(pid)
                self._dirty = True
                return await self.async_step_custom_pids()

        if user_input is not None and errors:
            defaults = user_input_to_form_defaults(flat_input)
        else:
            defaults = (
                pid_to_form_defaults(existing) if existing else empty_form_defaults()
            )

        return self.async_show_form(
            step_id="custom_pid_edit",
            description_placeholders={
                "action": "Editing" if existing else "Adding",
                "pid_name": existing.name if existing else "new PID",
            },
            data_schema=_build_custom_pid_schema(
                defaults,
                expand_structured=SECTION_STRUCTURED in errors,
                expand_addressing=SECTION_ADDRESSING in errors,
            ),
            errors=errors,
        )

    def _async_save_options(self) -> ConfigFlowResult:
        """Write the committed options back to the config entry."""
        self._options[CONF_PROFILE] = self._profile.to_dict()
        return self.async_create_entry(title="", data=self._options)
