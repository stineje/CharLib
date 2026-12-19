import json
import math

import pytest
from schema import SchemaError

from charlib.config.syntax import ConfigFile


def make_cell(**overrides):
    cell = {
        'netlist': 'inv.sp',
        'models': [],
        'functions': ['Y=!A'],
        'data_slews': [0.1],
    }
    cell.update(overrides)
    return cell


def expected_derate_dict(
    timing_rise=0.0,
    timing_fall=0.0,
    transition_rise=0.0,
    transition_fall=0.0,
    capacitance_rise=0.0,
    capacitance_fall=0.0,
    timing_check_rise=0.0,
    timing_check_fall=0.0,
):
    return {
        'timing': {'rise': timing_rise, 'fall': timing_fall},
        'transition': {'rise': transition_rise, 'fall': transition_fall},
        'capacitance': {'rise': capacitance_rise, 'fall': capacitance_fall},
        'timing_check': {'rise': timing_check_rise, 'fall': timing_check_fall},
    }


def test_derate_defaults_to_zero():
    config = ConfigFile.validate({'cells': {'INV': make_cell()}})

    assert config['settings']['derate'] == expected_derate_dict()
    assert config['cells']['INV']['derate'] == expected_derate_dict()


@pytest.mark.parametrize('factor', [0, 0.1, -0.05])
def test_global_scalar_derate_under_settings_and_cell(factor):
    expected = expected_derate_dict(*([float(factor)] * 8))

    cfg_settings = ConfigFile.validate({
        'settings': {'derate': factor},
        'cells': {'INV': make_cell()},
    })
    assert cfg_settings['settings']['derate'] == expected
    assert cfg_settings['cells']['INV']['derate'] == expected

    cfg_cell = ConfigFile.validate({
        'cells': {'INV': make_cell(derate=factor)},
    })
    assert cfg_cell['settings']['derate'] == expected_derate_dict()
    assert cfg_cell['cells']['INV']['derate'] == expected


def test_category_and_direction_specific_derate():
    config = ConfigFile.validate({
        'cells': {
            'DFF': make_cell(
                derate={
                    'timing': {'rise': 0.05, 'fall': 0.07},
                    'transition': {'rise': 0.03},
                    'capacitance': 0.04,
                    'timing_check': {'fall': 0.09},
                }
            )
        }
    })

    assert config['cells']['DFF']['derate'] == expected_derate_dict(
        timing_rise=0.05,
        timing_fall=0.07,
        transition_rise=0.03,
        transition_fall=0.0,
        capacitance_rise=0.04,
        capacitance_fall=0.04,
        timing_check_rise=0.0,
        timing_check_fall=0.09,
    )


def test_derate_precedence_settings_cell_defaults_and_cell():
    config = ConfigFile.validate({
        'settings': {
            'derate': 0.1,
            'cell_defaults': {
                'derate': {
                    'timing': {'rise': 0.05, 'fall': 0.07},
                    'capacitance': 0.02,
                }
            },
        },
        'cells': {
            'DEFAULT_CELL': make_cell(),
            'PARTIAL_CELL': make_cell(derate={'timing': {'rise': 0.03}}),
            'RESET_CELL': make_cell(derate=0),
        },
    })

    assert config['cells']['DEFAULT_CELL']['derate'] == expected_derate_dict(
        timing_rise=0.05,
        timing_fall=0.07,
        transition_rise=0.1,
        transition_fall=0.1,
        capacitance_rise=0.02,
        capacitance_fall=0.02,
        timing_check_rise=0.1,
        timing_check_fall=0.1,
    )
    assert config['cells']['PARTIAL_CELL']['derate'] == expected_derate_dict(
        timing_rise=0.03,
        timing_fall=0.07,
        transition_rise=0.1,
        transition_fall=0.1,
        capacitance_rise=0.02,
        capacitance_fall=0.02,
        timing_check_rise=0.1,
        timing_check_fall=0.1,
    )
    assert config['cells']['RESET_CELL']['derate'] == expected_derate_dict()


@pytest.mark.parametrize(
    'bad_derate',
    [
        '0.1',
        True,
        False,
        [0.1],
        math.nan,
        math.inf,
        -math.inf,
        {'unknown_category': 0.1},
        {'timing': '0.05'},
        {'timing': True},
        {'timing': {'up': 0.05}},
        {'transition': {'rise': False}},
        {'capacitance': [0.05]},
        {'timing_check': {'fall': math.nan}},
    ],
)
def test_invalid_derate_rejected_in_cell_settings_and_cell_defaults(bad_derate):
    with pytest.raises(SchemaError):
        ConfigFile.validate({'cells': {'INV': make_cell(derate=bad_derate)}})

    with pytest.raises(SchemaError):
        ConfigFile.validate({'settings': {'derate': bad_derate}, 'cells': {}})

    with pytest.raises(SchemaError):
        ConfigFile.validate({
            'settings': {'cell_defaults': {'derate': bad_derate}},
            'cells': {},
        })


@pytest.mark.parametrize(
    'kind',
    [ConfigFile.SchemaKind.CELL_SCHEMA, ConfigFile.SchemaKind.SETTINGS_SCHEMA],
)
def test_dump_json_schema_includes_derate(tmp_path, kind):
    out_file = tmp_path / 'schema.json'
    ConfigFile.dump_json_schema(kind, out_file)

    schema_json = json.loads(out_file.read_text(encoding='utf-8'))
    assert 'derate' in schema_json['properties']
