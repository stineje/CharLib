"""Derating configuration and measurement scaling utilities."""

from dataclasses import dataclass, replace
import math


DERATE_CATEGORIES = ('timing', 'transition', 'capacitance', 'timing_check')
DERATE_DIRECTIONS = ('rise', 'fall')
DERATE_TOP_KEYS = ('global', *DERATE_CATEGORIES)


def is_valid_derate_factor(value) -> bool:
    """Return True if ``value`` is a finite int or float (excluding bool)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _validate_factor(value) -> float:
    if not is_valid_derate_factor(value):
        raise ValueError(f'Invalid derate factor {value!r}: expected a finite float or int')
    return float(value)


@dataclass(frozen=True)
class DeratingConfig:
    """Resolved per-category, per-direction fractional derating factors.

    A factor ``d`` scales a measured value ``v`` to ``v * (1 + d)``.
    All factors default to ``0.0`` (no derating).
    """

    timing_rise: float = 0.0
    timing_fall: float = 0.0
    transition_rise: float = 0.0
    transition_fall: float = 0.0
    capacitance_rise: float = 0.0
    capacitance_fall: float = 0.0
    timing_check_rise: float = 0.0
    timing_check_fall: float = 0.0

    def with_override(self, spec) -> 'DeratingConfig':
        """Return a new ``DeratingConfig`` with ``spec`` layered onto ``self``."""
        if spec is None:
            return self
        if isinstance(spec, DeratingConfig):
            return spec
        if is_valid_derate_factor(spec):
            factor = float(spec)
            return DeratingConfig(
                timing_rise=factor,
                timing_fall=factor,
                transition_rise=factor,
                transition_fall=factor,
                capacitance_rise=factor,
                capacitance_fall=factor,
                timing_check_rise=factor,
                timing_check_fall=factor,
            )
        if not isinstance(spec, dict):
            raise ValueError(
                f'Invalid derate specification {spec!r}: expected a finite number or mapping'
            )

        unknown = set(spec.keys()) - set(DERATE_TOP_KEYS)
        if unknown:
            raise ValueError(f'Unknown derate key(s): {sorted(unknown)}')

        current = self
        if 'global' in spec:
            g = _validate_factor(spec['global'])
            current = DeratingConfig(
                timing_rise=g,
                timing_fall=g,
                transition_rise=g,
                transition_fall=g,
                capacitance_rise=g,
                capacitance_fall=g,
                timing_check_rise=g,
                timing_check_fall=g,
            )

        updates = {}
        for category in DERATE_CATEGORIES:
            if category not in spec:
                continue
            cat_spec = spec[category]
            if isinstance(cat_spec, dict):
                bad_dirs = set(cat_spec.keys()) - set(DERATE_DIRECTIONS)
                if bad_dirs:
                    raise ValueError(
                        f'Unknown direction key(s) under derate.{category}: {sorted(bad_dirs)}'
                    )
                if 'rise' in cat_spec:
                    updates[f'{category}_rise'] = _validate_factor(cat_spec['rise'])
                if 'fall' in cat_spec:
                    updates[f'{category}_fall'] = _validate_factor(cat_spec['fall'])
            else:
                factor = _validate_factor(cat_spec)
                updates[f'{category}_rise'] = factor
                updates[f'{category}_fall'] = factor

        return replace(current, **updates)

    @classmethod
    def from_configs(cls, *specs) -> 'DeratingConfig':
        """Resolve a sequence of derating specs ordered from lowest to highest precedence."""
        resolved = cls()
        for spec in specs:
            resolved = resolved.with_override(spec)
        return resolved

    def to_dict(self) -> dict:
        """Return a normalized dictionary representation that is idempotent under re-merging."""
        return {
            'timing': {'rise': self.timing_rise, 'fall': self.timing_fall},
            'transition': {'rise': self.transition_rise, 'fall': self.transition_fall},
            'capacitance': {'rise': self.capacitance_rise, 'fall': self.capacitance_fall},
            'timing_check': {'rise': self.timing_check_rise, 'fall': self.timing_check_fall},
        }

    @staticmethod
    def _apply(value: float, factor: float) -> float:
        if math.isnan(value):
            return value
        return value * (1.0 + factor)

    def derate_timing(self, value: float, direction: str) -> float:
        """Scale a propagation delay measurement for ``'rise'`` or ``'fall'``."""
        if direction == 'rise':
            return self._apply(value, self.timing_rise)
        if direction == 'fall':
            return self._apply(value, self.timing_fall)
        raise ValueError(f'Unknown timing direction {direction!r}')

    def derate_transition(self, value: float, direction: str) -> float:
        """Scale an output transition measurement for ``'rise'`` or ``'fall'``."""
        if direction == 'rise':
            return self._apply(value, self.transition_rise)
        if direction == 'fall':
            return self._apply(value, self.transition_fall)
        raise ValueError(f'Unknown transition direction {direction!r}')

    def derate_lut_value(self, lut_name: str, value: float) -> float:
        """Scale a delay/transition lookup table entry based on its Liberty table type."""
        match lut_name:
            case 'cell_rise':
                return self.derate_timing(value, 'rise')
            case 'cell_fall':
                return self.derate_timing(value, 'fall')
            case 'rise_transition':
                return self.derate_transition(value, 'rise')
            case 'fall_transition':
                return self.derate_transition(value, 'fall')
            case _:
                return value

    def derate_capacitance(self, value: float, direction: str | None = None) -> float:
        """Scale an input capacitance measurement."""
        if direction == 'rise':
            factor = self.capacitance_rise
        elif direction == 'fall':
            factor = self.capacitance_fall
        elif direction is None:
            factor = 0.5 * (self.capacitance_rise + self.capacitance_fall)
        else:
            raise ValueError(f'Unknown capacitance direction {direction!r}')
        return self._apply(value, factor)

    def derate_timing_check(self, value: float, direction: str | None = None) -> float:
        """Scale a sequential setup/hold timing-check measurement."""
        if direction in ('rise', 'rise_constraint', '01'):
            factor = self.timing_check_rise
        elif direction in ('fall', 'fall_constraint', '10'):
            factor = self.timing_check_fall
        elif direction is None:
            factor = 0.5 * (self.timing_check_rise + self.timing_check_fall)
        else:
            raise ValueError(f'Unknown timing_check direction {direction!r}')
        return self._apply(value, factor)


def resolve_derating(settings=None, config=None) -> DeratingConfig:
    """Resolve effective derating for a cell from library ``settings`` and cell ``config``."""
    settings_derate = getattr(settings, 'derate', None)
    cell_defaults = getattr(settings, 'cell_defaults', None)
    defaults_derate = cell_defaults.get('derate') if isinstance(cell_defaults, dict) else None

    cell_derate = getattr(config, 'derate', None)
    if cell_derate is None and hasattr(config, 'parameters') and isinstance(config.parameters, dict):
        cell_derate = config.parameters.get('derate')

    return DeratingConfig.from_configs(settings_derate, defaults_derate, cell_derate)
