# Changelog

<https://github.com/kellerza/sunsynk/commits/>

## Unreleased

======= All items below are changes since add-on **1.3.0**.

- TCP/UDP: recycle the Modbus connection when every attempt of a read times out, so a gateway
  session that stopped answering no longer stalls polling until the kernel drops the socket (~16
  min).
- Single-phase PV4: power 189, voltage 115, current 116. `pv_power` alone includes it. Select group
  `pv4`.
- Debounce `homeassistant/status` **online** by 3s before publishing discovery (fixes MQTT
  integration reload without a preceding **offline**; #48). Each **online** restarts the timer so
  subscribe races still publish once. [mqtt-entity]
- Failed Modbus writes no longer update the local register cache. #692
- Fix AsyncCallback checks. #693
- Bump whenever to 0.11
- `serial-tcp://` uses `ModbusSerialParams(socket://…)` (modbus-connection 4.12+); timeouts
  disconnect like other serial links.
- Retain all sensor states, so Home Assistant gets them as soon as it subscribes after discovery.
  Schedule-reported sensors (energy, temperatures) are no longer unknown for up to 5 min after an HA
  restart.
- Three-phase `grid_standard`: add options 13-20 and 23-28 (EN50549_1, G98/G99, NRS097, …). #711
- Number sensors: round to the nearest register value when writing. Some settings were written one
  step too low, e.g. a generator max operating time of 2.3 hours was written as 2.2.
- Three-phase `battery_type`: coordinate registers 111 (Battery Operate Mode) and 98 (Control Mode)
  so switching to `Lithium (Use BMS)` restores Lithium mode instead of `Use Battery %`, and expose
  the `Use Battery %` option. #710

## Release 1.3.0

- Single-phase **Grid Trickle Feed power** number (register 206, −500…500 W).
- mqtt-entity ≥ 1.2.5.
- Per-inverter poll stagger so multi-inverter schedules do not all fire on the same second.
- Identity/serial read uses **`READ_ATTEMPTS`**. #687
- Components use a retrying holding-register unit (add-on retries + serial flush).

## Release 1.2.0

- tmodbus 0.6.0 - improved re-synchronization logic for RTU-streams that got out of sync.
- Prefix **`PORT`** with **`pymodbus-`** to use the pymodbus Modbus backend (e.g.
  `pymodbus-tcp://host:502`, `pymodbus-/dev/ttyUSB0`). Default is tmodbus.
  **`pymodbus-serial-udp://`** enables RTU-over-UDP (not supported on tmodbus).
- Solarman **`PORT`** scheme is **`solarman-tcp://host:8899`** (legacy `solarman://` and dongle
  - `tcp://` remap at startup).
- **`READ_ATTEMPTS`** (default **3**, max **5**) – tries per FC03 read and FC16 write. Worst-case
  wait per group is **`TIMEOUT × READ_ATTEMPTS`**.
- **`TIMEOUT`** is now **3** seconds per connect and each register **attempt**. On timeout,
  **serial** links disconnect so the next attempt reconnects with an empty buffer; TCP and Solarman
  do not. Other I/O errors still flush.
- Add a 50ms `connect_delay` for serial
- Remove Gen L1/L2/L3 current sensors & check for duplicates. #676
- Sensor **aliases** are registered as copies whose primary ``name`` is the alias (HA entity name
  follows the id you put in ``SENSORS``).

## Release 1.1.1

- Removed leftover `DRIVER` option from the add-on schema.

## Release 1.1.0

- **Breaking:** three-phase **Parallel Mode** select options are **Client** (was Master) and
  **Server** (was Slave). The inverter LCD may still say Master/Slave. Update automations that match
  the old strings.
- Docs use Modbus **client** / **server**: the add-on is the client (initiates requests); each
  inverter is a server (replies). `MODBUS_ID` is the server id. See
  [Modbus](https://kellerza.github.io/sunsynk/guide/overview#modbus).
- **Breaking:** leftover `DRIVER` is no longer ignored — startup fails until it is removed. `tcp://`
  plus a non-zero `DONGLE_SERIAL_NUMBER` still remaps to `solarman://`; a dongle serial with a
  serial device path fails instead of warning.
- **Breaking:** `power_flow_card` no longer includes per-MPPT live sensors (`pv1_power`, etc.). It
  still includes `pv_power` (dynamic total). Add `pv1`–`pv8` for the trackers you want.
- Sensor groups `pv1`–`pv8` include that MPPT's `pvN_power`, `pvN_current` and `pvN_voltage`.
- `pv_power` is a dynamic total: it sums only the configured `pvN_power` sensors (or all profile
  MPPTs when `pv_power` is enabled alone) - #671. Added for single-phase profiles.
- Serial `TIMEOUT` should now be passed to tmodbus
  [modbus-connection#213](https://github.com/home-assistant-libs/modbus-connection/pull/213). See
  [#672](https://github.com/kellerza/sunsynk/issues/672).
- Modbus requests wait **`READ_MESSAGE_SPACING`** seconds after each reply (default **0.05**).
  tmodbus's RTU 3.5-character gap is measured from *send*, so v1.0.0 issued the next poll as soon as
  the previous reply was parsed — too fast for Deye + USB-FTDI / RS485 gateways. Raising `TIMEOUT`
  does not add that gap. On timeout or gateway **0x0B** (`GatewayTargetError`), the add-on
  **disconnects** the Modbus link so the next request reconnects with a clean buffer
  ([#672](https://github.com/kellerza/sunsynk/issues/672)).
- `TIMEOUT` is the client/socket deadline for connect and each register I/O. Nested
  `asyncio.timeout` wrappers (including the **`2 × TIMEOUT`** batch cap) are removed so a hang is
  not cancelled twice. Solarman uses the same `TIMEOUT` for `socket_timeout` and does not retry
  `TimeoutError` (AInverter still retries the whole read).
- Solarman identity/register read errors now include the exception type and register (empty
  `TimeoutError` used to log as `Error reading: (retry N)`).

## Release 1.0.0

### Major changes

The following are major changes, but should accept and convert older configuration:

- The `DRIVER` option is obsolete (ignored with a warning); leftover `DRIVER: solarman` / non-zero
  dongle serial with `tcp://` remaps to `solarman://`. Legacy `serial:///dev/...` ports normalize to
  `/dev/...`.
- **PORT selects transport** – Modbus uses `tcp://`, `serial-tcp://`, `udp://`, or a serial device
  path (tmodbus). Solarman uses `solarman://host:8899` plus `DONGLE_SERIAL_NUMBER`.
- **Modbus underlay** – Holding-register I/O uses
  [modbus-connection](https://home-assistant-libs.github.io/modbus-connection/); Multi-inverter
  setups share one connection per port, all locaks controlled by the modbus connection. This
  replaces pymodbus, umosbus and modbusrs with the underlying tmodbus driver.

### GitHub issues (in progress)

- [#639](https://github.com/kellerza/sunsynk/issues/639) – Loss of communication with one inverter
  blocked MQTT updates for **all** inverters; **per-inverter availability** is aimed at isolating
  failure to the affected device. Issue remains **open** until validated in the field.
- [#642](https://github.com/kellerza/sunsynk/issues/642) – Ongoing work to improve
  **AUX / generator port** alignment between **single-phase** and **three-phase** sensor definitions
  (issue **not closed**). *(GitHub thread title may also cover related inverter-side options.)*
- [#641](https://github.com/kellerza/sunsynk/issues/641) – Solarman / dongle connectivity (e.g. Fuji
  micro-inverter setups); **clearer warnings and validation** around **`DONGLE_SERIAL_NUMBER`** so
  misconfiguration shows up early in logs. Issue **open** while scenarios are confirmed.
- [#635](https://github.com/kellerza/sunsynk/issues/635) – New firmware **SELL** option per time
  program slot; **commented-out** proposed `SwitchRWSensor` definitions (`Prog1 sell` …
  `Prog6 sell`) are in `single_phase.py` for review—**not enabled** until register/bitmask behaviour
  is **verified** on hardware. Issue **open**.
- [#401](https://github.com/kellerza/sunsynk/issues/401) – **Near realtime** MQTT switch on the
  first inverter: while on, every unit-`W` sensor publishes its last sample after each Modbus read
  (schedules unchanged). Auto-offs after **10 minutes**.

### Add-on behaviour

- **Per-inverter availability** – Each inverter publishes its own retained lifecycle topic
  (`SS/availability_1_<HA_PREFIX>`). Home Assistant device discovery uses that together with the
  add-on MQTT session topic, so one inverter can enter a **stale** state (failed reads / timeouts)
  and its entities reflect **unavailable** without dragging the whole multi-inverter add-on offline.
- **`TIMEOUT`** – Modbus connect/read timeout in **seconds** (edge schema and translations). A full
  sensor batch/run is bounded by **`2 × TIMEOUT`** (`asyncio.timeout`) so slow buses can be tuned
  without changing schedule intervals alone.
- **`STALE_INVERTER_AFTER_SECONDS`** / **`STALE_INVERTER_SKIP_SECONDS`** – Grace period after the
  last good read before going stale, and how long to skip Modbus for that inverter while in stale
  quiet (then probe again). Defaults appear in edge `config.yaml`; see reference docs for details.
- **`DONGLE_SERIAL_NUMBER` (Solarman)** – Clearer **validation and logging** for the Wi-Fi dongle
  serial (non-zero integer, driver consistency, ignored values on non-Solarman drivers)—see
  [#641](https://github.com/kellerza/sunsynk/issues/641).

### Sensor definitions

- **Aliases** – Sensors may declare an `alias` (string or tuple). Each alias is registered in
  `SensorDefinitions.all` under a **slug** of that name, pointing at the **same** `Sensor` instance
  as the canonical `name`. Your `SENSORS` list can use either the primary id (from `name`) or any
  alias id (e.g. **Gen** vs **AUX** labelling on generator port registers) without duplicating
  registers in the definition set.
- **Single-phase / three-phase** – Commented register notes for **Essential power** math sensors;
  continued tweaks in `single_phase.py` and `three_phase_common.py` (including **Gen** / **AUX**
  port sensors) toward clearer parity across definitions.
- **Program slot SELL** – Enabled **`Prog1 sell` … `Prog6 sell`** `SwitchRWSensor` lines (one per
  slot) for the firmware **SELL** bit (`0x40` single-phase, `0x20` three-phase)—see
  [#635](https://github.com/kellerza/sunsynk/issues/635).
- **Tooling and docs** – `gen_sensors.py`, **Solarman** read path, generated **reference group**
  HTML, and power-flow / Lovelace examples updated to stay in sync with definition changes.

### Diagnostics and library

- **RS485 timeout** – Per-inverter MQTT sensor reflecting timeout counters from the connector (helps
  spot noisy RS485 / Solarman issues).

### Docs and repo hygiene

- **rumdl** – Markdown rules wired into **pre-commit** and applied across the VitePress site, README
  files, and GitHub issue templates (consistent lists, headings, emphasis).
- **Wiring** – [Wiring guide](https://kellerza.github.io/sunsynk/guide/wiring.html) clarifies using
  the inverter **RS‑232 (DB9)** port: **Modbus RTU** at **RS‑232** signalling (TX/RX vs ground),
  **not** RS‑485 levels—use a **USB‑RS‑232** adapter or a gateway that supports that port when you
  want a dedicated serial link instead of the **RS‑485** terminal block bus.
- **Reference docs** – `multi-options.md` updated for `TIMEOUT`, stale options, and the two-level
  availability model; other guide/example fixes (e.g. fault-finding, Lovelace).

### Internal / developer

- **Cursor and Copilot instructions** – Added **Cursor** rules (e.g. `.cursor/rules/`) and
  **GitHub Copilot** repo instructions (`.github/copilot-instructions.md`) so contributors and AI
  assistants follow the same add-on layout and editing policy.
- **`sunsynk.utils`** split (e.g. stats vs. pretty table), expanded **`a_inverter`** tests, and
  related **`uv.lock`** / dependency updates from the same workstream.
