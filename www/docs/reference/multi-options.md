# Configuration

A typical Home Assistant OS setup needs three things: inverter type, which sensors to poll, and one
`INVERTERS` entry. MQTT is discovered from the Supervisor. Tune [Connection](#connection) and
[Stale inverter](#stale-inverter-global) only if the bus is flaky or you share RS485 between units.

1. Set `SENSOR_DEFINITIONS` and `SENSORS` (groups or names — see [Sensors](#sensors)).
2. Add one `INVERTERS` item: `SERIAL_NR`, `PORT`, `MODBUS_ID`, `HA_PREFIX`.
3. Leave MQTT blank on Home Assistant OS.
4. If reads fail or several inverters share a wire, lower the batch size, add spacing, or use the
   stale options.

```yaml
SENSOR_DEFINITIONS: single-phase
SENSORS:
  - energy_management
  - power_flow_card
  - pv1
SENSORS_FIRST_INVERTER:
  - settings
INVERTERS:
  - SERIAL_NR: "007"
    HA_PREFIX: SS
    MODBUS_ID: 1
    PORT: tcp://homeassistant.local:502
```

::: tip
Options with a <i-mdi-dev-to class="vp-edge-option-icon" /> icon appear only in the **edge** add-on
and are not in **sunsynk-multi** yet.
:::

## Sensors

Sensor ids, groups, and custom sensors are listed under [definitions](./definitions).

- `SENSOR_DEFINITIONS` – Inverter family: `single-phase`, `single-phase-16kw`, `three-phase`, or
  `three-phase-hv`.

  - <i-mdi-dev-to class="vp-edge-option-icon" /> `micro-hybrid-ess` – Deye SUN-BK balcony storage
    (device type 0x0104).

- `SENSORS` – Groups or sensor ids to poll on **every** inverter (`energy_management`,
  `battery_soc`, `pv1`, …).

- `SENSORS_FIRST_INVERTER` – Extra sensors for the **first** inverter only (typically `settings`).

- `SENSOR_OVERRIDES` – List of `key=value` strings that override a sensor attribute.

  ```yaml
  SENSOR_OVERRIDES:
    - prog4_power.max=4990
    - battery_max_charge_current.max=350
    - battery_max_discharge_current.max=350
  ```

  ::: details The log will show if an override was applied.
  During startup, the log prints all overrides, directly after the line that shows which sensor
  definitions were loaded.

  ```log
  [08:19:42] INFO    Importing sensor definitions single-phase (view the source online: https://github.com/kellerza/sunsynk/tree/main/src/sunsynk/definitions/single_phase.py )
  [08:19:42] INFO    Applying sensor overrides from configuration
  +-------------+-----------+-------+----------+
  |    Sensor   | Attribute | Value | Message  |
  +-------------+-----------+-------+----------+
  |    Serial   |   trace   |   1   | ✓ 0 -> 1 |
  | Battery SOC |   trace   |   1   | ✓ 0 -> 1 |
  | Prog5 power |   trace   |   1   | ✓ 0 -> 1 |
  +-------------+-----------+-------+----------+
  ```

  :::
  ::: details Trace the value of any sensor.
  Set `.trace=1` on a sensor to log every change (old/new value and raw registers). Useful when
  debugging definitions; leave it off for normal use.

  ```yaml
  SENSOR_OVERRIDES:
    - prog4_power.trace=1
  ```

  :::

## Inverters

`INVERTERS` is a list. Each item needs:

- `SERIAL_NR` – Inverter serial. On startup the connected serial is printed in the log. The add-on
  will not run if this does not match.
  ::: tip
  This must be a string. Quote a numeric serial, especially if it starts with a zero: `'01000'`.
  :::

- `HA_PREFIX` – Unique per inverter. Used as the Home Assistant device name and as the prefix on
  entity ids (default `SS`). Must be unique when you have more than one inverter.

- `MODBUS_ID` – Modbus **server** id (the inverter answers requests). Typically `1`. Must match the
  inverter **Modbus SN**. Unique per inverter on a shared bus. See
  [Modbus](../guide/overview#modbus).

- `DONGLE_SERIAL_NUMBER` – Required for `solarman-tcp://`. A non-zero value also remaps `tcp://host`
  to Solarman.

- <i-mdi-dev-to class="vp-edge-option-icon" /> `ELINTER_ALLOW_WRITES` – Enable [optional controls](#optional-controls) for this E-Linter logger (default `false`).

- `PORT` – Transport URL or serial path. See [Port](#port).

### Port

| Scheme                     | When                                                | Extra                                                                                                           |
| -------------------------- | --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `tcp://host:502`           | Modbus TCP gateway or [mbusd](../guide/mbusd)       | tmodbus (default)                                                                                               |
| `serial-tcp://host:port`   | Gateway that does **not** convert Modbus TCP to RTU | Sends RTU frames over TCP                                                                                       |
| `udp://host:port`          | Modbus UDP                                          | tmodbus                                                                                                         |
| `pymodbus-tcp://…`         | Same as `tcp://`                                    | pymodbus backend; prefix any Modbus scheme (see below)                                                          |
| `pymodbus-serial-udp://…`  | RTU-over-UDP                                        | pymodbus only                                                                                                   |
| `elinter://192.168.1.182`  | Sunsynk E-Linter logger (local HTTP)                | Local HTTP on port 80. See [E-Linter](#e-linter) below.                                                         |
| `solarman-tcp://host:8899` | Solarman / Wi-Fi dongle                             | Set `DONGLE_SERIAL_NUMBER`. Prefer a fixed IP                                                                   |
| `/dev/ttyUSB0`             | Direct USB RS485                                    | tmodbus. If it fails, try [mbusd](../guide/mbusd) ([issue 131](https://github.com/kellerza/sunsynk/issues/131)) |
| `""`                       | First inverter only                                 | Uses `DEBUG_DEVICE` from the bottom of the config                                                               |

Prefix **`pymodbus-`** before any Modbus `PORT` to use the pymodbus backend instead of tmodbus (e.g.
`pymodbus-tcp://host:502`, `pymodbus-/dev/ttyUSB0`). Shared-bus keys include the prefix, so `tcp://`
and `pymodbus-tcp://` are separate connections.

```yaml
INVERTERS:
  - PORT: tcp://homeassistant.local:502
```

List USB serial devices under _Supervisor_ → _System_ → _Host_ **&vellip;** → _Hardware_ (or copy
the path from `DEBUG_DEVICE`).

`DRIVER` is obsolete. The add-on will not start if it is still set.

::: details Solarman Wi-Fi dongle
Use `solarman-tcp://` with the dongle's local IP (typically port **8899**) and set
`DONGLE_SERIAL_NUMBER`. Find the IP on your router, or use a utility like
[netscan](https://www.portablefreeware.com/?id=730). Prefer a fixed IP.

```yaml
INVERTERS:
  - PORT: solarman-tcp://192.168.1.182:8899
    DONGLE_SERIAL_NUMBER: "1234567890"
```

Reduce how often you read — see [Schedules](./schedules#proposed-schedule-overrides-for-solarman).
:::

::: tip Shared RS485 bus (one connector, many inverters)
Repeat the **same** `PORT` on each `INVERTERS` entry. Each unit still needs its own `MODBUS_ID`,
`SERIAL_NR`, and `HA_PREFIX`. The add-on runs **one I/O request at a time** on that shared port so
several clients are not fighting the same link. This is the recommended layout when every inverter
is on one physical bus.
:::

#### E-Linter <i-mdi-dev-to class="vp-edge-option-icon" /> {#e-linter}

If your Sunsynk logger supports `/fdbg.cgi`, the add-on can read the inverter over your local network.
You still need MQTT, but you do not need an extra RS485 adapter or DNS changes.

Use the logger's private IPv4 address and the **inverter's** serial number.
Leave `DONGLE_SERIAL_NUMBER` unset.
Replace the example address and serial number with your own.

```yaml
INVERTERS:
  - SERIAL_NR: "0123456789"
    HA_PREFIX: SS
    MODBUS_ID: 1
    PORT: elinter://192.168.1.182
```

- Use one inverter per logger and one local reader at a time.
- Settings appear as read-only sensors by default.
- This connection uses plain HTTP on port 80. Keep it on a trusted network.
- Tested over Ethernet with an AEMT-0005-01 and a SYNK-5K-SG04LP1. Wi-Fi is unverified.

The logger can time out or return an invalid reply.
The add-on limits each group to 20 registers and waits at least 0.4 seconds after a read or 1 second after an error.
A busy reply triggers a five-second pause.
`TIMEOUT` and `READ_ATTEMPTS` also apply to the reads that check a control change.

Start with a [slower schedule](./schedules) for the default sensor groups.
The five-second defaults can keep the logger busy continuously.
This example worked in simulation.
Schedules apply to all inverters in the add-on.

```yaml
SCHEDULES:
  - { KEY: W, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_BY: 80 }
  - { KEY: rw, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_ANY: true }
  - { KEY: any_unit, READ_EVERY: 30, REPORT_EVERY: 60 }
  - { KEY: no_unit, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_ANY: true }
```

##### Optional controls

Use the `single-phase` profile with a hybrid inverter (device type `0x003` or `0x103`).
Set `ELINTER_ALLOW_WRITES: true` only on the inverter you want to control.
For example, to adjust the power limit for the first timer slot, use the following configuration.

```yaml
INVERTERS:
  - SERIAL_NR: "0123456789"
    HA_PREFIX: SS
    MODBUS_ID: 1
    PORT: elinter://192.168.1.182
    ELINTER_ALLOW_WRITES: true
SENSORS:
  - prog1_power
SENSORS_FIRST_INVERTER: []
```

Check your existing sensor list before enabling writes.
Groups can enable timer start times, power limits, state of charge targets and charge sources for all six slots.
For any other control, include its name in `SENSORS` or, for the first inverter, `SENSORS_FIRST_INVERTER`.
This includes `grid_charge_battery_current`, export settings, the clock and battery limits.
Custom and overridden definitions stay read-only.

Restrict MQTT command access and clear old retained commands before enabling controls.
Use one writer at a time.
Changes to an active slot or charging current can take effect immediately.
Check the limits for your installation before changing battery or grid settings.
The sensor ranges do not account for your battery model or export agreement.
For example, `battery_shutdown_voltage` inherits a generic maximum of 100 from the number sensor definition.
Check the permitted range for your equipment before enabling this control.

The driver checks the inverter identity and reads the current setting and any limits it depends on.
Keep timer start times distinct and in order.
Timer selectors appear once the logger returns their start times.
They preserve the existing slot that starts first after midnight.
If slots share a start time, correct the schedule on the inverter first.
When moving adjacent slots, make space first and wait for each change to appear in HA.
The add-on discards pending E-Linter commands when it marks the inverter offline.
The driver sends each change once and reads it back, even if the acknowledgement is lost.
If confirmation fails, check the inverter before trying again.
Removing `ELINTER_ALLOW_WRITES` disables controls and leaves the inverter settings in place.
When switching between monitoring and control, check dashboards and automations.
A `sensor` can become a `number`, `switch`, `select` or `text` with a different entity ID.

On the Ethernet setup above, a separate wired Modbus reader confirmed changes to timer power, start time, charge source, state of charge target and grid charge current.
Other controls have only been tested in simulation.

## Connection

Global. Change these when a gateway or RS485 link is unreliable.

- `READ_SENSORS_BATCH_SIZE` – Max registers per Modbus read (default **20**). USR-style devices
  often need **8**. mbusd can go higher.

- `READ_ALLOW_GAP` – Unused registers allowed inside one sequential read block (default **2**). A
  slightly larger block is often cheaper than extra requests.

- `READ_MESSAGE_SPACING` – Seconds to wait after each successful Modbus reply before the next
  request on the same link (serial, `tcp://`, `serial-tcp://`, `udp://`). Default **0.05**. **0**
  disables the gap. Increase on flaky RS485 / USB-FTDI links. Not used for `solarman-tcp://`.
  Raising `TIMEOUT` does not add this pause.

- `READ_ATTEMPTS` – Tries per holding-register read (FC03) and write (FC16). Default **3**, max
  **5**. Allow `TIMEOUT × READ_ATTEMPTS` per group plus any delays between requests.

- `TIMEOUT` – Seconds for connect and each register read/write attempt (default **3**, max **15**).
  Each group is tried `READ_ATTEMPTS` times. Increase on slow links. If timeouts persist, lower
  `READ_SENSORS_BATCH_SIZE` or increase `READ_MESSAGE_SPACING`.

### Wait times by component

Same three knobs at every layer. When the add-on talks through **pymodbus** or **mbusd**, those
layers wait **as well**, so a missing reply can take longer than `TIMEOUT × READ_ATTEMPTS` alone.

| Component                     | `READ_ATTEMPTS` | `TIMEOUT`         | `READ_MESSAGE_SPACING` | Notes                                                                                                                                                                                                                                         |
| ----------------------------- | --------------- | ----------------- | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Add-on default (tmodbus)      | **3**           | **3 s**           | **0.05 s**             | Per FC03/FC16 group. tmodbus does **not** retry a missing reply; the add-on does. Serial also waits **0.05 s** after connect. Worst case per group: `TIMEOUT × READ_ATTEMPTS`.                                                                |
| pymodbus (`pymodbus-` `PORT`) | **3** (library) | Add-on `TIMEOUT`  | Add-on spacing         | pymodbus retries **3** times per request **on top of** the add-on. A silent bus waits longer than tmodbus.                                                                                                                                    |
| mbusd                         | **3** (`-N`)    | **500 ms** (`-W`) | **100 ms** (`-R`)      | Serial-side gateway. Keep this RTU wait **shorter** than the add-on `TIMEOUT` so a dead inverter fails inside one add-on attempt. The mbusd add-on's own `TIMEOUT` option is TCP idle (`-T`, seconds), not `-W`. See [mbusd](../guide/mbusd). |
| Solarman                      | **3**           | Add-on `TIMEOUT`  | —                      | `socket_timeout` only; no message gap. Prefer slower [schedules](./schedules).                                                                                                                                                                |

## Schedules

`SCHEDULES` controls how often sensors are read and published. Defaults and Solarman-friendly
overrides: [Schedules](./schedules).

## Stale inverter (global)

If several inverters share one RS485 bus and one unit stops answering, pause polling **that** unit
so the others keep running.

- `STALE_INVERTER_AFTER_SECONDS` – After each **successful** read, if failures continue for this
  many seconds, polling that inverter pauses. Default `120`.

- `STALE_INVERTER_SKIP_SECONDS` – How long to stay paused before one serial probe and a possible
  resume. Default `600`.

See also [Fault finding](../guide/fault-finding).

## Home Assistant Discovery options

- `HA_PREFIX` – See [Inverters](#inverters). Device name and prefix on every entity id.

- `MANUFACTURER` – Name shown on the Home Assistant device. It does not have to be Sunsynk ;-)

- `NUMBER_ENTITY_MODE` – How read/write number entities display: `auto` (default), `box`, or
  `slider`.

- `PROG_TIME_INTERVAL` – Step in minutes for program-time select lists (`5`, `10`, `15`, `30`, `45`,
  `60`). **5** produces a very long list.

## MQTT Settings

On a standard Home Assistant OS install you do not need MQTT settings. The add-on asks the
Supervisor for the broker and credentials and ignores YAML when that succeeds.

The MQTT integration should publish birth (**online**) and last will (**offline**) to
`homeassistant/status` (_Re-configure MQTT_ in the UI).

::: details MQTT configuration options (optional)

Supervisor discovery is used unless `MQTT_CUSTOM: true` is set.

```yaml
MQTT_CUSTOM: true   # Force the add-on to use this MQTT configuration
MQTT_HOST: core-mosquitto
MQTT_PORT: 1883
MQTT_USERNAME: hass
MQTT_PASSWORD: my-secure-password
```

:::

::: details Availability topics (advanced)

Discovery uses two **retained** topics. Home Assistant availability mode **all** requires **both**
to be **online**:

- **`SS/availability_<joined>`** – MQTT session for the whole add-on. `<joined>` is every inverter’s
  slugged `HA_PREFIX`, sorted alphabetically, joined with `_`. Examples: one inverter `ss` →
  `SS/availability_ss`; two inverters `shed` and `house` → `SS/availability_house_shed`. **offline**
  when the MQTT client disconnects (broker last will) or crashes before the will is cleared.
- **`SS/availability_1_<HA_PREFIX>`** – Per-inverter poll loop. **offline** when that inverter is
  not polling (repeated read errors / stale skip, or reconnecting Modbus while the broker session is
  still up).

:::

## Debug options

- `DEBUG` – Log verbosity (`0`–`5`). `0` is normal.

  | Value | Description                  |
  | ----- | ---------------------------- |
  | `0`   | No extra debug messages.     |
  | `1`   | Messages for filter changes. |
  | `2`   | Debug level logging.         |

- `DEBUG_DEVICE` – USB serial picker in the UI. Used only when `PORT` is empty. Supervisor still
  requires a device to be selected.

- `MUTE_LOGS` – Local times (`hh:mm`) when logging is raised to critical for 60 seconds to hide
  noisy expected messages.
