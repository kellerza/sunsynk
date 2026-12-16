"""Test driver."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from mqtt_entity import MQTTNumberEntity, MQTTSelectEntity
from mqtt_entity.helpers import hass_abbreviate

from ha_addon_sunsynk_multi.a_inverter import AInverter
from ha_addon_sunsynk_multi.a_sensor import MQTT, ASensor
from ha_addon_sunsynk_multi.driver import STATE, init_driver
from ha_addon_sunsynk_multi.options import OPT, InverterOptions, Options
from ha_addon_sunsynk_multi.sensor_callback import build_callback_schedule
from ha_addon_sunsynk_multi.sensor_options import DEFS, SOPT, SensorOption
from ha_addon_sunsynk_multi.timer_schedule import Schedule
from sunsynk.definitions.single_phase import SENSORS
from sunsynk.elinter import ElinterUnit
from sunsynk.elinter_controls import BUILTINS
from sunsynk.rwsensors import NumberRWSensor
from sunsynk.solarman import SolarmanUnit
from sunsynk.sunsynk import Sunsynk

from .conftest import NOSCHEDULE


def test_init() -> None:
    """Test init."""
    inv_port = "tcp://127.0.0.1:123"
    inv_option = {"inverters": [{"port": inv_port, "modbus_id": 1}]}

    OPT.load_dict(inv_option)

    AInverter.connections.clear()
    AInverter.solarman_ports.clear()
    mock_conn = MagicMock()
    mock_conn.for_unit.return_value = MagicMock()
    with patch(
        "ha_addon_sunsynk_multi.driver.open_connection", return_value=mock_conn
    ) as open_conn:
        init_driver(OPT)
    assert len(STATE) == 1
    ist = STATE[0].inv
    assert isinstance(ist, Sunsynk)
    assert ist.port == inv_port
    assert ist.read_attempts == 3
    mock_conn.for_unit.assert_called_once_with(1)
    open_conn.assert_called_once_with(
        inv_port, timeout=OPT.timeout, message_spacing=0.05
    )

    AInverter.connections.clear()
    AInverter.solarman_ports.clear()
    OPT.read_message_spacing = 0
    mock_conn = MagicMock()
    mock_conn.for_unit.return_value = MagicMock()
    with patch(
        "ha_addon_sunsynk_multi.driver.open_connection", return_value=mock_conn
    ) as open_conn:
        init_driver(OPT)
    open_conn.assert_called_once_with(inv_port, timeout=OPT.timeout, message_spacing=0)
    OPT.read_message_spacing = 0.05

    AInverter.connections.clear()
    AInverter.solarman_ports.clear()
    solar_port = "solarman://127.0.0.1:8899"
    inv_option = {
        "inverters": [
            {
                "port": solar_port,
                "modbus_id": 1,
                "dongle_serial_number": "101",
            }
        ]
    }
    OPT.inverters = []
    OPT.load_dict(inv_option)
    init_driver(OPT)
    assert len(STATE) == 1
    ist = STATE[0].inv
    assert isinstance(ist, Sunsynk)
    assert isinstance(ist.unit, SolarmanUnit)
    assert ist.port == solar_port
    assert ist.unit.dongle_serial_number == 101


def test_elinter_discovery() -> None:
    """A normally writable setting must have no MQTT command topic."""
    inv = InverterOptions(
        port="elinter://192.168.1.182", modbus_id=1, serial_nr="888", ha_prefix="ss"
    )
    opt = Options(inverters=[inv], read_sensors_batch_size=60)
    try:
        init_driver(opt)
        (ist,) = STATE
        assert isinstance(ist.inv.unit, ElinterUnit)
        assert ist.inv.read_sensors_batch_size == 20
        assert not AInverter.connections
        ist.create_stats_entities()
        assert ist.entity_timeout.name == "E-Linter timeout"
        sensor = ASensor(
            opt=SensorOption(
                sensor=NumberRWSensor(230, "Charge current", "A"),
                schedule=NOSCHEDULE,
                visible=True,
            )
        )
        discovery = hass_abbreviate(sensor.create_entity(ist).as_discovery_dict)
        assert discovery["p"] == "sensor"
        assert discovery["stat_t"] == "SS/ss/charge_current"
        assert "cmd_t" not in discovery
        opt.inverters.append(inv)
        with pytest.raises(ValueError, match="one inverter"):
            init_driver(opt)
    finally:
        STATE.clear()


async def test_elinter_controls() -> None:
    """Opt-in, explicit names for sensitive controls and no optimistic MQTT state."""
    opt = Options(sensors=["battery_low_capacity"])
    opt.load_dict(
        {
            "inverters": [
                {
                    "port": "elinter://192.168.1.182",
                    "ha_prefix": "lab",
                    "serial_nr": "1234567890",
                    "modbus_id": 1,
                    "elinter_allow_writes": True,
                }
            ]
        }
    )
    opt.sensors = ["battery_low_capacity"]
    try:
        init_driver(opt)
        (ist,) = STATE
        assert isinstance(ist.inv.unit, ElinterUnit)
        ist.lifecycle = "running"
        assert ist.inv.unit.can_write(BUILTINS["battery_low_capacity"])
        assert not ist.inv.unit.can_write(NumberRWSensor(230, "Prog4 power", "W"))
        for name, enabled in (
            ("prog4_power", True),
            ("prog2_charge", True),
            ("bms_protocol", False),
            ("grid_charge_battery_current", False),
            ("solar_export", False),
            ("date_time", False),
            ("battery_low_capacity", True),
        ):
            setting = BUILTINS[name]
            sensor = ASensor(
                opt=SensorOption(sensor=setting, schedule=NOSCHEDULE, visible=True)
            )
            entity = sensor.create_entity(ist)
            discovery = hass_abbreviate(entity.as_discovery_dict)
            assert ("cmd_t" in discovery) == enabled
            if name == "prog4_power":
                assert isinstance(entity, MQTTNumberEntity)
                assert entity.on_command is not None
                callback = cast(
                    Callable[[str, str], Awaitable[None]], entity.on_command
                )
                with (
                    patch.object(ASensor, "publish") as publish,
                    patch.object(
                        ElinterUnit, "write_sensor", return_value=(4999,)
                    ) as write,
                ):
                    await callback("4999", entity.command_topic)
                    await ist.write_sensor(setting, ist.write_queue.pop(setting))
                    write.assert_awaited_once_with(setting, "4999")
                    publish.assert_not_called()
                    await callback("4123", entity.command_topic)
                    assert ist.write_queue
                    await ist.set_lifecycle("stale_quiet")
                    await callback("4567", entity.command_topic)
                    assert not ist.write_queue
                    ist.lifecycle = "running"
        opt.sensor_definitions = "three-phase"
        with pytest.raises(ValueError, match="single-phase"):
            init_driver(opt)
    finally:
        STATE.clear()


@pytest.mark.parametrize("enabled", [False, True])
def test_elinter_all_control_topics(enabled: bool) -> None:
    """Check discovery for every setting with and without write access."""
    inv = InverterOptions(
        port="elinter://192.168.1.182",
        modbus_id=1,
        serial_nr="1234567890",
        ha_prefix="lab",
        elinter_allow_writes=enabled,
    )
    try:
        init_driver(Options(inverters=[inv], sensors=list(BUILTINS)))
        (ist,) = STATE
        ist.state.update(dict(enumerate((30, 530, 900, 1300, 1700, 2100), 250)))
        for setting in BUILTINS.values():
            sensor = ASensor(
                opt=SensorOption(sensor=setting, schedule=NOSCHEDULE, visible=True)
            )
            discovery = hass_abbreviate(sensor.create_entity(ist).as_discovery_dict)
            assert ("cmd_t" in discovery) == enabled, setting.id
    finally:
        STATE.clear()


@pytest.mark.parametrize("flag", ["false", "true", "off", 1, None])
def test_elinter_requires_boolean(flag: object) -> None:
    """A quoted false must never enable writes."""
    with pytest.raises(ValueError, match="ELINTER_ALLOW_WRITES"):
        Options().load_dict({"INVERTERS": [{"ELINTER_ALLOW_WRITES": flag}]})


def test_elinter_first_inverter_only() -> None:
    """Only the first logger gets controls named in SENSORS_FIRST_INVERTER."""
    opt = Options()
    opt.load_dict(
        {
            "INVERTERS": [
                {
                    "PORT": f"elinter://192.168.1.{i}",
                    "HA_PREFIX": f"lab{i}",
                    "MODBUS_ID": 1,
                    "SERIAL_NR": f"123456789{i}",
                    "ELINTER_ALLOW_WRITES": True,
                }
                for i in (1, 2)
            ],
            "SENSORS": ["settings", "advanced"],
            "SENSORS_FIRST_INVERTER": ["Grid Charge Battery current"],
        }
    )
    try:
        init_driver(opt)
        assert len(STATE) == 2
        for i, ist in enumerate(STATE):
            unit = ist.inv.unit
            assert isinstance(unit, ElinterUnit)
            assert unit.can_write(BUILTINS["grid_charge_battery_current"]) == (i == 0)
            assert unit.can_write(BUILTINS["prog1_time"])
            assert not unit.can_write(BUILTINS["battery_shutdown_capacity"])
    finally:
        STATE.clear()


async def test_verified_write_on_poll_tick() -> None:
    """A scheduled read of the same word must not suppress the MQTT update."""
    inv = InverterOptions(
        port="elinter://192.168.1.182",
        modbus_id=1,
        serial_nr="1234567890",
        ha_prefix="lab",
        elinter_allow_writes=True,
    )
    charge, sell = BUILTINS["prog4_charge"], BUILTINS["prog4_sell"]
    schedule = Schedule("rw", read_every=5, change_any=True)
    try:
        init_driver(Options(inverters=[inv]))
        (ist,) = STATE
        ist.lifecycle = "running"
        with patch.dict(
            SOPT,
            {
                s: SensorOption(sensor=s, schedule=schedule, visible=True)
                for s in (charge, sell)
            },
            clear=True,
        ):
            ist.init_sensors()
            ist.state.update({277: 4})
            ist.write_queue[charge] = "Allow Grid"
            build_callback_schedule(ist)
            with (
                patch.object(ElinterUnit, "write_sensor", return_value=(5,)),
                patch.object(
                    ElinterUnit, "read_holding_registers", return_value=[5]
                ) as read,
                patch.object(ist, "publish_sensors") as publish,
            ):
                await ist.cb.callback(5)
                await asyncio.sleep(0)
                read.assert_awaited_once_with(277, 1)
                publish.assert_awaited_once_with(
                    states={ist.ss[charge.id]: "Allow Grid"}
                )
    finally:
        STATE.clear()


async def test_adjacent_slots_in_order() -> None:
    """Move the later slot first so that the previous slot can use its old time."""
    inv = InverterOptions(
        port="elinter://192.168.1.182",
        modbus_id=1,
        serial_nr="1234567890",
        ha_prefix="lab",
        elinter_allow_writes=True,
    )
    try:
        init_driver(Options(inverters=[inv]))
        (ist,) = STATE
        ist.write_queue[BUILTINS["prog5_time"]] = "18:00"
        ist.write_queue[BUILTINS["prog4_time"]] = "17:00"
        assert [(s.id, v) for s, v in ist.pending_writes()] == [
            ("prog5_time", "18:00"),
            ("prog4_time", "17:00"),
        ]
    finally:
        STATE.clear()


async def test_elinter_conflicting_dongle() -> None:
    """A leftover Solarman serial must never silently rewrite the transport."""
    inv = InverterOptions(
        port="elinter://192.168.1.182",
        modbus_id=1,
        serial_nr="1234567890",
        ha_prefix="lab",
        dongle_serial_number=12345,
    )
    with (
        patch("mqtt_entity.options.MQTTOptions.init_addon"),
        pytest.raises(ValueError, match="DONGLE_SERIAL_NUMBER"),
    ):
        await Options(inverters=[inv]).init_addon()


@pytest.mark.parametrize("names", [["settings"], ["prog1_time"]])
def test_timer_discovery_recovers(names: list[str]) -> None:
    """Missing startup registers must not permanently hide timer selectors."""
    inv = InverterOptions(
        port="elinter://192.168.1.182",
        modbus_id=1,
        serial_nr="1234567890",
        ha_prefix="lab",
        elinter_allow_writes=True,
    )
    with (
        patch.object(OPT, "sensors", names),
        patch.object(OPT, "sensors_first_inverter", []),
        patch.object(DEFS, "all", SENSORS.all),
        patch.object(MQTT, "devs", []),
        patch.dict(SOPT, clear=True),
        patch.object(SOPT, "startup", []),
    ):
        try:
            init_driver(Options(inverters=[inv], sensors=names))
            (ist,) = STATE
            SOPT.init_sensors()
            ist.init_sensors()
            ist.state.update({16: 50000, 17: 0})
            ist.hass_create_discovery_info()
            components = ist.mqtt_dev.components
            assert "prog1_time" not in components
            ist.state.update(dict(enumerate((30, 530, 900, 1300, 1700, 2100), 250)))
            expected = (
                {f"prog{i}_time" for i in range(1, 7)}
                if "settings" in names
                else set(names)
            )
            assert {k for k in components if k.endswith("_time")} == expected
            for name in expected:
                selector = components[name]
                assert isinstance(selector, MQTTSelectEntity)
                assert len(selector.options) > 1
        finally:
            STATE.clear()
