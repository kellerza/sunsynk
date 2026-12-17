"""Inverter state."""

import asyncio
import logging
import statistics
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Literal

from mqtt_entity import MQTTDevice, MQTTSensorEntity, MQTTSwitchEntity

from sunsynk.connection import ModbusConnection
from sunsynk.helpers import slug
from sunsynk.identity import Identity, suggested_sensor_definitions
from sunsynk.rwsensors import RWSensor
from sunsynk.state import InverterState
from sunsynk.sunsynk import Sensor, Sunsynk, ValType
from sunsynk.utils import percentile, pretty_table_sensors

from .a_sensor import MQTT, SS_TOPIC, ASensor
from .near_realtime import NEAR_REALTIME
from .options import OPT, InverterOptions
from .sensor_options import DEFS, SOPT, SensorOptions
from .timer_callback import AsyncCallback

if TYPE_CHECKING:
    from .sensor_callback import SensorSchedule

_LOG = logging.getLogger(__name__)

# Addon poll/connection lifecycle (distinct from Modbus register values in `state`).
type AInverterLifecycle = Literal[
    "starting",
    "running",
    "stale_quiet",
    "stale_probing",
]


@dataclass(kw_only=True)
class AInverter:
    """Addon Inverter state (per inverter)."""

    index: int
    opt: InverterOptions
    inv: Sunsynk
    """Per-inverter Sunsynk (unit id fixed at construction)."""

    ss: dict[str, ASensor] = field(default_factory=dict)
    """Sensor states."""

    sched: "SensorSchedule" = field(init=False)

    mqtt_dev: MQTTDevice = field(
        default_factory=lambda: MQTTDevice(components={}, identifiers=[("", "")])
    )
    """MQTT Device for the inverter."""

    read_errors: int = field(default=0, init=False)

    lifecycle: AInverterLifecycle = field(default="starting", init=False)
    """Where this inverter is in the add-on poll loop (see `AInverterLifecycle`)."""

    refresh_pending: bool = field(default=False, init=False)
    """Allow normal writes but keep MQTT offline until the first fresh state batch."""

    _stale_quiet_until: float = 0
    _stale_enter_at: float = 0

    write_queue: dict[Sensor, str | int | float | bool] = field(default_factory=dict)
    """Write queue for RWSensors."""

    # Reporting stats
    entity_timeout: MQTTSensorEntity = field(init=False)
    entity_cbstats: MQTTSensorEntity = field(init=False)
    entity_near_realtime: MQTTSwitchEntity | None = field(default=None, init=False)
    cb: AsyncCallback = field(init=False)

    state: InverterState = field(default_factory=InverterState)
    """The inverter state, which tracks all sensors and their values."""

    identity: Identity | None = field(default=None, init=False)
    """Last read identity (regs 0-7); source of truth for type/protocol/serial."""

    connections: ClassVar[dict[str, ModbusConnection]] = {}
    """Shared Modbus connections, keyed by port."""

    solarman_ports: ClassVar[set[str]] = set()
    """Ports already used for a Solarman unit (sharing is untested)."""

    @property
    def availability_topic(self) -> str:
        """MQTT topic: ``online`` / ``offline`` reflect poll-loop lifecycle (retained)."""
        return f"{SS_TOPIC}/availability_1_{self.opt.ha_prefix}"

    async def set_lifecycle(self, lifecycle: AInverterLifecycle | None) -> None:
        """Publish retained lifecycle availability (no-op if MQTT is not connected)."""
        if lifecycle is not None:
            self.lifecycle = lifecycle
        if not MQTT.client.is_connected():
            return
        try:
            await MQTT.publish_availability(
                self.availability_topic,
                self.lifecycle == "running" and not self.refresh_pending,
                retain=True,
            )
        except Exception as err:
            _LOG.debug("Lifecycle availability publish failed: %s", err)

    async def refresh_sensors(self, sensors: set[Sensor]) -> None:
        """Publish complete samples before releasing their availability topics."""
        fresh = {
            s
            for s in sensors
            if self.state.last_update.issuperset(s.address)
            and self.state[s] is not None
        }
        for sensor in fresh:
            if sensor in self.state.history:
                self.state.history[sensor][:] = self.state.history[sensor][-1:]
        await self.publish_sensors(states={self.ss[s.id]: self.state[s] for s in fresh})
        for sensor in sensors:
            await self.ss[sensor.id].set_ready(sensor in fresh)
        if not self.refresh_pending:
            return
        if self.lifecycle != "running" or not MQTT.client.is_connected():
            return
        await MQTT.publish_availability(self.availability_topic, True, retain=True)
        self.refresh_pending = False

    async def lifecycle_enter_stale(self, reason: str | None = None) -> bool:
        """Start or extend stale quiet: refresh deadline, set lifecycle, and log."""
        past_stale = time.monotonic() >= self._stale_enter_at
        if self.lifecycle in ("running", "starting") and not past_stale:
            return False

        self._stale_quiet_until = time.monotonic() + OPT.stale_inverter_skip_seconds
        await self.set_lifecycle("stale_quiet")
        if reason is None:
            reason = f"after {OPT.stale_inverter_after_seconds}s without a successful Modbus read"
        _LOG.warning(
            "Inverter %s stale. Skip Modbus for %ss: %s",
            self.opt.ha_prefix,
            OPT.stale_inverter_skip_seconds,
            reason,
        )
        return True

    async def lifecycle_attempt_recovery(self) -> None:
        """Handle stale quiet or run a serial probe when quiet has elapsed."""
        if self.lifecycle != "stale_quiet":
            return
        if time.monotonic() < self._stale_quiet_until:
            await self.set_lifecycle("stale_quiet")
            return

        await self.inv.connect()

        await self.set_lifecycle("stale_probing")

        try:
            await asyncio.sleep(0.005)
            await self.read_identity()
        except Exception as err:
            await self.lifecycle_enter_stale(f"Inverter probe failed: {err!s}")
            return

        try:
            self.serial_matches_config()
            _LOG.info("Inverter %s (%s): resumed", self.index, self.opt.ha_prefix)
            self.refresh_pending = True
            self.lifecycle = "running"
        except ValueError as err:
            await self.lifecycle_enter_stale(str(err))
            return

    async def read_identity(self) -> Identity:
        """Read device type, protocol, and serial via the Identity Component."""
        identity = Identity(self.inv.retrying_unit)  # type: ignore[arg-type]
        await identity.async_update()
        self.identity = identity
        return identity

    def warn_device_type_config(self) -> None:
        """Warn when SENSOR_DEFINITIONS does not match the identity device type."""
        if self.identity is None:
            return
        code = self.identity.device_type_code
        label = self.identity.device_type
        suggested = suggested_sensor_definitions(code)
        cfg = OPT.sensor_definitions
        if suggested != cfg:
            _LOG.warning(
                "Device type %s (%s) suggests SENSOR_DEFINITIONS=%s, config has %s",
                label,
                hex(code),
                suggested,
                cfg,
            )

    def serial_matches_config(self) -> bool:
        """Return whether the last identity read left the serial matching config."""
        if self.identity is None:
            raise ValueError("Identity not read yet")
        expected_ser = self.opt.serial_nr.replace("_", "")
        actual_ser = str(self.identity.serial)
        if expected_ser != actual_ser:
            msg = f"Serial number mismatch. Expected {expected_ser}, got {actual_ser}"
            self.log_bold(msg)
            raise ValueError(msg)
        return True

    async def read_sensors(self, *, sensors: Iterable[Sensor], msg: str = "") -> bool:
        """Read from the Modbus interface."""
        await asyncio.sleep(0.005)
        self.state.last_update = frozenset()
        try:
            await self.inv.read_sensors(sensors)
            self.read_errors = 0
            self._stale_enter_at = time.monotonic() + OPT.stale_inverter_after_seconds
            return True
        except ExceptionGroup as err:
            self.read_errors += 1
            # The driver updates successful blocks before raising the group.
            if self.state.last_update:
                self._stale_enter_at = (
                    time.monotonic() + OPT.stale_inverter_after_seconds
                )
            elif await self.lifecycle_enter_stale():
                return False
            if msg:
                arg0, *argn = err.args if err.args else ("",)
                err.args = tuple([f"{arg0} {msg}".strip(), *argn])

            if msg:
                msg += ": "
            msg += compact_exception_group(err)
            if OPT.debug > 1:
                _LOG.error("ExceptionGroup: %s", msg, exc_info=err)
            else:
                _LOG.error("ExceptionGroup: %s", msg)
        except Exception as err:
            _LOG.fatal("Exception: %s", err)

        return False

    async def write_sensor(
        self, sensor: RWSensor, value: ValType, *, msg: str = ""
    ) -> None:
        """Write to the Modbus interface."""
        await self.inv.write_sensor(sensor, value, msg=msg)

    async def read_sensors_retry(self, *, sensors: list[Sensor], msg: str = "") -> bool:
        """Read sensors with a retry."""
        for c in range(1, 4):
            if c > 1:
                _LOG.warning("Retry %s read %s", c, msg)
            try:
                if await self.read_sensors(sensors=sensors, msg=msg):
                    return True
            except Exception as err:
                _LOG.error("Retry %s read failed %s", c, err)
            await asyncio.sleep(0.2)

        if len(sensors) == 1:
            return False

        _LOG.warning("Retry individual sensors - %s", [s.id for s in sensors])
        errs = []
        for sen in sensors:
            await asyncio.sleep(0.02)
            if not await self.read_sensors_retry(sensors=[sen], msg=sen.name):
                errs.append(sen.name)

        if errs:
            _LOG.error("Could not read sensors: %s", errs)
            return False
        return True

    async def publish_sensors(self, *, states: dict[ASensor, ValType]) -> None:
        """Publish state to HASSH."""
        for state, value in states.items():
            # Entity was never created, don't publish state
            if not state.entity:
                continue
            if value is None:
                await state.publish(self.state[state.opt.sensor])
            else:
                await state.publish(
                    value, force=self.refresh_pending or state.ready is False
                )

    async def connect(self) -> None:
        """Connect."""
        await self.set_lifecycle("starting")
        _LOG.info("Connecting to %s", self.inv.port)
        try:
            await self.inv.connect()
        except ConnectionError as exc:
            raise ConnectionError(
                f"Could not connect to {self.inv.port}: {exc}"
            ) from exc

        _LOG.info("Reading inverter identity (registers 0-7)")
        try:
            await self.read_identity()
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            raise ConnectionError(
                f"No response on the Modbus interface {self.opt.port}: {detail}, "
                "see https://kellerza.github.io/sunsynk/guide/fault-finding"
            ) from exc

        assert self.identity is not None
        self.log_bold(str(self.identity))
        self.warn_device_type_config()
        self.serial_matches_config()

        sensors = list(SOPT.startup)
        _LOG.info("Reading startup sensors %s", ", ".join(s.name for s in sensors))

        if not await self.read_sensors_retry(sensors=sensors):
            raise ConnectionError(
                f"No response on the Modbus interface {self.opt.port}, "
                "see https://kellerza.github.io/sunsynk/guide/fault-finding"
            )
        self.refresh_pending = True
        self.lifecycle = "running"

        tab = pretty_table_sensors(sensors, self.state, [], {})
        _LOG.info("Inverter %s - startup sensors\n%s", self.index, tab)

        # Initial read for all sensors
        sensors = list(SOPT)
        _LOG.info("Reading configured sensors %s", len(sensors))
        await self.read_sensors(sensors=sensors)
        # tab = pretty_table_sensors(sensors, self.inv)
        # _LOG.info("Inverter %s - active sensors\n%s", self.inv.port, tab)

    @property
    def rated_power(self) -> float:
        """Return the inverter power."""
        try:
            return float(self.state[DEFS.rated_power])  # type:ignore[arg-type]
        except (ValueError, TypeError):
            return 0

    def log_bold(self, msg: str) -> None:
        """Log a message."""
        _LOG.info("#" * 60)
        _LOG.info(f"{msg:^60}".rstrip())
        _LOG.info("#" * 60)

    def hass_create_discovery_info(self) -> None:
        """Create discovery info for the inverter."""
        serial_nr = self.opt.serial_nr

        ids = list(self.mqtt_dev.components)

        if self.mqtt_dev.id == "":
            self.mqtt_dev = MQTTDevice(
                identifiers=[serial_nr],
                # https://github.com/kellerza/sunsynk/issues/165
                # name=f"{OPT.manufacturer} AInverter {serial_nr}",
                name=self.opt.ha_prefix,
                model=f"{int(self.rated_power / 1000)}kW Inverter (**{serial_nr[-4:]})",
                manufacturer=OPT.manufacturer,
                components={},
                availability_topics=[self.availability_topic],
                availability_mode="all",
            )
            MQTT.devs.append(self.mqtt_dev)
            self.create_stats_entities()
            for s in self.ss.values():
                if s.visible_on(self):  # type: ignore[arg-type]
                    ids.append(s.opt.sensor.id)

        for s in self.ss.values():
            if s.opt.sensor.id not in ids:
                continue
            try:
                s.entity = s.create_entity(self)  # type: ignore[arg-type]
                if s.opt.schedule.read_every:
                    # Component availability overrides the device list. Keep both topics.
                    topics = (
                        MQTT.availability_topic,
                        self.availability_topic,
                        f"{s.entity.state_topic}/availability",
                    )
                    s.entity.discovery_extra["availability"] = [
                        {"topic": topic} for topic in topics if topic
                    ]
                self.mqtt_dev.components[s.opt.sensor.id] = s.entity
            except Exception as err:
                _LOG.error("Could not create MQTT entity for %s: %s", s, err)

    async def hass_discover_sensors(self, *, mqtt_connect: bool = False) -> bool:
        """Discover all sensors."""
        self.hass_create_discovery_info()
        if mqtt_connect:
            # The broker can still hold per-inverter "online" from the last process.
            # Install the will now, but defer mqtt_entity's automatic online until
            # every per-inverter topic has been reset.
            topic = MQTT.availability_topic
            MQTT.client.will_set(topic, "offline", retain=True)
            MQTT.availability_topic = ""
            try:
                await MQTT.connect(OPT, wait_connected=True)
                for inverter in STATE:
                    await MQTT.publish_availability(
                        inverter.availability_topic, False, retain=True
                    )
            finally:
                MQTT.availability_topic = topic
            await MQTT.publish_availability(topic, True, retain=True)
            await MQTT.monitor_homeassistant_status()
        if self.entity_near_realtime is not None:
            await self.entity_near_realtime.send_state(MQTT, "OFF", retain=True)
        return True

    def init_sensors(self, soptions: SensorOptions | None = None) -> None:
        """Initialize the sensors."""
        soptions = soptions or SOPT
        # Track startup sensors
        for sen in soptions.startup:
            self.state.track(sen)

        # create state entry
        for sopt in soptions.values():
            sen = sopt.sensor
            self.state.track(sen)
            # Retained: HA gets the state as soon as it subscribes after discovery.
            self.ss[sen.id] = ASensor(opt=sopt, retain=True)

    def create_stats_entities(self) -> None:
        """Create entities."""
        dev_id = self.mqtt_dev.id
        name = "timeout"
        self.entity_timeout = MQTTSensorEntity(
            name="RS485 timeout",
            unique_id=f"{dev_id}_{name}",
            unit_of_measurement=" ",
            state_topic=f"{SS_TOPIC}/{self.opt.ha_prefix}/{name}",
            entity_category="diagnostic",
            default_entity_id=slug(f"{self.opt.ha_prefix} {name}".strip()),
        )
        self.mqtt_dev.components[name] = self.entity_timeout
        name = "cb_stats"
        self.entity_cbstats = MQTTSensorEntity(
            name="Callback stats",
            unique_id=f"{self.mqtt_dev.id}_{name}",
            unit_of_measurement=" ",
            state_topic=f"{SS_TOPIC}/{self.opt.ha_prefix}/{name}",
            json_attributes_topic=f"{SS_TOPIC}/{self.opt.ha_prefix}/{name}_attr",
            entity_category="diagnostic",
            default_entity_id=slug(f"{self.opt.ha_prefix} {name}".strip()),
        )
        self.mqtt_dev.components[name] = self.entity_cbstats

        if self.index == 0:
            self._create_near_realtime_switch(dev_id)

    def _create_near_realtime_switch(self, dev_id: str) -> None:
        """MQTT switch: publish every W reading for 10 minutes (#401)."""
        name = "near_realtime"
        state_topic = f"{SS_TOPIC}/{self.opt.ha_prefix}/{name}"

        async def on_command(val: float | str | bool, _: str) -> None:
            enabled = val in (True, "ON", "on", 1, "1")
            NEAR_REALTIME.set(enabled)
            assert self.entity_near_realtime is not None
            await self.entity_near_realtime.send_state(
                MQTT, "ON" if enabled else "OFF", retain=True
            )

        async def on_auto_off() -> None:
            if self.entity_near_realtime is None:
                return
            await self.entity_near_realtime.send_state(MQTT, "OFF", retain=True)

        self.entity_near_realtime = MQTTSwitchEntity(
            name="Near realtime",
            unique_id=f"{dev_id}_{name}",
            state_topic=state_topic,
            command_topic=f"{state_topic}_set",
            entity_category="config",
            default_entity_id=slug(f"{self.opt.ha_prefix} {name}".strip()),
            on_command=on_command,
        )
        self.mqtt_dev.components[name] = self.entity_near_realtime
        NEAR_REALTIME.on_auto_off = on_auto_off

    async def publish_stats(self, period: int) -> None:
        """Publish stats."""
        await self.entity_timeout.send_state(MQTT, self.inv.timeouts)

        # calc stats
        times = self.cb.stat_time
        if not times:
            times = [0]
        attr = {
            "count": len(times),
            "min": min(times),
            "max": max(times),
            "mean": statistics.mean(times),
            "median": statistics.median(times),
            "stdev": statistics.stdev(times) if len(times) > 1 else 0.0,
            "p5": percentile(times, 5),
            "p95": percentile(times, 95),
            "busy_count": self.cb.stat_busy_count,
            "error_count": self.cb.stat_error_count,
        }

        await self.entity_cbstats.send_state(MQTT, attr["mean"])
        await self.entity_cbstats.send_json_attributes(MQTT, attr)
        self.cb.stat_time.clear()
        self.cb.stat_busy_count = 0
        self.cb.stat_error_count = 0


STATE: list[AInverter] = []


def compact_exception_group(err: ExceptionGroup) -> str:
    """Compact exception group."""
    try:
        res = ", ".join([f"{err.__class__.__name__}: {err}" for err in err.exceptions])
        return res.replace("TimeoutError: t", "T")
    except Exception:
        return str(err)
