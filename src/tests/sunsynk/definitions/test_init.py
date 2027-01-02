"""Test sensor definitions."""

from unittest.mock import AsyncMock

from sunsynk.definitions import import_all_defs, import_defs
from sunsynk.rwsensors import SelectRWSensor
from sunsynk.sunsynk import Sunsynk


def test_import_defs() -> None:
    """Test importing sensors."""
    libs = (
        "single_phase",
        "three_phase_hv",
        "three_phase_lv",
        "micro_hybrid_ess",
    )
    for lib in libs:
        defs = import_defs(lib)
        assert len(defs.all) > 50
        assert defs.rated_power
        assert defs.register_bit_conflicts() == []


def test_three_phase_grid_standard() -> None:
    """Grid standard 27 as reported in #711."""
    for lib in ("three_phase_lv", "three_phase_hv"):
        sen = import_defs(lib).all["grid_standard"]
        assert sen.reg_to_value((27,)) == "EN50549_1"


async def test_three_phase_battery_type_registers() -> None:
    """Battery Type on three-phase inverters must coordinate registers 111 and 98 (#710)."""
    for lib in ("three_phase_lv", "three_phase_hv"):
        sen = import_defs(lib).all["battery_type"]
        assert isinstance(sen, SelectRWSensor)
        assert sen.address == (111, 98)
        assert sen.available_values() == [
            "Use Battery Voltage",
            "Use Battery %",
            "Lithium (Use BMS)",
            "No Battery",
        ]

        unit = AsyncMock()
        ss = Sunsynk(unit=unit)
        ss.state.track(sen)

        # Simulate inverter after switching to "No Battery" (firmware resets reg 98 to 0)
        ss.state.update({111: 2, 98: 0})
        assert ss.state[sen] == "No Battery"

        # Switching back to "Lithium (Use BMS)" must write 111=1 first, then 98=1
        await ss.write_sensor(sen, "Lithium (Use BMS)")
        assert [c.args for c in unit.write_registers.await_args_list] == [
            (111, [1]),
            (98, [1]),
        ]
        ss.state.update({})
        assert ss.state.registers[111] == 1
        assert ss.state.registers[98] == 1
        assert sen.reg_to_value((1, 1)) == "Lithium (Use BMS)"
        assert sen.reg_to_value((1, 0)) == "Use Battery %"
        assert sen.reg_to_value((0, 0)) == "Use Battery Voltage"
        assert sen.reg_to_value((2, 0)) == "No Battery"


def test_all_defs() -> None:
    """Test all sensor definitions."""
    all_defs = import_all_defs()
    assert len(all_defs) == 5
