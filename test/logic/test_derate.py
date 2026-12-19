import math
from types import SimpleNamespace

import numpy as np
import PySpice
from PySpice.Unit import u_ns, u_pF, u_s, u_V
import pytest
from schema import SchemaError

from charlib.characterizer.cell import Cell
from charlib.characterizer.characterizer import Characterizer, CharacterizationSettings
from charlib.characterizer.derate import DeratingConfig, resolve_derating
from charlib.characterizer.procedures.combinational.delay import (
    measure_delays_for_path_with_criterion,
)
from charlib.characterizer.procedures.pin_capacitance.ac_sweep import (
    measure_pin_cap_by_ac_sweep,
)
from charlib.characterizer.procedures.pin_capacitance.charge_integration import (
    measure_pin_cap_by_charge_integration,
)
from charlib.characterizer.procedures.sequential.constraint.metastability.c2q_contour import (
    find_setup_hold_for_path,
)


def _write_inv_netlist(tmp_path):
    sp = tmp_path / 'inv.sp'
    sp.write_text(
        '.subckt INV A Y VDD VSS VNW VPW\n'
        'R1 A Y 1k\n'
        '.ends INV\n',
        encoding='utf-8',
    )
    return sp


def _write_dff_netlist(tmp_path):
    sp = tmp_path / 'dff.sp'
    sp.write_text(
        '.subckt DFF CLK D Q VDD VSS VNW VPW\n'
        'R1 D Q 1k\n'
        '.ends DFF\n',
        encoding='utf-8',
    )
    return sp


def _supply_pins():
    return {
        'VDD': 'primary_power',
        'VSS': 'primary_ground',
        'VPW': 'pwell',
        'VNW': 'nwell',
    }


def test_programmatic_characterizer_derate_inheritance_and_validation(monkeypatch):
    monkeypatch.setattr('charlib.characterizer.characterizer.Cell', lambda *args, **kwargs: object())
    char = Characterizer(
        lib_name='test',
        derate=0.1,
        cell_defaults={'derate': {'capacitance': 0.03}},
    )
    base_props = {
        'netlist': 'inv.sp',
        'models': [],
        'functions': ['Y=!A'],
        'data_slews': [0.1],
    }

    char.add_cell('INV_DEFAULT', dict(base_props))
    char.add_cell('INV_OVERRIDE', {**base_props, 'derate': {'timing': {'rise': 0.05, 'fall': 0.07}}})
    char.add_cell('INV_ZERO', {**base_props, 'derate': 0})

    d_default = char.cells[0][1].derate
    assert d_default == DeratingConfig(
        timing_rise=0.1,
        timing_fall=0.1,
        transition_rise=0.1,
        transition_fall=0.1,
        capacitance_rise=0.03,
        capacitance_fall=0.03,
        timing_check_rise=0.1,
        timing_check_fall=0.1,
    )

    d_override = char.cells[1][1].derate
    assert d_override.timing_rise == pytest.approx(0.05)
    assert d_override.timing_fall == pytest.approx(0.07)
    assert d_override.transition_rise == pytest.approx(0.1)
    assert d_override.capacitance_rise == pytest.approx(0.03)
    assert d_override.timing_check_rise == pytest.approx(0.1)

    d_zero = char.cells[2][1].derate
    assert d_zero == DeratingConfig()

    with pytest.raises(SchemaError):
        Characterizer(lib_name='bad', derate={'invalid': 0.1})

    with pytest.raises(SchemaError):
        char.add_cell('INV_BAD', {**base_props, 'derate': True})


def test_combinational_delay_and_transition_derating(tmp_path, monkeypatch):
    netlist = _write_inv_netlist(tmp_path)

    class FakeSimulator:
        def simulation(self, *args, **kwargs):
            return SimpleNamespace(
                options=lambda *a, **kw: None,
                measure=lambda *a, **kw: None,
                transient=lambda *a, **kw: None,
            )

        def run(self, simulation):
            # 100 ps propagation delay, 50 ps output transition (in SI seconds)
            return SimpleNamespace(
                measurements={
                    'cell_rise__a_to_y': 100e-12,
                    'rise_transition__a_to_y': 50e-12,
                    'cell_fall__a_to_y': 120e-12,
                    'fall_transition__a_to_y': 60e-12,
                }
            )

    monkeypatch.setattr(PySpice.Simulator, 'factory', lambda **kwargs: FakeSimulator())

    def run_for_path(path, derate=None, dry_run=False):
        settings = CharacterizationSettings(derate=derate, dry_run=dry_run)
        cell = Cell(
            'INV',
            _supply_pins(),
            netlist=str(netlist),
            functions=['Y=!A'],
            data_slews=[0.1],
            loads=[0.05],
        )
        config = SimpleNamespace(
            models=[],
            plots=[],
            derate=None,
            parameters={'loads': [0.05], 'data_slews': [0.1]},
        )
        variation = {'data_slews': 0.1, 'loads': 0.05, 'transient_sim_end_time': 1.0}
        res = measure_delays_for_path_with_criterion(cell, config, settings, variation, path)
        timing_group = next(iter(res.group('pin', 'Y').subgroups_with_name('timing')))
        return {lut.name: lut.values[0, 0] for lut in timing_group.groups.values()}

    # Default (no derating): 0.100 ns / 0.050 ns and 0.120 ns / 0.060 ns
    base_rise = run_for_path(['A', '10', 'Y', '01'])
    base_fall = run_for_path(['A', '01', 'Y', '10'])
    assert base_rise['cell_rise'] == pytest.approx(0.100)
    assert base_rise['rise_transition'] == pytest.approx(0.050)
    assert base_fall['cell_fall'] == pytest.approx(0.120)
    assert base_fall['fall_transition'] == pytest.approx(0.060)

    # Separate rise/fall timing & transition derating
    derate_cfg = {
        'timing': {'rise': 0.05, 'fall': 0.10},
        'transition': {'rise': 0.20, 'fall': -0.05},
    }
    derated_rise = run_for_path(['A', '10', 'Y', '01'], derate=derate_cfg)
    derated_fall = run_for_path(['A', '01', 'Y', '10'], derate=derate_cfg)
    assert derated_rise['cell_rise'] == pytest.approx(0.100 * 1.05)
    assert derated_rise['rise_transition'] == pytest.approx(0.050 * 1.20)
    assert derated_fall['cell_fall'] == pytest.approx(0.120 * 1.10)
    assert derated_fall['fall_transition'] == pytest.approx(0.060 * 0.95)

    # Dry-run sentinel (-1 in seconds -> -1e9 ns) is not derated
    dry_base = run_for_path(['A', '10', 'Y', '01'], derate=None, dry_run=True)
    dry_derated = run_for_path(['A', '10', 'Y', '01'], derate=0.25, dry_run=True)
    assert dry_derated == dry_base


def test_ac_sweep_capacitance_derating(tmp_path, monkeypatch):
    netlist = _write_inv_netlist(tmp_path)
    freqs = np.array([1e3, 1e6, 1e9])
    target_c_farads = 2.0e-15  # 2 fF = 0.002 pF
    i_in_amp = 1e-6
    vin = u_V(i_in_amp / (2.0 * np.pi * freqs * target_c_farads))

    class FakeSimulator:
        def simulation(self, *args, **kwargs):
            return SimpleNamespace(ac=lambda *a, **kw: None)

        def run(self, simulation):
            return SimpleNamespace(frequency=freqs, vin=vin)

    monkeypatch.setattr(PySpice.Simulator, 'factory', lambda **kwargs: FakeSimulator())

    def measure_cap(derate=None):
        settings = CharacterizationSettings(derate=derate)
        cell = Cell('INV', _supply_pins(), netlist=str(netlist), functions=['Y=!A'], data_slews=[0.1])
        config = SimpleNamespace(models=[], derate=None, parameters={})
        res = measure_pin_cap_by_ac_sweep(cell, settings, config, 'A')
        return res.group('pin', 'A').attributes['capacitance'].value

    assert measure_cap() == pytest.approx(0.002)
    assert measure_cap(derate=0.1) == pytest.approx(0.002 * 1.1)
    assert measure_cap(derate={'capacitance': 0.25}) == pytest.approx(0.002 * 1.25)


def test_charge_integration_capacitance_derating(tmp_path, monkeypatch):
    netlist = _write_inv_netlist(tmp_path)

    class FakeSimulator:
        def simulation(self, *args, **kwargs):
            return SimpleNamespace(
                options=lambda *a, **kw: None,
                measure=lambda *a, **kw: None,
                transient=lambda *a, **kw: None,
            )

        def run(self, simulation):
            # VDD = 3.3 V -> rise_cap = 3.3e-15 / 3.3 = 1 fF (0.001 pF),
            #                fall_cap = 6.6e-15 / 3.3 = 2 fF (0.002 pF)
            return SimpleNamespace(measurements={'q_rise': -3.3e-15, 'q_fall': 6.6e-15})

    monkeypatch.setattr(PySpice.Simulator, 'factory', lambda **kwargs: FakeSimulator())

    def measure_ci(derate=None, criterion='average'):
        settings = CharacterizationSettings(derate=derate)
        cell = Cell('INV', _supply_pins(), netlist=str(netlist), functions=['Y=!A'], data_slews=[0.1])
        config = SimpleNamespace(models=[], derate=None, parameters={'data_slews': [0.1]})
        res = measure_pin_cap_by_charge_integration(cell, settings, config, 'A', criterion=criterion)
        attrs = res.group('pin', 'A').attributes
        return (
            attrs['rise_capacitance'].value,
            attrs['fall_capacitance'].value,
            attrs['capacitance'].value,
        )

    assert measure_ci() == pytest.approx((0.001, 0.002, 0.0015))
    assert measure_ci(derate={'capacitance': 0.10}) == pytest.approx(
        (0.001 * 1.10, 0.002 * 1.10, 0.0015 * 1.10)
    )
    assert measure_ci(derate={'capacitance': {'rise': 0.20, 'fall': 0.05}}, criterion='max') == pytest.approx(
        (0.001 * 1.20, 0.002 * 1.05, 0.002 * 1.05)
    )


def test_sequential_setup_hold_timing_check_derating(tmp_path, monkeypatch):
    netlist = _write_dff_netlist(tmp_path)
    c2q_mod = 'charlib.characterizer.procedures.sequential.constraint.metastability.c2q_contour'

    monkeypatch.setattr(f'{c2q_mod}.get_t_stabilizing', lambda *a, **kw: 1.0 @ u_ns)
    monkeypatch.setattr(f'{c2q_mod}.get_c2q', lambda *a, **kw: 100e-12)
    monkeypatch.setattr(
        'charlib.characterizer.utils.find_min_valid',
        lambda *a, **kw: (0.2 @ u_ns, [], []),
    )
    monkeypatch.setattr(
        f'{c2q_mod}.sweep_2d_space_for_contour',
        lambda *a, **kw: (
            np.array([[True]]),
            np.array([[100e-12]]),
            np.array([[True]]),
            np.array([[True]]),
            np.array([[100e-12]]),
            np.array([[True]]),
            np.array([0.08]),
            np.array([0.04]),
        ),
    )
    monkeypatch.setattr(
        'charlib.characterizer.utils.find_knee_point',
        lambda *a, **kw: ((0.08, 0.04), False),
    )

    def run_check(data_transition, derate=None):
        settings = CharacterizationSettings(derate=derate)
        cell = Cell(
            'DFF',
            _supply_pins(),
            netlist=str(netlist),
            clock='posedge CLK',
            state=['IQ=D'],
            functions=['Q=IQ'],
            data_slews=[0.1],
            clock_slews=[0.1],
        )
        config = SimpleNamespace(
            models=[],
            derate=None,
            parameters={'clock_slews': [0.1], 'data_slews': [0.1]},
        )
        variation = {
            'data_slews': 0.1,
            'clock_slews': 0.1,
            'metastability_constraint_search_tolerance': 0.01,
            'metastability_constraint_search_timestep': 0.005,
            'metastability_constraint_load': 0.1,
            'metastability_constraint_sweep_samples': 2,
            'delay_growth_threshold': 0.2,
        }
        path = ['D', data_transition, 'Q', data_transition]
        res = find_setup_hold_for_path(cell, config, settings, variation, path, [{'CLK': '1'}])
        out = {}
        for tg in res.group('pin', 'D').subgroups_with_name('timing'):
            t_type = tg.attributes['timing_type'].value
            lut = next(iter(tg.groups.values()))
            out[t_type] = lut.values[0, 0]
        return out

    assert run_check('01') == pytest.approx({'setup_rising': 0.08, 'hold_rising': 0.04})
    assert run_check('01', derate=0.10) == pytest.approx(
        {'setup_rising': 0.08 * 1.10, 'hold_rising': 0.04 * 1.10}
    )
    assert run_check('01', derate={'timing_check': {'rise': 0.05, 'fall': 0.15}}) == pytest.approx(
        {'setup_rising': 0.08 * 1.05, 'hold_rising': 0.04 * 1.05}
    )
    assert run_check('10', derate={'timing_check': {'rise': 0.05, 'fall': 0.15}}) == pytest.approx(
        {'setup_rising': 0.08 * 1.15, 'hold_rising': 0.04 * 1.15}
    )


def test_resolve_derating_preserves_nan():
    d = resolve_derating(SimpleNamespace(derate=0.1), None)
    assert math.isnan(d.derate_timing(math.nan, 'rise'))
