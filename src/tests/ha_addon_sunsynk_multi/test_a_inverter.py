"""Tests for ha_addon_sunsynk_multi.a_inverter."""

import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from modbus_connection import ModbusTimeoutError

from ha_addon_sunsynk_multi.a_inverter import AInverter
from ha_addon_sunsynk_multi.a_sensor import MQTT, ASensor
from ha_addon_sunsynk_multi.options import OPT, InverterOptions
from ha_addon_sunsynk_multi.sensor_options import (
    DEFS,
    SensorOption,
    import_definitions,
)
from sunsynk.definitions.single_phase import SENSORS
from sunsynk.identity import Identity
from sunsynk.state import InverterState
from sunsynk.sunsynk import Sunsynk

from .conftest import NOSCHEDULE

# Avoid lifecycle MQTT publish calling wait_connected() (no broker in unit tests).
P_MOCK_MQTT_PUBLISH_AVAILABILITY = patch(
    "ha_addon_sunsynk_multi.a_inverter.MQTT.publish_availability",
    new_callable=AsyncMock,
)


def _ist(inv_opt: InverterOptions, inv: Sunsynk, *, state: InverterState) -> AInverter:
    """Build an AInverter with the given Sunsynk."""
    return AInverter(index=0, opt=inv_opt, inv=inv, state=state, ss={})  # type: ignore[arg-type]


async def test_set_lifecycle_publish_availability_uses_retain() -> None:
    """Per-inverter lifecycle MQTT must be retained (HA after broker restart)."""
    inv_opt = InverterOptions(
        modbus_id=1, ha_prefix="my_inv", serial_nr="1", port="tcp://x:502"
    )
    mock_ss = MagicMock(spec=Sunsynk)
    mock_ss.read_sensors = AsyncMock()
    mock_ss.connect = AsyncMock()
    ist = AInverter(index=0, opt=inv_opt, inv=mock_ss, ss={})  # type: ignore[arg-type]

    mock_client = MagicMock()
    mock_client.is_connected.return_value = True
    with patch.object(MQTT, "client", mock_client):
        with patch.object(
            MQTT, "publish_availability", new_callable=AsyncMock
        ) as pub_av:
            await ist.set_lifecycle("running")
    pub_av.assert_awaited_once_with("SS/availability_1_my_inv", True, retain=True)


async def test_ss_tcp_read(
    state: InverterState,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Simulate a timeout during retry read.

    https://github.com/kellerza/sunsynk/issues/180
    """
    unit = MagicMock()
    unit.read_holding_registers = AsyncMock(side_effect=TimeoutError("test"))
    ss = Sunsynk(unit=unit, port="tcp://1.1.1.1", state=state)
    battery_soc = SENSORS.all["battery_soc"]
    ss.state.track(SENSORS.rated_power)
    ss.state.track(battery_soc)

    inv_opt = InverterOptions(modbus_id=1, ha_prefix="test")
    ist = _ist(inv_opt, ss, state=state)
    # Default _stale_enter_at is inf until a successful read arms the deadline.

    sensors = [SENSORS.rated_power]

    assert await ist.read_sensors(sensors=sensors) is False

    res = await ist.read_sensors_retry(sensors=sensors)
    assert res is False
    assert "Could not read" not in caplog.text

    # more sensors to retry individual
    sensors.append(battery_soc)

    res = await ist.read_sensors_retry(sensors=sensors)
    assert res is False
    assert "Could not read" in caplog.text


async def test_stale_skip_after_successive_read_errors(state: InverterState) -> None:
    """Enter stale quiet after read failures once the grace window (seconds) has elapsed."""
    old_a = OPT.stale_inverter_after_seconds
    old_s = OPT.stale_inverter_skip_seconds
    try:
        OPT.stale_inverter_after_seconds = 2
        OPT.stale_inverter_skip_seconds = 60

        inv_opt = InverterOptions(
            modbus_id=1,
            ha_prefix="st",
            serial_nr="888",
            port="tcp://stale-skip-test:502",
        )
        mock_ss = MagicMock(spec=Sunsynk)
        eg_fail = ExceptionGroup("read", (RuntimeError("crc"),))
        mock_ss.read_sensors = AsyncMock(side_effect=[eg_fail, eg_fail])
        mock_ss.connect = AsyncMock()

        import_definitions()
        state.track(DEFS.rated_power)
        ist = _ist(inv_opt, mock_ss, state=state)

        with P_MOCK_MQTT_PUBLISH_AVAILABILITY:
            # Finite deadline: failures before deadline only increment read_errors.
            ist._stale_enter_at = time.monotonic() + 100.0
            assert await ist.read_sensors(sensors=[DEFS.rated_power]) is False
            assert ist.lifecycle == "starting"
            assert ist.read_errors == 1

            ist._stale_enter_at = time.monotonic() - 1.0
            assert await ist.read_sensors(sensors=[DEFS.rated_power]) is False
            assert ist.lifecycle == "stale_quiet"
            assert ist._stale_quiet_until > 0
            assert ist.read_errors == 2
    finally:
        OPT.stale_inverter_after_seconds = old_a
        OPT.stale_inverter_skip_seconds = old_s


async def test_attempt_stale_recovery_quiet_period_skips_connect(
    state: InverterState,
) -> None:
    """During stale quiet, attempt_stale_recovery does not call connect."""
    old_a = OPT.stale_inverter_after_seconds
    old_skip = OPT.stale_inverter_skip_seconds
    try:
        OPT.stale_inverter_after_seconds = 1
        OPT.stale_inverter_skip_seconds = 60

        inv_opt = InverterOptions(
            modbus_id=1,
            ha_prefix="q",
            serial_nr="888",
            port="tcp://stale-quiet-test:502",
        )
        mock_ss = MagicMock(spec=Sunsynk)
        mock_ss.read_sensors = AsyncMock(
            side_effect=ExceptionGroup("read", (TimeoutError("timeout"),))
        )
        mock_ss.connect = AsyncMock()

        import_definitions()
        state.track(DEFS.rated_power)
        ist = _ist(inv_opt, mock_ss, state=state)
        # Arm stale: failures only count after a successful read set a finite deadline;
        # simulate "deadline already passed" for this scenario.
        ist._stale_enter_at = time.monotonic() - 1.0

        with P_MOCK_MQTT_PUBLISH_AVAILABILITY:
            assert await ist.read_sensors(sensors=[DEFS.rated_power]) is False
            assert ist.lifecycle == "stale_quiet"

            await ist.lifecycle_attempt_recovery()
        mock_ss.connect.assert_not_called()
    finally:
        OPT.stale_inverter_after_seconds = old_a
        OPT.stale_inverter_skip_seconds = old_skip


async def test_attempt_stale_recovery_probe_success_returns_to_running(
    state: InverterState,
) -> None:
    """After quiet elapses, identity probe resumes when serial matches config."""
    old_skip = OPT.stale_inverter_skip_seconds
    try:
        OPT.stale_inverter_skip_seconds = 60

        inv_opt = InverterOptions(
            modbus_id=1,
            ha_prefix="ok",
            serial_nr="888",
            port="tcp://stale-probe-ok:502",
        )
        mock_ss = MagicMock()
        mock_ss.connect = AsyncMock()

        import_definitions()
        ist = _ist(inv_opt, mock_ss, state=state)

        async def fake_read_identity() -> Identity:
            identity = MagicMock(spec=Identity)
            identity.serial = "888"
            identity.device_type_code = 3
            identity.device_type = "Single-phase hybrid"
            identity.protocol = "1.0"
            ist.identity = identity
            return identity

        mono = [0.0]

        def fake_monotonic() -> float:
            return mono[0]

        with (
            patch(
                "ha_addon_sunsynk_multi.a_inverter.time.monotonic",
                new=fake_monotonic,
            ),
            patch(
                "ha_addon_sunsynk_multi.a_inverter.asyncio.sleep",
                new_callable=AsyncMock,
            ),
            patch.object(ist, "read_identity", side_effect=fake_read_identity),
            P_MOCK_MQTT_PUBLISH_AVAILABILITY,
        ):
            await ist.lifecycle_enter_stale("test setup")
            mono[0] = 10_000.0
            await ist.lifecycle_attempt_recovery()

        mock_ss.connect.assert_called_once()
        assert ist.lifecycle == "running"
    finally:
        OPT.stale_inverter_skip_seconds = old_skip


async def test_attempt_stale_recovery_probe_failure_reenters_stale(
    state: InverterState,
) -> None:
    """If the identity probe fails, lifecycle returns to stale_quiet."""
    old_skip = OPT.stale_inverter_skip_seconds
    try:
        OPT.stale_inverter_skip_seconds = 60

        inv_opt = InverterOptions(
            modbus_id=1,
            ha_prefix="bad",
            serial_nr="888",
            port="tcp://stale-probe-fail:502",
        )
        mock_ss = MagicMock()
        mock_ss.connect = AsyncMock()

        import_definitions()
        ist = _ist(inv_opt, mock_ss, state=state)

        mono = [0.0]

        def fake_monotonic() -> float:
            return mono[0]

        with (
            patch(
                "ha_addon_sunsynk_multi.a_inverter.time.monotonic",
                new=fake_monotonic,
            ),
            patch(
                "ha_addon_sunsynk_multi.a_inverter.asyncio.sleep",
                new_callable=AsyncMock,
            ),
            patch.object(ist, "read_identity", side_effect=OSError("bus")),
            P_MOCK_MQTT_PUBLISH_AVAILABILITY,
        ):
            await ist.lifecycle_enter_stale("test setup")
            mono[0] = 10_000.0
            await ist.lifecycle_attempt_recovery()

        mock_ss.connect.assert_called_once()
        assert ist.lifecycle == "stale_quiet"
    finally:
        OPT.stale_inverter_skip_seconds = old_skip


async def test_connect_identity_failure_includes_cause() -> None:
    """Identity read failure must keep the underlying error in ConnectionError."""
    inv_opt = InverterOptions(
        modbus_id=1,
        ha_prefix="id",
        serial_nr="888",
        port="solarman://192.168.5.30:50500",
    )
    mock_ss = MagicMock(spec=Sunsynk)
    mock_ss.connect = AsyncMock()
    mock_ss.port = inv_opt.port
    ist = AInverter(index=0, opt=inv_opt, inv=mock_ss, ss={})  # type: ignore[arg-type]

    with (
        patch.object(
            ist,
            "read_identity",
            side_effect=OSError("Failed to read register 0: TimeoutError"),
        ),
        P_MOCK_MQTT_PUBLISH_AVAILABILITY,
        pytest.raises(ConnectionError, match="TimeoutError") as raised,
    ):
        await ist.connect()

    assert "solarman://192.168.5.30:50500" in str(raised.value)


async def test_read_identity_retries_dropped_reply(state: InverterState) -> None:
    """READ_ATTEMPTS must cover the identity read (regs 0-7), not only sensor reads."""
    unit = MagicMock()
    unit.read_holding_registers = AsyncMock(
        side_effect=[
            ModbusTimeoutError("no reply"),
            # device type 6, protocol 1.4, serial "2303218594"
            [6, 0, 0x0104, 0x3233, 0x3033, 0x3231, 0x3835, 0x3934],
        ]
    )
    inv_opt = InverterOptions(modbus_id=1, ha_prefix="id", serial_nr="2303218594")
    ss = Sunsynk(unit=unit, port="/dev/ttyUSB0", state=state, read_attempts=3)

    identity = await _ist(inv_opt, ss, state=state).read_identity()

    assert unit.read_holding_registers.await_count == 2
    assert identity.serial == "2303218594"


async def test_prog_capacity_limit_before_state(state: InverterState) -> None:
    """HA rejects a new target if it still has the old Low Batt minimum."""
    import_definitions()
    opt = InverterOptions(modbus_id=1, ha_prefix="test", serial_nr="888")
    ist = _ist(opt, MagicMock(), state=state)
    prog = SENSORS.all["prog2_capacity"]
    target = ASensor(SensorOption(prog, NOSCHEDULE, visible=True), retain=True)
    ist.ss[prog.id] = target
    state.track(SENSORS.all["battery_low_capacity"], prog)

    with (
        patch.object(MQTT, "devs", []),
        patch.object(MQTT, "_last_discovery", {}),
        patch.object(MQTT, "clean_entities", 0),
        patch.object(MQTT, "topic_subscribe"),
        patch.object(MQTT, "publish") as publish,
    ):
        state.update({219: 15, 269: 15})
        ist.hass_create_discovery_info()
        await ist.publish_sensors(states={target: 15})
        publish.reset_mock()

        state.update({219: 12, 269: 12})
        ist.hass_create_discovery_info()
        ist.mqtt_dev.flag_discovery()
        await ist.publish_sensors(states={target: 12})
        first = publish.await_args_list[0]
        assert first.args[0].endswith("/config")
        assert json.loads(first.args[1])["cmps"][prog.id]["min"] == 12
        assert publish.await_args_list[-1].args == ("SS/test/prog2_capacity", "12")


async def test_programme_options_before_state(state: InverterState) -> None:
    """Moving Prog 5 must advertise the new Prog 4 range before the time report."""
    import_definitions()
    opt = InverterOptions(modbus_id=1, ha_prefix="test", serial_nr="888")
    ist = _ist(opt, MagicMock(), state=state)
    prog3, prog4, prog5, prog6 = (SENSORS.all[f"prog{i}_time"] for i in range(3, 7))
    state.track(prog3, prog4, prog5, prog6)
    for prog in (prog4, prog5):
        ist.ss[prog.id] = ASensor(
            SensorOption(prog, NOSCHEDULE, visible=True), retain=True
        )
    target = ist.ss[prog5.id]
    with (
        patch.object(MQTT, "devs", []),
        patch.object(MQTT, "_last_discovery", {}),
        patch.object(MQTT, "clean_entities", 0),
        patch.object(MQTT, "topic_subscribe"),
        patch.object(MQTT, "publish") as publish,
    ):
        state.update({252: 1300, 253: 1430, 254: 1700, 255: 2330})
        ist.hass_create_discovery_info()
        await ist.publish_sensors(states={target: "17:00"})
        for raw, reported in ((2300, "23:00"), (1700, "17:00")):
            publish.reset_mock()
            state.update({254: raw})
            ist.hass_create_discovery_info()
            ist.mqtt_dev.flag_discovery()
            await ist.publish_sensors(states={target: reported})
            first = publish.await_args_list[0]
            assert first.args[0].endswith("/config")
            options = json.loads(first.args[1])["cmps"][prog4.id]["ops"]
            assert ("22:45" in options) == (raw == 2300)
            assert publish.await_args_list[-1].args == ("SS/test/prog5_time", reported)

        # Rebuilding the same choices should not trigger another discovery publish.
        ist.hass_create_discovery_info()
        with patch.object(MQTT, "publish_discovery_info") as discover:
            await ist.publish_sensors(states={target: "17:00"})
            discover.assert_not_awaited()
