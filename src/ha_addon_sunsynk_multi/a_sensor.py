"""State of a sensor & entity."""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mqtt_entity import (
    MQTTBinarySensorEntity,
    MQTTClient,
    MQTTEntity,
    MQTTNumberEntity,
    MQTTRWEntity,
    MQTTSelectEntity,
    MQTTSensorEntity,
    MQTTSwitchEntity,
    MQTTTextEntity,
)
from mqtt_entity.client import TopicCallback
from mqtt_entity.helpers import (
    MQTTEntityOptions,
    hass_default_rw_icon,
    hass_device_class,
)

from sunsynk.elinter_controls import timer_choices
from sunsynk.helpers import ValType, slug
from sunsynk.rwsensors import (
    NumberRWSensor,
    RWSensor,
    SelectRWSensor,
    SwitchRWSensor,
    SwitchRWSensor0,
    TimeRWSensor,
)
from sunsynk.sensors import LOG_TRACE, BinarySensor, EnumSensor, TextSensor

from .options import OPT
from .sensor_options import SensorOption

if TYPE_CHECKING:
    from .a_inverter import AInverter


SS_TOPIC = "SS"
_LOG = logging.getLogger(__name__)
"""An array of the Sunsynk driver instances."""
MQTT = MQTTClient(devs=[], origin_name="Sunsynk Add-on")
"""The MQTTClient instance."""


@dataclass(slots=True)
class ASensor:
    """Addon Sensor state & entity."""

    opt: SensorOption
    # istate: int = field()
    entity: MQTTEntity | None = None
    "The entity will be None if hidden."

    def __hash__(self) -> int:
        """Hasable."""
        return self.opt.sensor.__hash__()

    # @property
    # def hidden(self) -> bool:
    #     """Hide state from HA."""
    #     return not self.opt.visible

    _last: ValType = None
    retain: bool = False

    @property
    def value(self) -> ValType:
        """Return the last value."""
        return self._last

    async def publish(self, val: ValType) -> None:
        """Set the value through MQTT."""
        if self.entity is None:
            _LOG.error("no entity %s", self.name)
            return
        if val is None:
            _LOG.debug("Cannot publish %s: value is None", self.name)
            return
        if self._last == val and self.retain:
            return
        if self.opt.sensor.trace:
            _LOG._log(
                LOG_TRACE,
                "MQTT Publish %s=%s %s",
                (self.name, val, "(retain)" if self.retain else ""),
            )
        await self.entity.send_state(MQTT, val, retain=self.retain)
        self._last = val

    @property
    def name(self) -> str:
        """Return the name of the sensor."""
        return self.opt.sensor.name

    def is_measurement(self, units: str) -> bool:
        """Return True if the units are a measurement."""
        return units in {"W", "V", "A", "Hz", "°C", "°F", "%", "Ah", "VA"}

    def visible_on(self, ist: "AInverter") -> bool:
        """Is entity visible on this inverter."""
        if not self.opt.visible:
            return False
        if self.opt.first and ist.index > 0:
            return False
        if self.opt.sensor is None:
            return False
        return True

    def _on_change_factory(self, ist: "AInverter", sensor: RWSensor) -> TopicCallback:
        """Create the callback that queues a write from an MQTT command."""
        if old_ent := ist.mqtt_dev.components.get(sensor.id):
            if isinstance(old_ent, MQTTRWEntity) and old_ent.on_command is not None:
                return old_ent.on_command

        async def on_change(val: float | str | bool, _: str) -> None:
            """On change callback."""
            if ist.elinter and ist.lifecycle != "running":
                _LOG.warning("Ignoring command for offline inverter: %s", sensor.id)
                return
            old_val = ist.write_queue.get(sensor)
            if old_val == val:
                if sensor.trace:
                    _LOG._log(
                        LOG_TRACE,
                        "Queue already contains this update %s=%s",
                        (sensor.id, val),
                    )
                return
            if old_val is not None:
                _LOG.warning(
                    "Skipping write of %s=%s, for new value %s (back of queue)",
                    sensor.id,
                    old_val,
                    val,
                )
                ist.write_queue.move_to_end(sensor)
            if sensor.trace:
                _LOG._log(LOG_TRACE, "Queue update %s=%s", (sensor.id, val))
            ist.write_queue[sensor] = val
            if ist.elinter is None:
                await self.publish(val)

        return on_change

    def create_entity(self, ist: "AInverter", /) -> MQTTEntity:  # noqa: PLR0911
        """Create HASS entity."""
        dev_id = ist.opt.serial_nr
        if not self.visible_on(ist):
            raise ValueError("Entity not visible")
        if self.opt.sensor is None:
            raise ValueError(f"Cannot create entity if no sensor specified: {self}")
        if not dev_id:
            raise ValueError(f"No device specified for create_entity: {self}")

        sensor = self.opt.sensor

        state_topic = f"{SS_TOPIC}/{ist.opt.ha_prefix}/{sensor.id}"
        command_topic = f"{state_topic}_set"

        ent: MQTTEntityOptions = {
            "name": sensor.name,
            "default_entity_id": slug(f"{ist.opt.ha_prefix} {sensor.name}".strip()),
            "state_topic": state_topic,
            "unique_id": f"{dev_id}_{sensor.id}",
            "unit_of_measurement": sensor.unit,
        }

        logger = ist.elinter
        if isinstance(sensor, EnumSensor) or (
            isinstance(sensor, RWSensor)
            and logger is not None
            and not logger.can_write(sensor)
        ):
            self.entity = MQTTSensorEntity(
                **ent,
                # options=sensor.available_values(),
            )
            return self.entity

        if not isinstance(sensor, RWSensor):
            ent["device_class"] = hass_device_class(unit=sensor.unit)
            if isinstance(sensor, BinarySensor):
                self.entity = MQTTBinarySensorEntity(**ent)
            elif isinstance(sensor, TextSensor):
                self.entity = MQTTSensorEntity(**ent)
            else:
                if self.is_measurement(sensor.unit):
                    ent["state_class"] = "measurement"
                self.entity = MQTTSensorEntity(**ent, suggested_display_precision=1)
            return self.entity

        ent["entity_category"] = "config"
        ent["icon"] = hass_default_rw_icon(unit=sensor.unit)

        if isinstance(sensor, NumberRWSensor):
            self.entity = MQTTNumberEntity(
                **ent,
                command_topic=command_topic,
                min=ist.state.resolve_num(sensor.min, 0),
                max=ist.state.resolve_num(sensor.max, 100),
                mode=OPT.number_entity_mode,
                step=abs(sensor.factor)
                if logger
                else (0.1 if sensor.factor < 1 else 1),
                suggested_display_precision=2
                if logger and abs(sensor.factor) == 0.01
                else 1,
                on_command=self._on_change_factory(ist, sensor),
            )
            return self.entity

        if isinstance(sensor, (SwitchRWSensor | SwitchRWSensor0)):
            self.entity = MQTTSwitchEntity(
                **ent,
                command_topic=command_topic,
                on_command=self._on_change_factory(ist, sensor),
            )
            return self.entity

        if isinstance(sensor, SelectRWSensor):
            self.entity = MQTTSelectEntity(
                **ent,
                command_topic=command_topic,
                options=sensor.available_values(),
                on_command=self._on_change_factory(ist, sensor),
            )
            return self.entity

        if isinstance(sensor, TimeRWSensor):
            ent["icon"] = "mdi:clock"
            self.entity = MQTTSelectEntity(
                **ent,
                command_topic=command_topic,
                options=timer_choices(sensor, ist.state, OPT.prog_time_interval)
                if logger
                else sensor.available_values(OPT.prog_time_interval, ist.state),
                on_command=self._on_change_factory(ist, sensor),
            )
            return self.entity

        ent["entity_category"] = "diagnostic"

        self.entity = MQTTTextEntity(
            **ent,
            command_topic=command_topic,
            on_command=self._on_change_factory(ist, sensor),
        )
        return self.entity


@dataclass(slots=True)
class TimeoutState(ASensor):
    """Entity definition for the timeout sensor."""

    def create_entity(self, ist: "AInverter", /) -> MQTTEntity:
        """MQTT entities for stats."""
        dev_id = ist.opt.serial_nr
        if not dev_id:
            raise ValueError(f"No device specified for create_entity! {self}")

        self.entity = MQTTSensorEntity(
            name="RS485 timeouts",
            unique_id=f"{dev_id}_timeouts",
            state_topic=f"{SS_TOPIC}/{ist.opt.ha_prefix}/timeouts",
            entity_category="config",
        )
        return self.entity
