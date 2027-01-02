"""E-Linter transport tests with synthetic RTU frames."""

import asyncio
import struct
from collections.abc import AsyncIterator
from unittest.mock import MagicMock, call, patch

import pytest
from modbus_connection import ModbusConnectionError, ModbusProtocolError
from tmodbus.utils.crc import calculate_crc16

from ha_addon_sunsynk_multi.driver import create_sunsynk
from ha_addon_sunsynk_multi.options import InverterOptions, Options
from sunsynk.elinter import ElinterUnit, LoggerBusy, WriteUnconfirmed
from sunsynk.elinter_controls import (
    BUILTINS,
    timer_choices,
    valid_timer_change,
)
from sunsynk.helpers import SSTime
from sunsynk.rwsensors import (
    NumberRWSensor,
    SelectRWSensor,
    SwitchRWSensor,
    SystemTimeRWSensor,
    TimeRWSensor,
)
from sunsynk.state import InverterState
from sunsynk.sunsynk import Sunsynk

PORT = "elinter://192.168.1.182"
REPLY = b'{"data":"01 03 0A 00 03 00 01 00 02 00 03 00 04 A8 85"}'


def response(body: bytes, status: int = 200) -> MagicMock:
    """Return a chunked reply like the logger's HTTP server."""

    async def chunks(_size: int) -> AsyncIterator[bytes]:
        yield body[:7]
        yield body[7:]

    ctx = MagicMock()
    reply = ctx.__aenter__.return_value
    reply.status = status
    reply.content.iter_chunked = chunks
    return ctx


@pytest.mark.parametrize(
    "port",
    [
        "elinter://8.8.8.8",
        "elinter://127.0.0.1",
        PORT + "/path",
        PORT + ":80",
        "tcp://192.168.1.182",
    ],
)
def test_invalid_port(port: str) -> None:
    """Only accept a local logger address."""
    with pytest.raises(ValueError):
        ElinterUnit(port=port, server_id=1, timeout=3)


async def test_read_and_retry() -> None:
    """Use the existing retry budget and space requests on the wire."""
    unit = ElinterUnit(port=PORT, server_id=1, timeout=3)
    ss = Sunsynk(unit=unit, read_attempts=3)
    with (
        patch(
            "aiohttp.request",
            side_effect=[TimeoutError, response(b"busy"), response(REPLY)],
        ) as post,
        patch("asyncio.sleep") as wait,
    ):
        assert await ss.read_holding_registers(0, 5) == [3, 1, 2, 3, 4]
        assert ss.timeouts == 1
        assert unit.connected
        assert wait.await_args_list == [call(1), call(5), call(0.4)]
        assert post.call_count == 3
        args, kwargs = post.call_args
        assert args == ("POST", "http://192.168.1.182/fdbg.cgi")
        assert kwargs["allow_redirects"] is False
        assert kwargs["data"] == b'{"data":"01 03 00 00 00 05 85 C9"}'
        assert kwargs["headers"]["Connection"] == "close"
        with pytest.raises(NotImplementedError, match="read-only"):
            await unit.write_registers(0, [1])
        assert post.call_count == 3


@pytest.mark.parametrize(
    "body",
    [
        b'{"data":"02 03 02 00 01 3D 84"}',  # different unit
        b'{"data":"01 04 02 00 01 78 F0"}',  # different function
        b'{"data":"01 83 02 C0 F1"}',  # exception
        b'{"data":"01 03 02 00 01 79 80"}',  # bad CRC
        REPLY,  # five registers instead of one
        b'{"data":"invalid"}',
        b'{"data":null}',
        b"x" * 4097,
    ],
)
async def test_bad_response(body: bytes) -> None:
    """Reject mismatches before updating sensor state."""
    unit = ElinterUnit(port=PORT, server_id=1, timeout=3)
    with (
        patch("aiohttp.request", return_value=response(body)),
        patch("asyncio.sleep"),
        pytest.raises(ModbusProtocolError),
    ):
        await unit.read_holding_registers(0, 1)
    assert not unit.connected


async def test_http_error() -> None:
    """Reject redirects even if the body looks valid."""
    unit = ElinterUnit(port=PORT, server_id=1, timeout=3)
    with (
        patch("aiohttp.request", return_value=response(REPLY, 302)),
        patch("asyncio.sleep"),
        pytest.raises(ModbusConnectionError),
    ):
        await unit.read_holding_registers(0, 5)


async def test_exhausted_reads() -> None:
    """Never reuse a previous reading if the logger stops replying."""
    unit = ElinterUnit(port=PORT, server_id=1, timeout=3, message_spacing=1.5)
    ss = Sunsynk(unit=unit, read_attempts=2)
    with (
        patch(
            "aiohttp.request",
            side_effect=[response(REPLY), response(b""), response(b"")],
        ) as post,
        patch("asyncio.sleep") as wait,
    ):
        assert await ss.read_holding_registers(0, 5) == [3, 1, 2, 3, 4]
        with pytest.raises(ExceptionGroup, match="Failed to read") as exc:
            await ss.read_holding_registers(0, 5)
        assert len(exc.value.exceptions) == 2
        assert post.call_count == 3
        assert wait.await_args_list == [call(1.5)] * 3
        assert not unit.connected


def rtu(data: bytes) -> bytes:
    """Add a Modbus checksum."""
    return data + calculate_crc16(data)


@pytest.mark.parametrize("ack", ["ok", "timeout", "wrong register"])
@pytest.mark.parametrize("applied", [True, False])
async def test_timer_power(ack: str, applied: bool) -> None:
    """Only a verified readback succeeds, even if FC16 returned a valid ACK."""
    ss = create_sunsynk(
        Options(),
        InverterOptions(
            port=PORT, modbus_id=1, serial_nr="1234567890", elinter_allow_writes=True
        ),
    )
    identity = rtu(bytes.fromhex("01 03 10 0003 0000 0000") + b"1234567890")
    rating = rtu(bytes.fromhex("01 03 04 c350 0000"))
    previous = rtu(bytes.fromhex("01 03 02 1388"))
    changed = rtu(bytes.fromhex("01 03 02 1387"))
    replies = {
        "ok": rtu(bytes.fromhex("01 10 0103 0001")),
        "timeout": TimeoutError(),
        "wrong register": rtu(bytes.fromhex("01 10 0104 0001")),
    }
    with (
        patch.object(
            ElinterUnit,
            "_post",
            side_effect=[
                identity,
                rating,
                previous,
                replies[ack],
                identity,
                changed if applied else previous,
            ],
        ) as post,
        patch("asyncio.sleep"),
    ):
        assert isinstance(ss.unit, ElinterUnit)
        if applied:
            await ss.write_sensor(BUILTINS["prog4_power"], "4999")
        else:
            with pytest.raises(ModbusProtocolError, match="not confirmed"):
                await ss.write_sensor(BUILTINS["prog4_power"], "4999")
        assert post.await_count == 6
        assert post.await_args_list[3].args == (
            rtu(bytes.fromhex("01 10 0103 0001 02 1387")),
        )
        assert sum(c.args[0][1] == 16 for c in post.await_args_list) == 1


class Logger:
    """Emulate holding registers and record all FC16 requests."""

    def __init__(self) -> None:
        """Start with a valid single-phase identity, limits and timer."""
        self.words = dict.fromkeys(range(330), 0)
        self.words.update(
            {0: 3, 16: 50000, 217: 10, 219: 15, 220: 4100, 222: 4600, 203: 5600}
        )
        self.words.update(enumerate(struct.unpack(">5H", b"1234567890"), 3))
        self.words.update(enumerate((30, 530, 900, 1300, 1700, 2100), 250))
        self.writes: list[tuple[int, list[int]]] = []

    async def post(self, frame: bytes) -> bytes:
        """Reply to a read or record a single write."""
        assert rtu(frame[:-2]) == frame
        unit, code, address, count = struct.unpack(">BBHH", frame[:6])
        assert unit == 1
        if code == 3:
            return rtu(
                bytes([1, 3, count * 2])
                + struct.pack(
                    f">{count}H",
                    *(self.words[i] for i in range(address, address + count)),
                )
            )
        assert code == 16 and frame[6] == 2 * count
        values = list(struct.unpack(f">{count}H", frame[7:-2]))
        self.writes.append((address, values))
        self.words.update(enumerate(values, address))
        return rtu(frame[:6])


def writable_unit() -> ElinterUnit:
    """All settings explicitly named on a simulated device."""
    return ElinterUnit(
        port=PORT,
        server_id=1,
        timeout=3,
        write_serial="1234567890",
        named_settings=frozenset(BUILTINS),
    )


@pytest.mark.parametrize("name", sorted(BUILTINS))
async def test_single_phase_write(name: str) -> None:
    """Every definition should make one verified change and preserve unrelated bits."""
    assert len(BUILTINS) == 73
    unit = writable_unit()
    log = Logger()
    setting = BUILTINS[name]
    address = setting.address[0]
    if setting.bitmask:
        log.words[address] = 0xA5A5 & ~setting.bitmask
    if isinstance(setting, NumberRWSensor):
        if setting.factor < 0:
            value = "-12"
        elif setting.factor == 0.01:
            value = "52.37"
        elif name == "battery_shutdown_capacity":
            value = "11"
        elif name == "battery_low_capacity":
            value = "17"
        else:
            value = "42"
        expected = [round(float(value) / abs(setting.factor)) & 65535]
    elif isinstance(setting, SystemTimeRWSensor):
        value = "2026-12-16 10:32:04"
        expected = [0x1A0C, 0x100A, 0x2004]
    elif isinstance(setting, TimeRWSensor):
        expected = [log.words[address] + 1]
        value = f"{expected[0] // 100}:{expected[0] % 100:02}"
    elif isinstance(setting, SwitchRWSensor):
        value = "ON"
        expected = [log.words[address] | (setting.on or 1)]
    else:
        assert isinstance(setting, SelectRWSensor)
        option = next(key for key in setting.options if key)
        value = setting.options[option]
        expected = [log.words[address] | option]
    with patch.object(unit, "_post", side_effect=log.post), patch("asyncio.sleep"):
        await unit.write_sensor(setting, value)
        await unit.write_sensor(setting, value)
    assert log.writes == [(address, expected)]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("prog4_power", "5001"),
        ("prog4_power", "-1"),
        ("prog4_power", "nan"),
        ("prog4_power", "12.3"),
        ("prog4_voltage", "52.123"),
        ("date_time", "2100-01-01 12:34:56"),
        ("prog4_capacity", "12"),
        ("prog4_time", "08:30"),
        ("prog3_time", "13:00"),
        ("prog3_time", "12:60"),
        ("prog1_charge", "unknown"),
        ("prog1_sell", "maybe"),
        ("date_time", "2026-02-29 00:00:00"),
        ("battery_float_voltage", "50.001"),
    ],
)
async def test_invalid_setting(name: str, value: str) -> None:
    """Bad inputs never send an inverter command."""
    unit = writable_unit()
    log = Logger()
    with (
        patch.object(unit, "_post", side_effect=log.post),
        patch("asyncio.sleep"),
        pytest.raises(ValueError),
    ):
        await unit.write_sensor(BUILTINS[name], value)
    assert not log.writes


async def test_parallel_flags() -> None:
    """Two simultaneous commands for the same slot cannot lose each other's bits."""
    unit = writable_unit()
    log = Logger()
    log.words[277] = 0x8004
    with patch.object(unit, "_post", side_effect=log.post):
        sleep = asyncio.sleep

        async def yield_io(_delay: float) -> None:
            await sleep(0)

        with patch("asyncio.sleep", side_effect=yield_io):
            await asyncio.gather(
                unit.write_sensor(BUILTINS["prog4_charge"], "Allow Grid"),
                unit.write_sensor(BUILTINS["prog4_sell"], "ON"),
            )
    assert log.words[277] == 0x8045


async def test_refuse_wrong_identity() -> None:
    """A replacement inverter cannot receive a pending write."""
    unit = writable_unit()
    log = Logger()
    log.words[3] = 0
    with (
        patch.object(unit, "_post", side_effect=log.post),
        patch("asyncio.sleep"),
        pytest.raises(ModbusProtocolError),
    ):
        await unit.write_sensor(BUILTINS["prog1_power"], "4999")
    assert not log.writes


async def test_no_raw_access() -> None:
    """Enabling named controls cannot enable arbitrary register writes."""
    with pytest.raises(NotImplementedError):
        await writable_unit().write_registers(256, [1200])


async def test_clock_rollover() -> None:
    """Verify one three-register clock write across midnight."""
    unit = writable_unit()
    log = Logger()

    async def advance(frame: bytes) -> bytes:
        reply = await log.post(frame)
        if frame[1] == 16:
            log.words.update({22: 0x1B01, 23: 0x0100, 24: 0})
        return reply

    with patch.object(unit, "_post", side_effect=advance), patch("asyncio.sleep"):
        actual = await unit.write_sensor(BUILTINS["date_time"], "2026-12-31 23:59:59")
    assert actual == (0x1B01, 0x0100, 0)
    assert log.writes == [(22, [0x1A0C, 0x1F17, 0x3B3B])]


async def test_changed_identity_on_confirmation() -> None:
    """A replacement device cannot confirm a change."""
    unit = writable_unit()
    log = Logger()

    async def swap(frame: bytes) -> bytes:
        reply = await log.post(frame)
        if frame[1] == 16:
            log.words[3] = 0
        return reply

    with (
        patch.object(unit, "_post", side_effect=swap),
        patch("asyncio.sleep"),
        pytest.raises(ModbusProtocolError, match="Unexpected inverter"),
    ):
        await unit.write_sensor(BUILTINS["prog1_power"], "3900")
    assert log.writes == [(256, [3900])]


@pytest.mark.parametrize(
    ("address", "raw"), [(16, 0), (16, 65535), (256, 65535), (0, 5)]
)
async def test_unavailable_limits(address: int, raw: int) -> None:
    """Reject unavailable settings and ratings or a different device type."""
    unit = writable_unit()
    log = Logger()
    log.words[address] = raw
    with (
        patch.object(unit, "_post", side_effect=log.post),
        patch("asyncio.sleep"),
        pytest.raises(ModbusProtocolError),
    ):
        await unit.write_sensor(BUILTINS["prog1_power"], "0")
    assert not log.writes


async def test_busy_after_write() -> None:
    """HTTP 200 with a busy reply still requires a readback, never a second write."""

    def registers(payload: bytes) -> MagicMock:
        frame = rtu(bytes([1, 3, len(payload)]) + payload)
        return response(b'{"data":"' + frame.hex(" ").encode() + b'"}')

    identity = bytes.fromhex("0003 0000 0000") + b"1234567890"
    with (
        patch(
            "aiohttp.request",
            side_effect=[
                registers(identity),
                registers(bytes.fromhex("0050")),
                response(b'{"data":"busy"}'),
                registers(identity),
                registers(bytes.fromhex("004A")),
            ],
        ) as post,
        patch("asyncio.sleep"),
    ):
        await writable_unit().write_sensor(
            BUILTINS["grid_charge_battery_current"], "74"
        )
    frames = [c.kwargs["data"] for c in post.call_args_list]
    assert len(frames) == 5
    assert frames[2].startswith(b'{"data":"01 10 00 E6 00 01 02 00 4A ')
    assert sum(b'{"data":"01 10 ' in frame for frame in frames) == 1


@pytest.mark.parametrize("busy_read", range(1, 6))
async def test_retry_reads_only(busy_read: int) -> None:
    """Each read around a timer power command can independently be busy."""
    log = Logger()
    unit = writable_unit()
    reads = 0

    async def busy(frame: bytes) -> bytes:
        nonlocal reads
        if frame[1] == 3:
            reads += 1
            if reads == busy_read:
                raise LoggerBusy("busy")
        return await log.post(frame)

    with patch.object(unit, "_post", side_effect=busy), patch("asyncio.sleep") as wait:
        assert await unit.write_sensor(BUILTINS["prog1_power"], "3900") == (3900,)
    assert log.writes == [(256, [3900])]
    assert reads == 6
    wait.assert_any_await(5)


async def test_exhausted_confirmation() -> None:
    """A timeout after sending the command leaves the outcome unknown."""
    log = Logger()
    unit = writable_unit()
    unit.read_attempts = 2

    async def lose_confirmation(frame: bytes) -> bytes:
        if log.writes and frame[2:4] == b"\x01\x00":
            raise TimeoutError
        return await log.post(frame)

    with (
        patch.object(unit, "_post", side_effect=lose_confirmation) as post,
        patch("asyncio.sleep"),
        pytest.raises(WriteUnconfirmed, match="Outcome unknown"),
    ):
        await unit.write_sensor(BUILTINS["prog1_power"], "3900")
    assert log.writes == [(256, [3900])]
    assert post.await_count == 7


@pytest.mark.parametrize(
    "times", [[30, 530, 900, 1300, 1700, 2100], [2330, 530, 900, 1300, 1700, 2100]]
)
def test_timer_options(times: list[int]) -> None:
    """All six selectors respect the configured midnight boundary and neighbours."""
    state = InverterState()
    state.update(dict(enumerate(times, 250)))
    for index in range(6):
        setting = BUILTINS[f"prog{index + 1}_time"]
        assert isinstance(setting, TimeRWSensor)
        options = timer_choices(setting, state, 15)
        assert SSTime(regv=times[index]).str_value in options
        assert len(options) > 1
        assert SSTime(regv=times[index - 1]).str_value not in options
        assert SSTime(regv=times[(index + 1) % 6]).str_value not in options
        assert all(
            valid_timer_change(times, index, SSTime(strv=v).reg_value) for v in options
        )
