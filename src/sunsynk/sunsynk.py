"""Sunsync Modbus interface."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, cast, runtime_checkable

from modbus_connection import (
    ModbusProtocolError,
    ModbusSerialParams,
    ModbusTimeoutError,
)

from sunsynk.connection import ModbusConnection, open_connection
from sunsynk.helpers import hex_str, patch_bitmask
from sunsynk.rwsensors import RWSensor
from sunsynk.sensors import LOG_TRACE, Sensor, ValType
from sunsynk.state import InverterState, group_sensors, register_map

_LOG = logging.getLogger(__name__)

WRITE_SPACING = 0.1
WRITE_READ_DELAY = 0.1
WRITE_VERIFY_ATTEMPTS = 5


def _exc_label(err: BaseException) -> str:
    """Type name, plus message when the exception string is empty (TimeoutError)."""
    text = str(err).strip()
    name = type(err).__name__
    return f"{name}: {text}" if text else name


@runtime_checkable
class HoldingUnit(Protocol):
    """Minimal unit surface used by ``Sunsynk`` (ModbusUnit or SolarmanUnit)."""

    @property
    def connected(self) -> bool:
        """Whether the underlying link is up."""
        ...

    async def read_holding_registers(self, /, address: int, count: int) -> list[int]:
        """Read ``count`` holding registers starting at ``address`` (FC03)."""
        ...

    async def write_registers(self, /, address: int, values: list[int]) -> None:
        """Write holding registers starting at ``address`` (FC16)."""
        ...


@dataclass(frozen=True, slots=True)
class _RetryingUnit:
    """``HoldingUnit`` facade: FC03/FC16 through ``Sunsynk`` retry policy."""

    ss: Sunsynk

    @property
    def connected(self) -> bool:
        return self.ss.unit.connected

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        return list(await self.ss.read_holding_registers(address, count))

    async def write_registers(self, address: int, values: list[int]) -> None:
        await self.ss.unit.write_registers(address, values)


@dataclass(kw_only=True)
class Sunsynk:
    """Sunsync inverter reached through a holding-register unit."""

    unit: HoldingUnit
    connection: ModbusConnection | None = field(default=None, repr=False)
    """Owned ``ModbusConnection`` when constructed via ``from_url``; else shared/None."""

    state: InverterState = field(default_factory=InverterState)
    port: str = ""
    baudrate: int = 9600
    timeout: int = 3
    read_attempts: int = 3
    read_sensors_batch_size: int = 20
    allow_gap: int = 2
    timeouts: int = 0

    @property
    def retrying_unit(self) -> HoldingUnit:
        """Unit handle for ``modbus_connection`` Components (retries + serial flush)."""
        return _RetryingUnit(self)

    @classmethod
    def from_url(
        cls,
        port: str,
        *,
        server_id: int = 1,
        baudrate: int = 9600,
        timeout: int = 3,
        **kwargs: object,
    ) -> Sunsynk:
        """Create a ``Sunsynk`` that owns a tmodbus connection for ``port``."""
        connection = open_connection(port, baudrate=baudrate, timeout=timeout)
        return cls(
            # ponytail: TmodbusUnit async methods type as Coroutine, Protocol wants
            # CoroutineType — same callable at runtime; cast until the stubs align.
            unit=cast(HoldingUnit, connection.for_unit(server_id)),
            connection=connection,
            port=port,
            baudrate=baudrate,
            timeout=timeout,
            **kwargs,  # type: ignore[arg-type]
        )

    async def connect(self) -> None:
        """Connect the owned link, or a unit that implements ``connect`` (Solarman)."""
        if self.connection is not None:
            try:
                await self.connection.connect()
            except ModbusTimeoutError:
                raise ConnectionError("Failed to connect: timeout") from None
            except Exception as err:
                raise ConnectionError(f"Failed to connect: {err}") from err
            return
        connect = getattr(self.unit, "connect", None)
        if connect is not None:
            await connect()

    async def _flush_modbus_connection(self, *, reason: str) -> None:
        """Drop the tmodbus link so the next request reconnects with an empty buffer."""
        try:
            if self.connection is None or not self.connection.connected:
                return
            _LOG.debug("Flushing Modbus connection after %s (%s)", reason, self.port)
            await self.connection.disconnect()
        except Exception as err:
            _LOG.error(
                "Failed to flush Modbus connection after %s (%s): %s",
                reason,
                self.port,
                err,
            )

    async def write_register(self, *, address: int, value: int) -> bool:
        """Write to a register - Sunsynk support function code 0x10."""
        for _ in range(self.read_attempts):
            try:
                await self.unit.write_registers(address, [value])
                return True
            except ModbusTimeoutError:
                _LOG.warning("timeout writing register %s=%s", address, value)
                self.timeouts += 1
            except Exception as err:
                _LOG.error("failed to write register %s=%s: %s", address, value, err)
                await self._flush_modbus_connection(reason=type(err).__name__)
        return False

    async def write_sensor(
        self, sensor: RWSensor, value: ValType, *, msg: str = ""
    ) -> None:
        """Write and verify a sensor."""
        from sunsynk.elinter import ElinterUnit  # noqa: PLC0415

        if isinstance(self.unit, ElinterUnit):
            # The logger may have applied a write even if the HTTP response was lost.
            actual = await self.unit.write_sensor(sensor, value)
            self.state.update(dict(zip(sensor.address, actual, strict=True)))
            return
        regs = sensor.value_to_reg(value, self.state)
        if sensor.bitmask:
            _LOG.debug("0 - %s", regs)
            regs = sensor.reg(*regs, msg=f"while setting value = {value}")
            _LOG.debug("1 - %s", regs)

        if sensor.trace:
            _LOG._log(
                LOG_TRACE,
                "Writing sensor %s=%s Registers:%s %s",
                (sensor.id, value, hex_str(regs, address=sensor.address), msg),
            )

        expected_value = sensor.reg_to_value(regs)
        last_error: Exception | None = None
        write_started = time.monotonic()
        for attempt in range(1, WRITE_VERIFY_ATTEMPTS + 1):
            delay_multiplier = 2 ** (attempt - 1)
            await asyncio.sleep(WRITE_SPACING * delay_multiplier)
            try:
                attempt_regs = await self._refresh_bitmask_registers(sensor, regs)
                await self._write_registers(sensor, attempt_regs)

                await asyncio.sleep(WRITE_READ_DELAY * delay_multiplier)
                readback = await self._read_sensor_registers(sensor)
                actual_value = sensor.reg_to_value(readback)
                elapsed_seconds = time.monotonic() - write_started
                if sensor.verify_write(expected_value, actual_value, elapsed_seconds):
                    self.state.update(dict(zip(sensor.address, readback, strict=True)))
                    return

                last_error = OSError(
                    f"readback mismatch: requested {expected_value}, read {actual_value}"
                )
                _LOG.warning(
                    "Could not verify write for %s: requested %s, read %s "
                    "(attempt %s/%s); retrying",
                    sensor.id,
                    expected_value,
                    actual_value,
                    attempt,
                    WRITE_VERIFY_ATTEMPTS,
                )
            except Exception as err:
                last_error = err
                _LOG.warning(
                    "Write verification failed for %s (attempt %s/%s): %s",
                    sensor.id,
                    attempt,
                    WRITE_VERIFY_ATTEMPTS,
                    err,
                )

        raise OSError(
            f"Failed to verify write for {sensor.id} after "
            f"{WRITE_VERIFY_ATTEMPTS} attempts"
        ) from last_error

    async def _refresh_bitmask_registers(
        self, sensor: RWSensor, regs: tuple[int, ...]
    ) -> tuple[int, ...]:
        if not sensor.bitmask:
            return regs
        current = (await self.read_holding_registers(sensor.address[0], 1))[0]
        return (
            patch_bitmask(current, regs[0], sensor.bitmask),
            *regs[1:],
        )

    async def _write_registers(self, sensor: RWSensor, regs: tuple[int, ...]) -> None:
        for idx, addr in enumerate(sensor.address):
            if idx:
                await asyncio.sleep(0.05)
            if not await self.write_register(address=addr, value=regs[idx]):
                raise OSError(f"Failed to write register {addr}")

    async def _read_sensor_registers(self, sensor: RWSensor) -> tuple[int, ...]:
        readback_map: dict[int, int] = {}
        for group in group_sensors(
            [sensor],
            allow_gap=self.allow_gap,
            max_group_size=self.read_sensors_batch_size,
        ):
            start = group[0]
            length = group[-1] - start + 1
            readback = await self.read_holding_registers(start, length)
            if len(readback) != length:
                raise OSError(
                    f"Response length mismatch reading {length} "
                    f"registers from {start}: got {len(readback)}"
                )
            readback_map.update(register_map(start, readback))

        missing = [addr for addr in sensor.address if addr not in readback_map]
        if missing:
            raise OSError(
                f"Missing readback registers for sensor {sensor.id}: {missing}"
            )
        return tuple(readback_map[addr] for addr in sensor.address)

    async def read_holding_registers(self, start: int, length: int) -> Sequence[int]:
        """Read holding registers (FC03)."""
        errs: list[Exception] = []
        for attempt in range(self.read_attempts):
            try:
                return await self.unit.read_holding_registers(start, length)
            except ModbusTimeoutError as err:
                self.timeouts += 1
                errs.append(err)
                _LOG.error(
                    "Read register %s x%s: %s [attempt %s/%s]",
                    start,
                    length,
                    _exc_label(err),
                    attempt + 1,
                    self.read_attempts,
                )
                if self.connection is not None and isinstance(
                    self.connection._params, ModbusSerialParams
                ):
                    await self._flush_modbus_connection(reason=type(err).__name__)
            except ModbusProtocolError as err:
                errs.append(err)
                _LOG.error(
                    "Read register %s x%s: protocol error [attempt %s/%s]",
                    start,
                    length,
                    attempt + 1,
                    self.read_attempts,
                )
            except Exception as err:
                errs.append(err)
                _LOG.error(
                    "Read register %s x%s: %s [attempt %s/%s]",
                    start,
                    length,
                    _exc_label(err),
                    attempt + 1,
                    self.read_attempts,
                )
                await self._flush_modbus_connection(reason=type(err).__name__)

        # TCP/UDP: recycle when every attempt timed out. One late reply needs no
        # flush (the transaction ID discards it). Serial already flushed above.
        if (
            self.connection is not None
            and not isinstance(self.connection._params, ModbusSerialParams)
            and errs
            and all(isinstance(e, ModbusTimeoutError) for e in errs)
        ):
            _LOG.warning(
                "All read attempts timed out: recycling the Modbus connection (%s)",
                self.port,
            )
            await self._flush_modbus_connection(reason="dead link")

        raise ExceptionGroup(f"Failed to read {length} registers at {start}", errs)

    async def read_sensors(self, sensors: Iterable[Sensor]) -> None:
        """Read a list of sensors - Sunsynk supports function code 0x03."""
        # Check if state is ok & tracking the sensors being read
        assert self.state is not None
        for sen in sensors:
            if sen not in self.state.values:
                _LOG.warning("sensor %s not being tracked", sen.id)

        new_regs: dict[int, int] = {}
        errs: list[Exception] = []
        groups = group_sensors(
            sensors,
            allow_gap=self.allow_gap,
            max_group_size=self.read_sensors_batch_size,
        )
        for grp in groups:
            glen = grp[-1] - grp[0] + 1
            try:
                perf = time.perf_counter()
                r_r = await self.read_holding_registers(grp[0], glen)
                perf = time.perf_counter() - perf
                _LOG.debug(
                    "Time taken to fetch %s registers starting at %s : %ss",
                    glen,
                    grp[0],
                    f"{perf:.2f}",
                )
            except Exception as err:
                errs.append(
                    Exception(
                        f"{err.__class__.__name__} reading {glen} registers from {grp[0]}: {err}"
                    )
                )
                continue

            if len(r_r) != glen:
                errs.append(
                    OSError(
                        f"response length mismatch reading {glen} registers from "
                        f"{grp[0]}: got {len(r_r)}"
                    )
                )
                continue

            regs = register_map(grp[0], r_r)
            new_regs.update(regs)

            _LOG.debug(
                "Request registers: %s glen=%d. Response %s len=%d. regs=%s",
                grp,
                glen,
                r_r,
                len(r_r),
                regs,
            )

        self.state.update(new_regs)
        if errs:
            raise ExceptionGroup("Errors reading sensors", errs) from None
