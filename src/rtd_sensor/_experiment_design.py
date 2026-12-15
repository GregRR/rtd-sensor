# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Private numerical foundations for calibration experiment design.

The public experiment-planning API is intentionally not introduced in this slice.
These helpers establish prospective polynomial information/covariance using the
same scaled weighted Householder system as :mod:`rtd_sensor.fitting`, while
expressing every covariance in one caller-specified planning reference basis. They
also construct the deterministic sensitivity-weighted moment matrix, analytical
full-range uncertainty diagnostic, and I-optimal score used to compare
complete run multisets or single-run augmentations of an existing experiment.
"""

from __future__ import annotations

import math
import sys
from bisect import bisect_left
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations, combinations_with_replacement
from types import ModuleType
from typing import Literal

from . import models as _public_models
from ._curves import (
    CallendarVanDusenCurve as _CallendarVanDusenCurve,
)
from ._curves import (
    PiecewisePolynomialRTDCurve as _PiecewisePolynomialRTDCurve,
)
from ._curves import (
    PolynomialRTDCurve as _PolynomialRTDCurve,
)
from ._curves import (
    _polynomial_derivative,
    _polynomial_roots_in_interval,
    _polynomial_value,
    _trim_polynomial,
)
from ._design_space import _complete_design_space, _CompleteDesignSpace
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
class _ProspectivePolynomialCovariance:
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
class _PlanningRun:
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
) -> tuple[tuple[_PlanningRun, ...], int]:
    if len(temperatures_c) != len(standard_uncertainties_ohms):
        raise ValueError(
            "Temperatures and resistance standard uncertainties must have the same "
            "length"
        )
    runs = tuple(
        sorted(
            _PlanningRun(t, u)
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
) -> _ProspectivePolynomialCovariance:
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


def _covariance_for_runs(
    runs: tuple[_PlanningRun, ...], degree: int, reference_temperature_c: float
) -> _ProspectivePolynomialCovariance:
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
    if not all(
        math.isfinite(value) for row in covariance_matrix for value in row
    ) or not all(
        covariance_matrix[index][index] > 0.0 for index in range(len(covariance_matrix))
    ):
        raise RTDExperimentDesignError(
            "Prospective polynomial covariance is not finitely representable"
        )

    return _ProspectivePolynomialCovariance(
        covariance_matrix=covariance_matrix,
        parameter_names=tuple(f"a{power}" for power in range(degree + 1)),
        reference_temperature_c=reference_temperature_c,
        scaled_temperature_center_c=scaled_center_c,
        scaled_temperature_half_range_c=scaled_half_range_c,
        scaled_system_condition_number=condition_number,
        scaled_system_condition_limit=_MAX_SCALED_SYSTEM_CONDITION_NUMBER,
        conditioning_method=_CONDITIONING_METHOD,
        solver=_SOLVER,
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
class _OperatingPriorityInterval:
    """One explicit constant relative-importance density over temperature."""

    minimum_temperature_c: float
    maximum_temperature_c: float
    relative_weight_density: float


@dataclass(frozen=True, slots=True)
class _SensitivityWeightedMomentMatrix:
    """Frozen numerical evidence for the sensitivity-weighted I-optimal moment."""

    moment_matrix: tuple[tuple[float, ...], ...]
    normalized_estimated_error_matrix: tuple[tuple[float, ...], ...]
    parameter_names: tuple[str, ...]
    reference_temperature_c: float
    priority_intervals: tuple[_OperatingPriorityInterval, ...]
    sensitivity_breakpoints_c: tuple[float, ...]
    analytical_pieces: tuple[_ResistanceSensitivityPiece, ...] | None
    priority_normalization_c: float
    structural_partition_c: tuple[float, ...]
    accepted_subinterval_count: int
    sensitivity_evaluation_count: int
    adaptive_subdivision_occurred: bool
    integration_method: str
    relative_error_target: float


@dataclass(frozen=True, slots=True)
class _QuadratureEstimate:
    values: tuple[float, ...]
    absolute_integrals: tuple[float, ...]
    errors: tuple[float, ...]
    evaluation_count: int


def _validated_priority_partition(
    priority_intervals: tuple[_OperatingPriorityInterval, ...],
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> tuple[_OperatingPriorityInterval, ...]:
    if not priority_intervals:
        raise RTDExperimentDesignError(
            "At least one operating-priority interval is required"
        )

    validated: list[_OperatingPriorityInterval] = []
    for interval in priority_intervals:
        if not isinstance(interval, _OperatingPriorityInterval):
            raise TypeError(
                "Operating priorities must be _OperatingPriorityInterval values"
            )
        lower = _as_planning_float(
            interval.minimum_temperature_c,
            name="Operating-priority minimum temperature",
        )
        upper = _as_planning_float(
            interval.maximum_temperature_c,
            name="Operating-priority maximum temperature",
        )
        weight = _as_planning_float(
            interval.relative_weight_density,
            name="Operating-priority relative weight density",
        )
        if upper <= lower:
            raise ValueError("Operating-priority intervals must have positive width")
        if weight < 0.0:
            raise ValueError(
                "Operating-priority relative weight density must be nonnegative"
            )
        validated.append(
            _OperatingPriorityInterval(
                minimum_temperature_c=lower,
                maximum_temperature_c=upper,
                relative_weight_density=weight,
            )
        )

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
    return tuple(validated)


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
    breakpoints_c: tuple[float, ...],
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
    except (TypeError, ValueError) as error:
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
        evaluation_count += 2
        sampled_pairs.append((index, left_values, right_values))
        for component in range(component_count):
            pair_sum = left_values[component] + right_values[component]
            kronrod[component] += _GK31_KRONROD_WEIGHTS[index] * pair_sum
            absolute[component] += _GK31_KRONROD_WEIGHTS[index] * (
                abs(left_values[component]) + abs(right_values[component])
            )
        if index % 2 == 1:
            gauss_weight = _GK31_GAUSS_WEIGHTS[(index - 1) // 2]
            for component in range(component_count):
                gauss[component] += gauss_weight * (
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
    priority_intervals: tuple[_OperatingPriorityInterval, ...],
    sensitivity_breakpoints_c: tuple[float, ...] = (),
) -> _SensitivityWeightedMomentMatrix:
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

    normalization = math.fsum(
        interval.relative_weight_density
        * (interval.maximum_temperature_c - interval.minimum_temperature_c)
        for interval in priorities
    )
    if not math.isfinite(normalization) or normalization <= 0.0:
        raise RTDExperimentDesignError(
            "Operating-priority normalization is not finitely representable"
        )

    dimension = degree + 1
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
        initial_pieces.append((lower, upper, priority.relative_weight_density))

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

    upper_values = tuple(math.fsum(terms) / normalization for terms in value_terms)
    upper_errors = tuple(math.fsum(terms) / normalization for terms in error_terms)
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

    return _SensitivityWeightedMomentMatrix(
        moment_matrix=tuple(tuple(row) for row in moment_rows),
        normalized_estimated_error_matrix=tuple(tuple(row) for row in error_rows),
        parameter_names=tuple(f"a{power}" for power in range(dimension)),
        reference_temperature_c=reference,
        priority_intervals=priorities,
        sensitivity_breakpoints_c=breakpoints,
        analytical_pieces=pieces,
        priority_normalization_c=normalization,
        structural_partition_c=structural_partition,
        accepted_subinterval_count=accepted_subinterval_count,
        sensitivity_evaluation_count=sensitivity_evaluation_count,
        adaptive_subdivision_occurred=adaptive_subdivision_occurred,
        integration_method=_MOMENT_INTEGRATION_METHOD,
        relative_error_target=_MOMENT_RELATIVE_ERROR_TARGET,
    )


_MAXIMUM_UNCERTAINTY_METHOD = "analytical_sensitivity_stationary_polynomial"
_MAX_STATIONARY_POLYNOMIAL_DEGREE = 34


@dataclass(frozen=True, slots=True)
class _ResistanceSensitivityPiece:
    """One package-owned analytical dR/dT polynomial over a closed interval."""

    minimum_temperature_c: float
    maximum_temperature_c: float
    local_origin_temperature_c: float
    coefficients_ohms_per_celsius: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class _MaximumUncertaintyLocation:
    """One exact computed maximizer or one-sided limiting location."""

    temperature_c: float
    side: Literal["point", "left_limit", "right_limit"]


@dataclass(frozen=True, slots=True)
class _MaximumPredictedTemperatureUncertainty:
    """Frozen result of the package-model full-range maximum diagnostic."""

    status: Literal["established", "not_established"]
    maximum_standard_uncertainty_c: float | None
    maximum_variance_c2: float | None
    locations: tuple[_MaximumUncertaintyLocation, ...]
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
) -> _ResistanceSensitivityPiece:
    local_origin = minimum_temperature_c + 0.5 * (
        maximum_temperature_c - minimum_temperature_c
    )
    coefficients = _translate_polynomial_coefficients(
        source_coefficients_ohms_per_celsius,
        source_origin_temperature_c=source_origin_temperature_c,
        target_origin_temperature_c=local_origin,
    )
    return _ResistanceSensitivityPiece(
        minimum_temperature_c=minimum_temperature_c,
        maximum_temperature_c=maximum_temperature_c,
        local_origin_temperature_c=local_origin,
        coefficients_ohms_per_celsius=coefficients,
    )


def _package_internal_model(model: object) -> _InternalRTDModel | None:
    """Return the package-owned internal model behind a supported public object."""

    if isinstance(model, _InternalRTDModel):
        return model

    if isinstance(model, _public_models.IEC60751RTDModel):
        return model._model
    if isinstance(model, _public_models.CallendarVanDusenRTDModel):
        return model._model
    if isinstance(model, _public_models.PolynomialRTDModel):
        return model._model
    if isinstance(model, _public_models.PiecewisePolynomialRTDModel):
        return model._model

    # Built-in convenience modules such as ``rtd_sensor.pt100`` are package-owned
    # model façades. Do not recognize arbitrary third-party modules merely because
    # they happen to expose an attribute named ``_MODEL``.
    if isinstance(model, ModuleType) and model.__name__.startswith("rtd_sensor."):
        internal = getattr(model, "_MODEL", None)
        if isinstance(internal, _InternalRTDModel):
            return internal

    return None


def _check_package_range(model: object, minimum_c: float, maximum_c: float) -> None:
    """Respect even a narrowed public range, without probing structural models."""

    if isinstance(
        model,
        (
            _public_models.IEC60751RTDModel,
            _public_models.CallendarVanDusenRTDModel,
            _public_models.PolynomialRTDModel,
            _public_models.PiecewisePolynomialRTDModel,
            _public_models.TabulatedRTDModel,
        ),
    ):
        lower, upper = model.minimum_temperature_c, model.maximum_temperature_c
    else:
        internal = _package_internal_model(model)
        if internal is None:
            return
        lower, upper = internal.minimum_temperature_c, internal.maximum_temperature_c
    if minimum_c < lower or maximum_c > upper:
        raise RTDExperimentDesignError(
            "The requested range must lie inside the nominal-model range"
        )


def _package_sensitivity_pieces(
    model: object,
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> tuple[_ResistanceSensitivityPiece, ...] | None:
    """Freeze package analytical dR/dT pieces, or return ``None`` for black boxes."""

    _check_package_range(
        model, fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    pieces: list[_ResistanceSensitivityPiece] = []
    if isinstance(model, _public_models.TabulatedRTDModel):
        temperatures = model._temperatures_c
        slopes = model._slopes_ohms_per_celsius
        for index, slope in enumerate(slopes):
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

    internal = _package_internal_model(model)
    if internal is None:
        return None

    curve = internal.curve
    resistance_scale = internal.reference_resistance_ohms
    pieces = []

    if isinstance(curve, _CallendarVanDusenCurve):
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

    if isinstance(curve, _PolynomialRTDCurve):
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

    if isinstance(curve, _PiecewisePolynomialRTDCurve):
        for segment in curve.segments:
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


def _predicted_temperature_variance_at_piece_temperature(
    covariance: _ProspectivePolynomialCovariance,
    piece: _ResistanceSensitivityPiece,
    temperature_c: float,
) -> float:
    x = temperature_c - covariance.reference_temperature_c
    basis = [1.0]
    for _ in range(len(covariance.covariance_matrix) - 1):
        basis.append(basis[-1] * x)
    try:
        resistance_variance = _covariance_quadratic_form(
            tuple(basis),
            covariance.covariance_matrix,
        )
        local_temperature = temperature_c - piece.local_origin_temperature_c
        resistance_sensitivity = _polynomial_value(
            piece.coefficients_ohms_per_celsius,
            local_temperature,
        )
    except (OverflowError, ValueError) as error:
        raise RTDExperimentDesignError(
            "Predicted fitted-curve temperature variance is not finitely representable"
        ) from error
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
    covariance: _ProspectivePolynomialCovariance,
    *,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> _MaximumPredictedTemperatureUncertainty:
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
    covariance: _ProspectivePolynomialCovariance,
    pieces: tuple[_ResistanceSensitivityPiece, ...] | None,
) -> _MaximumPredictedTemperatureUncertainty:
    """Use the frozen branches after ranking, without revisiting the model."""

    if pieces is None:
        return _MaximumPredictedTemperatureUncertainty(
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

    evaluations: list[tuple[float, _MaximumUncertaintyLocation]] = []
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

        lower_side: Literal["point", "right_limit"] = (
            "point" if piece_index == 0 else "right_limit"
        )
        upper_side: Literal["point", "left_limit"] = (
            "point" if piece_index == len(pieces) - 1 else "left_limit"
        )
        for temperature_c, side in (
            (piece.minimum_temperature_c, lower_side),
            (piece.maximum_temperature_c, upper_side),
        ):
            evaluations.append(
                (
                    _predicted_temperature_variance_at_piece_temperature(
                        covariance,
                        piece,
                        temperature_c,
                    ),
                    _MaximumUncertaintyLocation(temperature_c, side),
                )
            )

        for root in roots:
            temperature_c = piece.local_origin_temperature_c + root
            evaluations.append(
                (
                    _predicted_temperature_variance_at_piece_temperature(
                        covariance,
                        piece,
                        temperature_c,
                    ),
                    _MaximumUncertaintyLocation(temperature_c, "point"),
                )
            )

    maximum_variance = max(value for value, _ in evaluations)
    locations = tuple(
        location for value, location in evaluations if value == maximum_variance
    )
    return _MaximumPredictedTemperatureUncertainty(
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


@dataclass(frozen=True, slots=True)
class _SensitivityWeightedTraceObjective:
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

    def reductions_to(
        self, later: _SensitivityWeightedTraceObjective
    ) -> tuple[float, float]:
        """Signed Delta J and Delta RMS (DESIGN.md, Diminishing returns)."""
        return (
            self.objective_variance_c2 - later.objective_variance_c2,
            self.weighted_rms_standard_uncertainty_c
            - later.weighted_rms_standard_uncertainty_c,
        )


@dataclass(frozen=True, slots=True)
class _PolynomialDesignScore:
    """Private score for one admissible prospective polynomial design."""

    run_temperatures_c: tuple[float, ...]
    standard_uncertainties_ohms: tuple[float, ...]
    covariance: _ProspectivePolynomialCovariance
    trace: _SensitivityWeightedTraceObjective
    criterion: str
    parameter_rank: int
    distinct_temperature_count: int
    fitted_minimum_temperature_c: float
    fitted_maximum_temperature_c: float
    minimum_calibration_temperature_c: float
    maximum_calibration_temperature_c: float
    covers_complete_fitted_range: bool


@dataclass(frozen=True, slots=True)
class _SelectedPolynomialDesignDiagnostics:
    """Diagnostics that are needed only after a design has been selected."""

    score: _PolynomialDesignScore
    full_range_maximum: _MaximumPredictedTemperatureUncertainty


def _validated_trace_inputs(
    covariance: _ProspectivePolynomialCovariance,
    moment: _SensitivityWeightedMomentMatrix,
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


def _sensitivity_weighted_trace_objective(
    covariance: _ProspectivePolynomialCovariance,
    moment: _SensitivityWeightedMomentMatrix,
) -> _SensitivityWeightedTraceObjective:
    """Evaluate ``J_T = trace(C_theta M_T)`` with deterministic audit evidence.

    Ranking uses one canonical row-major ``math.fsum`` over the frozen binary64
    matrices. Re-evaluating that exact path must be bit-identical. A deliberately
    different upper-triangle representation is checked only as a numerical
    invariant using the cancellation-aware ULP allowance documented in DESIGN.md;
    that allowance never changes ranking or exact-tie semantics.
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
        repeated_objective = math.fsum(products)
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
    except OverflowError as error:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted I-optimal objective is not finitely representable"
        ) from error

    if repeated_objective != objective:
        raise RTDExperimentDesignError(
            "Canonical sensitivity-weighted trace evaluation is not deterministic"
        )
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
    if objective < 0.0:
        raise RTDExperimentDesignError(
            "Sensitivity-weighted I-optimal objective produced a negative variance"
        )
    if objective < sys.float_info.min and any(
        covariance.covariance_matrix[index][index] > 0.0
        and moment.moment_matrix[index][index] > 0.0
        for index in range(dimension)
    ):
        # trace(C*M) is strictly positive when C is positive semidefinite with
        # a positive diagonal entry where M is positive definite; zero or
        # subnormal results are underflow, not a genuinely certain design.
        raise RTDExperimentDesignError(
            "Sensitivity-weighted I-optimal objective underflowed; the positive "
            "variance is not representable with binary64 precision"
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

    return _SensitivityWeightedTraceObjective(
        objective_variance_c2=objective,
        weighted_rms_standard_uncertainty_c=math.sqrt(objective),
        absolute_product_sum_c2=absolute_sum,
        roundoff_audit_allowance_c2=roundoff_allowance,
        audit_objective_variance_c2=audit_objective,
        audit_difference_c2=audit_difference,
        moment_error_contribution_c2=moment_error_contribution,
        trace_method=_TRACE_METHOD,
        audit_method=_TRACE_AUDIT_METHOD,
    )


def _score_polynomial_design(
    temperatures_c: tuple[float, ...],
    standard_uncertainties_ohms: tuple[float, ...],
    *,
    degree: int,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    moment: _SensitivityWeightedMomentMatrix,
) -> _PolynomialDesignScore:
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
    runs: tuple[_PlanningRun, ...],
    distinct_temperature_count: int,
    moment: _SensitivityWeightedMomentMatrix,
) -> _PolynomialDesignScore:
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

    return _PolynomialDesignScore(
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


def _selected_polynomial_design_diagnostics(
    model: object,
    score: _PolynomialDesignScore,
) -> _SelectedPolynomialDesignDiagnostics:
    """Attach diagnostics that do not participate in design ranking."""

    maximum = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        score.covariance,
        fitted_minimum_temperature_c=score.fitted_minimum_temperature_c,
        fitted_maximum_temperature_c=score.fitted_maximum_temperature_c,
    )
    return _SelectedPolynomialDesignDiagnostics(
        score=score,
        full_range_maximum=maximum,
    )


_RepeatPolicy = Literal["distinct_only", "repeats_allowed"]


@dataclass(frozen=True, slots=True)
class _DesignAssessment:
    """Compact feasibility and criterion evidence for one run multiset."""

    distinct_temperature_count: int
    covers_complete_fitted_range: bool
    scaled_system_condition_number: float | None
    rejection_reason: str | None
    trace: _SensitivityWeightedTraceObjective | None

    @property
    def admissible(self) -> bool:
        return self.trace is not None


@dataclass(frozen=True, slots=True)
class _CandidateComparison:
    candidate: _PlanningRun
    is_repeat: bool
    augmented: _DesignAssessment
    objective_reduction_c2: float | None
    rms_reduction_c: float | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _PlanningAssumptions:
    """Retain the scientific assumptions even if no budget can be solved."""

    degree: int
    repeat_policy: _RepeatPolicy
    nominal_minimum_temperature_c: float
    nominal_maximum_temperature_c: float
    fitted_model_family: Literal["polynomial"] = "polynomial"
    criterion: str = _I_OPTIMAL_CRITERION
    assumptions: tuple[str, ...] = (
        "The objective is first-order mean fitted-curve temperature variance "
        "weighted by operating priority. Zero-weight regions are not optimized.",
        "Resistance observations are conditionally independent given absolute "
        "standard uncertainties. Shared systematic effects can reduce repeat gains.",
        "Reference-temperature uncertainty and model inadequacy are excluded. "
        "One polynomial must be appropriate across all included runs.",
        "For third-party models the caller asserts positive finite sensitivity "
        "and continuity between declared breakpoints. Only evaluated values "
        "are checked.",
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _PlanningEvidence(_PlanningAssumptions):
    """Frozen moments and diagnostics for the selected design."""

    moment: _SensitivityWeightedMomentMatrix
    selected: _SelectedPolynomialDesignDiagnostics


@dataclass(frozen=True, slots=True)
class _NextObservationEvidence(_PlanningEvidence):
    """Frozen request and exhaustive comparison, including inadmissible choices."""

    existing_runs: tuple[_PlanningRun, ...]
    existing_runs_outside_nominal_domain: tuple[_PlanningRun, ...]
    baseline: _DesignAssessment
    comparisons: tuple[_CandidateComparison, ...]


@dataclass(frozen=True, slots=True)
class _NextObservationPlan:
    """All exact minimizers, with diagnostics for the lowest-temperature one."""

    best_candidates: tuple[_PlanningRun, ...]
    evidence: _NextObservationEvidence


def _ordered_planning_runs(runs: Sequence[_PlanningRun]) -> tuple[_PlanningRun, ...]:
    materialized = tuple(runs)
    if not all(isinstance(run, _PlanningRun) for run in materialized):
        raise TypeError("Existing runs and candidates must be _PlanningRun values")
    return tuple(sorted(materialized))


def _validated_planning_candidates(
    model: RTDUncertaintyModel,
    candidates: Sequence[_PlanningRun],
    repeat_policy: _RepeatPolicy,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
) -> tuple[tuple[_PlanningRun, ...], float, float]:
    if repeat_policy not in ("distinct_only", "repeats_allowed"):
        raise ValueError("repeat_policy must be 'distinct_only' or 'repeats_allowed'")
    choices = _ordered_planning_runs(candidates)
    if not choices:
        raise RTDExperimentDesignError("At least one candidate is required")
    if len({run.temperature_c for run in choices}) != len(choices):
        raise RTDExperimentDesignError("Candidate temperatures must be unique")

    nominal_minimum, nominal_maximum = _nominal_domain(
        nominal_minimum_temperature_c, nominal_maximum_temperature_c
    )
    _check_package_range(model, nominal_minimum, nominal_maximum)
    if (
        choices[0].temperature_c < nominal_minimum
        or choices[-1].temperature_c > nominal_maximum
    ):
        raise RTDExperimentDesignError(
            "Every candidate must lie inside the nominal-sensitivity domain"
        )

    return choices, nominal_minimum, nominal_maximum


def _finalize_design(
    score: _PolynomialDesignScore, moment: _SensitivityWeightedMomentMatrix
) -> _SelectedPolynomialDesignDiagnostics:
    """Compute the non-ranking maximum once from the frozen sensitivity pieces."""
    return _SelectedPolynomialDesignDiagnostics(
        score=score,
        full_range_maximum=_maximum_from_pieces(
            score.covariance, moment.analytical_pieces
        ),
    )


def _assess_design(
    moment: _SensitivityWeightedMomentMatrix,
    runs: tuple[_PlanningRun, ...],
    distinct: int,
    *,
    forbidden_repeat: bool = False,
) -> tuple[_DesignAssessment, _PolynomialDesignScore | None]:
    reason = None
    condition = None
    score = None
    if distinct < len(moment.parameter_names):
        reason = "insufficient_distinct_temperatures"
    elif forbidden_repeat:
        reason = "repeat_disallowed"
    else:
        try:
            score = _score_canonical_runs(runs, distinct, moment)
            condition = score.covariance.scaled_system_condition_number
        except _InadmissibleDesign as error:
            # Only rank/conditioning failures disqualify an otherwise eligible
            # design. A failed trace or covariance computation must stop the
            # search rather than silently discard a potential winner.
            condition = error.condition_number
            reason = "rank_deficient" if condition is None else "ill_conditioned"
    return _DesignAssessment(
        distinct_temperature_count=distinct,
        covers_complete_fitted_range=(
            runs[0].temperature_c <= moment.structural_partition_c[0]
            and runs[-1].temperature_c >= moment.structural_partition_c[-1]
        ),
        scaled_system_condition_number=condition,
        rejection_reason=reason,
        trace=score.trace if score is not None else None,
    ), score


def _plan_next_observation(
    model: RTDUncertaintyModel,
    *,
    existing_runs: Sequence[_PlanningRun],
    candidates: Sequence[_PlanningRun],
    repeat_policy: _RepeatPolicy,
    degree: int,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
    priority_intervals: tuple[_OperatingPriorityInterval, ...],
    sensitivity_breakpoints_c: tuple[float, ...] = (),
) -> _NextObservationPlan:
    """Minimize computed J_T over exactly one additional independent run.

    See docs/DESIGN.md (next-observation planning) and docs/REFERENCES.md
    (Atkinson 2015 and NIST 5.1.4, 5.5.2). The exhaustive comparison and
    exact binary64 tie rule are project choices. Repeating this operation
    greedily does not solve the joint multi-run design problem.

    Completed runs contribute only to polynomial information. Retain and flag
    any outside the nominal domain, where dT/dR is never evaluated. The caller
    must justify a common polynomial across the full observation span.
    """

    degree = _validate_degree(degree)
    choices, nominal_minimum, nominal_maximum = _validated_planning_candidates(
        model,
        candidates,
        repeat_policy,
        nominal_minimum_temperature_c,
        nominal_maximum_temperature_c,
    )
    existing = _ordered_planning_runs(existing_runs)
    temperatures = {run.temperature_c for run in existing}
    count = len(temperatures)
    if count < degree:
        raise RTDExperimentDesignError(
            f"Polynomial degree {degree} requires {degree + 1} distinct temperatures. "
            f"With {count} existing, one run leaves a shortfall of {degree - count}"
        )
    if (count == degree or repeat_policy == "distinct_only") and all(
        run.temperature_c in temperatures for run in choices
    ):
        raise RTDExperimentDesignError(
            "A new distinct temperature is required but every candidate is a repeat"
        )

    moment = _sensitivity_weighted_moment_matrix(
        model,
        degree=degree,
        fitted_minimum_temperature_c=fitted_minimum_temperature_c,
        fitted_maximum_temperature_c=fitted_maximum_temperature_c,
        nominal_minimum_temperature_c=nominal_minimum,
        nominal_maximum_temperature_c=nominal_maximum,
        priority_intervals=priority_intervals,
        sensitivity_breakpoints_c=sensitivity_breakpoints_c,
    )

    baseline, _ = _assess_design(moment, existing, count)
    comparisons: list[_CandidateComparison] = []
    best: _PolynomialDesignScore | None = None
    winners: list[_PlanningRun] = []
    for candidate in choices:
        repeat = candidate.temperature_c in temperatures
        index = bisect_left(existing, candidate)
        augmented, score = _assess_design(
            moment,
            existing[:index] + (candidate,) + existing[index:],
            count if repeat else count + 1,
            forbidden_repeat=repeat and repeat_policy == "distinct_only",
        )
        delta_j = delta_rms = None
        if score is not None:
            trace = score.trace
            if baseline.trace is not None:
                # DESIGN.md, Diminishing returns (see docs/REFERENCES.md).
                # An independent row adds positive semidefinite information.
                # Retain the computed changes in J_T and sqrt(J_T) separately,
                # without rounding, clamping, or using either to break ties.
                delta_j, delta_rms = baseline.trace.reductions_to(trace)
            if (
                best is None
                or trace.objective_variance_c2 < best.trace.objective_variance_c2
            ):
                best = score
                winners = [candidate]
            elif trace.objective_variance_c2 == best.trace.objective_variance_c2:
                winners.append(candidate)
        comparisons.append(
            _CandidateComparison(candidate, repeat, augmented, delta_j, delta_rms)
        )

    if best is None:
        raise RTDExperimentDesignError(
            "No candidate yields an identifiable, numerically admissible augmentation"
        )
    return _NextObservationPlan(
        best_candidates=tuple(winners),
        evidence=_NextObservationEvidence(
            degree=degree,
            existing_runs=existing,
            existing_runs_outside_nominal_domain=tuple(
                run
                for run in existing
                if not nominal_minimum <= run.temperature_c <= nominal_maximum
            ),
            repeat_policy=repeat_policy,
            nominal_minimum_temperature_c=nominal_minimum,
            nominal_maximum_temperature_c=nominal_maximum,
            moment=moment,
            baseline=baseline,
            comparisons=tuple(comparisons),
            selected=_finalize_design(best, moment),
        ),
    )


# Resource policy for the private exhaustive search, not a scientific threshold.
# See docs/DESIGN.md for the benchmark envelope and counting rule.
_MAX_COMPLETE_DESIGNS = 20_000


class _CompleteDesignSearchLimitExceeded(RTDExperimentDesignError):
    """The exact structurally eligible count exceeds the search budget."""

    def __init__(self, space: _CompleteDesignSpace, limit: int) -> None:
        self.space = space
        self.limit = limit
        try:
            eligible, raw = str(space.eligible_count), str(space.raw_count)
        except ValueError:
            # Python limits decimal conversion of huge integers. Keep exact
            # counts without changing the interpreter's process-wide limit.
            eligible, raw = hex(space.eligible_count), hex(space.raw_count)
        super().__init__(
            "Exhaustive search not attempted: "
            f"{eligible} structurally eligible designs "
            f"({raw} raw) exceed the limit of {limit}"
        )


class _NoAdmissibleCompleteDesign(RTDExperimentDesignError):
    """Every structurally eligible design failed the fitter's QR guardrails."""


@dataclass(frozen=True, slots=True)
class _CompleteDesignEvidence(_PlanningEvidence):
    """Complete request and bounded evidence of a globally solved search."""

    candidates: tuple[_PlanningRun, ...]
    space: _CompleteDesignSpace
    search_limit: int
    admissible_count: int
    rank_deficient_count: int
    ill_conditioned_count: int
    exact_tie_count: int
    next_distinct_objective_variance_c2: float | None
    search_method: Literal["exhaustive"] = "exhaustive"
    status: Literal["globally_solved"] = "globally_solved"


@dataclass(frozen=True, slots=True)
class _CompleteDesignPlan:
    """The lexicographically first minimizer, in display order only."""

    runs: tuple[_PlanningRun, ...]
    evidence: _CompleteDesignEvidence


def _plan_complete_design(
    model: RTDUncertaintyModel,
    *,
    candidates: Sequence[_PlanningRun],
    run_count: int,
    repeat_policy: _RepeatPolicy,
    degree: int,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
    priority_intervals: tuple[_OperatingPriorityInterval, ...],
    sensitivity_breakpoints_c: tuple[float, ...] = (),
) -> _CompleteDesignPlan:
    """Jointly minimize the computed J_T over the finite admissible run multisets.

    See docs/DESIGN.md (Exhaustive complete-design search) and docs/REFERENCES.md
    (Atkinson 2015 and NIST 5.5.2.1). Exhaustive search, strict binary64 ordering
    and the resource ceiling are project policies. No intermediate design is
    fixed by a greedy decision, and the returned tuple implies no run order.
    """
    profile = _plan_run_budget_profile(
        model,
        candidates=candidates,
        minimum_run_count=run_count,
        maximum_run_count=run_count,
        repeat_policy=repeat_policy,
        degree=degree,
        fitted_minimum_temperature_c=fitted_minimum_temperature_c,
        fitted_maximum_temperature_c=fitted_maximum_temperature_c,
        nominal_minimum_temperature_c=nominal_minimum_temperature_c,
        nominal_maximum_temperature_c=nominal_maximum_temperature_c,
        priority_intervals=priority_intervals,
        sensitivity_breakpoints_c=sensitivity_breakpoints_c,
    )
    row = profile.rows[0]
    if row.status == "search_limit_exceeded":
        raise _CompleteDesignSearchLimitExceeded(row.space, profile.search_limit)
    if row.plan is None:
        raise _NoAdmissibleCompleteDesign(
            f"No numerically admissible design among {row.space.eligible_count} "
            f"eligible designs ({row.rank_deficient_count} rank deficient, "
            f"{row.ill_conditioned_count} ill-conditioned)"
        )
    return row.plan


# Two independently computed objectives, each with a 5e-7 relative regression
# envelope. See DESIGN.md (Deterministic floating-point ordering and ties).
_BUDGET_RELATIVE_ALLOWANCE = 1.0e-6


@dataclass(frozen=True, slots=True)
class _RunBudgetRow:
    """One budget, or the first over-limit budget of a proven over-limit tail."""

    space: _CompleteDesignSpace
    status: Literal["globally_solved", "search_limit_exceeded", "no_admissible_design"]
    plan: _CompleteDesignPlan | None = None
    rank_deficient_count: int = 0
    ill_conditioned_count: int = 0
    objective_reduction_c2: float | None = None
    rms_reduction_c: float | None = None
    blocked_extension_run_counts: tuple[int, ...] = ()
    search_limit_through_run_count: int | None = None

    @property
    def run_count(self) -> int:
        return self.space.run_count


@dataclass(frozen=True, slots=True)
class _RunBudgetProfile(_PlanningAssumptions):
    """Independent exact-budget searches with a single frozen planning criterion."""

    rows: tuple[_RunBudgetRow, ...]
    minimum_run_count: int
    maximum_run_count: int
    candidates: tuple[_PlanningRun, ...]
    fitted_minimum_temperature_c: float
    fitted_maximum_temperature_c: float
    priority_intervals: tuple[_OperatingPriorityInterval, ...]
    sensitivity_breakpoints_c: tuple[float, ...]
    moment: _SensitivityWeightedMomentMatrix | None
    search_limit: int
    relative_monotonicity_allowance: float = _BUDGET_RELATIVE_ALLOWANCE


@dataclass(slots=True)
class _BudgetOptimum:
    """Temporary audit state. The result retains only the canonical winner."""

    run_count: int
    trace: _SensitivityWeightedTraceObjective
    winners: list[tuple[int, ...]]


def _check_budget_increases(
    previous: list[_BudgetOptimum],
    space: _CompleteDesignSpace,
    repeat_policy: _RepeatPolicy,
    objective: float,
    rejected: set[tuple[int, ...]],
) -> tuple[int, ...]:
    """Check even nonadjacent budgets against the same frozen criterion.

    DESIGN.md, Diminishing returns, and REFERENCES.md (Higham). An independent
    row adds positive semidefinite information, so any admissible extension of
    any earlier optimum suffices to bound the new minimum. The fitter's QR
    guard can exclude every such extension. Verify that exception using the
    actual rejected tuples, without a second QR solve or a greedy search.
    """
    blocked: list[int] = []
    for earlier in previous:
        increase = objective - earlier.trace.objective_variance_c2
        if increase <= _BUDGET_RELATIVE_ALLOWANCE * objective:
            continue
        extra = space.run_count - earlier.run_count
        candidates = range(space.candidate_count)
        for winner in earlier.winners:
            additions: Iterator[tuple[int, ...]]
            if repeat_policy == "repeats_allowed":
                additions = combinations_with_replacement(candidates, extra)
            else:
                used = set(winner)
                additions = combinations(
                    (i for i in candidates if i not in used), extra
                )
            for addition in additions:
                if tuple(sorted(winner + addition)) not in rejected:
                    raise RTDExperimentDesignError(
                        "Budget monotonicity invariant failed between "
                        f"{earlier.run_count} and {space.run_count} runs despite "
                        "an admissible extension"
                    )
        blocked.append(earlier.run_count)
    return tuple(blocked)


def _search_complete_design(
    space: _CompleteDesignSpace,
    choices: tuple[_PlanningRun, ...],
    repeat_policy: _RepeatPolicy,
    nominal_minimum: float,
    nominal_maximum: float,
    moment: _SensitivityWeightedMomentMatrix,
    previous: list[_BudgetOptimum] | None,
) -> _RunBudgetRow:
    """Solve one budget independently. Earlier optima only audit the result."""
    best: _PolynomialDesignScore | None = None
    winners: list[tuple[int, ...]] = []
    rejected: set[tuple[int, ...]] = set()
    runner_up: float | None = None
    admissible = rank_deficient = ill_conditioned = ties = 0
    for indices, distinct in space.designs():
        runs = tuple(choices[i] for i in indices)
        try:
            score = _score_canonical_runs(runs, distinct, moment)
        except _InadmissibleDesign as error:
            # Only QR rejections exclude a design. Arithmetic or audit errors
            # must abort the search because they could hide a better score.
            if previous:
                rejected.add(indices)
            if error.condition_number is None:
                rank_deficient += 1
            else:
                ill_conditioned += 1
            continue
        admissible += 1
        objective = score.trace.objective_variance_c2
        if best is None or objective < best.trace.objective_variance_c2:
            if best is not None:
                runner_up = best.trace.objective_variance_c2
            best, winners, ties = score, [indices], 1
        elif objective == best.trace.objective_variance_c2:
            # Enumeration is lexicographic, so the first minimizer remains canonical.
            ties += 1
            if previous is not None:
                winners.append(indices)
        elif runner_up is None or objective < runner_up:
            runner_up = objective

    if admissible + rank_deficient + ill_conditioned != space.eligible_count:
        raise RTDExperimentDesignError(
            "Enumeration disagrees with structural preflight"
        )
    if best is None:
        return _RunBudgetRow(
            space=space,
            status="no_admissible_design",
            rank_deficient_count=rank_deficient,
            ill_conditioned_count=ill_conditioned,
        )

    plan = _CompleteDesignPlan(
        runs=tuple(choices[i] for i in winners[0]),
        evidence=_CompleteDesignEvidence(
            degree=len(moment.parameter_names) - 1,
            candidates=choices,
            repeat_policy=repeat_policy,
            nominal_minimum_temperature_c=nominal_minimum,
            nominal_maximum_temperature_c=nominal_maximum,
            moment=moment,
            selected=_finalize_design(best, moment),
            space=space,
            search_limit=_MAX_COMPLETE_DESIGNS,
            admissible_count=admissible,
            rank_deficient_count=rank_deficient,
            ill_conditioned_count=ill_conditioned,
            exact_tie_count=ties,
            next_distinct_objective_variance_c2=runner_up,
        ),
    )
    delta_j = delta_rms = None
    blocked: tuple[int, ...] = ()
    if previous is not None:
        trace = best.trace
        blocked = _check_budget_increases(
            previous, space, repeat_policy, trace.objective_variance_c2, rejected
        )
        # DESIGN.md, Diminishing returns. Only consecutive solved budgets
        # define a one-run reduction. Preserve plateaus and signed differences.
        if previous and previous[-1].run_count == space.run_count - 1:
            delta_j, delta_rms = previous[-1].trace.reductions_to(trace)
        previous.append(_BudgetOptimum(space.run_count, trace, winners))

    return _RunBudgetRow(
        space=space,
        status="globally_solved",
        plan=plan,
        rank_deficient_count=rank_deficient,
        ill_conditioned_count=ill_conditioned,
        objective_reduction_c2=delta_j,
        rms_reduction_c=delta_rms,
        blocked_extension_run_counts=blocked,
    )


def _plan_run_budget_profile(
    model: RTDUncertaintyModel,
    *,
    candidates: Sequence[_PlanningRun],
    minimum_run_count: int,
    maximum_run_count: int,
    repeat_policy: _RepeatPolicy,
    degree: int,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
    nominal_minimum_temperature_c: float,
    nominal_maximum_temperature_c: float,
    priority_intervals: tuple[_OperatingPriorityInterval, ...],
    sensitivity_breakpoints_c: tuple[float, ...] = (),
) -> _RunBudgetProfile:
    """Optimize each exact run count in the inclusive, structurally feasible range.

    See DESIGN.md (Diminishing returns and Exhaustive complete-design search).
    Apply the same limit separately to each budget. Never skip later distinct
    designs after a gap. With repeats, a single over-limit row certifies the
    remaining interval by monotonicity of the positive allocation counts.
    """
    degree = _validate_degree(degree)
    choices, nominal_minimum, nominal_maximum = _validated_planning_candidates(
        model,
        candidates,
        repeat_policy,
        nominal_minimum_temperature_c,
        nominal_maximum_temperature_c,
    )
    lower, upper, _ = _fitted_range(
        fitted_minimum_temperature_c, fitted_maximum_temperature_c
    )
    for count in (minimum_run_count, maximum_run_count):
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("Run count must be an integer")
    if minimum_run_count > maximum_run_count:
        raise ValueError("Minimum run count cannot exceed maximum run count")
    if repeat_policy == "distinct_only" and maximum_run_count > len(choices):
        raise RTDExperimentDesignError(
            "Run count cannot exceed the candidate count under distinct_only"
        )

    temperatures = tuple(run.temperature_c for run in choices)
    rows: list[_RunBudgetRow] = []
    previous: list[_BudgetOptimum] | None = (
        [] if minimum_run_count < maximum_run_count else None
    )
    moment = None
    for count in range(minimum_run_count, maximum_run_count + 1):
        space = _complete_design_space(
            temperatures,
            run_count=count,
            degree=degree,
            repeats_allowed=repeat_policy == "repeats_allowed",
            fitted_minimum_temperature_c=lower,
            fitted_maximum_temperature_c=upper,
        )
        if space.eligible_count > _MAX_COMPLETE_DESIGNS:
            tail = repeat_policy == "repeats_allowed"
            rows.append(
                _RunBudgetRow(
                    space=space,
                    status="search_limit_exceeded",
                    search_limit_through_run_count=maximum_run_count if tail else count,
                )
            )
            if tail:
                break
            continue

        if moment is None:
            moment = _sensitivity_weighted_moment_matrix(
                model,
                degree=degree,
                fitted_minimum_temperature_c=lower,
                fitted_maximum_temperature_c=upper,
                nominal_minimum_temperature_c=nominal_minimum,
                nominal_maximum_temperature_c=nominal_maximum,
                priority_intervals=priority_intervals,
                sensitivity_breakpoints_c=sensitivity_breakpoints_c,
            )
        rows.append(
            _search_complete_design(
                space,
                choices,
                repeat_policy,
                nominal_minimum,
                nominal_maximum,
                moment,
                previous,
            )
        )

    # If every budget exceeded the limit, freeze the inputs without evaluating
    # the nominal model. Otherwise reuse the validated quadrature inputs.
    if moment is None:
        priorities = _validated_priority_partition(
            priority_intervals,
            fitted_minimum_temperature_c=lower,
            fitted_maximum_temperature_c=upper,
        )
        breakpoints = _validated_sensitivity_breakpoints(
            sensitivity_breakpoints_c,
            nominal_minimum_temperature_c=nominal_minimum,
            nominal_maximum_temperature_c=nominal_maximum,
        )
    else:
        priorities = moment.priority_intervals
        breakpoints = moment.sensitivity_breakpoints_c
    return _RunBudgetProfile(
        rows=tuple(rows),
        minimum_run_count=minimum_run_count,
        maximum_run_count=maximum_run_count,
        candidates=choices,
        degree=degree,
        repeat_policy=repeat_policy,
        fitted_minimum_temperature_c=lower,
        fitted_maximum_temperature_c=upper,
        nominal_minimum_temperature_c=nominal_minimum,
        nominal_maximum_temperature_c=nominal_maximum,
        priority_intervals=priorities,
        sensitivity_breakpoints_c=breakpoints,
        moment=moment,
        search_limit=_MAX_COMPLETE_DESIGNS,
    )
