# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Numerical kernels and immutable inputs and diagnostics for experiment design.

All planners use the fitter's scaled weighted Householder system and a common
planning reference basis. See rtd_sensor.experiment_design for the public API.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from types import ModuleType
from typing import Literal

from . import catalog as _catalog
from . import models as _public_models
from . import ni120, ni1000, ni1000_tk5000, pt100, pt500, pt1000
from ._curves import (
    CallendarVanDusenCurve as _CallendarVanDusenCurve,
)
from ._curves import (
    PiecewisePolynomialRTDCurve as _PiecewisePolynomialRTDCurve,
)
from ._curves import (
    PolynomialRTDCurve as _PolynomialRTDCurve,
)
from ._curves import PolynomialRTDSegment as _PolynomialRTDSegment
from ._curves import (
    _polynomial_derivative,
    _polynomial_roots_in_interval,
    _polynomial_value,
    _trim_polynomial,
)
from ._models import RTDModel as _InternalRTDModel
from ._protocols import RTDUncertaintyModel
from .exceptions import RTDExperimentDesignError, RTDFitError
from .fitting import (
    _CONDITIONING_METHOD,
    _MAX_SCALED_SYSTEM_CONDITION_NUMBER,
    _SOLVER,
    _householder_qr_upper,
    _IllConditionedSystem,
    _normalized_inverse_variance_weights,
    _scale_covariance_matrix,
    _shift_scaled_polynomial_transform,
    _transform_covariance_matrix,
    _upper_triangular_information_inverse,
    _validate_degree,
)
from .uncertainty import _covariance_quadratic_form


@dataclass(frozen=True, slots=True)
class ProspectivePolynomialCovariance:
    """Prospective polynomial covariance in one fixed planning basis."""

    covariance_matrix: tuple[tuple[float, ...], ...]
    parameter_names: tuple[str, ...]
    reference_temperature_c: float
    scaled_temperature_center_c: float
    scaled_temperature_half_range_c: float
    scaled_system_condition_number: float
    scaled_system_condition_limit: float
    conditioning_method: str
    solver: str
    scaled_qr_upper: tuple[tuple[float, ...], ...] = ()
    minimum_standard_uncertainty_ohms: float | None = None
    coefficient_scale_bounds: tuple[float, ...] = ()


def _as_planning_float(value: float, *, name: str) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a real number, not bool")
    try:
        converted = float(value)
    except OverflowError as error:
        raise ValueError(f"{name} must be finite") from error
    except (TypeError, ValueError) as error:
        raise TypeError(f"{name} must be a real number") from error
    if not math.isfinite(converted):
        raise ValueError(f"{name} must be finite")
    return converted


@dataclass(frozen=True, order=True, slots=True)
class CalibrationRun:
    """One completed or prospective run with its own absolute resistance u(R)."""

    temperature_c: float
    standard_uncertainty_ohms: float

    def __post_init__(self) -> None:
        temperature = _as_planning_float(self.temperature_c, name="Temperature")
        uncertainty = _as_planning_float(
            self.standard_uncertainty_ohms, name="Resistance standard uncertainty"
        )
        if uncertainty <= 0.0:
            raise ValueError(
                "Resistance standard uncertainty must be greater than zero"
            )
        object.__setattr__(self, "temperature_c", temperature)
        object.__setattr__(self, "standard_uncertainty_ohms", uncertainty)


def _canonical_runs(
    temperatures_c: tuple[float, ...],
    standard_uncertainties_ohms: tuple[float, ...],
    degree: int,
) -> tuple[tuple[CalibrationRun, ...], int]:
    if len(temperatures_c) != len(standard_uncertainties_ohms):
        raise ValueError(
            "Temperatures and resistance standard uncertainties must have the same "
            "length"
        )
    runs = tuple(
        sorted(
            CalibrationRun(t, u)
            for t, u in zip(temperatures_c, standard_uncertainties_ohms, strict=True)
        )
    )
    if not runs:
        raise RTDExperimentDesignError(
            "At least one prospective calibration observation is required"
        )
    distinct_temperatures = {run.temperature_c for run in runs}
    if len(distinct_temperatures) < degree + 1:
        raise RTDExperimentDesignError(
            f"Polynomial degree {degree} requires at least {degree + 1} distinct "
            "prospective calibration temperatures"
        )
    return runs, len(distinct_temperatures)


class _InadmissibleDesign(RTDExperimentDesignError):
    """A QR feasibility rejection, distinct from failure to compute a score."""

    def __init__(self, error: RTDFitError) -> None:
        self.condition_number = (
            error.condition_number if isinstance(error, _IllConditionedSystem) else None
        )
        super().__init__(
            "Prospective polynomial design is not identifiable or numerically "
            f"admissible: {error}"
        )


def _prospective_polynomial_covariance(
    temperatures_c: tuple[float, ...],
    standard_uncertainties_ohms: tuple[float, ...],
    *,
    degree: int,
    planning_reference_temperature_c: float,
) -> ProspectivePolynomialCovariance:
    """Construct prospective fitted-polynomial covariance before responses exist.

    The weighted design rows are formed in a candidate-span-scaled coordinate and
    reduced with the same Householder QR and conditioning guardrail used by
    ``fit_polynomial()``. With normalized inverse-variance weights
    ``w_i = (u_min / u_i)^2`` and Householder factor ``R``, the prospective
    covariance in that scaled basis is

    ``C_scaled = u_min^2 * (R.T @ R)^-1``.

    If ``A`` is the affine power-series coefficient transform from the scaled
    candidate coordinate into the fixed planning coordinate, the covariance used
    by the experiment-design criterion is the congruence transform

    ``C_theta = A @ C_scaled @ A.T``.

    This is the covariance that must share a basis with the planned moment matrix
    in ``J_T = trace(C_theta M_T)``. No resistance observations, fitted
    coefficients, or residuals are fabricated.
    """

    degree = _validate_degree(degree)
    reference_temperature_c = _as_planning_float(
        planning_reference_temperature_c,
        name="Planning reference temperature",
    )

    runs, _ = _canonical_runs(temperatures_c, standard_uncertainties_ohms, degree)
    return _covariance_for_runs(runs, degree, reference_temperature_c)


# Switch before an expanded calculation risks losing half its significant digits.
_TRACE_SCREEN_RELATIVE = math.sqrt(sys.float_info.epsilon)


def _scaled_qr_projection(
    upper: tuple[tuple[float, ...], ...],
    uncertainty: float,
    rhs: Sequence[float],
    first: int,
) -> list[float]:
    """Solve R.T y = rhs, skipping known leading zeros, then return u_min y."""
    y = [0.0] * len(upper)
    for j in range(first, len(upper)):
        projection = math.fsum(upper[k][j] * y[k] for k in range(first, j))
        y[j] = (rhs[j] - projection) / upper[j][j]
    return [uncertainty * value for value in y]


def _covariance_for_runs(
    runs: tuple[CalibrationRun, ...], degree: int, reference_temperature_c: float
) -> ProspectivePolynomialCovariance:
    """Use validated, canonically ordered rows, including every replicate."""

    observed_minimum_c = runs[0].temperature_c
    observed_maximum_c = runs[-1].temperature_c
    scaled_half_range_c = (observed_maximum_c - observed_minimum_c) / 2.0
    if scaled_half_range_c <= 0.0 or not math.isfinite(scaled_half_range_c):
        raise RTDExperimentDesignError(
            "Prospective calibration temperatures must span a finite interval"
        )
    scaled_center_c = (observed_minimum_c + observed_maximum_c) / 2.0

    uncertainties = tuple(run.standard_uncertainty_ohms for run in runs)
    try:
        minimum_uncertainty, effective_weights = _normalized_inverse_variance_weights(
            uncertainties
        )
    except ValueError as error:
        raise RTDExperimentDesignError(str(error)) from error
    covariance_scale = minimum_uncertainty * minimum_uncertainty
    if not math.isfinite(covariance_scale) or covariance_scale <= 0.0:
        raise RTDExperimentDesignError(
            "Resistance standard uncertainties have an unrepresentable covariance scale"
        )

    matrix: list[list[float]] = []
    for run, weight in zip(runs, effective_weights, strict=True):
        scaled_temperature = (run.temperature_c - scaled_center_c) / scaled_half_range_c
        row = [1.0]
        for _ in range(degree):
            row.append(row[-1] * scaled_temperature)
        row_scale = math.sqrt(weight)
        matrix.append([value * row_scale for value in row])

    try:
        upper, condition_number, transformed_rhs = _householder_qr_upper(matrix)
        assert transformed_rhs is None
        scaled_information_inverse = _upper_triangular_information_inverse(upper)
        scaled_covariance = _scale_covariance_matrix(
            scaled_information_inverse,
            covariance_scale,
        )
        transform = _shift_scaled_polynomial_transform(
            degree + 1,
            scaled_center_c=scaled_center_c,
            scaled_half_range_c=scaled_half_range_c,
            reference_temperature_c=reference_temperature_c,
        )
        transformed_covariance = _transform_covariance_matrix(
            scaled_covariance,
            transform,
        )
        scale_bounds = _coefficient_scale_bounds(scaled_covariance, transform)
        # The trace can look well resolved after cancellation has already
        # damaged the individual coefficient variances. In that case form
        # C_theta as the Gram matrix of the rows of u_min A R^-1.
        roundoff_scale = 8 * (degree + 1) ** 2 * sys.float_info.epsilon
        if any(
            transformed_covariance[i][i] <= 0.0
            or roundoff_scale * bound * bound
            > _TRACE_SCREEN_RELATIVE * transformed_covariance[i][i]
            for i, bound in enumerate(scale_bounds)
        ):
            rows = [
                _scaled_qr_projection(upper, minimum_uncertainty, row, i)
                for i, row in enumerate(transform)
            ]
            transformed_covariance = tuple(
                tuple(
                    math.fsum(a * b for a, b in zip(left, right, strict=True))
                    for right in rows
                )
                for left in rows
            )
    except RTDFitError as error:
        raise _InadmissibleDesign(error) from error
    except (OverflowError, ValueError) as error:
        raise RTDExperimentDesignError(
            "Prospective polynomial covariance is not finitely representable"
        ) from error

    covariance_matrix = tuple(
        tuple(
            0.5 * transformed_covariance[row][column]
            + 0.5 * transformed_covariance[column][row]
            for column in range(len(transformed_covariance))
        )
        for row in range(len(transformed_covariance))
    )
    # A full-rank design with positive absolute uncertainties has strictly
    # positive parameter variances. A zero diagonal can hide underflow before
    # the trace audit and make an unusable design look perfectly precise.
    if (
        not all(math.isfinite(value) for value in scale_bounds)
        or not all(math.isfinite(value) for row in covariance_matrix for value in row)
        or not all(
            covariance_matrix[index][index] > 0.0
            for index in range(len(covariance_matrix))
        )
    ):
        raise RTDExperimentDesignError(
            "Prospective polynomial covariance is not finitely representable"
        )

    return ProspectivePolynomialCovariance(
        covariance_matrix=covariance_matrix,
        parameter_names=tuple(f"a{power}" for power in range(degree + 1)),
        reference_temperature_c=reference_temperature_c,
        scaled_temperature_center_c=scaled_center_c,
        scaled_temperature_half_range_c=scaled_half_range_c,
        scaled_system_condition_number=condition_number,
        scaled_system_condition_limit=_MAX_SCALED_SYSTEM_CONDITION_NUMBER,
        conditioning_method=_CONDITIONING_METHOD,
        solver=_SOLVER,
        scaled_qr_upper=upper,
        minimum_standard_uncertainty_ohms=minimum_uncertainty,
        coefficient_scale_bounds=scale_bounds,
    )


def _coefficient_scale_bounds(
    scaled_covariance: tuple[tuple[float, ...], ...],
    transform: tuple[tuple[float, ...], ...],
) -> tuple[float, ...]:
    """Bound coefficient scales before signed re-centering terms cancel."""
    deviations = tuple(math.sqrt(row[i]) for i, row in enumerate(scaled_covariance))
    return tuple(
        math.fsum(abs(value) * deviations[j] for j, value in enumerate(row))
        for row in transform
    )


# Standard 15-point Gauss / 31-point Kronrod pair used by QUADPACK DQK31.
# The odd-index Kronrod abscissae are the seven nonzero Gauss abscissae;
# the center is shared by both rules. See Piessens et al. (1983), QUADPACK.
_GK31_ABSCISSAE = (
    0.998002298693397060285172840152271,
    0.987992518020485428489565718586613,
    0.967739075679139134257347978784337,
    0.937273392400705904307758947710209,
    0.897264532344081900882509656454496,
    0.848206583410427216200648320774217,
    0.790418501442465932967649294817947,
    0.724417731360170047416186054613938,
    0.650996741297416970533735895313275,
    0.570972172608538847537226737253911,
    0.485081863640239680693655740232351,
    0.394151347077563369897207370981045,
    0.299180007153168812166780024266389,
    0.201194093997434522300628303394596,
    0.101142066918717499027074231447392,
    0.0,
)
_GK31_GAUSS_WEIGHTS = (
    0.030753241996117268354628393577204,
    0.070366047488108124709267416450667,
    0.107159220467171935011869546685869,
    0.139570677926154314447804794511028,
    0.166269205816993933553200860481209,
    0.186161000015562211026800561866423,
    0.198431485327111576456118326443839,
    0.202578241925561272880620199967519,
)
_GK31_KRONROD_WEIGHTS = (
    0.005377479872923348987792051430128,
    0.015007947329316122538374763075807,
    0.025460847326715320186874001019653,
    0.035346360791375846222037948478360,
    0.044589751324764876608227299373280,
    0.053481524690928087265343147239430,
    0.062009567800670640285139230960803,
    0.069854121318728258709520077099147,
    0.076849680757720378894432777482659,
    0.083080502823133021038289247286104,
    0.088564443056211770647275443693774,
    0.093126598170825321225486872747346,
    0.096642726983623678505179907627589,
    0.099173598721791959332393173484603,
    0.100769845523875595044946662617570,
    0.101330007014791549017374792767493,
)
_MOMENT_INTEGRATION_METHOD = "adaptive_gauss_kronrod_15_31"
# Numerical integration accuracy only. It is never a scientific-equivalence,
# design-ranking, or tie threshold.
_MOMENT_RELATIVE_ERROR_TARGET = 1.0e-12
# Implementation resource guard, not a scientific threshold. This is deliberately
# private and may be benchmark-adjusted without changing the meaning of a result.
_MAX_MOMENT_INTERVAL_EVALUATIONS = 4096


@dataclass(frozen=True, slots=True)
class OperatingPriorityInterval:
    """One explicit constant relative-importance density over temperature."""

    minimum_temperature_c: float
    maximum_temperature_c: float
    relative_weight_density: float

    def __post_init__(self) -> None:
        lower = _as_planning_float(
            self.minimum_temperature_c, name="Operating-priority minimum temperature"
        )
        upper = _as_planning_float(
            self.maximum_temperature_c, name="Operating-priority maximum temperature"
        )
        density = _as_planning_float(
            self.relative_weight_density,
            name="Operating-priority relative weight density",
        )
        if upper <= lower:
            raise ValueError("Operating-priority intervals must have positive width")
        if density < 0.0:
            raise ValueError(
                "Operating-priority relative weight density must be nonnegative"
            )
        object.__setattr__(self, "minimum_temperature_c", lower)
        object.__setattr__(self, "maximum_temperature_c", upper)
        object.__setattr__(self, "relative_weight_density", density)


@dataclass(frozen=True, slots=True)
class SensitivityWeightedMomentMatrix:
    """Frozen numerical evidence for the sensitivity-weighted I-optimal moment."""

    moment_matrix: tuple[tuple[float, ...], ...]
    normalized_estimated_error_matrix: tuple[tuple[float, ...], ...]
    parameter_names: tuple[str, ...]
    reference_temperature_c: float
    priority_intervals: tuple[OperatingPriorityInterval, ...]
    sensitivity_breakpoints_c: tuple[float, ...]
    analytical_pieces: tuple[ResistanceSensitivityPiece, ...] | None
    priority_normalization_c: float
    structural_partition_c: tuple[float, ...]
    accepted_subinterval_count: int
    sensitivity_evaluation_count: int
    adaptive_subdivision_occurred: bool
    integration_method: str
    relative_error_target: float
    factor_reference_temperature_c: float | None = None
    kronrod_factor: tuple[tuple[float, ...], ...] = ()
    gauss_factor: tuple[tuple[float, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class _QuadratureEstimate:
    values: tuple[float, ...]
    absolute_integrals: tuple[float, ...]
    errors: tuple[float, ...]
    evaluation_count: int
    # T, integrand's constant component, Kronrod weight, embedded Gauss weight.
    samples: tuple[tuple[float, float, float, float], ...]


def _validated_priority_partition(
    priority_intervals: Sequence[OperatingPriorityInterval],
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> tuple[OperatingPriorityInterval, ...]:
    validated = tuple(priority_intervals)
    if not validated:
        raise RTDExperimentDesignError(
            "At least one operating-priority interval is required"
        )

    if not all(isinstance(item, OperatingPriorityInterval) for item in validated):
        raise TypeError("Operating priorities must be OperatingPriorityInterval values")

    if validated[0].minimum_temperature_c != fitted_minimum_temperature_c:
        raise RTDExperimentDesignError(
            "Operating priorities must begin at the fitted-range minimum"
        )
    if validated[-1].maximum_temperature_c != fitted_maximum_temperature_c:
        raise RTDExperimentDesignError(
            "Operating priorities must end at the fitted-range maximum"
        )
    for previous, current in zip(validated, validated[1:], strict=False):
        if previous.maximum_temperature_c != current.minimum_temperature_c:
            raise RTDExperimentDesignError(
                "Operating priorities must form a complete non-overlapping partition"
            )
    if not any(interval.relative_weight_density > 0.0 for interval in validated):
        raise RTDExperimentDesignError(
            "At least one operating-priority interval must have positive weight"
        )
    return validated


def _fitted_range(
    fitted_minimum_temperature_c: float, fitted_maximum_temperature_c: float
) -> tuple[float, float, float]:
    """Use one fixed planning midpoint for integration, scoring and diagnostics."""

    fitted_minimum = _as_planning_float(
        fitted_minimum_temperature_c,
        name="Fitted-range minimum temperature",
    )
    fitted_maximum = _as_planning_float(
        fitted_maximum_temperature_c,
        name="Fitted-range maximum temperature",
    )
    if fitted_maximum <= fitted_minimum:
        raise ValueError("Fitted range must have positive width")
    midpoint = fitted_minimum + 0.5 * (fitted_maximum - fitted_minimum)
    if not math.isfinite(midpoint):
        raise RTDExperimentDesignError("Fitted range must have finite width")
    return fitted_minimum, fitted_maximum, midpoint


def _nominal_domain(
    nominal_minimum_temperature_c: float, nominal_maximum_temperature_c: float
) -> tuple[float, float]:
    nominal_minimum = _as_planning_float(
        nominal_minimum_temperature_c,
        name="Nominal-sensitivity domain minimum temperature",
    )
    nominal_maximum = _as_planning_float(
        nominal_maximum_temperature_c,
        name="Nominal-sensitivity domain maximum temperature",
    )
    if nominal_maximum <= nominal_minimum:
        raise ValueError("Nominal-sensitivity domain must have positive width")
    return nominal_minimum, nominal_maximum


def _validated_sensitivity_breakpoints(
    breakpoints_c: Sequence[float],
    *,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
) -> tuple[float, ...]:
    converted = tuple(
        _as_planning_float(value, name="Nominal-sensitivity breakpoint")
        for value in breakpoints_c
    )
    if converted != tuple(sorted(set(converted))):
        raise ValueError(
            "Nominal-sensitivity breakpoints must be unique and strictly increasing"
        )
    if any(
        value <= nominal_minimum_temperature_c or value >= nominal_maximum_temperature_c
        for value in converted
    ):
        raise ValueError(
            "Nominal-sensitivity breakpoints must lie inside the declared "
            "nominal domain"
        )
    return converted


def _moment_integrand_upper_triangle(
    model: RTDUncertaintyModel,
    temperature_c: float,
    *,
    degree: int,
    reference_temperature_c: float,
    relative_weight_density: float,
) -> tuple[float, ...]:
    sensitivity = model.temperature_sensitivity_celsius_per_ohm(temperature_c)
    if isinstance(sensitivity, bool):
        raise RTDExperimentDesignError(
            "Nominal temperature sensitivity must be a finite positive real number"
        )
    try:
        sensitivity = float(sensitivity)
    except (TypeError, ValueError, OverflowError) as error:
        raise RTDExperimentDesignError(
            "Nominal temperature sensitivity must be a finite positive real number"
        ) from error
    if not math.isfinite(sensitivity) or sensitivity <= 0.0:
        raise RTDExperimentDesignError(
            "Nominal temperature sensitivity must remain finite and strictly positive"
        )

    x = temperature_c - reference_temperature_c
    basis = [1.0]
    for _ in range(degree):
        basis.append(basis[-1] * x)
    if not all(math.isfinite(value) for value in basis):
        raise RTDExperimentDesignError(
            "Polynomial planning basis is not finitely representable over the "
            "fitted range"
        )

    scale = relative_weight_density * sensitivity * sensitivity
    if not math.isfinite(scale):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment integrand is not finitely representable"
        )
    if scale == 0.0 and relative_weight_density > 0.0:
        # Strictly positive weight and sensitivity cannot give a zero weight;
        # a zero here is binary64 underflow, which would silently discard
        # real prediction uncertainty from the score.
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment integrand underflowed to zero for a "
            "positive priority weight and sensitivity"
        )
    values = tuple(
        scale * basis[row] * basis[column]
        for row in range(degree + 1)
        for column in range(row, degree + 1)
    )
    if not all(math.isfinite(value) for value in values):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment integrand is not finitely representable"
        )
    return values


def _gauss_kronrod_15_31_vector(
    evaluate: Callable[[float], tuple[float, ...]],
    lower: float,
    upper: float,
) -> _QuadratureEstimate:
    """Integrate a finite vector on one interval with QUADPACK-style DQK31.

    ``evaluate`` is intentionally kept internal and is called at exactly the
    31 Kronrod nodes. The embedded 15-point Gauss rule supplies the raw error
    difference, which is adjusted using QUADPACK's ``resasc`` formulation and
    roundoff floor. All vector components share exactly the same nodes.
    """

    # This helper is private and always receives the closure constructed by
    # _sensitivity_weighted_moment_matrix. Avoid exporting a callable-based API.
    center = 0.5 * (lower + upper)
    half_length = 0.5 * (upper - lower)
    absolute_half_length = abs(half_length)

    center_values = evaluate(center)
    samples = [
        (center, center_values[0], _GK31_KRONROD_WEIGHTS[15], _GK31_GAUSS_WEIGHTS[7])
    ]
    component_count = len(center_values)
    # The explicit comprehensions below are clearer than broadcasting and keep the
    # package dependency-free.
    gauss = [
        _GK31_GAUSS_WEIGHTS[7] * center_values[index]
        for index in range(component_count)
    ]
    kronrod = [
        _GK31_KRONROD_WEIGHTS[15] * center_values[index]
        for index in range(component_count)
    ]
    absolute = [
        _GK31_KRONROD_WEIGHTS[15] * abs(center_values[index])
        for index in range(component_count)
    ]
    sampled_pairs: list[tuple[int, tuple[float, ...], tuple[float, ...]]] = []
    evaluation_count = 1

    for index in range(15):
        abscissa = half_length * _GK31_ABSCISSAE[index]
        left_values = evaluate(center - abscissa)
        right_values = evaluate(center + abscissa)
        wk = _GK31_KRONROD_WEIGHTS[index]
        wg = _GK31_GAUSS_WEIGHTS[index // 2] if index % 2 else 0.0
        samples.append((center - abscissa, left_values[0], wk, wg))
        samples.append((center + abscissa, right_values[0], wk, wg))
        evaluation_count += 2
        sampled_pairs.append((index, left_values, right_values))
        for component in range(component_count):
            pair_sum = left_values[component] + right_values[component]
            kronrod[component] += wk * pair_sum
            absolute[component] += wk * (
                abs(left_values[component]) + abs(right_values[component])
            )
        if wg:
            for component in range(component_count):
                gauss[component] += wg * (
                    left_values[component] + right_values[component]
                )

    means = [0.5 * value for value in kronrod]
    ascending = [
        _GK31_KRONROD_WEIGHTS[15] * abs(center_values[component] - means[component])
        for component in range(component_count)
    ]
    for index, left_values, right_values in sampled_pairs:
        weight = _GK31_KRONROD_WEIGHTS[index]
        for component in range(component_count):
            ascending[component] += weight * (
                abs(left_values[component] - means[component])
                + abs(right_values[component] - means[component])
            )

    values = tuple(value * half_length for value in kronrod)
    absolute_integrals = tuple(value * absolute_half_length for value in absolute)
    ascending_integrals = tuple(value * absolute_half_length for value in ascending)
    raw_errors = tuple(
        abs((kronrod[index] - gauss[index]) * half_length)
        for index in range(component_count)
    )
    errors: list[float] = []
    epsilon = sys.float_info.epsilon
    minimum_normal = sys.float_info.min
    for raw_error, resasc, resabs in zip(
        raw_errors,
        ascending_integrals,
        absolute_integrals,
        strict=True,
    ):
        adjusted = raw_error
        if resasc != 0.0 and adjusted != 0.0:
            adjusted = resasc * min(1.0, (200.0 * adjusted / resasc) ** 1.5)
        if resabs > minimum_normal / (50.0 * epsilon):
            adjusted = max(50.0 * epsilon * resabs, adjusted)
        errors.append(adjusted)

    return _QuadratureEstimate(
        values=values,
        absolute_integrals=absolute_integrals,
        errors=tuple(errors),
        evaluation_count=evaluation_count,
        samples=tuple(samples),
    )


def _append_moment_row(factor: list[list[float]], x: float, amplitude: float) -> None:
    """Fold amplitude * (1, x, ..., x**d) into a square root by Givens QR."""
    if not math.isfinite(amplitude) or amplitude <= 0.0:
        raise RTDExperimentDesignError("Moment factor weight is not representable")
    row = [amplitude]
    for _ in range(1, len(factor)):
        row.append(row[-1] * x)
    for i, pivot in enumerate(factor):
        if row[i] == 0.0:
            continue
        norm = math.hypot(pivot[i], row[i])
        cosine, sine = pivot[i] / norm, row[i] / norm
        pivot[i] = norm
        for j in range(i + 1, len(factor)):
            pivot[j], row[j] = (
                cosine * pivot[j] + sine * row[j],
                cosine * row[j] - sine * pivot[j],
            )


def _quadrature_estimate_meets_target(estimate: _QuadratureEstimate) -> bool:
    return all(
        (
            error == 0.0
            if absolute_integral == 0.0
            else error <= _MOMENT_RELATIVE_ERROR_TARGET * absolute_integral
        )
        for error, absolute_integral in zip(
            estimate.errors,
            estimate.absolute_integrals,
            strict=True,
        )
    )


def _sensitivity_weighted_moment_matrix(
    model: RTDUncertaintyModel,
    *,
    degree: int,
    planning_reference_temperature_c: float | None = None,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
    priority_intervals: Sequence[OperatingPriorityInterval],
    sensitivity_breakpoints_c: Sequence[float] = (),
) -> SensitivityWeightedMomentMatrix:
    """Construct the frozen sensitivity-weighted I-optimal moment matrix.

    For ``phi(T) = (1, x, ..., x**degree)`` with
    ``x = T - planning_reference_temperature_c``, relative priority density
    ``w(T)``, and nominal inverse sensitivity ``s(T) = dT/dR``, DESIGN.md defines

    ``M_T = integral w(T) s(T)^2 phi(T) phi(T).T dT / W``

    where ``W = integral w(T) dT``. This helper evaluates the complete upper
    triangle together with the dependency-free adaptive 15/31 Gauss-Kronrod
    procedure, then mirrors it exactly. With the package degree cap of 12,
    ``phi_i * phi_j`` has degree at most 24; on tabulated constant-sensitivity
    pieces the embedded Gauss-15 rule is already exact through degree 29 in
    exact arithmetic. Analytical CVD/polynomial sensitivity pieces instead rely
    on the adaptive error estimate. Breakpoints and priority boundaries are
    structural partitions, so quadrature never knowingly crosses them.
    """

    degree = _validate_degree(degree)
    fitted_minimum, fitted_maximum, midpoint = _fitted_range(
        fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    nominal_minimum, nominal_maximum = _nominal_domain(
        nominal_minimum_temperature_c, nominal_maximum_temperature_c
    )
    if fitted_minimum < nominal_minimum or fitted_maximum > nominal_maximum:
        raise RTDExperimentDesignError(
            "The complete fitted range must lie inside the nominal-sensitivity domain"
        )

    reference = (
        midpoint
        if planning_reference_temperature_c is None
        else _as_planning_float(
            planning_reference_temperature_c, name="Planning reference temperature"
        )
    )
    priorities = _validated_priority_partition(
        priority_intervals,
        fitted_minimum_temperature_c=fitted_minimum,
        fitted_maximum_temperature_c=fitted_maximum,
    )
    breakpoints = _validated_sensitivity_breakpoints(
        sensitivity_breakpoints_c,
        nominal_minimum_temperature_c=nominal_minimum,
        nominal_maximum_temperature_c=nominal_maximum,
    )
    return _integrate_moment(
        model,
        degree=degree,
        fitted_minimum=fitted_minimum,
        fitted_maximum=fitted_maximum,
        reference=reference,
        priorities=priorities,
        breakpoints=breakpoints,
    )


def _priority_normalization(
    priorities: tuple[OperatingPriorityInterval, ...], densities: tuple[float, ...]
) -> float:
    """Sum w ΔT directly, resolving range-boundary rounding before rejecting W."""
    try:
        total = math.fsum(
            weight * (interval.maximum_temperature_c - interval.minimum_temperature_c)
            for interval, weight in zip(priorities, densities, strict=True)
        )
    except OverflowError:
        # Rounding the individual products can push a finite total over the limit.
        return _exact_priority_normalization(priorities, densities)
    if sys.float_info.min <= total < sys.float_info.max:
        return total
    # Tiny products can round to zero separately even when W is representable.
    return _exact_priority_normalization(priorities, densities)


def _exact_priority_normalization(
    priorities: tuple[OperatingPriorityInterval, ...], densities: tuple[float, ...]
) -> float:
    """Round once from the exact binary64 inputs, including interval endpoints."""
    mass = sum(
        Fraction(weight)
        * (
            Fraction(interval.maximum_temperature_c)
            - Fraction(interval.minimum_temperature_c)
        )
        for interval, weight in zip(priorities, densities, strict=True)
        if weight
    )
    try:
        total = float(mass)
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Operating-priority normalization is not finitely representable"
        ) from error
    if not math.isfinite(total) or total <= 0.0:
        raise RTDExperimentDesignError(
            "Operating-priority normalization is not finitely representable"
        )
    return total


def _integrate_moment(
    model: RTDUncertaintyModel,
    *,
    degree: int,
    fitted_minimum: float,
    fitted_maximum: float,
    reference: float,
    priorities: tuple[OperatingPriorityInterval, ...],
    breakpoints: tuple[float, ...],
) -> SensitivityWeightedMomentMatrix:
    """Integrate the validated criterion once (DESIGN.md, deterministic moments)."""
    # Freeze the analytical branches once. Quadrature must respect known knots
    # even if the caller supplies only third-party breakpoints (DESIGN.md).
    pieces = _package_sensitivity_pieces(
        model,
        fitted_minimum_temperature_c=fitted_minimum,
        fitted_maximum_temperature_c=fitted_maximum,
    )
    relevant_breakpoints = tuple(
        value for value in breakpoints if fitted_minimum < value < fitted_maximum
    )
    structural_partition = tuple(
        sorted(
            {
                fitted_minimum,
                fitted_maximum,
                *(interval.minimum_temperature_c for interval in priorities),
                *(interval.maximum_temperature_c for interval in priorities),
                *relevant_breakpoints,
                *(piece.minimum_temperature_c for piece in pieces or ()),
            }
        )
    )

    # Remove a common priority scale before either quadrature rule rounds
    # the integrand. Retain the original densities and W as request evidence.
    densities = tuple(p.relative_weight_density for p in priorities)
    original_normalization = _priority_normalization(priorities, densities)
    density_scale = max(densities)
    scaled = tuple(weight / density_scale for weight in densities)
    if any(w > 0 and s == 0 for w, s in zip(densities, scaled, strict=True)):
        raise RTDExperimentDesignError("Relative priority density underflowed")
    normalization = _priority_normalization(priorities, scaled)
    support = [p for p in priorities if p.relative_weight_density > 0.0]
    start = support[0].minimum_temperature_c
    factor_reference = start + 0.5 * (support[-1].maximum_temperature_c - start)
    dimension = degree + 1
    kronrod_factor = [[0.0] * dimension for _ in range(dimension)]
    gauss_factor = [[0.0] * dimension for _ in range(dimension)]
    component_count = dimension * (dimension + 1) // 2
    value_terms: list[list[float]] = [[] for _ in range(component_count)]
    error_terms: list[list[float]] = [[] for _ in range(component_count)]
    sensitivity_evaluation_count = 0
    accepted_subinterval_count = 0
    interval_evaluation_count = 0
    adaptive_subdivision_occurred = False

    priority_index = 0
    initial_pieces: list[tuple[float, float, float]] = []
    for lower, upper in zip(
        structural_partition,
        structural_partition[1:],
        strict=False,
    ):
        while (
            priority_index + 1 < len(priorities)
            and lower >= priorities[priority_index].maximum_temperature_c
        ):
            priority_index += 1
        priority = priorities[priority_index]
        if not (
            priority.minimum_temperature_c <= lower
            and upper <= priority.maximum_temperature_c
        ):
            raise AssertionError("Structural partition escaped its priority interval")
        initial_pieces.append((lower, upper, scaled[priority_index]))

    for initial_lower, initial_upper, weight in initial_pieces:
        if weight == 0.0:
            continue

        def evaluate(
            temperature_c: float,
            piece_weight: float = weight,
        ) -> tuple[float, ...]:
            return _moment_integrand_upper_triangle(
                model,
                temperature_c,
                degree=degree,
                reference_temperature_c=reference,
                relative_weight_density=piece_weight,
            )

        stack = [(initial_lower, initial_upper, False)]
        while stack:
            lower, upper, subdivided = stack.pop()
            if interval_evaluation_count >= _MAX_MOMENT_INTERVAL_EVALUATIONS:
                raise RTDExperimentDesignError(
                    "Sensitivity-weighted moment integration exceeded its "
                    "deterministic resource limit before meeting the fixed error target"
                )
            estimate = _gauss_kronrod_15_31_vector(evaluate, lower, upper)
            interval_evaluation_count += 1
            sensitivity_evaluation_count += estimate.evaluation_count
            if _quadrature_estimate_meets_target(estimate):
                # Only accepted leaves contribute. G[0,0] already contains
                # w*s², so neither rule needs another nominal-model call.
                width_scale = math.sqrt(0.5 * (upper - lower)) / math.sqrt(
                    normalization
                )
                for temperature, scale, wk, wg in estimate.samples:
                    amplitude = math.sqrt(scale) * width_scale
                    x = temperature - factor_reference
                    _append_moment_row(kronrod_factor, x, amplitude * math.sqrt(wk))
                    if wg:
                        _append_moment_row(gauss_factor, x, amplitude * math.sqrt(wg))
                accepted_subinterval_count += 1
                adaptive_subdivision_occurred = (
                    adaptive_subdivision_occurred or subdivided
                )
                for component in range(component_count):
                    value_terms[component].append(estimate.values[component])
                    error_terms[component].append(estimate.errors[component])
                continue

            midpoint = 0.5 * (lower + upper)
            if midpoint in (lower, upper):
                raise RTDExperimentDesignError(
                    "Sensitivity-weighted moment integration cannot subdivide the "
                    "interval further while meeting the fixed error target"
                )
            adaptive_subdivision_occurred = True
            # LIFO stack: push right first so traversal remains deterministic
            # left-before-right, as specified in DESIGN.md.
            stack.append((midpoint, upper, True))
            stack.append((lower, midpoint, True))

    if not all(
        math.isfinite(value)
        for factor in (kronrod_factor, gauss_factor)
        for row in factor
        for value in row
    ):
        raise RTDExperimentDesignError("Moment factors are not finitely representable")

    # A single leaf can overflow to infinity, while the same integral split
    # over finite leaves can raise in fsum. Keep model calls outside this guard.
    try:
        upper_values = tuple(math.fsum(terms) / normalization for terms in value_terms)
        upper_errors = tuple(math.fsum(terms) / normalization for terms in error_terms)
    except (OverflowError, ValueError) as error:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment matrix is not finitely representable"
        ) from error
    if not all(math.isfinite(value) for value in (*upper_values, *upper_errors)):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment matrix is not finitely representable"
        )

    # The normalization is strictly positive, so some interval has positive
    # weight and every true diagonal moment integral(w*s^2*x^(2k))/W is
    # strictly positive. A zero or subnormal diagonal therefore indicates
    # underflow that would understate (possibly to exactly zero) the score.
    diagonal_component = 0
    for row in range(dimension):
        if upper_values[diagonal_component] < sys.float_info.min:
            raise RTDExperimentDesignError(
                "Sensitivity-weighted moment matrix diagonal underflowed; the "
                "positive moment is not representable with binary64 precision"
            )
        diagonal_component += dimension - row

    moment_rows = [[0.0] * dimension for _ in range(dimension)]
    error_rows = [[0.0] * dimension for _ in range(dimension)]
    component = 0
    for row in range(dimension):
        for column in range(row, dimension):
            moment_rows[row][column] = upper_values[component]
            moment_rows[column][row] = upper_values[component]
            error_rows[row][column] = upper_errors[component]
            error_rows[column][row] = upper_errors[component]
            component += 1

    return SensitivityWeightedMomentMatrix(
        moment_matrix=tuple(tuple(row) for row in moment_rows),
        normalized_estimated_error_matrix=tuple(tuple(row) for row in error_rows),
        parameter_names=tuple(f"a{power}" for power in range(dimension)),
        reference_temperature_c=reference,
        priority_intervals=priorities,
        sensitivity_breakpoints_c=breakpoints,
        analytical_pieces=pieces,
        priority_normalization_c=original_normalization,
        structural_partition_c=structural_partition,
        accepted_subinterval_count=accepted_subinterval_count,
        sensitivity_evaluation_count=sensitivity_evaluation_count,
        adaptive_subdivision_occurred=adaptive_subdivision_occurred,
        integration_method=_MOMENT_INTEGRATION_METHOD,
        relative_error_target=_MOMENT_RELATIVE_ERROR_TARGET,
        factor_reference_temperature_c=factor_reference,
        kronrod_factor=tuple(map(tuple, kronrod_factor)),
        gauss_factor=tuple(map(tuple, gauss_factor)),
    )


_MAXIMUM_UNCERTAINTY_METHOD = "analytical_sensitivity_stationary_polynomial"
_MAX_STATIONARY_POLYNOMIAL_DEGREE = 34


@dataclass(frozen=True, slots=True)
class ResistanceSensitivityPiece:
    """Analytical dR/dT on one positive-width interval, including its limits.

    When the fitted maximum is an interior source knot, the final polynomial
    gives the left limit there. The optional endpoint value holds the exact
    point sensitivity from the source interval on the right.
    """

    minimum_temperature_c: float
    maximum_temperature_c: float
    local_origin_temperature_c: float
    coefficients_ohms_per_celsius: tuple[float, ...]
    upper_endpoint_sensitivity_ohms_per_celsius: float | None = None


@dataclass(frozen=True, slots=True)
class MaximumUncertaintyLocation:
    """One exact computed maximizer or one-sided limiting location."""

    temperature_c: float
    side: Literal["point", "left_limit", "right_limit"]


@dataclass(frozen=True, slots=True)
class MaximumPredictedTemperatureUncertainty:
    """Frozen result of the package-model full-range maximum diagnostic."""

    status: Literal["established", "not_established"]
    maximum_standard_uncertainty_c: float | None
    maximum_variance_c2: float | None
    locations: tuple[MaximumUncertaintyLocation, ...]
    method: str | None
    reason: str | None
    analytical_piece_count: int
    stationary_root_count: int
    maximum_stationary_polynomial_degree: int | None


def _translate_polynomial_coefficients(
    coefficients: Sequence[float],
    *,
    source_origin_temperature_c: float,
    target_origin_temperature_c: float,
) -> tuple[float, ...]:
    """Translate an ascending-power polynomial into a new local coordinate."""

    shift = target_origin_temperature_c - source_origin_temperature_c
    translated_terms: list[list[float]] = [[] for _ in range(len(coefficients))]
    try:
        for source_power, coefficient in enumerate(coefficients):
            for target_power in range(source_power + 1):
                translated_terms[target_power].append(
                    coefficient
                    * math.comb(source_power, target_power)
                    * shift ** (source_power - target_power)
                )
        translated = tuple(math.fsum(terms) for terms in translated_terms)
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Analytical sensitivity polynomial is not finitely representable"
        ) from error
    if not all(math.isfinite(value) for value in translated):
        raise RTDExperimentDesignError(
            "Analytical sensitivity polynomial is not finitely representable"
        )
    return _trim_polynomial(translated)


def _localized_sensitivity_piece(
    *,
    minimum_temperature_c: float,
    maximum_temperature_c: float,
    source_origin_temperature_c: float,
    source_coefficients_ohms_per_celsius: Sequence[float],
) -> ResistanceSensitivityPiece:
    local_origin = minimum_temperature_c + 0.5 * (
        maximum_temperature_c - minimum_temperature_c
    )
    coefficients = _translate_polynomial_coefficients(
        source_coefficients_ohms_per_celsius,
        source_origin_temperature_c=source_origin_temperature_c,
        target_origin_temperature_c=local_origin,
    )
    return ResistanceSensitivityPiece(
        minimum_temperature_c=minimum_temperature_c,
        maximum_temperature_c=maximum_temperature_c,
        local_origin_temperature_c=local_origin,
        coefficients_ohms_per_celsius=coefficients,
    )


# A module name and an attribute called _MODEL do not establish which
# sensitivity function is used. Keep the original bindings for each facade.
_BUILTIN_FACADES = {
    module: (module._MODEL, module.temperature_sensitivity_celsius_per_ohm)
    for module in (pt100, pt500, pt1000, ni1000, ni1000_tk5000, ni120)
}


def _resolve_package_model(
    model: object, minimum_c: float, maximum_c: float
) -> _InternalRTDModel | _public_models.TabulatedRTDModel | None:
    """Validate the declared range only for known analytical implementations.

    A subclass can override dT/dR while inheriting an unrelated private curve,
    range or table. Treat it like any other structural model (DESIGN.md).
    """
    source: _InternalRTDModel | _public_models.TabulatedRTDModel
    if (
        type(model) is _public_models.TabulatedRTDModel
        or type(model) is _InternalRTDModel
    ):
        source = model
    elif (
        type(model) is _public_models.IEC60751RTDModel
        or type(model) is _public_models.CallendarVanDusenRTDModel
        or type(model) is _public_models.PolynomialRTDModel
        or type(model) is _public_models.PiecewisePolynomialRTDModel
        or type(model) is _catalog._BuiltinRTDModelAdapter
    ):
        if type(model._model) is not _InternalRTDModel:
            return None
        source = model._model
    elif type(model) is ModuleType:
        bindings = _BUILTIN_FACADES.get(model)
        if bindings is None:
            return None
        source, sensitivity = bindings
        if (
            getattr(model, "_MODEL", None) is not source
            or getattr(model, "temperature_sensitivity_celsius_per_ohm", None)
            is not sensitivity
        ):
            return None
    else:
        return None

    # IEC models may restrict the domain of their shared standard curve.
    domain = model if type(model) is _public_models.IEC60751RTDModel else source
    if (
        minimum_c < domain.minimum_temperature_c
        or maximum_c > domain.maximum_temperature_c
    ):
        raise RTDExperimentDesignError(
            "The requested range must lie inside the nominal-model range"
        )
    return source


def _with_upper_knot(
    pieces: list[ResistanceSensitivityPiece], point_slope: float
) -> tuple[ResistanceSensitivityPiece, ...]:
    """Keep the right-owned point without adding a zero-width polynomial."""
    pieces[-1] = replace(
        pieces[-1], upper_endpoint_sensitivity_ohms_per_celsius=point_slope
    )
    return tuple(pieces)


def _package_sensitivity_pieces(
    model: object,
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> tuple[ResistanceSensitivityPiece, ...] | None:
    """Freeze package analytical dR/dT pieces, or return ``None`` for black boxes."""

    source = _resolve_package_model(
        model, fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    if source is None:
        return None
    pieces: list[ResistanceSensitivityPiece] = []
    # The resolver already established the exact implementation. Dispatch
    # only on its two possible return types here.
    if isinstance(source, _public_models.TabulatedRTDModel):
        temperatures = source._temperatures_c
        slopes = source._slopes_ohms_per_celsius
        for index, slope in enumerate(slopes):
            if temperatures[index] == fitted_maximum_temperature_c:
                return _with_upper_knot(pieces, slope)
            lower = max(fitted_minimum_temperature_c, temperatures[index])
            upper = min(fitted_maximum_temperature_c, temperatures[index + 1])
            if lower >= upper:
                continue
            pieces.append(
                _localized_sensitivity_piece(
                    minimum_temperature_c=lower,
                    maximum_temperature_c=upper,
                    source_origin_temperature_c=lower,
                    source_coefficients_ohms_per_celsius=(slope,),
                )
            )
        return tuple(pieces)

    curve = source.curve
    resistance_scale = source.reference_resistance_ohms

    if type(curve) is _CallendarVanDusenCurve:
        source_pieces: list[tuple[float, float, tuple[float, ...]]] = []
        negative_upper = min(fitted_maximum_temperature_c, 0.0)
        if fitted_minimum_temperature_c < negative_upper:
            source_pieces.append(
                (
                    fitted_minimum_temperature_c,
                    negative_upper,
                    (
                        resistance_scale * curve.a,
                        resistance_scale * 2.0 * curve.b,
                        resistance_scale * -300.0 * curve.c,
                        resistance_scale * 4.0 * curve.c,
                    ),
                )
            )
        positive_lower = max(fitted_minimum_temperature_c, 0.0)
        if positive_lower < fitted_maximum_temperature_c:
            source_pieces.append(
                (
                    positive_lower,
                    fitted_maximum_temperature_c,
                    (
                        resistance_scale * curve.a,
                        resistance_scale * 2.0 * curve.b,
                    ),
                )
            )
        # A range ending or beginning exactly at 0 °C still needs one analytical
        # piece. The applicable derivative is the side present inside the range.
        if not source_pieces:
            fallback_coefficients: tuple[float, ...] = (
                resistance_scale * curve.a,
                resistance_scale * 2.0 * curve.b,
            )
            source_pieces.append(
                (
                    fitted_minimum_temperature_c,
                    fitted_maximum_temperature_c,
                    fallback_coefficients,
                )
            )
        for lower, upper, coefficients in source_pieces:
            pieces.append(
                _localized_sensitivity_piece(
                    minimum_temperature_c=lower,
                    maximum_temperature_c=upper,
                    source_origin_temperature_c=0.0,
                    source_coefficients_ohms_per_celsius=coefficients,
                )
            )
        return tuple(pieces)

    if type(curve) is _PolynomialRTDCurve:
        source_coefficients = tuple(
            resistance_scale * power * coefficient
            for power, coefficient in enumerate(curve.coefficients, start=1)
        )
        return (
            _localized_sensitivity_piece(
                minimum_temperature_c=fitted_minimum_temperature_c,
                maximum_temperature_c=fitted_maximum_temperature_c,
                source_origin_temperature_c=curve.reference_temperature_c,
                source_coefficients_ohms_per_celsius=source_coefficients,
            ),
        )

    if type(curve) is _PiecewisePolynomialRTDCurve:
        if any(
            type(segment) is not _PolynomialRTDSegment for segment in curve.segments
        ):
            return None
        for segment in curve.segments:
            if segment.minimum_temperature_c == fitted_maximum_temperature_c:
                return _with_upper_knot(
                    pieces,
                    resistance_scale
                    * segment.resistance_ratio_slope_unchecked(
                        fitted_maximum_temperature_c
                    ),
                )
            lower = max(fitted_minimum_temperature_c, segment.minimum_temperature_c)
            upper = min(fitted_maximum_temperature_c, segment.maximum_temperature_c)
            if lower >= upper:
                continue
            source_coefficients = tuple(
                resistance_scale * power * coefficient
                for power, coefficient in enumerate(segment.coefficients[1:], start=1)
            )
            pieces.append(
                _localized_sensitivity_piece(
                    minimum_temperature_c=lower,
                    maximum_temperature_c=upper,
                    source_origin_temperature_c=segment.temperature_origin_c,
                    source_coefficients_ohms_per_celsius=source_coefficients,
                )
            )
        return tuple(pieces)

    # A future package model family does not silently inherit an analytical
    # maximum claim. It must explicitly define the exact piece semantics first.
    return None


def _variance_polynomial_in_local_coordinate(
    covariance_matrix: tuple[tuple[float, ...], ...],
    *,
    planning_reference_temperature_c: float,
    local_origin_temperature_c: float,
) -> tuple[float, ...]:
    """Return q(T)=phi(T).T C phi(T) in one local temperature coordinate."""

    dimension = len(covariance_matrix)
    maximum_power = 2 * (dimension - 1)
    coefficient_terms: list[list[float]] = [[] for _ in range(maximum_power + 1)]
    shift = local_origin_temperature_c - planning_reference_temperature_c
    try:
        for row in range(dimension):
            for column in range(dimension):
                source_power = row + column
                covariance = covariance_matrix[row][column]
                for target_power in range(source_power + 1):
                    coefficient_terms[target_power].append(
                        covariance
                        * math.comb(source_power, target_power)
                        * shift ** (source_power - target_power)
                    )
        coefficients = tuple(math.fsum(terms) for terms in coefficient_terms)
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Predicted fitted-curve variance polynomial is not finitely representable"
        ) from error
    if not all(math.isfinite(value) for value in coefficients):
        raise RTDExperimentDesignError(
            "Predicted fitted-curve variance polynomial is not finitely representable"
        )
    return _trim_polynomial(coefficients)


def _multiply_polynomials(
    left: Sequence[float],
    right: Sequence[float],
) -> tuple[float, ...]:
    if not left or not right:
        return (0.0,)
    terms: list[list[float]] = [[] for _ in range(len(left) + len(right) - 1)]
    try:
        for left_power, left_coefficient in enumerate(left):
            for right_power, right_coefficient in enumerate(right):
                terms[left_power + right_power].append(
                    left_coefficient * right_coefficient
                )
        result = tuple(math.fsum(component_terms) for component_terms in terms)
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Stationary-point polynomial is not finitely representable"
        ) from error
    if not all(math.isfinite(value) for value in result):
        raise RTDExperimentDesignError(
            "Stationary-point polynomial is not finitely representable"
        )
    return _trim_polynomial(result)


def _stationary_polynomial(
    variance_coefficients: Sequence[float],
    sensitivity_coefficients: Sequence[float],
) -> tuple[float, ...]:
    """Build h=q'r-2qr', whose interior roots locate extrema of q/r^2."""

    first = _multiply_polynomials(
        _polynomial_derivative(variance_coefficients),
        sensitivity_coefficients,
    )
    second = _multiply_polynomials(
        variance_coefficients,
        _polynomial_derivative(sensitivity_coefficients),
    )
    size = max(len(first), len(second))
    result = tuple(
        math.fsum(
            (
                first[power] if power < len(first) else 0.0,
                -2.0 * second[power] if power < len(second) else 0.0,
            )
        )
        for power in range(size)
    )
    if not all(math.isfinite(value) for value in result):
        raise RTDExperimentDesignError(
            "Stationary-point polynomial is not finitely representable"
        )
    return _trim_polynomial(result)


def _stationary_roots_in_interval(
    coefficients: Sequence[float],
    lower: float,
    upper: float,
) -> tuple[float, ...]:
    """Locate roots of a validated degree-at-most-34 stationary polynomial."""

    polynomial = _trim_polynomial(coefficients)
    degree = len(polynomial) - 1
    if degree > _MAX_STATIONARY_POLYNOMIAL_DEGREE:
        raise RTDExperimentDesignError(
            "Stationary-point polynomial exceeds the validated degree limit"
        )
    try:
        roots = tuple(_polynomial_roots_in_interval(polynomial, lower, upper))
    except (OverflowError, ValueError) as error:
        raise RTDExperimentDesignError(
            "Stationary-point root calculation did not remain finite"
        ) from error
    if not all(math.isfinite(root) and lower < root < upper for root in roots):
        raise RTDExperimentDesignError(
            "Stationary-point root calculation produced an invalid root"
        )
    return roots


def _predicted_resistance_variance(
    covariance: ProspectivePolynomialCovariance,
    temperature_c: float,
) -> float:
    x = temperature_c - covariance.reference_temperature_c
    basis = [1.0]
    for _ in range(len(covariance.covariance_matrix) - 1):
        basis.append(basis[-1] * x)
    try:
        return _covariance_quadratic_form(
            tuple(basis),
            covariance.covariance_matrix,
        )
    except (OverflowError, ValueError) as error:
        raise RTDExperimentDesignError(
            "Predicted fitted-curve temperature variance is not finitely representable"
        ) from error


def _temperature_variance(
    resistance_variance: float, resistance_sensitivity: float
) -> float:
    if not math.isfinite(resistance_sensitivity) or resistance_sensitivity <= 0.0:
        raise RTDExperimentDesignError(
            "Package analytical resistance sensitivity must remain finite and "
            "strictly positive"
        )
    try:
        inverse_sensitivity = 1.0 / resistance_sensitivity
        variance = resistance_variance * inverse_sensitivity * inverse_sensitivity
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Predicted fitted-curve temperature variance is not finitely representable"
        ) from error
    if not math.isfinite(variance) or variance < 0.0:
        raise RTDExperimentDesignError(
            "Predicted fitted-curve temperature variance is not finitely representable"
        )
    return variance


def _full_range_maximum_predicted_temperature_uncertainty(
    model: object,
    covariance: ProspectivePolynomialCovariance,
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> MaximumPredictedTemperatureUncertainty:
    """Establish the full-range maximum fitted-curve uncertainty when possible.

    Package-owned CVD, polynomial, piecewise-polynomial, and tabulated models expose
    exact analytical dR/dT pieces internally. On each piece, with resistance-domain
    fitted-curve variance ``q(T)`` and resistance sensitivity ``r(T)=dR/dT``, the
    temperature-domain variance is ``v_T=q/r**2``. Its interior stationary points
    are the real roots of ``h=q' r - 2 q r'``. For degree-12 fits and degree-12
    nominal polynomial pieces, ``h`` has degree at most 34.

    Arbitrary structural third-party models are deliberately not sampled in search
    of a pseudo-maximum. Their integrated I-optimal criterion may still use dT/dR,
    but this diagnostic returns ``not_established`` unless the package owns the
    analytical piece semantics.
    """

    fitted_minimum, fitted_maximum, midpoint = _fitted_range(
        fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    if covariance.reference_temperature_c != midpoint:
        raise RTDExperimentDesignError(
            "Full-range maximum uncertainty requires the fixed planning basis "
            "at the midpoint of the complete fitted range"
        )

    pieces = _package_sensitivity_pieces(
        model,
        fitted_minimum_temperature_c=fitted_minimum,
        fitted_maximum_temperature_c=fitted_maximum,
    )
    return _maximum_from_pieces(covariance, pieces)


def _maximum_from_pieces(
    covariance: ProspectivePolynomialCovariance,
    pieces: tuple[ResistanceSensitivityPiece, ...] | None,
) -> MaximumPredictedTemperatureUncertainty:
    """Use the frozen branches after ranking, without revisiting the model."""

    if pieces is None:
        return MaximumPredictedTemperatureUncertainty(
            status="not_established",
            maximum_standard_uncertainty_c=None,
            maximum_variance_c2=None,
            locations=(),
            method=None,
            reason=(
                "The nominal model does not expose package-owned analytical "
                "sensitivity pieces for a proof-oriented full-range maximum"
            ),
            analytical_piece_count=0,
            stationary_root_count=0,
            maximum_stationary_polynomial_degree=None,
        )
    if not pieces:
        raise RTDExperimentDesignError(
            "No analytical nominal-model sensitivity piece covers the fitted range"
        )

    evaluations: list[tuple[float, MaximumUncertaintyLocation]] = []
    stationary_root_count = 0
    maximum_stationary_degree = 0

    for piece_index, piece in enumerate(pieces):
        variance_coefficients = _variance_polynomial_in_local_coordinate(
            covariance.covariance_matrix,
            planning_reference_temperature_c=covariance.reference_temperature_c,
            local_origin_temperature_c=piece.local_origin_temperature_c,
        )
        stationary = _stationary_polynomial(
            variance_coefficients,
            piece.coefficients_ohms_per_celsius,
        )
        stationary_degree = len(stationary) - 1
        maximum_stationary_degree = max(maximum_stationary_degree, stationary_degree)
        lower_local = piece.minimum_temperature_c - piece.local_origin_temperature_c
        upper_local = piece.maximum_temperature_c - piece.local_origin_temperature_c
        roots = _stationary_roots_in_interval(
            stationary,
            lower_local,
            upper_local,
        )
        stationary_root_count += len(roots)

        candidates = [
            MaximumUncertaintyLocation(
                piece.minimum_temperature_c,
                "point" if piece_index == 0 else "right_limit",
            ),
            MaximumUncertaintyLocation(
                piece.maximum_temperature_c,
                "point" if piece_index == len(pieces) - 1 else "left_limit",
            ),
        ]
        candidates.extend(
            MaximumUncertaintyLocation(piece.local_origin_temperature_c + root, "point")
            for root in roots
        )
        for location in candidates:
            temperature_c = location.temperature_c
            resistance_variance = _predicted_resistance_variance(
                covariance, temperature_c
            )
            slope = _polynomial_value(
                piece.coefficients_ohms_per_celsius,
                temperature_c - piece.local_origin_temperature_c,
            )
            point_slope = piece.upper_endpoint_sensitivity_ohms_per_celsius
            if (
                temperature_c == piece.maximum_temperature_c
                and point_slope is not None
                and point_slope != slope
            ):
                # One q(T), two distinct sensitivities at the same temperature.
                evaluations.append(
                    (
                        _temperature_variance(resistance_variance, slope),
                        MaximumUncertaintyLocation(temperature_c, "left_limit"),
                    )
                )
                slope = point_slope
            evaluations.append(
                (_temperature_variance(resistance_variance, slope), location)
            )

    maximum_variance = max(value for value, _ in evaluations)
    locations = tuple(
        location for value, location in evaluations if value == maximum_variance
    )
    return MaximumPredictedTemperatureUncertainty(
        status="established",
        maximum_standard_uncertainty_c=math.sqrt(maximum_variance),
        maximum_variance_c2=maximum_variance,
        locations=locations,
        method=_MAXIMUM_UNCERTAINTY_METHOD,
        reason=None,
        analytical_piece_count=len(pieces),
        stationary_root_count=stationary_root_count,
        maximum_stationary_polynomial_degree=maximum_stationary_degree,
    )


_I_OPTIMAL_CRITERION = "sensitivity_weighted_i_optimal"
_TRACE_METHOD = "row_major_fsum"
_TRACE_AUDIT_METHOD = "row_blocked_fsum"
# Two estimates with the measured 5e-7 per-score error envelope (DESIGN.md).
_FACTOR_AUDIT_RELATIVE = 1e-6


@dataclass(frozen=True, slots=True)
class SensitivityWeightedTraceObjective:
    """Deterministic trace evaluation and numerical-audit evidence."""

    objective_variance_c2: float
    weighted_rms_standard_uncertainty_c: float
    absolute_product_sum_c2: float
    roundoff_audit_allowance_c2: float
    audit_objective_variance_c2: float
    audit_difference_c2: float
    moment_error_contribution_c2: float
    trace_method: str
    audit_method: str
    expanded_trace_c2: float | None = None
    factor_audit_allowance_c2: float | None = None

    def reductions_to(
        self, later: SensitivityWeightedTraceObjective
    ) -> tuple[float, float]:
        """Signed Delta J and Delta RMS (DESIGN.md, Diminishing returns)."""
        return (
            self.objective_variance_c2 - later.objective_variance_c2,
            self.weighted_rms_standard_uncertainty_c
            - later.weighted_rms_standard_uncertainty_c,
        )


@dataclass(frozen=True, slots=True)
class PolynomialDesignScore:
    """Score and diagnostics for one admissible prospective polynomial design."""

    run_temperatures_c: tuple[float, ...]
    standard_uncertainties_ohms: tuple[float, ...]
    covariance: ProspectivePolynomialCovariance
    trace: SensitivityWeightedTraceObjective
    criterion: str
    parameter_rank: int
    distinct_temperature_count: int
    fitted_minimum_temperature_c: float
    fitted_maximum_temperature_c: float
    minimum_calibration_temperature_c: float
    maximum_calibration_temperature_c: float
    covers_complete_fitted_range: bool


@dataclass(frozen=True, slots=True)
class SelectedPolynomialDesignDiagnostics:
    """Diagnostics that are needed only after a design has been selected."""

    score: PolynomialDesignScore
    full_range_maximum: MaximumPredictedTemperatureUncertainty


def _validated_trace_inputs(
    covariance: ProspectivePolynomialCovariance,
    moment: SensitivityWeightedMomentMatrix,
) -> int:
    """Validate the shared fixed polynomial basis required by ``trace(C M)``."""

    if covariance.parameter_names != moment.parameter_names:
        raise RTDExperimentDesignError(
            "Prospective covariance and moment matrix must use the same parameter basis"
        )
    if covariance.reference_temperature_c != moment.reference_temperature_c:
        raise RTDExperimentDesignError(
            "Prospective covariance and moment matrix must use the same reference "
            "temperature"
        )

    dimension = len(covariance.parameter_names)
    if dimension == 0:
        raise RTDExperimentDesignError(
            "Experiment-design trace matrices must be nonempty"
        )
    matrices = (
        ("Prospective covariance", covariance.covariance_matrix),
        ("Sensitivity-weighted moment", moment.moment_matrix),
        (
            "Sensitivity-weighted moment error",
            moment.normalized_estimated_error_matrix,
        ),
    )
    for name, matrix in matrices:
        if len(matrix) != dimension or any(len(row) != dimension for row in matrix):
            raise RTDExperimentDesignError(f"{name} matrix has the wrong dimensions")
        if not all(math.isfinite(value) for row in matrix for value in row):
            raise RTDExperimentDesignError(f"{name} matrix must remain finite")
        if any(
            matrix[row][column] != matrix[column][row]
            for row in range(dimension)
            for column in range(row + 1, dimension)
        ):
            raise RTDExperimentDesignError(f"{name} matrix must be exactly symmetric")
    if any(
        value < 0.0 for row in moment.normalized_estimated_error_matrix for value in row
    ):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment error estimates must be nonnegative"
        )
    return dimension


def _factorized_objectives(
    covariance: ProspectivePolynomialCovariance,
    moment: SensitivityWeightedMomentMatrix,
) -> tuple[float, float]:
    """Compute the Kronrod and embedded Gauss traces as positive squared norms."""
    upper = covariance.scaled_qr_upper
    uncertainty = covariance.minimum_standard_uncertainty_ohms
    reference = moment.factor_reference_temperature_c
    size = len(moment.parameter_names)
    if (
        uncertainty is None
        or reference is None
        or any(
            len(matrix) != size or any(len(row) != size for row in matrix)
            for matrix in (upper, moment.kronrod_factor, moment.gauss_factor)
        )
    ):
        raise RTDExperimentDesignError(
            "Cancellation requires complete QR and moment factors"
        )

    def squared_norm(factor: tuple[tuple[float, ...], ...]) -> float:
        terms: list[float] = []
        for i, row in enumerate(factor):
            # F and the basis transform B are upper triangular (DESIGN.md).
            rhs = [0.0] * size
            for j in range(i, size):
                rhs[j] = math.fsum(row[k] * transform[k][j] for k in range(i, j + 1))
            projected = _scaled_qr_projection(upper, uncertainty, rhs, i)
            terms.extend(value * value for value in projected)
        return math.fsum(terms)

    try:
        transform = _shift_scaled_polynomial_transform(
            size,
            scaled_center_c=covariance.scaled_temperature_center_c,
            scaled_half_range_c=covariance.scaled_temperature_half_range_c,
            reference_temperature_c=reference,
        )
        scores = squared_norm(moment.kronrod_factor), squared_norm(moment.gauss_factor)
    except (OverflowError, ValueError, ZeroDivisionError) as error:
        raise RTDExperimentDesignError(
            "Factorized objective is not finitely representable"
        ) from error
    if not all(math.isfinite(score) for score in scores):
        raise RTDExperimentDesignError(
            "Factorized objective is not finitely representable"
        )
    if min(scores) < sys.float_info.min:
        raise RTDExperimentDesignError("Factorized objective underflowed")
    return scores


def _sensitivity_weighted_trace_objective(
    covariance: ProspectivePolynomialCovariance,
    moment: SensitivityWeightedMomentMatrix,
) -> SensitivityWeightedTraceObjective:
    """Evaluate ``J_T = trace(C_theta M_T)`` with deterministic audit evidence.

    Screen the expanded trace for cancellation before accepting its score.
    When necessary, use the frozen square roots of the moment and the original
    QR system. Neither the screen nor the audit changes exact-tie semantics.
    """

    dimension = _validated_trace_inputs(covariance, moment)
    try:
        products = tuple(
            covariance.covariance_matrix[row][column]
            * moment.moment_matrix[column][row]
            for row in range(dimension)
            for column in range(dimension)
        )
        if not all(math.isfinite(value) for value in products):
            raise RTDExperimentDesignError(
                "Sensitivity-weighted I-optimal objective is not finitely representable"
            )
        objective = math.fsum(products)
        absolute_sum = math.fsum(abs(value) for value in products)
        audit_row_sums = tuple(
            math.fsum(products[row * dimension : (row + 1) * dimension])
            for row in range(dimension)
        )
        audit_objective = math.fsum(audit_row_sums)
        moment_error_contribution = math.fsum(
            abs(covariance.covariance_matrix[row][column])
            * moment.normalized_estimated_error_matrix[column][row]
            for row in range(dimension)
            for column in range(dimension)
        )
        # |C_scaled[i,j]| <= sigma_i sigma_j, and likewise for M.
        # This scale also sees cancellation hidden inside A C_scaled A.T.
        scale = math.fsum(
            bound * math.sqrt(moment.moment_matrix[i][i])
            for i, bound in enumerate(covariance.coefficient_scale_bounds)
        )
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted I-optimal objective is not finitely representable"
        ) from error

    if not all(
        math.isfinite(value)
        for value in (
            objective,
            absolute_sum,
            audit_objective,
            moment_error_contribution,
        )
    ):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted I-optimal objective is not finitely representable"
        )
    term_count = dimension * dimension
    roundoff_allowance = (
        8.0 * term_count * math.ulp(absolute_sum) if absolute_sum > 0.0 else 0.0
    )
    audit_difference = abs(audit_objective - objective)
    if audit_difference > roundoff_allowance:
        raise RTDExperimentDesignError(
            "Independent trace audit exceeded the deterministic roundoff allowance"
        )

    expanded_trace = objective
    trace_method, audit_method = _TRACE_METHOD, _TRACE_AUDIT_METHOD
    factor_allowance = None
    transformation_screen = 8 * term_count * sys.float_info.epsilon * scale * scale
    if (
        objective < sys.float_info.min
        or max(roundoff_allowance, transformation_screen) + moment_error_contribution
        > _TRACE_SCREEN_RELATIVE * objective
    ):
        objective, audit_objective = _factorized_objectives(covariance, moment)
        trace_method, audit_method = "qr_kronrod_squared_norm", "qr_gauss_squared_norm"
        audit_difference = abs(objective - audit_objective)
        factor_allowance = _FACTOR_AUDIT_RELATIVE * max(objective, audit_objective)
        if audit_difference > factor_allowance:
            raise RTDExperimentDesignError(
                "Factorized Gauss and Kronrod objectives disagree beyond the "
                "numerical allowance"
            )

    return SensitivityWeightedTraceObjective(
        objective_variance_c2=objective,
        weighted_rms_standard_uncertainty_c=math.sqrt(objective),
        absolute_product_sum_c2=absolute_sum,
        roundoff_audit_allowance_c2=roundoff_allowance,
        audit_objective_variance_c2=audit_objective,
        audit_difference_c2=audit_difference,
        moment_error_contribution_c2=moment_error_contribution,
        trace_method=trace_method,
        audit_method=audit_method,
        expanded_trace_c2=expanded_trace,
        factor_audit_allowance_c2=factor_allowance,
    )


def _score_polynomial_design(
    temperatures_c: tuple[float, ...],
    standard_uncertainties_ohms: tuple[float, ...],
    *,
    degree: int,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    moment: SensitivityWeightedMomentMatrix,
) -> PolynomialDesignScore:
    """Score one admissible design without computing non-ranking diagnostics.

    Exhaustive search may call this helper many times, so it computes only the
    quantities needed for strict ``J_T`` ordering plus compact winning evidence.
    The full-range maximum is deliberately deferred until a selected design is
    finalized because it is diagnostic and never a hidden tie breaker.
    """

    degree = _validate_degree(degree)
    fitted_minimum, fitted_maximum, midpoint = _fitted_range(
        fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    if moment.reference_temperature_c != midpoint:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment matrix must use the midpoint of the "
            "complete fitted range as the fixed planning reference"
        )
    if (fitted_minimum, fitted_maximum) != (
        moment.structural_partition_c[0],
        moment.structural_partition_c[-1],
    ):
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment matrix must match the complete fitted range"
        )
    expected_parameter_names = tuple(f"a{power}" for power in range(degree + 1))
    if moment.parameter_names != expected_parameter_names:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted moment matrix does not match the requested "
            "polynomial degree"
        )

    runs, distinct_count = _canonical_runs(
        temperatures_c, standard_uncertainties_ohms, degree
    )
    return _score_canonical_runs(runs, distinct_count, moment)


def _score_canonical_runs(
    runs: tuple[CalibrationRun, ...],
    distinct_temperature_count: int,
    moment: SensitivityWeightedMomentMatrix,
) -> PolynomialDesignScore:
    """Score in the shared planning basis without re-sorting the experiment."""

    degree = len(moment.parameter_names) - 1
    fitted_minimum = moment.structural_partition_c[0]
    fitted_maximum = moment.structural_partition_c[-1]
    covariance = _covariance_for_runs(runs, degree, moment.reference_temperature_c)
    trace = _sensitivity_weighted_trace_objective(covariance, moment)
    run_temperatures = tuple(run.temperature_c for run in runs)
    run_uncertainties = tuple(run.standard_uncertainty_ohms for run in runs)
    minimum_temperature = run_temperatures[0]
    maximum_temperature = run_temperatures[-1]

    return PolynomialDesignScore(
        run_temperatures_c=run_temperatures,
        standard_uncertainties_ohms=run_uncertainties,
        covariance=covariance,
        trace=trace,
        criterion=_I_OPTIMAL_CRITERION,
        parameter_rank=degree + 1,
        distinct_temperature_count=distinct_temperature_count,
        fitted_minimum_temperature_c=fitted_minimum,
        fitted_maximum_temperature_c=fitted_maximum,
        minimum_calibration_temperature_c=minimum_temperature,
        maximum_calibration_temperature_c=maximum_temperature,
        covers_complete_fitted_range=(
            minimum_temperature <= fitted_minimum
            and maximum_temperature >= fitted_maximum
        ),
    )


# Use the objective's 5e-7 regression envelope as a scale for each variance.
# Taking square roots halves the first-order relative error of each estimate.
_MAXIMUM_RMS_RELATIVE_ALLOWANCE = 5e-7


def _selected_polynomial_design_diagnostics(
    score: PolynomialDesignScore,
    moment: SensitivityWeightedMomentMatrix,
) -> SelectedPolynomialDesignDiagnostics:
    """Check the selected design against the same frozen model used for ranking."""
    maximum = _maximum_from_pieces(score.covariance, moment.analytical_pieces)
    if maximum.status == "established":
        # The normalized priority is nonnegative, so its RMS cannot exceed
        # the maximum over the entire fitted range, including zero-weight regions.
        peak = maximum.maximum_standard_uncertainty_c
        rms = score.trace.weighted_rms_standard_uncertainty_c
        if peak is None or not math.isfinite(peak):
            raise RTDExperimentDesignError(
                "Established maximum uncertainty must be finite"
            )
        if rms - peak > _MAXIMUM_RMS_RELATIVE_ALLOWANCE * rms:
            raise RTDExperimentDesignError(
                "Established maximum uncertainty is below the weighted RMS uncertainty"
            )
    return SelectedPolynomialDesignDiagnostics(score=score, full_range_maximum=maximum)
