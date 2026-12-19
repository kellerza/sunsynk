"""Validate E-Linter commands against the original single-phase definitions."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from time import monotonic

from mqtt_entity.utils import BOOL_OFF, BOOL_ON

from sunsynk.definitions.single_phase import SENSORS
from sunsynk.helpers import RegType, SSTime, ValType, pack_value, patch_bitmask
from sunsynk.rwsensors import (
    NumberRWSensor,
    RWSensor,
    SelectRWSensor,
    SwitchRWSensor,
    SystemTimeRWSensor,
    TimeRWSensor,
)
from sunsynk.state import InverterState

# Snapshot before custom sensors and overrides can replace entries in DEFS.all.
BUILTINS = {k: s for k, s in SENSORS.all.items() if isinstance(s, RWSensor)}
CLOCK_FORMAT = "%Y-%m-%d %H:%M:%S"


TIMER_CONTROLS = frozenset(
    f"prog{slot}_{field}"
    for slot in range(1, 7)
    for field in ("time", "power", "capacity", "charge")
)


def number_word(sensor: NumberRWSensor, value: ValType, state: InverterState) -> int:
    """Reject out-of-range or fractional steps before the normal encoder can clamp."""
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid number") from exc
    lower = Decimal(str(state.resolve_num(sensor.min)))
    upper = Decimal(str(state.resolve_num(sensor.max)))
    if not number.is_finite() or not lower <= number <= upper:
        raise ValueError("Value outside inverter limits")
    raw, remainder = divmod(number, Decimal(str(abs(sensor.factor))))
    if remainder:
        raise ValueError("Invalid step")
    return pack_value(int(raw), signed=sensor.factor < 0)[0]


def command_words(
    sensor: RWSensor, value: ValType, current: RegType, state: InverterState
) -> RegType:
    """Only encode a complete, validated sensor value."""
    if isinstance(sensor, NumberRWSensor):
        return (number_word(sensor, value, state),)
    if isinstance(sensor, SwitchRWSensor):
        if value not in (BOOL_ON, BOOL_OFF):
            raise ValueError("Expected an ON or OFF command")
    elif isinstance(sensor, SelectRWSensor):
        if value not in sensor.available_values():
            raise ValueError("Unknown selection")
    elif isinstance(sensor, SystemTimeRWSensor):
        stamp = datetime.strptime(str(value), CLOCK_FORMAT)
        if not 2000 <= stamp.year <= 2099:
            raise ValueError("Invalid inverter year")
    elif isinstance(sensor, TimeRWSensor):
        datetime.strptime(str(value), "%H:%M")
    else:
        raise ValueError("Unsupported E-Linter setting")
    words = sensor.value_to_reg(value, state)
    if sensor.bitmask:
        return (patch_bitmask(current[0], words[0], sensor.bitmask),)
    return words


def matches(sensor: RWSensor, requested: RegType, actual: RegType, sent: float) -> bool:
    """Allow the inverter clock to advance while the command is being verified."""
    if not isinstance(sensor, SystemTimeRWSensor):
        return requested == actual
    before = datetime.strptime(str(sensor.reg_to_value(requested)), CLOCK_FORMAT)
    after = datetime.strptime(str(sensor.reg_to_value(actual)), CLOCK_FORMAT)
    return 0 <= (after - before).total_seconds() <= monotonic() - sent + 1


def valid_timer_change(times: list[int], index: int, start: int) -> bool:
    """Keep six distinct ordered start times and the existing midnight boundary."""
    if len(times) != 6 or any(t < 0 or t > 2359 or t % 100 >= 60 for t in times):
        return False
    first = times.index(min(times))
    updated = times.copy()
    updated[index] = start
    return (
        0 <= start <= 2359
        and start % 100 < 60
        and updated[first:] + updated[:first] == sorted(set(updated))
    )


def timer_choices(sensor: TimeRWSensor, state: InverterState, step: int) -> list[str]:
    """Only offer changes the inverter driver will accept."""
    index = sensor.address[0] - 250
    times = [state.registers.get(address, -1) for address in range(250, 256)]
    current = state.get(sensor)
    choices = []
    for minute in range(0, 1440, step):
        time = SSTime(minutes=minute)
        if valid_timer_change(times, index, time.reg_value):
            choices.append(time.str_value)
    if isinstance(current, str) and current not in choices:
        choices.append(current)
        choices.sort(key=lambda value: SSTime(strv=value).minutes)
    return choices
