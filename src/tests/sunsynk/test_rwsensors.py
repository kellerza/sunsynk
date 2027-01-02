"""Sunsynk sensor tests."""

import logging

import pytest

from sunsynk import HZ
from sunsynk.rwsensors import (
    NumberRWSensor,
    RWSensor,
    SelectRWSensor,
    Sensor,
    SwitchRWSensor,
    SystemTimeRWSensor,
    TimeRWSensor,
)
from sunsynk.state import InverterState

_LOG = logging.getLogger(__name__)


def test_bitmask(caplog: pytest.LogCaptureFixture, state: InverterState) -> None:
    """Tests."""
    s = RWSensor(1, "", bitmask=0x1)
    with pytest.raises(NotImplementedError):
        s.value_to_reg(None, state)

    s = NumberRWSensor(1, "", min=1, max=10, bitmask=0x1)

    state.track(s)
    assert state[s] is None

    state.update({1: 1})
    assert state[s] == 1
    assert "outside" not in caplog.text

    state.update({1: 3})

    val = 3
    reg = s.value_to_reg(val, state)
    reg = s.reg(*reg, msg=f"value was {val}")

    assert reg == (1,)
    assert "outside" in caplog.text


def test_bitmask2(caplog: pytest.LogCaptureFixture, state: InverterState) -> None:
    """Tests."""
    s = SwitchRWSensor(1, "", on=4, bitmask=0x4)
    state.track(s)

    assert state[s] is None
    state.update({1: 0x1})

    assert state[s] is False
    assert "outside" not in caplog.text

    state.update({1: 0x14})
    assert state[s] is True

    val = "OFF"
    reg = s.value_to_reg(val, state)
    reg = s.reg(*reg, msg=f"value was {val}")
    assert reg == (0,)


def test_number_rw(state: InverterState) -> None:
    """Tests."""
    s = NumberRWSensor(1, "s1", min=1, max=10, factor=1)

    assert s.dependencies == []
    assert s.min == 1
    assert s.max == 10

    s.min = Sensor(2, "2")
    assert s.dependencies == [s.min]

    s.max = Sensor(3, "3")
    assert s.dependencies == [s.min, s.max]

    state.track(s)

    state.update(
        {
            1: 230,
            2: 1,
            3: 300,
        }
    )
    assert state[s] == 230

    state.update({1: 500})
    assert state[s] == 500  # does not take min/max into account!

    assert s.value_to_reg(200, state) == (200,)
    assert s.value_to_reg(500, state) == (300,)
    assert s.value_to_reg(-1, state) == (1,)
    # writing negative values (when allowed by min)
    s.min = -10
    s.factor = -1  # indicate signed values
    assert s.value_to_reg(-1, state) == (65535,)

    s = NumberRWSensor(1, "s2", factor=0.01)
    state.track(s)

    state.update({1: 4850})
    assert state.registers[1] == 4850
    assert state[s] == 48.5

    long = NumberRWSensor((1, 2), "long", max=0xFFFFF)
    reg55 = (55, 1)
    res55 = (1 << 16) + 55
    assert long.reg_to_value(reg55) == res55
    assert long.value_to_reg(res55, state) == reg55

    with pytest.raises(NotImplementedError):
        s.address = tuple()  # type:ignore[misc]
        s.value_to_reg(123, state)


def test_number_rw2(state: InverterState) -> None:
    """Test fractional RW."""
    # https://github.com/kellerza/sunsynk/issues/186
    s = NumberRWSensor(290, "Grid frequency min", HZ, 0.01)
    state.track(s)

    state.update({290: 4850})
    assert state.registers[290] == 4850
    assert state[s] == 48.5

    assert s.value_to_reg(48, state) == (4800,)

    # signed RW.
    # https://github.com/kellerza/sunsynk/issues/145
    s2 = NumberRWSensor(206, "Grid Trickle Feed", "W", -1, min=-500, max=500)
    state.track(s2)
    state.update({206: 0xFFBA})
    assert state[s2] == -70
    assert s2.value_to_reg(-70, state) == (0xFFBA,)


@pytest.mark.parametrize("factor", [0.01, 0.1, -0.1, 1, -1])
def test_number_rw_same_value(factor: float, state: InverterState) -> None:
    """Writing the value that was read should not change the register."""
    s = NumberRWSensor(1, "s1", factor=factor, min=-1000, max=1000)
    regs = [(r,) for r in range(1001)]
    if factor < 0:
        regs += [(0x10000 - r,) for r in range(1, 1001)]
    assert [s.value_to_reg(s.reg_to_value(r), state) for r in regs] == regs


def test_number_rw_fraction(state: InverterState) -> None:
    """Values that are not exact in floating point."""
    s = NumberRWSensor(121, "Generator Max Operating Time", "Hours", 0.1)
    assert s.value_to_reg("2.3", state) == (23,)
    # the min/max still apply
    s.max = 2.3
    assert s.value_to_reg("2.4", state) == (23,)


def test_select_rw(caplog: pytest.LogCaptureFixture, state: InverterState) -> None:
    """Tests."""
    s = SelectRWSensor(1, "", options={1: "one", 2: "two"})

    assert s.reg_to_value((2,)) == "two"
    assert s.value_to_reg("two", state) == (2,)
    assert s.reg_to_value((5,)) is None

    state.track(s)
    state.update({1: 1})
    assert state[s] == "one"

    state.update({1: 2})
    assert state[s] == "two"

    assert s.available_values() == ["one", "two"]

    assert s.value_to_reg("five", state) == (2,)
    assert caplog.records[-1].message == "Unknown five"
    assert caplog.records[-1].levelname == "WARNING"


def test_systemtime_rw(state: InverterState) -> None:
    """Tests."""
    s = SystemTimeRWSensor((1, 2, 3), "Time")
    state.track(s)

    tim = "2023-03-01 12:34:56"
    res = s.value_to_reg(tim, state)
    assert res == (5891, 268, 8760)
    assert s.reg_to_value(res) == tim

    with pytest.raises(ValueError):
        s.value_to_reg("2023-03-01 12:34", state)


def test_time_rw(state: InverterState) -> None:
    """Tests."""
    s = TimeRWSensor(60, "two", factor=0.1)
    state.track(s)

    state.update(
        {
            60: 300,
        }
    )
    assert state[s] == "3:00"

    assert s.value_to_reg("0:00", state) == (0,)
    assert s.value_to_reg("4:01", state) == (401,)
    assert s.value_to_reg("23:59", state) == (2359,)

    assert s.dependencies == []
    s.min = TimeRWSensor(50, "min", factor=0.1)
    assert s.dependencies == [s.min]
    s.max = TimeRWSensor(70, "max", factor=0.1)
    assert s.dependencies == [s.min, s.max]

    state.track(s.min, s.max)
    assert state[s.min] is None
    assert state[s.max] is None
    state.update({50: 200, 70: 300})
    assert state[s.min] == "2:00"
    assert state[s.max] == "3:00"

    assert s.available_values(15, state) == [
        "2:00",
        "2:15",
        "2:30",
        "2:45",
        "3:00",
    ]

    s.reg_to_value((201,))
    assert s.available_values(15, state) == [
        "2:00",
        "2:15",
        "2:30",
        "2:45",
        "3:00",
    ]

    state.update(
        {
            50: 2300,  # min
            60: 2330,  # value
            70: 2400,  # max
        }
    )
    assert s.available_values(15, state) == [
        "23:00",
        "23:15",
        "23:30",
        "23:45",
        "0:00",
        # "0:00",
        # "0:15",
        # "0:30",
    ]

    state.update(
        {
            50: 203,
            60: 210,
            70: 222,
        }
    )
    assert s.available_values(15, state) == ["2:03", "2:10", "2:15", "2:22"]


def test_time_rw_wrap_over_midnight() -> None:
    """A time sensor whose window wraps past midnight offers the wrapped slots."""
    state = InverterState()
    sensor = TimeRWSensor(60, "prog1", factor=0.1)
    sensor.min = TimeRWSensor(50, "prog6", factor=0.1)
    sensor.max = TimeRWSensor(70, "prog2", factor=0.1)
    state.track(sensor, sensor.min, sensor.max)
    state.update({50: 2300, 60: 100, 70: 500})

    values = sensor.available_values(60, state)

    assert values == ["23:00", "0:00", "1:00", "2:00", "3:00", "4:00", "5:00"]
    assert len(values) == len(set(values))


# def test_update_sensor(caplog) -> None:
#     s = NumberRWSensor(60, "two", factor=0.1)
#     assert s.value is None
#     update_sensors([s], {})
#     assert s.value is None
#     update_sensors([s], {60: 10})
#     assert s.value == 1


def test_bad_sensor(caplog: pytest.LogCaptureFixture) -> None:
    """Tests."""
    NumberRWSensor((60, 1), "two", factor=0.1, bitmask=1)
    assert "single register" in caplog.text


def test_sensor_hash() -> None:
    """Tests."""
    ss = {Sensor(0, "S 1"), Sensor(0, "S 1")}
    assert len(ss) == 1
    ss = {Sensor(0, "S 1"), Sensor(0, "S 2")}
    assert len(ss) == 2

    s = RWSensor((0, 1), "rwswitch")
    m = SelectRWSensor((0, 1), "switch")
    ss = {s, m}
    assert len(ss) == 2


def test_select_rw_multi_register(
    caplog: pytest.LogCaptureFixture, state: InverterState
) -> None:
    """Test multi-register SelectRWSensor read/write and deduplicated options."""
    s = SelectRWSensor(
        (111, 98),
        "Battery Type",
        options={
            (0, 0): "Use Battery Voltage",
            (1, 0): "Use Battery %",
            (1, 1): "Lithium (Use BMS)",
            (2, 0): "No Battery",
            (0, 1): "Lithium (Use BMS)",
            (2, 1): "No Battery",
        },
    )

    assert s.available_values() == [
        "Use Battery Voltage",
        "Use Battery %",
        "Lithium (Use BMS)",
        "No Battery",
    ]

    state.track(s)
    state.update({111: 2, 98: 0})
    assert state[s] == "No Battery"

    assert s.value_to_reg("Lithium (Use BMS)", state) == (1, 1)
    assert s.value_to_reg("Use Battery %", state) == (1, 0)
    assert s.value_to_reg("Use Battery Voltage", state) == (0, 0)
    assert s.value_to_reg("No Battery", state) == (2, 0)

    # Read-only fallback combinations decode without warnings
    state.update({111: 0, 98: 1})
    assert state[s] == "Lithium (Use BMS)"
    state.update({111: 2, 98: 1})
    assert state[s] == "No Battery"
    assert "Unknown register value" not in caplog.text

    assert s.reg_to_value((9, 9)) is None
    assert "Unknown register value (9, 9)" in caplog.records[-1].message

    with pytest.raises(ValueError, match="2-tuple register keys"):
        SelectRWSensor((111, 98), "Bad", options={0: "bad"})
