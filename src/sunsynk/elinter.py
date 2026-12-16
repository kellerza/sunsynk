"""Access holding registers through the local E-Linter HTTP bridge."""

import asyncio
import json
import logging
import struct
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from time import monotonic

import aiohttp
from modbus_connection import (
    ModbusConnectionError,
    ModbusProtocolError,
    ModbusTimeoutError,
)
from tmodbus.exceptions import InvalidResponseError
from tmodbus.pdu.holding_registers import (
    ReadHoldingRegistersPDU,
    WriteMultipleRegistersPDU,
)
from tmodbus.utils.crc import calculate_crc16, validate_crc16

from sunsynk.elinter_controls import (
    BUILTINS,
    TIMER_CONTROLS,
    command_words,
    matches,
    valid_timer_change,
)
from sunsynk.helpers import RegType, ValType
from sunsynk.rwsensors import NumberRWSensor, RWSensor, TimeRWSensor
from sunsynk.state import InverterState
from sunsynk.sunsynk import WriteUnconfirmed

ELINTER_SCHEME = "elinter://"
MAX_RESPONSE = 4096


class LoggerBusy(ModbusProtocolError):
    """The logger cannot handle another request yet."""


@dataclass(kw_only=True)
class ElinterUnit:
    """One inverter behind a stock E-Linter logger."""

    port: str
    server_id: int
    timeout: float
    message_spacing: float = 0.4
    read_attempts: int = 3
    write_serial: str = field(default="", repr=False)
    named_settings: frozenset[str] = frozenset()
    connected: bool = field(default=False, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _url: str = field(init=False)

    def __post_init__(self) -> None:
        """Accept only a local IPv4 address and the logger's fixed endpoint."""
        host = IPv4Address(self.port.removeprefix(ELINTER_SCHEME))
        if (
            not self.port.startswith(ELINTER_SCHEME)
            or not host.is_private
            or host.is_loopback
            or host.is_unspecified
            or host.is_link_local
            or host.is_reserved
        ):
            raise ValueError("Use elinter:// followed by the local IPv4 address")
        if not 1 <= self.server_id <= 247:
            raise ValueError("E-Linter requires a Modbus ID from 1 to 247")
        self._url = f"http://{host}/fdbg.cgi"

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        """Serialize reads and let the existing Sunsynk retry loop handle failures."""
        async with self._lock:
            return await self._read_once(address, count)

    async def _read(self, address: int, count: int) -> list[int]:
        """Retry only FC03 reads inside an already locked write transaction."""
        for attempt in range(1, self.read_attempts):
            try:
                return await self._read_once(address, count)
            except (ModbusConnectionError, ModbusProtocolError, ModbusTimeoutError):
                logging.getLogger(__name__).debug(
                    "Retrying E-Linter read after attempt %s", attempt
                )
        return await self._read_once(address, count)

    async def _read_once(self, address: int, count: int) -> list[int]:
        pdu = ReadHoldingRegistersPDU(address, count)
        payload = bytes([self.server_id]) + pdu.encode_request()
        frame = payload + calculate_crc16(payload)
        self.connected = False
        delay = 1.0
        try:
            reply = await self._post(frame)
            if (
                len(reply) < 5
                or reply[0] != self.server_id
                or not validate_crc16(reply)
            ):
                raise ModbusProtocolError("Invalid E-Linter unit or CRC")
            registers = pdu.decode_response(reply[1:-2])
        except LoggerBusy:
            delay = 5.0
            raise
        except TimeoutError as exc:
            raise ModbusTimeoutError("E-Linter timed out") from exc
        except aiohttp.ClientError as exc:
            raise ModbusConnectionError("E-Linter HTTP request failed") from exc
        except InvalidResponseError:
            raise ModbusProtocolError("Invalid E-Linter register reply") from None
        else:
            delay = 0.4
            self.connected = True
            return registers
        finally:
            await asyncio.sleep(max(self.message_spacing, delay))

    async def _post(self, frame: bytes) -> bytes:
        body = b'{"data":"' + frame.hex(" ").upper().encode("ascii") + b'"}'
        async with aiohttp.request(
            "POST",
            self._url,
            data=body,
            headers={"Content-Type": "application/octet-stream", "Connection": "close"},
            timeout=aiohttp.ClientTimeout(total=self.timeout),
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ModbusConnectionError(f"E-Linter HTTP status {response.status}")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(MAX_RESPONSE):
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE:
                    raise ModbusProtocolError("Oversized E-Linter response")
        try:
            if raw.strip().lower() == b"busy":
                raise LoggerBusy("E-Linter busy")
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("data"), str):
                if data["data"].strip().lower() == "busy":
                    raise LoggerBusy("E-Linter busy")
                return bytes.fromhex(data["data"])
        except (ValueError, RecursionError):
            pass
        raise ModbusProtocolError("Invalid E-Linter response")

    async def write_registers(self, address: int, values: list[int]) -> None:
        """Raw register writes bypass validation and are never allowed."""
        raise NotImplementedError("Raw E-Linter access is read-only")

    def can_write(self, sensor: RWSensor) -> bool:
        """Only exact built-in settings on the paired profile can be controlled."""
        return (
            bool(self.write_serial)
            and BUILTINS.get(sensor.id) is sensor
            and (sensor.id in TIMER_CONTROLS or sensor.id in self.named_settings)
        )

    async def write_sensor(self, sensor: RWSensor, value: ValType) -> RegType:
        """Hold one lock from the initial read to verification. Never replay FC16."""
        if not self.can_write(sensor):
            raise ValueError("Unsupported or disabled E-Linter setting")
        address = sensor.address[0]
        async with self._lock:
            await self._check_identity()
            state = InverterState()
            if isinstance(sensor, NumberRWSensor):
                for dep in sensor.dependencies:
                    regs = await self._read(dep.address[0], len(dep.address))
                    if 65535 in regs or (dep.id == "rated_power" and not any(regs)):
                        raise ModbusProtocolError("Unavailable inverter limit")
                    state.values[dep] = dep.reg_to_value(tuple(regs))
            if isinstance(sensor, TimeRWSensor):
                times = await self._read(250, 6)
                current = (times[address - 250],)
            else:
                current = tuple(await self._read(address, len(sensor.address)))
            if current == (65535,) and sensor.factor >= 0:
                raise ModbusProtocolError("Unavailable inverter setting")
            words = command_words(sensor, value, current, state)
            if current == words:
                return current
            if isinstance(sensor, TimeRWSensor) and not valid_timer_change(
                times, address - 250, words[0]
            ):
                raise ValueError("Timer slots must stay in chronological order")
            sent = monotonic()
            await self._send_once(address, list(words))
            try:
                await self._check_identity()
                actual = tuple(await self._read(address, len(words)))
                confirmed = matches(sensor, words, actual, sent)
            except (
                ValueError,
                ModbusConnectionError,
                ModbusProtocolError,
                ModbusTimeoutError,
            ) as exc:
                raise WriteUnconfirmed(
                    f"Outcome unknown. Check the inverter. {exc}"
                ) from exc
            if not confirmed:
                raise WriteUnconfirmed(
                    "E-Linter change not confirmed. Check the inverter"
                )
            return actual

    async def _send_once(self, address: int, values: list[int]) -> None:
        pdu = WriteMultipleRegistersPDU(address, values)
        payload = bytes([self.server_id]) + pdu.encode_request()
        self.connected = False
        try:
            reply = await self._post(payload + calculate_crc16(payload))
            if (
                len(reply) != 8
                or reply[0] != self.server_id
                or not validate_crc16(reply)
            ):
                raise ModbusProtocolError("Invalid E-Linter acknowledgement")
            pdu.decode_response(reply[1:-2])
        except LoggerBusy:
            await asyncio.sleep(5)
        except (
            TimeoutError,
            aiohttp.ClientError,
            ModbusConnectionError,
            ModbusProtocolError,
            InvalidResponseError,
        ):
            logging.getLogger(__name__).warning(
                "No valid E-Linter acknowledgement. Checking the setting"
            )
            await asyncio.sleep(1)
        await asyncio.sleep(max(self.message_spacing, 0.4))

    async def _check_identity(self) -> None:
        words = await self._read(0, 8)
        if words[0] not in (3, 0x103) or struct.pack(">5H", *words[3:]).strip(
            b"\x00 "
        ) != self.write_serial.encode("ascii"):
            raise ModbusProtocolError("Unexpected inverter for E-Linter controls")
