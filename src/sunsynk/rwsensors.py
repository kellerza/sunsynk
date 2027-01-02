"""Sensor classes represent modbus registers for an inverter."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

from mqtt_entity.utils import BOOL_OFF, BOOL_ON

from sunsynk.helpers import (
    RegType,
    SSTime,
    ValType,
    hex_str,
    pack_value,
)
from sunsynk.sensors import Sensor

if TYPE_CHECKING:
    from sunsynk.state import InverterState

_LOG = logging.getLogger(__name__)


@dataclass(slots=True, eq=False)
class RWSensor(Sensor):
    """Read & write sensor."""

    def verify_write(
        self, expected: ValType, actual: ValType, elapsed_seconds: float
    ) -> bool:
        """Return whether a readback value verifies the requested write."""
        return expected == actual

    def reg(self, *regs: int, msg: str = "") -> RegType:
        """Check the registers are within the bitmask."""
        if self.bitmask and regs[0] != (regs[0] & self.bitmask):
            _LOG.error(
                "Trying to set a register value outside the sensor's bitmask! sensor:%s regvalue:%s %s",
                self.name,
                regs,
                msg,
            )
            return (regs[0] & self.bitmask, *regs[1:])
        return regs

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value."""
        raise NotImplementedError

    def __post_init__(self, address0: RegType | int) -> None:
        """Run post init."""
        # Bare calls to super() are supported from Python 3.14+
        super(RWSensor, self).__post_init__(address0)
        if self.bitmask > 0 and len(self.address) != 1:
            _LOG.fatal(
                "Sensors with a bitmask should reference a single register! %s [registers=%s]",
                self.name,
                self.address,
            )

    @property
    def dependencies(self) -> list[Sensor]:
        """Dependencies."""
        return []


@dataclass(slots=True, eq=False)
class NumberRWSensor(RWSensor):
    """Numeric sensor which can be read and written."""

    min: int | float | Sensor = 0
    max: int | float | Sensor = 100

    @property
    def dependencies(self) -> list[Sensor]:
        """Get a list of sensors upon which this sensor depends."""
        return [s for s in (self.min, self.max) if isinstance(s, Sensor)]

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value."""
        if not self.address:
            raise NotImplementedError("Cannot write to a sensor with no address")
        fval = float(value)  # type:ignore[arg-type]
        minv = state.resolve_num(self.min, 0)
        maxv = state.resolve_num(self.max, 100)
        # round, 2.3 / 0.1 = 22.999999999999996
        val = round(max(minv, min(maxv, fval)) / abs(self.factor))
        return self.reg(
            *pack_value(val, bits=len(self.address) * 16, signed=self.factor < 0)
        )


@dataclass(slots=True, eq=False)
class SelectRWSensor(RWSensor):
    """Sensor with a set of options to select from."""

    options: dict[int, str] = field(default_factory=dict)
    # switch: tuple[int, int] | None = None

    # def __post_init__(self) -> None:
    #     """Ensure correct parameters."""
    #     if self.switch:
    #         assert not self.options
    #         assert len(self.switch) == 2
    #         self.options = {self.switch[0]: "OFF", self.switch[1]: "ON"}

    def available_values(self) -> list[str]:
        """Get the available values for this sensor."""
        return list(self.options.values())

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value, or the current reg value if out of range."""
        value = str(value)
        regs = [r for r, v in self.options.items() if v == value]
        if regs:
            return self.reg(regs[0])
        _LOG.warning("Unknown %s", value)
        current = state.get(self, "")
        return self.value_to_reg(current, state)

    def reg_to_value(self, regs: RegType) -> ValType:
        """Decode the register."""
        regsm = self.masked(regs)
        res = self.options.get(regsm[0])
        if res is None:
            _LOG.warning("%s: Unknown register value %s", self.id, regsm[0])
        return res


@dataclass(slots=True, eq=False)
class SwitchRWSensor0(SelectRWSensor):
    """Switch Sensor. The original implementation."""

    on: int = 1
    """The register value representing ON."""
    off: int = 0
    """The register value representing OFF."""

    def __post_init__(self, address0: RegType | int) -> None:
        """Ensure correct parameters."""
        super(SwitchRWSensor0, self).__post_init__(address0)
        assert not self.options
        assert self.on != self.off
        self.options = {self.off: BOOL_OFF, self.on: BOOL_ON}
        if self.bitmask:
            if self.on is not None:
                assert self.on & self.bitmask == self.on
            assert self.off & self.bitmask == self.off


@dataclass(slots=True, eq=False)
class SwitchRWSensor(RWSensor):
    """Switch. Similar to BinarySensor, but writeable."""

    on: int | None = None
    """The register value representing ON."""
    off: int = 0
    """The register value representing OFF."""

    def __post_init__(self, address0: RegType | int) -> None:
        """Ensure correct parameters."""
        super(SwitchRWSensor, self).__post_init__(address0)
        if self.bitmask:
            if self.on is not None:
                assert self.on & self.bitmask == self.on
            assert self.off & self.bitmask == self.off

    def reg_to_value(self, regs: RegType) -> ValType:
        """Reg to value for binary."""
        res = super(SwitchRWSensor, self).reg_to_value(regs)
        if res is None:
            return ""
        if self.on is not None:
            return res == self.on
        return res != self.off

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value, or the current reg value if out of range."""
        value = str(value)
        if value == BOOL_ON:
            return (self.on,) if self.on else self.masked((0xFF,))
        if value != BOOL_OFF:
            _LOG.warning("%s: ON/OFF expected, got %s", self.name, value)
        return (self.off,)


@dataclass(slots=True, eq=False)
class SystemTimeRWSensor(RWSensor):
    """Read & write time sensor."""

    retain: ClassVar[bool] = False
    year_offset: int = 2000
    clock_readback_tolerance: ClassVar[timedelta] = timedelta(seconds=1)

    def __post_init__(self, address0: RegType | int) -> None:
        """Run post init."""
        super(RWSensor, self).__post_init__(address0)
        if len(self.address) != 3:
            raise ValueError("SystemTimeRWSensor requires exactly 3 registers")

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value."""
        redt = re.compile(r"(2\d{3})-(\d{2})-(\d{2}) ([012]?\d{1}):(\d{2}):(\d{2})")
        match = redt.fullmatch(str(value).strip())
        if not match:
            raise ValueError(f"Invalid datetime {value}")
        y, m, d, h, mn, s = [int(match.group(i)) for i in range(1, 7)]
        y -= self.year_offset
        regs = (
            (y << 8) + m,
            (d << 8) + h,
            (mn << 8) + s,
        )
        msg = f"20{y:02}-{m:02}-{d:02} {h:02}:{mn:02}:{s:02}"
        msg += f"==> Registers(ym, dh, ms):{hex_str(regs, address=self.address)}"
        assert len(regs) == len(self.address)
        _LOG.debug("Set date_time = %s", msg)
        return regs

    def reg_to_value(self, regs: RegType) -> ValType:
        """Decode the register."""
        y = ((regs[0] & 0xFF00) >> 8) + self.year_offset
        m = regs[0] & 0xFF
        d = (regs[1] & 0xFF00) >> 8
        h = regs[1] & 0xFF
        mn = (regs[2] & 0xFF00) >> 8
        s = regs[2] & 0xFF
        return f"{y}-{m:02}-{d:02} {h}:{mn:02}:{s:02}"

    def verify_write(
        self, expected: ValType, actual: ValType, elapsed_seconds: float
    ) -> bool:
        """Allow the inverter clock to advance during verification."""
        if expected == actual:
            return True
        if not isinstance(expected, str) or not isinstance(actual, str):
            return False

        clock_format = "%Y-%m-%d %H:%M:%S"
        expected_time = datetime.strptime(expected, clock_format)
        actual_time = datetime.strptime(actual, clock_format)
        elapsed = timedelta(seconds=elapsed_seconds)
        return (
            timedelta()
            <= actual_time - expected_time
            <= elapsed + self.clock_readback_tolerance
        )


@dataclass(slots=True, eq=False)
class TimeRWSensor(RWSensor):
    """Extract the time."""

    min: TimeRWSensor | None = None
    max: TimeRWSensor | None = None

    def available_values(self, step_minutes: int, state: InverterState) -> list[str]:
        """Get the available values for this sensor."""
        day = list(range(0, 48 * 60, step_minutes))
        minv = SSTime(strv=str(state.get(self.min, "0:00"))).minutes if self.min else 0
        maxv = SSTime(strv=str(state.get(self.max, "0:00"))).minutes if self.max else 0
        wraps_midnight = minv >= maxv
        if wraps_midnight:
            maxv += 24 * 60
        opt = [minv, *[v for v in day if (v > minv and v < maxv)], maxv]
        val = SSTime(strv=str(state.get(self, "0:00"))).minutes
        if wraps_midnight and val < minv:
            val += 24 * 60
        if val not in opt:
            opt.append(val)
        opt.sort()
        return list(dict.fromkeys(SSTime(minutes=m).str_value for m in opt))

    @property
    def dependencies(self) -> list[Sensor]:
        """Get a list of sensors upon which this sensor depends."""
        return [s for s in (self.min, self.max) if isinstance(s, TimeRWSensor)]

    def reg_to_value(self, regs: RegType) -> ValType:
        """Decode the time from a register."""
        return SSTime(regv=regs[0]).str_value

    def value_to_reg(self, value: ValType, state: InverterState) -> RegType:
        """Get the reg value from a display value."""
        if not self.address:
            raise NotImplementedError("Cannot write to a sensor with no address")
        return self.reg(SSTime(strv=str(value)).reg_value)
