"""Sunsynk / Deye 16kW hybrid inverter sensor definitions."""

from sunsynk import AMPS, WATT
from sunsynk.definitions.single_phase import SENSORS as COMMON
from sunsynk.rwsensors import NumberRWSensor
from sunsynk.sensors import MathSensor, Sensor

SENSORS = COMMON.copy()

SENSORS += Sensor(191, "Battery current", AMPS, -0.1)

#######
# Grid and load
#######

SENSORS += (
    Sensor(167, "Grid LD power", WATT, -10),
    Sensor(169, "Grid power", WATT, -10),
    Sensor(172, "Grid CT power", WATT, -10),
    Sensor(176, "Load L1 power", WATT, -10),
    Sensor(178, "Load power", WATT, -10),
    # MathSensor reads raw registers. Inverter and generator are already in watts.
    MathSensor((175, 169, 166), "Essential power", WATT, factors=(1, 10, -1)),
    MathSensor((175, 167, 166), "Essential 1 power", WATT, factors=(1, 10, -1)),
    MathSensor(
        (175, 169, 166), "Essential 2 power", WATT, factors=(1, 10, -1), absolute=True
    ),
    MathSensor(
        (172, 167), "Non-essential power", WATT, factors=(10, -10), no_negative=True
    ),
)

#############
# Inverter settings
#############

SENSORS += NumberRWSensor(230, "Grid Charge Battery current", AMPS, min=0, max=140)
SENSORS += NumberRWSensor(210, "Battery Max Charge current", AMPS, min=0, max=290)
SENSORS += NumberRWSensor(211, "Battery Max Discharge current", AMPS, min=0, max=290)
