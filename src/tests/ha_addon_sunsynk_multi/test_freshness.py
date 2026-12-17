"""Exercise state and availability together with the real scheduler."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ha_addon_sunsynk_multi.a_inverter import AInverter
from ha_addon_sunsynk_multi.a_sensor import MQTT
from ha_addon_sunsynk_multi.options import InverterOptions
from ha_addon_sunsynk_multi.sensor_callback import build_callback_schedule
from ha_addon_sunsynk_multi.sensor_options import SOPT, SensorOption
from ha_addon_sunsynk_multi.timer_schedule import Schedule
from sunsynk.definitions.single_phase import SENSORS
from sunsynk.rwsensors import NumberRWSensor
from sunsynk.sunsynk import HoldingUnit, Sunsynk

pytestmark = pytest.mark.asyncio
CLOCK = SENSORS.all["date_time"]
NEW = "2026-12-13 0:35:39"


def inverter() -> AInverter:
    """Set up a previously connected inverter after the stale timeout."""
    ist = AInverter(
        index=0,
        opt=InverterOptions(ha_prefix="ss", serial_nr="888", modbus_id=1),
        inv=Sunsynk(unit=MagicMock(spec=HoldingUnit)),
    )
    ist.inv.state = ist.state
    ist.identity = MagicMock(serial="888", device_type_code=3)
    ist.init_sensors()
    for sen in ist.ss.values():
        sen.create_entity(ist)
    build_callback_schedule(ist)
    ist.lifecycle = "stale_quiet"
    return ist


@pytest.mark.parametrize(
    "case",
    ["due", "later", "failed", "unchanged", "startup", "publish_error"],
)
async def test_first_refresh(case: str) -> None:
    """A matching identity permits work. Availability waits for a fresh publication."""
    sensor = SensorOption(
        sensor=CLOCK,
        schedule=Schedule(read_every=60, report_every=60, change_any=True),
        visible=True,
    )
    events: list[str] = []
    failed = case == "failed"

    async def publish(topic: str, online: bool, **kwargs: object) -> None:
        if online and topic == ist.availability_topic:
            events.append("online")

    async def states(*, states: dict) -> None:
        if case == "publish_error":
            raise TimeoutError
        events.append(states[ist.ss["date_time"]])

    async def read(sensors: list) -> None:
        assert CLOCK in sensors
        events.append("read")
        await ist.set_lifecycle(None)
        if failed:
            raise ExceptionGroup("failed", [TimeoutError()])
        ist.state.update({22: 0x1A0C, 23: 0x0D00, 24: 0x2327})

    with (
        patch.dict(SOPT, {CLOCK: sensor}, clear=True),
        patch.object(SOPT, "startup", [CLOCK]),
        patch.object(MQTT.client, "is_connected", return_value=True),
        patch.object(MQTT, "publish_availability", side_effect=publish),
    ):
        ist = inverter()
        ist.state.update(
            {22: 0x1A0C, 23: 0x0D00, 24: 0x2327 if case == "unchanged" else 0x1D39}
        )
        if case == "later":
            ist.sched.read[60].next_run = 450
        if case in ("later", "unchanged"):
            ist.sched.report[60].next_run = 450
        with (
            patch.object(ist, "read_identity", new_callable=AsyncMock),
            patch.object(ist.inv, "read_sensors", side_effect=read),
            patch.object(ist, "publish_sensors", side_effect=states),
        ):
            if case == "startup":
                await ist.connect()
                assert "online" not in events
                events.clear()
            if case == "publish_error":
                with pytest.raises(TimeoutError):
                    await ist.cb.callback(400)
                assert events == ["read"]
                return
            await ist.cb.callback(400)
            if failed:
                assert events == ["read"]
                assert ist.lifecycle == "stale_quiet"
                failed = False
                ist._stale_quiet_until = 0
                events.clear()
                await ist.cb.callback(401)
            assert events == [
                "read",
                NEW,
                "online",
            ]


async def test_startup_resets_both_inverters_before_global_online() -> None:
    """An old retained online must not be exposed by the global birth message."""
    with patch.dict(SOPT, clear=True):
        first = inverter()
        second = inverter()
    second.opt.ha_prefix = "second"
    topic = "SS/availability_ss_second"
    events: list[tuple[str, bool]] = []

    async def publish(key: str, online: bool, *, retain: bool) -> None:
        assert retain
        events.append((key, online))

    async def connect(*args: object, **kwargs: object) -> None:
        if MQTT.availability_topic:
            events.append((MQTT.availability_topic, True))

    with (
        patch("ha_addon_sunsynk_multi.a_inverter.STATE", [first, second]),
        patch.object(first, "hass_create_discovery_info"),
        patch.object(MQTT, "availability_topic", topic),
        patch.object(MQTT.client, "will_set") as will,
        patch.object(MQTT, "publish_availability", side_effect=publish),
        patch.object(MQTT, "connect", side_effect=connect),
        patch.object(MQTT, "monitor_homeassistant_status", new_callable=AsyncMock),
    ):
        await first.hass_discover_sensors(mqtt_connect=True)
        assert events == [
            (first.availability_topic, False),
            (second.availability_topic, False),
            (topic, True),
        ]
        assert MQTT.availability_topic == topic
        will.assert_called_once_with(topic, "offline", retain=True)


async def test_first_numeric_report_excludes_old_average() -> None:
    """A small change must not be lost to thresholds or an old average."""
    soc = SENSORS.all["battery_soc"]
    opt = SensorOption(
        sensor=soc,
        schedule=Schedule(read_every=15, report_every=300, change_by=20),
        visible=True,
    )
    with patch.dict(SOPT, {soc: opt}, clear=True):
        ist = inverter()
        ist.state.update({soc.address[0]: 50})
        ist.state.update({soc.address[0]: 51})
        ist.sched.report[300].next_run = 650

        async def read(*args: object) -> None:
            ist.state.update({soc.address[0]: 52})

        with (
            patch.object(ist, "read_identity", new_callable=AsyncMock),
            patch.object(ist.inv, "read_sensors", side_effect=read),
            patch.object(ist, "publish_sensors", new_callable=AsyncMock) as pub,
            patch.object(MQTT.client, "is_connected", return_value=True),
            patch.object(MQTT, "publish_availability", new_callable=AsyncMock),
        ):
            await ist.cb.callback(400)
            pub.assert_awaited_once_with(states={ist.ss[soc.id]: 52})
            assert ist.state.history[soc] == [52]


@pytest.mark.parametrize("missing_clock", [True, False])
async def test_partial_refresh(missing_clock: bool) -> None:
    """One unreadable block must neither revive stale data nor block other sensors."""
    soc = SENSORS.all["battery_soc"]
    missing, healthy = (CLOCK, soc) if missing_clock else (soc, CLOCK)
    options = {
        s: SensorOption(
            sensor=s,
            schedule=Schedule(read_every=5, report_every=10),
            visible=True,
        )
        for s in (CLOCK, soc)
    }
    failed = True

    async def read(start: int, count: int) -> list[int]:
        if failed and start == missing.address[0]:
            raise TimeoutError
        return [0x1A0C, 0x0D00, 0x2327] if start == 22 else [52]

    with (
        patch.dict(SOPT, options, clear=True),
        patch.object(MQTT.client, "is_connected", return_value=True),
        patch.object(MQTT, "publish", new_callable=AsyncMock) as pub,
    ):
        ist = inverter()
        ist.state.update({22: 0x1A0C, 23: 0x0D00, 24: 0x1D39, soc.address[0]: 41})
        good = f"SS/ss/{healthy.id}"
        bad = f"SS/ss/{missing.id}"
        with (
            patch.object(ist, "read_identity", new_callable=AsyncMock),
            patch.object(ist.inv, "read_holding_registers", side_effect=read),
        ):
            await ist.cb.callback(400)
            assert ist.lifecycle == "running"
            messages = [(c.args[0], str(c.args[1])) for c in pub.await_args_list]
            assert (bad + "/availability", "offline") in messages
            assert (good, "52" if missing_clock else NEW) in messages
            assert messages[-1] == (ist.availability_topic, "online")
            ist._stale_enter_at = 0
            await ist.cb.callback(410)
            assert ist.lifecycle == "running"
            assert not any(c.args[0] == bad for c in pub.await_args_list)
            pub.reset_mock()
            failed = False
            await ist.cb.callback(415)
            messages = [(c.args[0], str(c.args[1])) for c in pub.await_args_list]
            assert messages.index(
                (bad, NEW if missing_clock else "52")
            ) < messages.index((bad + "/availability", "online"))


async def test_discovery_and_unchanged_clock() -> None:
    """Retain all availability conditions and force an unchanged reading on recovery."""
    opt = SensorOption(sensor=CLOCK, schedule=Schedule(read_every=60), visible=True)
    with (
        patch.dict(SOPT, {CLOCK: opt}, clear=True),
        patch("ha_addon_sunsynk_multi.a_inverter.DEFS", SENSORS),
        patch.object(MQTT, "availability_topic", "SS/app"),
        patch.object(MQTT, "devs", []),
        patch.object(MQTT.client, "is_connected", return_value=True),
        patch.object(MQTT, "publish", new_callable=AsyncMock) as pub,
    ):
        ist = inverter()
        ist.hass_create_discovery_info()
        entity = ist.ss[CLOCK.id].entity
        assert entity is not None
        assert ist.mqtt_dev.availability_mode == "all"
        gate = f"{entity.state_topic}/availability"
        assert entity.as_discovery_dict["availability"] == [
            {"topic": "SS/app"},
            {"topic": ist.availability_topic},
            {"topic": gate},
        ]
        await ist.ss[CLOCK.id].publish(NEW)
        pub.reset_mock()
        ist.lifecycle = "running"
        ist.refresh_pending = True
        ist.state.update({22: 0x1A0C, 23: 0x0D00, 24: 0x2327})
        await ist.refresh_sensors({CLOCK})
        assert [c.args for c in pub.await_args_list] == [
            (entity.state_topic, NEW),
            (gate, "online"),
            (ist.availability_topic, "online"),
        ]


async def test_queued_write_before_refresh() -> None:
    """Process a queued change before publishing the first batch."""
    setting = NumberRWSensor(100, "setting", max=100)
    opt = SensorOption(sensor=setting, schedule=Schedule(read_every=5), visible=True)
    events: list[str] = []

    async def write(sensor: NumberRWSensor, value: int) -> None:
        assert sensor == setting and value == 42
        events.append("write")

    async def read(sensors: list) -> None:
        assert setting in sensors
        ist.state.update({100: 42})

    async def publish(topic: str, value: str, **kwargs: object) -> None:
        if topic == ist.availability_topic and value == "online":
            events.append("online")
        if topic == "SS/ss/setting":
            events.append(str(value))

    with (
        patch.dict(SOPT, {setting: opt}, clear=True),
        patch.object(MQTT.client, "is_connected", return_value=True),
        patch.object(MQTT, "publish", side_effect=publish),
    ):
        ist = inverter()
        ist.write_queue[setting] = 42
        with (
            patch.object(ist, "read_identity", new_callable=AsyncMock),
            patch.object(ist.inv, "read_sensors", side_effect=read),
            patch.object(ist, "write_sensor", side_effect=write),
        ):
            await ist.cb.callback(400)
        assert events == ["write", "42", "online"]
        assert not ist.write_queue
