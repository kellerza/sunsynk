"""Test sunsynk library."""

import asyncio
import logging
from collections.abc import Sequence
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from modbus_connection import ModbusProtocolError

from sunsynk import Sunsynk
from sunsynk.rwsensors import NumberRWSensor, SystemTimeRWSensor
from sunsynk.sensors import Sensor
from sunsynk.state import InverterState

# All test coroutines will be treated as marked.
pytestmark = pytest.mark.asyncio

_LOG = logging.getLogger(__name__)


def _ss(**kwargs: object) -> Sunsynk:
    """Sunsynk with a dummy unit."""
    return Sunsynk(unit=MagicMock(), **kwargs)  # type: ignore[arg-type]


async def test_retrying_unit_routes_fc03_through_sunsynk() -> None:
    """retrying_unit uses Sunsynk.read_holding_registers, not the raw unit."""
    unit = MagicMock()
    unit.connected = True
    ss = Sunsynk(unit=unit)
    ss.read_holding_registers = AsyncMock(return_value=[0, 1, 2])  # type: ignore[method-assign]

    got = await ss.retrying_unit.read_holding_registers(0, 3)

    assert got == [0, 1, 2]
    ss.read_holding_registers.assert_awaited_once_with(0, 3)  # type: ignore[attr-defined]
    unit.read_holding_registers.assert_not_called()


@patch("sunsynk.Sunsynk.read_holding_registers")
@patch("sunsynk.Sunsynk.write_register")
async def test_ss_write_sensor(
    wreg: MagicMock,
    rhr: MagicMock,
    state: InverterState,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tests."""
    ss = _ss()
    ss.state = state

    sen = NumberRWSensor((1,), "s1")
    state.track(sen)

    assert sen.value_to_reg(44, state) == (44,)

    rhr.side_effect = [[44], [1], [3], [1], [1]]
    await ss.write_sensor(sen, 44)
    assert state.registers == {1: 44}

    wreg.assert_called_once()
    assert wreg.call_args == call(address=1, value=44)

    # test a sensor with a bitmask
    sen = NumberRWSensor((1,), "s2", min=1, max=10, bitmask=0x3)
    state.track(sen)

    await ss.write_sensor(sen, 3)
    assert state.registers == {1: 3}

    await ss.write_sensor(sen, 5)
    assert state.registers == {1: 1}
    assert "outside" in caplog.text


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_raises_on_failed_write(
    wreg: AsyncMock, sleep: AsyncMock, state: InverterState
) -> None:
    """Failed write_register must not update the register cache (#692)."""
    ss = _ss()
    ss.state = state
    sen = NumberRWSensor((1,), "s1")
    state.track(sen)
    wreg.return_value = False

    with pytest.raises(OSError, match="Failed to verify write"):
        await ss.write_sensor(sen, 44)

    assert state.registers == {}
    assert wreg.await_count == 5
    wreg.assert_awaited_with(address=1, value=44)
    assert sleep.await_args_list == [
        call(0.1),
        call(0.2),
        call(0.4),
        call(0.8),
        call(1.6),
    ]


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.read_holding_registers", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_retries_verification(
    wreg: AsyncMock,
    rhr: AsyncMock,
    sleep: AsyncMock,
    state: InverterState,
) -> None:
    """Retry write/readback verification with fixed exponential backoff."""
    ss = _ss()
    ss.state = state
    sensor = NumberRWSensor((1,), "setting")
    state.track(sensor)
    rhr.return_value = [0]
    wreg.return_value = True

    with pytest.raises(OSError, match="Failed to verify write"):
        await ss.write_sensor(sensor, 7)

    assert wreg.await_count == 5
    assert rhr.await_count == 5
    assert sleep.await_args_list == [
        item
        for attempt in range(5)
        for item in (
            call(0.1 * 2**attempt),
            call(0.1 * 2**attempt),
        )
    ]


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.read_holding_registers", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_refreshes_bitmask_before_retry(
    wreg: AsyncMock,
    rhr: AsyncMock,
    sleep: AsyncMock,
    state: InverterState,
) -> None:
    """A retry must preserve unrelated bits changed by another controller."""
    ss = _ss()
    ss.state = state
    sensor = NumberRWSensor((279,), "prog6 charge", bitmask=0x03)
    state.track(sensor)

    register = 0

    async def write_register(*, address: int, value: int) -> bool:
        nonlocal register
        if wreg.await_count == 1:
            register = 0x80
            return False
        register = value
        return True

    rhr.side_effect = [[0x40], [0x80], [0x81]]
    wreg.side_effect = write_register

    await ss.write_sensor(sensor, 1)

    assert register == 0x81
    assert wreg.await_args_list == [
        call(address=279, value=0x41),
        call(address=279, value=0x81),
    ]


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.read_holding_registers", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_maps_readback_to_sensor_addresses(
    wreg: AsyncMock,
    rhr: AsyncMock,
    sleep: AsyncMock,
    state: InverterState,
) -> None:
    """Readback gaps must not be mapped to the next sensor address."""
    ss = _ss()
    ss.state = state
    sensor = NumberRWSensor((1, 3), "pair", max=65538)
    state.track(sensor)
    rhr.return_value = [2, 0xFFFF, 1]
    wreg.return_value = True

    await ss.write_sensor(sensor, 65538)

    rhr.assert_awaited_once_with(1, 3)
    wreg.assert_has_awaits(
        [
            call(address=1, value=2),
            call(address=3, value=1),
        ]
    )
    assert state.registers == {1: 2, 3: 1}


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.read_holding_registers", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_accepts_elapsed_clock_time(
    wreg: AsyncMock,
    rhr: AsyncMock,
    sleep: AsyncMock,
    state: InverterState,
) -> None:
    """Clock readback may advance while write verification is in progress."""
    ss = _ss()
    ss.state = state
    sensor = SystemTimeRWSensor((22, 23, 24), "Date time")
    state.track(sensor)
    rhr.return_value = [0x1901, 0x0100, 0x0001]
    wreg.return_value = True

    await ss.write_sensor(sensor, "2025-01-01 00:00:00")

    wreg.assert_has_awaits(
        [
            call(address=22, value=0x1901),
            call(address=23, value=0x0100),
            call(address=24, value=0x0000),
        ]
    )
    assert wreg.await_count == 3
    assert rhr.await_count == 1


@patch("sunsynk.sunsynk.asyncio.sleep", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.read_holding_registers", new_callable=AsyncMock)
@patch("sunsynk.Sunsynk.write_register", new_callable=AsyncMock)
async def test_ss_write_sensor_rejects_clock_time_outside_tolerance(
    wreg: AsyncMock,
    rhr: AsyncMock,
    sleep: AsyncMock,
    state: InverterState,
) -> None:
    """Clock readback beyond elapsed time plus one second must retry."""
    ss = _ss()
    ss.state = state
    sensor = SystemTimeRWSensor((22, 23, 24), "Date time")
    state.track(sensor)
    rhr.return_value = [0x1901, 0x0100, 0x0005]
    wreg.return_value = True

    with pytest.raises(OSError, match="Failed to verify write"):
        await ss.write_sensor(sensor, "2025-01-01 00:00:00")

    assert wreg.await_count == 15
    assert rhr.await_count == 5


@patch("sunsynk.Sunsynk.read_holding_registers")
@patch("sunsynk.Sunsynk.write_register")
async def test_ss_write_sensor_bm(
    wreg: MagicMock,
    rhr: MagicMock,
    state: InverterState,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tests."""
    ss = _ss()
    ss.state = state

    sen = NumberRWSensor((1,), "s1", bitmask=0x10)
    state.track(sen)
    state.update({1: 0xFF})
    assert state.registers == {1: 0xFF}

    assert sen.value_to_reg(0x10, state) == (0x10,)
    assert "outside" not in caplog.text

    rhr.side_effect = [[0xF8], [0xF8], [0xF8], [0xE8]]
    await ss.write_sensor(sen, 0x10)
    assert "outside" not in caplog.text
    assert state.registers == {1: 0xF8}
    wreg.assert_called_once()
    assert wreg.call_args == call(address=1, value=0xF8)

    await ss.write_sensor(sen, 0x00)
    assert state.registers == {1: 0xE8}
    assert "outside" not in caplog.text


@patch("sunsynk.Sunsynk.read_holding_registers")
async def test_ss_read_sensors(rhr: MagicMock, state: InverterState) -> None:
    """Tests."""
    ss = _ss()
    ss.state = state
    sensors = [
        NumberRWSensor((1,), "One", min=1, max=10),
        Sensor((10, 11), "Two"),
    ]
    for sen in sensors:
        ss.state.track(sen)

    assert ss.state[sensors[0]] is None
    assert ss.state[sensors[1]] is None

    def rhr_side_effect1(start: int, length: int) -> Sequence[int]:
        """Return values."""
        return {
            (1, 1): [1],
            (10, 2): [0, 1],
        }[(start, length)]

    rhr.side_effect = rhr_side_effect1
    await ss.read_sensors(sensors)
    states = [ss.state[s] for s in sensors]
    assert states == [1, 65536]

    def rhr_side_effect2(start: int, length: int) -> Sequence[int]:
        """Return values."""
        match (start, length):
            case (1, 1):
                raise OSError("a")
            case (10, 2):
                raise ValueError("b")
            case _:
                raise RuntimeError("x")

    rhr.side_effect = rhr_side_effect2
    with pytest.raises(ExceptionGroup) as excinfo:
        await ss.read_sensors(sensors)
    assert len(excinfo.value.exceptions) == 2


@patch("sunsynk.Sunsynk.read_holding_registers")
async def test_ss_read_sensors_propagates_cancelled(
    rhr: MagicMock, state: InverterState
) -> None:
    """Task cancellation must not be swallowed as a per-group read error."""
    ss = _ss()
    ss.state = state
    sen = Sensor(1, "One")
    state.track(sen)
    rhr.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await ss.read_sensors([sen])


@pytest.mark.parametrize("response", ([9], [9, 8, 7]))
@patch("sunsynk.Sunsynk.read_holding_registers")
async def test_ss_rejects_response_length_mismatch(
    rhr: MagicMock,
    response: list[int],
    state: InverterState,
) -> None:
    """A malformed response must not mix new words with cached registers."""
    ss = _ss()
    ss.state = state
    single = Sensor(1, "Single")
    pair = Sensor((10, 11), "Pair")
    state.track(single, pair)
    state.update({10: 0, 11: 7})

    def rhr_side_effect(start: int, length: int) -> Sequence[int]:
        return [5] if (start, length) == (1, 1) else response

    rhr.side_effect = rhr_side_effect
    with pytest.raises(ExceptionGroup) as excinfo:
        await ss.read_sensors([single, pair])

    assert len(excinfo.value.exceptions) == 1
    assert str(excinfo.value.exceptions[0]) == (
        f"response length mismatch reading 2 registers from 10: got {len(response)}"
    )
    assert state[single] == 5
    assert state[pair] == 7 << 16
    assert state.registers == {1: 5, 10: 0, 11: 7}


async def test_ss_protocol_error_raises_exception_group() -> None:
    """Protocol errors must reach the ExceptionGroup, not leave it empty."""
    unit = MagicMock()
    unit.read_holding_registers.side_effect = ModbusProtocolError("desync")
    ss = Sunsynk(unit=unit, read_attempts=2)  # type: ignore[arg-type]

    with pytest.raises(ExceptionGroup) as excinfo:
        await ss.read_holding_registers(622, 4)
    assert len(excinfo.value.exceptions) == 2
