"""Tests for retained sensor states."""

from ha_addon_sunsynk_multi.sensor_options import SensorOption, SensorOptions
from ha_addon_sunsynk_multi.timer_schedule import Schedule
from sunsynk.rwsensors import SystemTimeRWSensor
from sunsynk.sensors import Sensor

from .conftest import ist_factory


def test_init_sensors_retains_all_except_clock() -> None:
    """New subscribers should wait for a current inverter time."""
    sensor = Sensor(1, "energy", "kWh")
    soptions = SensorOptions()
    soptions[sensor] = SensorOption(
        sensor=sensor, schedule=Schedule("slow", read_every=5, report_every=60)
    )
    clock = SystemTimeRWSensor((22, 23, 24), "Inverter clock")
    soptions[clock] = SensorOption(sensor=clock, schedule=soptions[sensor].schedule)
    ist = ist_factory()

    ist.init_sensors(soptions)

    assert ist.ss[sensor.id].retain
    assert not ist.ss[clock.id].retain
