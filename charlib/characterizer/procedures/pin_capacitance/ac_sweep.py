import numpy as np
import PySpice
from PySpice.Unit import *

from charlib.characterizer import utils
from charlib.characterizer.cell import Port
from charlib.characterizer.derate import resolve_derating
from charlib.characterizer.procedures import register
from charlib.liberty import liberty

@register
def ac_sweep(cell, config, settings):
    """Measure input capacitance for each input pin using ac sweep and return a liberty cell group"""
    # Yield simulation tasks for measuring capacitance of each pin
    roles=['logic', 'clock', 'set', 'reset', 'enable']
    for target_pin in cell.filter_pins(direction=['input'], role=roles):
        yield (measure_pin_cap_by_ac_sweep, cell, settings, config, target_pin.name)

def measure_pin_cap_by_ac_sweep(cell, settings, config, target_pin):
    """Use an AC frequency sweep to measure the capacitance of target_pin

    Treat the cell as a grounded capacitor with fixed capacitance. Perform an ac sweep with fixed
    current amplitude, then evaluate capacitance as d/ds(i(s)/v(s))

    Returns a liberty cell group with the capacitance included on the appropriate pin.
    """
    result = cell.liberty

    vdd = settings.primary_power.voltage * settings.units.voltage
    vss = settings.primary_ground.voltage * settings.units.voltage

    # TODO: Make these values configurable
    f_start = 10 @ u_Hz
    f_stop = 10 @ u_GHz
    r_in = 10 @ u_GOhm
    i_in = 1 @ u_uA
    r_out = 10 @ u_GOhm
    c_out = 1 @ u_pF

    # Initialize circuit
    circuit_name = f'cell-{cell.name}-pin-{target_pin}-cap'
    circuit = utils.init_circuit(circuit_name, cell.netlist, config.models,
                                 settings.named_nodes, settings.units)
    circuit.I('in', circuit.gnd, 'vin', f'DC 0 AC {PySpice.Spice.unit.str_spice(i_in)}')
    circuit.R('in', circuit.gnd, 'vin', r_in)

    # Initialize device under test and wire up pins
    connections = []
    for pin in cell.pins_in_netlist_order():
        match pin.role:
            case Port.Role.POWER:
                connections.append(settings.primary_power.name)
            case Port.Role.GROUND:
                connections.append(settings.primary_ground.name)
            case Port.Role.NWELL:
                connections.append(settings.nwell.name)
            case Port.Role.PWELL:
                connections.append(settings.pwell.name)
            case _: # Any other role (logic, clock, analog, clear, enable, set, or preset)
                if pin.name == target_pin:
                    connections.append('vin')
                else:
                    # Add a resistor and capacitor to each other pin
                    # TODO: Determine whether the capacitors are actually needed.
                    # In general this method for cap measurement needs further investigation.
                    circuit.C(pin.name, f'v{pin.name}', circuit.gnd, c_out)
                    circuit.R(pin.name, f'v{pin.name}', circuit.gnd, r_out)
                    connections.append(f'v{pin.name}')
    circuit.X('dut', cell.name, *connections)

    simulator = PySpice.Simulator.factory(simulator=settings.simulation.backend)
    simulation = simulator.simulation(circuit, temperature=settings.temperature)
    simulation.ac('dec', 100, f_start, f_stop, run=False)

    if settings.debug:
        debug_path = settings.debug_dir / cell.name / __name__.split('.')[-1]
        debug_path.mkdir(parents=True, exist_ok=True)
        with open(debug_path/f'{target_pin}.spice', 'w', encoding='utf-8') as spice_file:
            spice_file.write(str(simulation))

    # Measure capacitance as the slope of the conductance with respect to frequency
    if settings.dry_run:
        # TODO: Display a message if not settings.quiet
        capacitance = -1
    else:
        analysis = simulator.run(simulation)
        conductance = np.reciprocal(np.abs(analysis.vin)/i_in)
        # |Y| = 2*pi*f*C in the capacitive region: the slope against frequency
        # in Hz is 2*pi*C, not C
        [*_, slope] = np.polynomial.polynomial.polyfit(analysis.frequency, conductance, 1)
        capacitance = slope / (2 * np.pi)

    # Add to the liberty group
    converted_cap = (capacitance @ u_F).convert(settings.units.capacitance.prefixed_unit).value
    if not settings.dry_run:
        converted_cap = resolve_derating(settings, config).derate_capacitance(converted_cap)
    result.group('pin', target_pin).add_attribute('capacitance', converted_cap)

    return result
