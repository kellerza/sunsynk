"""Test sensor definitions."""

from sunsynk.definitions import import_all_defs, import_defs
from sunsynk.rwsensors import NumberRWSensor
from sunsynk.state import InverterState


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


def test_grid_charge_current_16kw(state: InverterState) -> None:
    """Accept the 290 A readback on register 230 only for the 16 kW profile."""
    for profile, maximum in (("single_phase_16kw", 290), ("single_phase", 185)):
        control = import_defs(profile).all["grid_charge_battery_current"]
        assert isinstance(control, NumberRWSensor)
        assert control.address == (230,)
        assert control.min == 0 and control.max == maximum
        assert control.reg_to_value((maximum,)) == maximum
        assert control.value_to_reg(maximum, state) == (maximum,)
        assert control.value_to_reg(maximum + 1, state) == (maximum,)


def test_three_phase_grid_standard() -> None:
    """Grid standard 27 as reported in #711."""
    for lib in ("three_phase_lv", "three_phase_hv"):
        sen = import_defs(lib).all["grid_standard"]
        assert sen.reg_to_value((27,)) == "EN50549_1"


def test_all_defs() -> None:
    """Test all sensor definitions."""
    all_defs = import_all_defs()
    assert len(all_defs) == 5
