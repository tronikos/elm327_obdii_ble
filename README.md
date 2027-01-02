# ELM327 OBD-II BLE

A Home Assistant custom integration for reading vehicle diagnostic data from Bluetooth Low Energy (BLE) ELM327 OBD-II adapters.

It exposes standard SAE J1979 Mode 01 parameters (engine speed, vehicle speed, coolant temperature, fuel level, ambient air temperature, and more) alongside vehicle-specific custom parameters (EV battery state of charge, high-voltage pack voltage and current, odometer, and manufacturer diagnostics) imported from the [OBDb](https://github.com/OBDb) community database or [WiCAN](https://github.com/meatpiHQ/wican-fw) profiles.

Built on the standalone [`elm327-obdii`](https://pypi.org/project/elm327-obdii/) Python library, with a built-in voltage-gated polling state machine to protect your vehicle's 12V auxiliary battery.

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=tronikos&repository=elm327_obdii_ble&category=integration)
<!-- ha-marketplace:exclude-end -->

## Table of contents

- [How you can use this integration](#how-you-can-use-this-integration)
- [Prerequisites](#prerequisites)
<!-- ha-marketplace:exclude-start -->
- [Installation](#installation)
<!-- ha-marketplace:exclude-end -->
- [Configuration](#configuration)
- [Sensors](#sensors)
- [Data updates and battery protection](#data-updates-and-battery-protection)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Examples](#examples)
- [Removing the integration](#removing-the-integration)
- [License](#license)

## How you can use this integration

- Monitor your vehicle's fuel level or EV battery state of charge and trigger low-level alerts
- Track high-voltage pack voltage, current, and temperature on electric and hybrid vehicles
- Monitor 12V auxiliary battery voltage while parked to detect parasitic drain
- Log odometer readings and engine temperatures for maintenance schedules

## Prerequisites

- Home Assistant **2026.12.0** or newer
- A working [Bluetooth](https://www.home-assistant.io/integrations/bluetooth) setup (local adapter or ESPHome Bluetooth Proxy) within range of your parked vehicle
- A Bluetooth Low Energy (BLE) ELM327 OBD-II adapter plugged into your vehicle's OBD-II port

### Supported adapters

The integration auto-discovers connectable BLE adapters advertising the following local name patterns, and supports manually selecting any discovered connectable BLE device during setup:

- Generic ELM327 / OBD-II BLE adapters (`OBD*`, `ELM327*`)
- Vgate iCar Pro (BLE) and iCar Pro 2S (`IOS-Vlink*`)
- Vgate vLinker MC+, BM+, and FD+ (`vLinker MC-IOS*`, `vLinker BM-IOS*`, `vLinker FD-IOS*`, plus pre-2020 units advertising `vLinker MC+*`, `vLinker BM+*`, `vLinker FD+*`)

**Not supported:**

- USB-only ELM327 adapters
- Wi-Fi ELM327 adapters
- Classic Bluetooth (SPP / RFCOMM / MFi BR/EDR, e.g. `Android-Vlink`, `vLinker FS`, `vLinker MS`) adapters (this integration is BLE-only)

### Vehicle profiles

During setup (or later via **Reconfigure**), you can choose one of three profile sources:

1. **None / Standard OBD-II Only** — polls standard SAE J1979 Mode 01 PIDs supported by any OBD-II-compliant vehicle (`Fuel Level` is preselected by default).
2. **Import from OBDb community** — fetches vehicle definitions directly from the [OBDb](https://github.com/OBDb) GitHub organization (800+ vehicle models, covering EVs, hybrids, and ICE vehicles) with optional model-year filtering.
3. **Import from WiCAN repository** — fetches vehicle profiles from [meatpiHQ/wican-fw](https://github.com/meatpiHQ/wican-fw). Standard Mode 01 PIDs in a WiCAN profile are automatically promoted to standard sensors.

You can also add, edit, or delete custom PIDs at any time via **Configure**.

<!-- ha-marketplace:exclude-start -->
## Installation

This integration depends on the [`elm327-obdii`](https://pypi.org/project/elm327-obdii/) Python package, which Home Assistant installs automatically from PyPI when the integration loads.

### Install via Home Assistant Marketplace (recommended)

1. Click the **Open integration on My Home Assistant** button above, or in Home Assistant go to **Settings** → **Marketplace**.
2. Search for **ELM327 OBD-II BLE** and open it.
3. Select **Install**.
4. Home Assistant loads the integration immediately and prompts you to configure it (no restart is required on initial installation).

### Manual installation

1. Download `elm327_obdii_ble.zip` from the [releases page](https://github.com/tronikos/elm327_obdii_ble/releases).
2. Create `/config/custom_components/elm327_obdii_ble/` and extract the ZIP contents directly into that directory so you end up with:

   ```text
   /config/custom_components/elm327_obdii_ble/
       __init__.py
       brand/
           icon.png
           icon@2x.png
       config_flow.py
       const.py
       coordinator.py
       diagnostics.py
       entity.py
       manifest.json
       quality_scale.yaml
       sensor.py
       strings.json
       translations/
           en.json
   ```

3. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=elm327_obdii_ble)

1. If your adapter is discovered via Bluetooth, open **Settings** → **Devices & services** and select **Add** on the discovered **ELM327 OBD-II BLE** card.
2. Otherwise, click the button above (or select **Add integration** → **ELM327 OBD-II BLE**) and pick your adapter from the list of discovered connectable Bluetooth devices.
3. The integration probes the adapter, auto-detects its GATT read/write characteristics, checks `AT RV` voltage support, and scans ECU-supported Mode 01 PIDs. If auto-detection fails, you are prompted to pick the RX and TX characteristics manually.
4. Choose a vehicle profile source (**None / Standard OBD-II Only**, **Import from OBDb community**, or **Import from WiCAN repository**).
5. Select which standard Mode 01 PIDs and (if a profile was imported) custom PIDs to enable.

### Installation parameters

- **Bluetooth address**: Selected from discovered connectable BLE devices.
- **Read (RX) Characteristic UUID**: GATT characteristic used for receiving adapter notifications. Auto-discovered for most adapters (default `0000fff1-0000-1000-8000-00805f9b34fb`).
- **Write (TX) Characteristic UUID**: GATT characteristic used for writing commands. Auto-discovered for most adapters (default `0000fff2-0000-1000-8000-00805f9b34fb`).

### Reconfiguring the integration

To replace your BLE adapter, re-probe GATT characteristic UUIDs, or switch/re-import a vehicle profile from OBDb or WiCAN without deleting your integration:

1. Go to **Settings** → **Devices & services** → **ELM327 OBD-II BLE**.
2. Open the three-dots menu (**⋮**) on your device entry and select **Reconfigure**.
3. Keep the current adapter or pick a replacement, verify the connection, and either keep your existing vehicle profile or import a new one.

### Configuration options

Select **Configure** on the integration entry to adjust:

- **Battery protection**:
  - **Query battery voltage via AT RV**: Enables ignition-on/off detection via `AT RV` (default: enabled).
  - **Ignition on threshold (V)**: Voltage at or above which the vehicle is treated as running (default: `13.1 V`). Must be higher than the off threshold.
  - **Ignition off threshold (V)**: Voltage below which the vehicle enters the grace period and then `car_off` (default: `13.0 V`).
  - **Post-shutdown grace period (seconds)**: How long to keep fast polling after voltage drops below the off threshold (default: `30 s`).
- **Standard OBD-II PIDs**: Add or remove standard Mode 01 sensors. When the vehicle is reachable, the list is filtered to ECU-supported PIDs (while preserving any already-enabled PIDs); if unreachable, all known standard PIDs are offered.
- **Custom PIDs**: Add, edit, or delete custom (proprietary) PID definitions using either shorthand formulas (`B(4)/2.55`, `B(4,5)/4`, `S(3)`, `BIT(2,0)`) or structured `fmt` bit-extraction fields (`bix`, `len`, `mul`, `div`, `add`, `sign`, `blsb`, `min`, `max`, `map`) plus CAN addressing (`ATSH`, `ATCRA`, extra AT commands) and display metadata. Changes remain staged in memory until you choose **Apply changes and close**; choosing **< Back to menu** discards staged edits.

#### Disabling the voltage check

If your vehicle's OBD-II port is only powered when the ignition is on, you may uncheck **Query battery voltage via AT RV**. The integration will then:

- Poll every 5 seconds continuously while the adapter is reachable (skipping `grace_period` and `car_off`).
- Show the **Battery Voltage** sensor as `unavailable` (no `AT RV` readings are collected).
- Show **Adapter State** as `car_on` while reachable and `out_of_range` when unreachable.

> [!WARNING]
> Do **not** disable the voltage check on vehicles whose OBD-II port remains powered when parked. Continuous 24/7 polling can drain the 12V auxiliary battery.

## Sensors

### Standard OBD-II sensors

Created for each enabled SAE J1979 Mode 01 PID (default: **Fuel Level**). Measurement sensors restore and retain their last known value across Home Assistant restarts and while the vehicle is parked or out of range.

### Custom sensors

Created for each custom PID imported from OBDb, imported from WiCAN, or defined manually (for example: **Battery SOC (BMS)**, **Battery Pack Voltage**, **Battery Pack Current**, and **Odometer**). Numeric custom sensors and enumeration (`map`) custom sensors both restore and retain their last known state across restarts.

### Diagnostic sensors

- **Adapter State** (`enum`, diagnostic): Current state of the polling state machine (`car_on`, `grace_period`, `car_off`, `out_of_range`).
- **Battery Voltage** (`voltage`, diagnostic): 12V auxiliary battery voltage reported by `AT RV` (created when the adapter supports `AT RV`; shows `unavailable` when out of range or when voltage checking is disabled).

## Data updates and battery protection

Polling intervals are fixed and adapt automatically to the vehicle's state:

| State | Poll interval | Behavior |
| --- | --- | --- |
| `car_on` | 5 seconds | Keeps BLE connected and polls all enabled standard and custom PIDs. |
| `grace_period` | 5 seconds | Voltage dropped below the off threshold; keeps polling for the configured grace period to ride out brief dips. |
| `car_off` | 300 seconds (5 minutes) | Disconnects the BLE GATT link between checks to free Bluetooth proxy slots and let the adapter sleep; reconnects every 5 minutes only to read `AT RV`. |
| `out_of_range` | 3600 seconds (1 hour) | Adapter is not reachable; a Bluetooth advertisement callback wakes the coordinator immediately when the vehicle returns in range. |

## Known limitations

- **BLE-only**: USB, Wi-Fi, and Classic Bluetooth (SPP) ELM327 adapters are not supported.
- **Structured formula scope**: Custom PID formulas use a contiguous bit-field `fmt` representation (matching OBDb) supporting bit extraction, linear scaling, two's-complement signedness, Intel byte order (`blsb`), clamping, null sentinels, and enumeration maps. Multi-field arithmetic (e.g. `voltage * current`) is not supported.
- **Clone adapter quirks**: Some inexpensive ELM327 clones do not properly implement `ATSH` / `ATCRA` / flow-control commands needed for manufacturer-specific Mode 22 PIDs, or fail to report voltage via `AT RV`.

## Troubleshooting

### Adapter not found during setup or startup

- Verify the adapter is plugged into the OBD-II port and powered (some vehicles only power the port with ignition on).
- Confirm Home Assistant's [Bluetooth](https://www.home-assistant.io/integrations/bluetooth) integration (or an ESPHome Bluetooth Proxy) sees the adapter as a **connectable** device.
- Try unplugging and re-plugging the adapter.

### Sensors show `unknown` or stop updating

- Check **Adapter State**:
  - `out_of_range`: The vehicle is out of Bluetooth range or the adapter is unpowered.
  - `car_off`: Voltage dropped below the off threshold; sensor polling resumes automatically when the vehicle starts or charges (voltage rises above the on threshold).
- If standard PIDs work but custom PIDs stay `unknown`, your ELM327 clone may not support CAN header switching (`ATSH`) or flow control (`ATFCSM1`).

### Wrong values on custom sensors

- Prefer **OBDb** profiles over WiCAN profiles where available, as OBDb enforces exact bit-field definitions and per-ECU `ATCRA` filters.
- Adjust `bix`, `len`, `mul`, `div`, `add`, `sign`, or `blsb` under **Configure** → **Custom PIDs**.

### Frequent disconnects or `BUFFER FULL`

- Reduce the number of enabled PIDs in **Configure**.
- Move a Bluetooth proxy closer to the vehicle's parking spot.

## Examples

### Low fuel alert

```yaml
alias: "Low fuel alert"
triggers:
  - trigger: numeric_state
    entity_id: sensor.my_car_fuel_level
    below: 25
actions:
  - action: notify.mobile_app_my_phone
    data:
      message: "Fuel level is at {{ states('sensor.my_car_fuel_level') }}% — time to refuel"
```

### Low 12V auxiliary battery alert

```yaml
alias: "12V battery low voltage"
triggers:
  - trigger: numeric_state
    entity_id: sensor.my_car_battery_voltage
    below: 12.0
    for:
      minutes: 10
actions:
  - action: notify.mobile_app_my_phone
    data:
      message: "12V battery voltage is low ({{ states('sensor.my_car_battery_voltage') }} V) — check for parasitic drain"
```

### Daily EV state-of-charge snapshot

```yaml
alias: "Log daily EV state of charge"
triggers:
  - trigger: time
    at: "23:59:00"
actions:
  - action: input_number.set_value
    target:
      entity_id: input_number.ev_soc_log
    data:
      value: "{{ states('sensor.my_car_battery_soc_bms') }}"
```

## Removing the integration

This integration follows standard Home Assistant removal:

1. Go to **Settings** → **Devices & services** → **ELM327 OBD-II BLE**.
2. Open the three-dots menu (**⋮**) on the device entry and select **Delete**.

## License

This integration is released under the [Apache License 2.0](LICENSE).

Vehicle profile data is fetched at runtime and is not redistributed with this integration:

- [OBDb](https://github.com/OBDb) — licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- [WiCAN](https://github.com/meatpiHQ/wican-fw) — licensed under [GPL-3.0](https://www.gnu.org/licenses/gpl-3.0.html)
