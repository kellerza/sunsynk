# Sunsynk loggers

Check the model on the logger before choosing a [connection](../reference/multi-options#port).
For a Solarman dongle, use `solarman-tcp://` and the dongle serial number.

## E-Linter

The **edge** add-on can read a compatible E-Linter logger over your local network.
You need MQTT, but no extra RS485 adapter or DNS changes.
Settings appear as read-only sensors by default.

The logger exposes a debug interface at `/fdbg.cgi`.
The add-on sends a Modbus RTU request in an HTTP POST and checks the inverter's reply.
A Modbus TCP client cannot use this interface.

### Compatibility and support

- Tested over Ethernet with an AEMT-0005-01 (firmware `48G0125302R`) and a SYNK-5K-SG04LP1.
  Wi-Fi is unverified.
- A firmware update can change or disable the debug interface.
  Use a [wired RS485 adapter](./wiring) if the interface is unavailable or you need frequent updates.
- Use one inverter per logger and one local reader at a time.
  The logger uses plain HTTP on port 80.
  Keep it on a trusted network.

Support for this experimental connection is limited to the add-on.
For help with logger firmware or access to the debug interface, contact your supplier.
When reporting an issue, include the logger model and firmware, inverter model, connection type and error message.
Remove serial numbers and network addresses from logs.

### Setup

Start with the default sensor groups for a single-phase inverter.
Use the logger's private IPv4 address and the **inverter's** serial number.
Set `MODBUS_ID` to match the inverter and leave `DONGLE_SERIAL_NUMBER` unset.

```yaml
SENSOR_DEFINITIONS: single-phase
INVERTERS:
  - SERIAL_NR: "0123456789"
    HA_PREFIX: SS
    MODBUS_ID: 1
    PORT: elinter://192.168.1.182
SENSORS: [energy_management, power_flow_card, pv1, pv2]
SENSORS_FIRST_INVERTER: [settings]
```

### Polling

The default five-second schedule can keep the logger busy.
Start with these [schedule overrides](../reference/schedules), tested in simulation.
They apply to all inverters in the add-on.

```yaml
SCHEDULES:
  - { KEY: W, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_BY: 80 }
  - { KEY: rw, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_ANY: true }
  - { KEY: any_unit, READ_EVERY: 30, REPORT_EVERY: 60 }
  - { KEY: no_unit, READ_EVERY: 30, REPORT_EVERY: 60, CHANGE_ANY: true }
```

The add-on reads up to 20 registers at a time.
It waits at least 0.4 seconds after a successful request, one second after an error and five seconds after a `busy` reply.
The logger can time out, send an incomplete reply or return `busy` with HTTP status 200.
If this happens often, increase `READ_EVERY` or reduce the sensor list.

### Optional controls

Controls require a `single-phase` hybrid inverter (device type `0x003` or `0x103`).
Set `ELINTER_ALLOW_WRITES: true` on that inverter.
This example keeps the monitoring groups and enables only the first timer slot's power limit.

```yaml
SENSOR_DEFINITIONS: single-phase
INVERTERS:
  - SERIAL_NR: "0123456789"
    HA_PREFIX: SS
    MODBUS_ID: 1
    PORT: elinter://192.168.1.182
    ELINTER_ALLOW_WRITES: true
SENSORS: [energy_management, power_flow_card, pv1, pv2, prog1_power]
SENSORS_FIRST_INVERTER: []
```

Check your [sensor list](../reference/multi-options#sensors) before enabling controls.
The `settings` group enables start time, power, target state of charge and charge source for all six slots.
List other controls individually in `SENSORS` or, for the first inverter, `SENSORS_FIRST_INVERTER`.
These include `grid_charge_battery_current`, export settings, the clock and battery limits.
Custom and overridden definitions stay read-only.

::: warning
Restrict MQTT command access, clear old retained commands and use one writer at a time.
Changes to an active slot or the charging current can take effect immediately.
Check the limits for your equipment and export agreement.
For example, the generic maximum of 100 for `battery_shutdown_voltage` may exceed your battery's limit.
:::

Timer selectors appear once the logger returns the start times.
Keep times distinct and in order, with the same slot first after midnight.
If two slots share a start time, correct them on the inverter first.
When moving adjacent slots, make space first and wait for each change to appear in HA.

The add-on checks the inverter identity, reads the current setting and sends each change once.
It reads the setting back even if the acknowledgement is lost.
[`READ_ATTEMPTS` and `TIMEOUT`](../reference/multi-options#connection) apply to those reads.
If the add-on cannot confirm a change, check the inverter before trying again.
The add-on discards queued commands when the inverter goes offline.

Remove `ELINTER_ALLOW_WRITES` to return to monitoring.
The inverter keeps its settings.
Check dashboards and automations when switching modes, as a `sensor` can become a `number`, `switch`, `select` or `text` with a different entity ID.

On the Ethernet setup above, a separate wired Modbus reader confirmed changes to timer power, start time, charge source, target state of charge and grid charge current.
Other controls have only been tested in simulation.
