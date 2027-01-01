"""Test sensor definitions."""

from sunsynk.definitions import import_all_defs, import_defs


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


def test_three_phase_grid_standard() -> None:
    """Grid standard 27 as reported in #711."""
    for lib in ("three_phase_lv", "three_phase_hv"):
        sen = import_defs(lib).all["grid_standard"]
        assert sen.reg_to_value((27,)) == "EN50549_1"


def test_all_defs() -> None:
    """Test all sensor definitions."""
    all_defs = import_all_defs()
    assert len(all_defs) == 5


def test_single_phase_16kw_current() -> None:
    """Check signed deciamps on the 16 kW profile and centiamps on standard models."""
    current = import_defs("single-phase-16kw").all["battery_current"]
    assert current.address == (191,)
    assert current.reg_to_value((614,)) == 61.4
    assert current.reg_to_value((0x10000 - 2068,)) == -206.8
    standard = import_defs("single-phase").all["battery_current"]
    assert standard.reg_to_value((614,)) == 6.14


def test_single_phase_16kw_power() -> None:
    """Grid and load use 10 W units while inverter and generator use watts."""
    sensors = import_defs("single-phase-16kw").all
    # Charging sample from a single-phase MAX 16 kW.
    assert sensors["grid_ld_power"].reg_to_value((1588,)) == 15880
    assert sensors["load_l1_power"].reg_to_value((356,)) == 3560
    assert sensors["load_power"].reg_to_value((356,)) == 3560
    assert sensors["non_essential_power"].reg_to_value((1944, 1588)) == 3560
    assert sensors["essential_1_power"].reg_to_value((0x10000 - 15876, 1588, 1)) == 3
    # Discharging reverses the LD flow.
    assert sensors["grid_ld_power"].reg_to_value((0x10000 - 320,)) == -3200
    assert sensors["non_essential_power"].reg_to_value((2, 0x10000 - 320)) == 3220
    assert sensors["non_essential_power"].reg_to_value((1, 11)) == 0
    # Signed inverter input, grid import and generator power.
    regs = (0x10000 - 1100, 99, 10)
    assert sensors["essential_power"].reg_to_value(regs) == -120
    assert sensors["essential_2_power"].reg_to_value(regs) == 120
    standard = import_defs("single-phase").all
    assert standard["non_essential_power"].reg_to_value((99, 11)) == 88
    assert standard["load_power"].reg_to_value((356,)) == 356
