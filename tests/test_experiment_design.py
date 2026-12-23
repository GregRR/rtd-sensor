# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import combinations, combinations_with_replacement
from types import ModuleType
from unittest.mock import Mock

import pytest

import rtd_sensor._experiment_design as _numerics
from rtd_sensor import _curves, _models, catalog, exceptions, experiment_design, pt100
from rtd_sensor._design_space import CompleteDesignSpace, _complete_design_space
from rtd_sensor._experiment_design import (
    _full_range_maximum_predicted_temperature_uncertainty,
    _prospective_polynomial_covariance,
    _score_polynomial_design,
    _selected_polynomial_design_diagnostics,
    _sensitivity_weighted_moment_matrix,
    _sensitivity_weighted_trace_objective,
    _stationary_roots_in_interval,
)
from rtd_sensor._protocols import RTDUncertaintyModel
from rtd_sensor.exceptions import RTDExperimentDesignError, RTDFitError
from rtd_sensor.experiment_design import (
    CalibrationRun,
    OperatingPriorityInterval,
    PolynomialDesignRequest,
    ProspectivePolynomialCovariance,
    plan_complete_design,
    plan_next_observation,
    plan_run_budget_profile,
)
from rtd_sensor.fitting import (
    CalibrationObservation,
    _householder_qr_upper,
    fit_polynomial,
)
from rtd_sensor.models import (
    IEC60751RTDModel,
    PiecewisePolynomialRTDModel,
    PiecewisePolynomialSegment,
    PolynomialRTDModel,
    TabulatedRTDModel,
    TabulatedRTDPoint,
)


def _power_series_variance(
    covariance: tuple[tuple[float, ...], ...],
    *,
    temperature_c: float,
    reference_temperature_c: float,
) -> float:
    x = temperature_c - reference_temperature_c
    basis = [1.0]
    for _ in range(len(covariance) - 1):
        basis.append(basis[-1] * x)
    return math.fsum(
        covariance[row][column] * basis[row] * basis[column]
        for row in range(len(covariance))
        for column in range(len(covariance))
    )


def test_prospective_covariance_matches_fitter_when_reference_basis_matches() -> None:
    temperatures = (-50.0, 0.0, 40.0, 100.0, 180.0)
    uncertainties = (0.01, 0.02, 0.015, 0.03, 0.018)

    def resistance(temperature_c: float) -> float:
        return (
            100.0
            + 0.39 * temperature_c
            + 1.0e-4 * temperature_c**2
            - 2.0e-7 * temperature_c**3
        )

    fit = fit_polynomial(
        tuple(
            CalibrationObservation(
                temperature_c,
                resistance(temperature_c),
                standard_uncertainty_ohms=uncertainty,
            )
            for temperature_c, uncertainty in zip(
                temperatures,
                uncertainties,
                strict=True,
            )
        ),
        degree=3,
    )
    fit_covariance = fit.evidence.parameter_covariance
    assert fit_covariance is not None

    prospective = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=3,
        planning_reference_temperature_c=65.0,
    )

    # Prospective planning uses no response values, but when the fixed planning
    # basis matches fit_polynomial()'s declared-range basis, it must reproduce the
    # same absolute-uncertainty information covariance exactly.
    assert prospective.covariance_matrix == fit_covariance.covariance_matrix
    assert prospective.reference_temperature_c == fit.model.reference_temperature_c
    assert (
        prospective.scaled_system_condition_number
        == fit.evidence.scaled_system_condition_number
    )
    assert prospective.conditioning_method == fit.evidence.conditioning_method
    assert prospective.solver == fit.evidence.solver


def test_prospective_covariance_can_use_fixed_basis_before_design_spans_range() -> None:
    temperatures = (0.0, 20.0, 40.0)
    uncertainties = (0.01, 0.015, 0.02)

    fixed_basis = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=2,
        planning_reference_temperature_c=50.0,
    )
    candidate_midpoint_basis = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=2,
        planning_reference_temperature_c=20.0,
    )

    assert fixed_basis.reference_temperature_c == 50.0
    assert fixed_basis.scaled_temperature_center_c == 20.0

    for temperature_c in (-10.0, 0.0, 25.0, 50.0, 80.0):
        fixed_variance = _power_series_variance(
            fixed_basis.covariance_matrix,
            temperature_c=temperature_c,
            reference_temperature_c=fixed_basis.reference_temperature_c,
        )
        midpoint_variance = _power_series_variance(
            candidate_midpoint_basis.covariance_matrix,
            temperature_c=temperature_c,
            reference_temperature_c=candidate_midpoint_basis.reference_temperature_c,
        )
        assert fixed_variance == pytest.approx(midpoint_variance, rel=2.0e-13)


def test_prospective_covariance_canonicalizes_run_order_before_qr() -> None:
    temperatures = (-80.0, -20.0, 0.0, 40.0, 40.0, 100.0, 160.0)
    uncertainties = (0.012, 0.02, 0.01, 0.024, 0.018, 0.015, 0.025)

    forward = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=3,
        planning_reference_temperature_c=40.0,
    )
    reverse = _prospective_polynomial_covariance(
        tuple(reversed(temperatures)),
        tuple(reversed(uncertainties)),
        degree=3,
        planning_reference_temperature_c=40.0,
    )

    assert reverse == forward


def test_prospective_covariance_rejects_insufficient_distinct_temperatures() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="requires at least 3 distinct prospective calibration temperatures",
    ):
        _prospective_polynomial_covariance(
            (0.0, 0.0, 100.0),
            (0.01, 0.01, 0.02),
            degree=2,
            planning_reference_temperature_c=50.0,
        )


def test_prospective_covariance_rejects_unrepresentable_uncertainty_range() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="unrepresentable inverse-variance weighting range",
    ):
        _prospective_polynomial_covariance(
            (0.0, 50.0, 100.0),
            (1.0e-200, 1.0, 1.0),
            degree=2,
            planning_reference_temperature_c=50.0,
        )


def test_prospective_covariance_rejects_unrepresentable_common_scale() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="unrepresentable covariance scale",
    ):
        _prospective_polynomial_covariance(
            (0.0, 50.0, 100.0),
            (1.0e-200, 1.0e-200, 1.0e-200),
            degree=2,
            planning_reference_temperature_c=50.0,
        )


def _decimal_inverse(matrix: list[list[Decimal]]) -> list[list[Decimal]]:
    """Invert a small matrix independently with high-precision Gauss-Jordan."""

    size = len(matrix)
    augmented = [
        row[:]
        + [Decimal(1) if row_index == column else Decimal(0) for column in range(size)]
        for row_index, row in enumerate(matrix)
    ]

    for column in range(size):
        pivot = max(
            range(column, size),
            key=lambda row_index: abs(augmented[row_index][column]),
        )
        if pivot != column:
            augmented[column], augmented[pivot] = augmented[pivot], augmented[column]

        pivot_value = augmented[column][column]
        assert pivot_value != 0
        for entry in range(2 * size):
            augmented[column][entry] /= pivot_value

        for row_index in range(size):
            if row_index == column:
                continue
            factor = augmented[row_index][column]
            if factor == 0:
                continue
            for entry in range(2 * size):
                augmented[row_index][entry] -= factor * augmented[column][entry]

    return [row[size:] for row in augmented]


def _decimal_power(base: Decimal, exponent: int) -> Decimal:
    """Raise a Decimal to a nonnegative integer power, including ``0**0``."""

    return Decimal(1) if exponent == 0 else base**exponent


def _decimal_degree_12_reference(
    temperatures: tuple[float, ...],
    uncertainties: tuple[float, ...],
    *,
    reference_temperature_c: float,
    operating_half_range_c: float,
) -> tuple[list[list[Decimal]], Decimal]:
    """Return an independent high-precision covariance and closed-form ``J_T``.

    This reference intentionally does not use the production QR, triangular inverse,
    covariance transform, or trace helper. It starts from the exact binary64 inputs,
    builds the absolute inverse-variance information matrix directly in high
    precision, inverts it with Gauss-Jordan, applies the analytical affine basis
    transform with ``Decimal``, and evaluates a closed-form
    uniform/constant-sensitivity I-optimal moment matrix.
    """

    degree = 12
    size = degree + 1
    decimal_temperatures = tuple(Decimal.from_float(value) for value in temperatures)
    decimal_uncertainties = tuple(Decimal.from_float(value) for value in uncertainties)
    observed_minimum = min(decimal_temperatures)
    observed_maximum = max(decimal_temperatures)
    scaled_center = (observed_minimum + observed_maximum) / Decimal(2)
    scaled_half_range = (observed_maximum - observed_minimum) / Decimal(2)
    scaled_temperatures = tuple(
        (temperature - scaled_center) / scaled_half_range
        for temperature in decimal_temperatures
    )

    information = [
        [
            sum(
                (
                    _decimal_power(scaled_temperature, row + column)
                    / (uncertainty * uncertainty)
                    for scaled_temperature, uncertainty in zip(
                        scaled_temperatures,
                        decimal_uncertainties,
                        strict=True,
                    )
                ),
                Decimal(0),
            )
            for column in range(size)
        ]
        for row in range(size)
    ]
    scaled_covariance = _decimal_inverse(information)

    reference = Decimal.from_float(reference_temperature_c)
    alpha = (reference - scaled_center) / scaled_half_range
    beta = Decimal(1) / scaled_half_range
    transform = [[Decimal(0) for _ in range(size)] for _ in range(size)]
    for scaled_power in range(size):
        for shifted_power in range(scaled_power + 1):
            transform[shifted_power][scaled_power] = (
                Decimal(math.comb(scaled_power, shifted_power))
                * _decimal_power(alpha, scaled_power - shifted_power)
                * _decimal_power(beta, shifted_power)
            )

    left_product = [
        [
            sum(
                (
                    transform[row][inner] * scaled_covariance[inner][column]
                    for inner in range(size)
                ),
                Decimal(0),
            )
            for column in range(size)
        ]
        for row in range(size)
    ]
    covariance = [
        [
            sum(
                (
                    left_product[row][inner] * transform[column][inner]
                    for inner in range(size)
                ),
                Decimal(0),
            )
            for column in range(size)
        ]
        for row in range(size)
    ]

    # For uniform priority and constant s(T)=1 over a range centered on the
    # planning reference, M_ij is the normalized even power moment:
    #     M_ij = H^(i+j)/(i+j+1) for even i+j, otherwise 0.
    # This is the closed-form version of DESIGN.md's sensitivity-weighted moment
    # matrix and avoids using the not-yet-implemented quadrature path in this test.
    half_range = Decimal.from_float(operating_half_range_c)
    moment = [[Decimal(0) for _ in range(size)] for _ in range(size)]
    for row in range(size):
        for column in range(size):
            power = row + column
            if power % 2 == 0:
                moment[row][column] = _decimal_power(half_range, power) / Decimal(
                    power + 1
                )

    objective = sum(
        (
            covariance[row][column] * moment[column][row]
            for row in range(size)
            for column in range(size)
        ),
        Decimal(0),
    )
    return covariance, objective


def _uniform_constant_sensitivity_moment_matrix(
    *,
    size: int,
    operating_half_range_c: float,
) -> tuple[tuple[float, ...], ...]:
    return tuple(
        tuple(
            (
                operating_half_range_c ** (row + column) / (row + column + 1)
                if (row + column) % 2 == 0
                else 0.0
            )
            for column in range(size)
        )
        for row in range(size)
    )


def _uniform_objective(
    covariance: tuple[tuple[float, ...], ...],
    *,
    operating_half_range_c: float,
) -> float:
    moment_matrix = _uniform_constant_sensitivity_moment_matrix(
        size=len(covariance),
        operating_half_range_c=operating_half_range_c,
    )
    return math.fsum(
        covariance[row][column] * moment_matrix[column][row]
        for row in range(len(covariance))
        for column in range(len(covariance))
    )


def _maximum_relative_covariance_error(
    actual: tuple[tuple[float, ...], ...],
    expected: list[list[Decimal]],
) -> float:
    maximum_relative_error = 0.0
    for row in range(len(actual)):
        for column in range(len(actual)):
            expected_value = expected[row][column]
            actual_value = Decimal.from_float(actual[row][column])
            assert expected_value != 0
            maximum_relative_error = max(
                maximum_relative_error,
                float(abs((actual_value - expected_value) / expected_value)),
            )
    return maximum_relative_error


def _relative_objective_error(actual: float, expected: Decimal) -> float:
    return float(abs((Decimal.from_float(actual) - expected) / expected))


def _near_guardrail_temperatures(close_temperature_c: float) -> tuple[float, ...]:
    return (
        -1.0,
        -0.8,
        -0.6,
        -0.4,
        -0.2,
        0.0,
        close_temperature_c,
        0.2,
        0.4,
        0.6,
        0.8,
        0.9,
        1.0,
    )


def test_degree_12_covariance_and_objective_against_high_precision_reference() -> None:
    temperatures = (
        -120.0,
        -105.0,
        -90.0,
        -72.0,
        -55.0,
        -37.0,
        -18.0,
        0.0,
        19.0,
        39.0,
        60.0,
        82.0,
        105.0,
        129.0,
        154.0,
        180.0,
        207.0,
    )
    uncertainties = (
        0.008,
        0.011,
        0.009,
        0.014,
        0.010,
        0.016,
        0.012,
        0.018,
        0.013,
        0.021,
        0.015,
        0.024,
        0.017,
        0.027,
        0.019,
        0.030,
        0.022,
    )
    planning_reference_temperature_c = 40.0
    operating_half_range_c = 140.0

    prospective = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=12,
        planning_reference_temperature_c=planning_reference_temperature_c,
    )

    with localcontext() as context:
        context.prec = 110
        reference_covariance, reference_objective = _decimal_degree_12_reference(
            temperatures,
            uncertainties,
            reference_temperature_c=planning_reference_temperature_c,
            operating_half_range_c=operating_half_range_c,
        )

    maximum_relative_covariance_error = _maximum_relative_covariance_error(
        prospective.covariance_matrix,
        reference_covariance,
    )
    computed_objective = _uniform_objective(
        prospective.covariance_matrix,
        operating_half_range_c=operating_half_range_c,
    )
    relative_objective_error = _relative_objective_error(
        computed_objective,
        reference_objective,
    )

    # This well-conditioned fixture establishes the ordinary degree-12 empirical
    # envelope required by the 0.9 design review. On the reviewed fixture the
    # current binary64 path is about 2.3e-11 relative in covariance and 2.9e-11 in
    # J_T. A 5e-10 regression ceiling preserves substantial margin over those
    # measured values while still detecting errors on the scale of the previously
    # observed ~1.9e-10 point-coefficient recentering result. It is a numerical
    # regression envelope, never an optimization tie/equivalence threshold.
    assert maximum_relative_covariance_error < 5.0e-10
    assert relative_objective_error < 5.0e-10


def test_degree_12_covariance_and_objective_near_conditioning_guardrail() -> None:
    temperatures = _near_guardrail_temperatures(2.5e-6)
    uncertainties = (0.01,) * 13
    planning_reference_temperature_c = 5.0
    operating_half_range_c = 6.0

    prospective = _prospective_polynomial_covariance(
        temperatures,
        uncertainties,
        degree=12,
        planning_reference_temperature_c=planning_reference_temperature_c,
    )

    # The candidate QR basis is centered near zero, while the fixed planning basis
    # is centered far outside the candidate span. The design is also deliberately
    # close to the existing 1e10 Householder-R conditioning guardrail.
    assert (
        0.9 * prospective.scaled_system_condition_limit
        < prospective.scaled_system_condition_number
        < prospective.scaled_system_condition_limit
    )

    with localcontext() as context:
        context.prec = 160
        reference_covariance, reference_objective = _decimal_degree_12_reference(
            temperatures,
            uncertainties,
            reference_temperature_c=planning_reference_temperature_c,
            operating_half_range_c=operating_half_range_c,
        )

    maximum_relative_covariance_error = _maximum_relative_covariance_error(
        prospective.covariance_matrix,
        reference_covariance,
    )
    computed_objective = _uniform_objective(
        prospective.covariance_matrix,
        operating_half_range_c=operating_half_range_c,
    )
    relative_objective_error = _relative_objective_error(
        computed_objective,
        reference_objective,
    )

    # On this reviewed near-guardrail fixture the current path is about 4.1e-8
    # relative in both covariance and J_T. The 5e-7 regression ceiling keeps
    # more than an order of magnitude of margin. This is empirical implementation
    # validation, not a scientific equivalence or optimization-tie threshold.
    assert maximum_relative_covariance_error < 5.0e-7
    assert relative_objective_error < 5.0e-7


def test_degree_12_close_scores_are_characterized_without_fuzzy_tie() -> None:
    uncertainties = (0.01,) * 13
    planning_reference_temperature_c = 5.0
    operating_half_range_c = 6.0
    first_temperatures = _near_guardrail_temperatures(2.5e-6)
    second_temperatures = _near_guardrail_temperatures(2.5000001e-6)

    first = _prospective_polynomial_covariance(
        first_temperatures,
        uncertainties,
        degree=12,
        planning_reference_temperature_c=planning_reference_temperature_c,
    )
    second = _prospective_polynomial_covariance(
        second_temperatures,
        uncertainties,
        degree=12,
        planning_reference_temperature_c=planning_reference_temperature_c,
    )
    first_objective = _uniform_objective(
        first.covariance_matrix,
        operating_half_range_c=operating_half_range_c,
    )
    second_objective = _uniform_objective(
        second.covariance_matrix,
        operating_half_range_c=operating_half_range_c,
    )

    with localcontext() as context:
        context.prec = 160
        _, first_reference = _decimal_degree_12_reference(
            first_temperatures,
            uncertainties,
            reference_temperature_c=planning_reference_temperature_c,
            operating_half_range_c=operating_half_range_c,
        )
        _, second_reference = _decimal_degree_12_reference(
            second_temperatures,
            uncertainties,
            reference_temperature_c=planning_reference_temperature_c,
            operating_half_range_c=operating_half_range_c,
        )

    first_error = _relative_objective_error(first_objective, first_reference)
    second_error = _relative_objective_error(second_objective, second_reference)
    reference_relative_separation = float(
        abs(second_reference - first_reference) / first_reference
    )

    # The independent objectives differ by only about 8e-8 relative, inside the
    # near-guardrail numerical regression envelope. The production values remain
    # strict binary64 scores; this study deliberately does not turn the measured
    # accuracy envelope into an isclose/fuzzy-tie rule or require that such a close
    # real-arithmetic ordering be resolved scientifically.
    assert 0.0 < reference_relative_separation < 5.0e-7
    assert first_error < 5.0e-7
    assert second_error < 5.0e-7


class _ConstantSensitivityModel:
    def __init__(self, sensitivity_celsius_per_ohm: float) -> None:
        self.sensitivity_celsius_per_ohm = sensitivity_celsius_per_ohm
        self.evaluated_temperatures: list[float] = []

    def resistance_to_celsius(self, resistance_ohms: float) -> float:
        return resistance_ohms

    def temperature_sensitivity_celsius_per_ohm(
        self,
        temperature_c: float,
    ) -> float:
        self.evaluated_temperatures.append(temperature_c)
        return self.sensitivity_celsius_per_ohm


class _OscillatorySensitivityModel(_ConstantSensitivityModel):
    def temperature_sensitivity_celsius_per_ohm(
        self,
        temperature_c: float,
    ) -> float:
        self.evaluated_temperatures.append(temperature_c)
        return 1.0 + 0.4 * math.sin(1000.0 * temperature_c)


def _piecewise_constant_sensitivity_moment(
    intervals: tuple[tuple[float, float, float, float], ...],
    *,
    degree: int,
    reference_temperature_c: float,
) -> tuple[tuple[float, ...], ...]:
    normalization = math.fsum(
        weight * (upper - lower) for lower, upper, weight, _ in intervals
    )
    rows: list[tuple[float, ...]] = []
    for row in range(degree + 1):
        values: list[float] = []
        for column in range(degree + 1):
            power = row + column
            numerator = math.fsum(
                weight
                * sensitivity
                * sensitivity
                * (
                    (upper - reference_temperature_c) ** (power + 1)
                    - (lower - reference_temperature_c) ** (power + 1)
                )
                / (power + 1)
                for lower, upper, weight, sensitivity in intervals
            )
            values.append(numerator / normalization)
        rows.append(tuple(values))
    return tuple(rows)


def test_moment_matrix_matches_closed_form_degree_12_constant_sensitivity() -> None:
    model = _ConstantSensitivityModel(0.25)
    result = _sensitivity_weighted_moment_matrix(
        model,
        degree=12,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-2.0,
        fitted_maximum_temperature_c=2.0,
        nominal_minimum_temperature_c=-2.0,
        nominal_maximum_temperature_c=2.0,
        priority_intervals=(OperatingPriorityInterval(-2.0, 2.0, 3.0),),
    )
    expected = _piecewise_constant_sensitivity_moment(
        ((-2.0, 2.0, 3.0, 0.25),),
        degree=12,
        reference_temperature_c=0.0,
    )

    for actual_row, expected_row in zip(
        result.moment_matrix,
        expected,
        strict=True,
    ):
        assert actual_row == pytest.approx(expected_row, rel=2.0e-14, abs=1.0e-15)

    assert result.integration_method == "adaptive_gauss_kronrod_15_31"
    assert result.relative_error_target == 1.0e-12
    assert result.priority_normalization_c == 12.0
    assert result.structural_partition_c == (-2.0, 2.0)
    assert result.accepted_subinterval_count == 1
    assert result.sensitivity_evaluation_count == 31
    assert result.adaptive_subdivision_occurred is False
    assert result.parameter_names == tuple(f"a{power}" for power in range(13))
    assert result.moment_matrix == tuple(
        tuple(result.moment_matrix[column][row] for column in range(13))
        for row in range(13)
    )


def test_moment_matrix_tabulated_breakpoint_matches_analytic_piecewise_result() -> None:
    from rtd_sensor._experiment_design import (
        OperatingPriorityInterval,
        _sensitivity_weighted_moment_matrix,
    )

    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-10.0, resistance_ohms=90.0),
            TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
            TabulatedRTDPoint(temperature_c=20.0, resistance_ohms=140.0),
        )
    )
    result = _sensitivity_weighted_moment_matrix(
        model,
        degree=3,
        planning_reference_temperature_c=5.0,
        fitted_minimum_temperature_c=-10.0,
        fitted_maximum_temperature_c=20.0,
        nominal_minimum_temperature_c=-10.0,
        nominal_maximum_temperature_c=20.0,
        priority_intervals=(OperatingPriorityInterval(-10.0, 20.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )
    expected = _piecewise_constant_sensitivity_moment(
        (
            (-10.0, 0.0, 1.0, 1.0),
            (0.0, 20.0, 1.0, 0.5),
        ),
        degree=3,
        reference_temperature_c=5.0,
    )

    for actual_row, expected_row in zip(
        result.moment_matrix,
        expected,
        strict=True,
    ):
        assert actual_row == pytest.approx(expected_row, rel=2.0e-14, abs=1.0e-13)
    assert result.structural_partition_c == (-10.0, 0.0, 20.0)
    assert result.accepted_subinterval_count == 2
    assert result.sensitivity_evaluation_count == 62
    assert result.adaptive_subdivision_occurred is False


def test_moment_matrix_priority_scale_and_split_are_invariant() -> None:
    model = _ConstantSensitivityModel(0.4)
    unsplit = _sensitivity_weighted_moment_matrix(
        model,
        degree=4,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-5.0,
        fitted_maximum_temperature_c=5.0,
        nominal_minimum_temperature_c=-5.0,
        nominal_maximum_temperature_c=5.0,
        priority_intervals=(OperatingPriorityInterval(-5.0, 5.0, 2.0),),
    )
    scaled_and_split = _sensitivity_weighted_moment_matrix(
        model,
        degree=4,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-5.0,
        fitted_maximum_temperature_c=5.0,
        nominal_minimum_temperature_c=-5.0,
        nominal_maximum_temperature_c=5.0,
        priority_intervals=(
            OperatingPriorityInterval(-5.0, -1.0, 34.0),
            OperatingPriorityInterval(-1.0, 5.0, 34.0),
        ),
    )

    for row in range(5):
        for column in range(5):
            difference = abs(
                scaled_and_split.moment_matrix[row][column]
                - unsplit.moment_matrix[row][column]
            )
            combined_estimated_error = (
                scaled_and_split.normalized_estimated_error_matrix[row][column]
                + unsplit.normalized_estimated_error_matrix[row][column]
            )
            assert difference <= combined_estimated_error


def test_moment_matrix_skips_zero_weight_intervals() -> None:
    class PositiveOnlyModel(_ConstantSensitivityModel):
        def temperature_sensitivity_celsius_per_ohm(
            self,
            temperature_c: float,
        ) -> float:
            if temperature_c < 0.0:
                raise AssertionError("zero-weight interval must not be evaluated")
            return super().temperature_sensitivity_celsius_per_ohm(temperature_c)

    model = PositiveOnlyModel(0.5)
    result = _sensitivity_weighted_moment_matrix(
        model,
        degree=2,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        nominal_minimum_temperature_c=-1.0,
        nominal_maximum_temperature_c=1.0,
        priority_intervals=(
            OperatingPriorityInterval(-1.0, 0.0, 0.0),
            OperatingPriorityInterval(0.0, 1.0, 1.0),
        ),
    )

    assert result.structural_partition_c == (-1.0, 0.0, 1.0)
    assert result.accepted_subinterval_count == 1
    assert all(temperature >= 0.0 for temperature in model.evaluated_temperatures)


def test_moment_matrix_rejects_incomplete_priority_partition() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="complete non-overlapping partition",
    ):
        _sensitivity_weighted_moment_matrix(
            _ConstantSensitivityModel(1.0),
            degree=1,
            planning_reference_temperature_c=0.0,
            fitted_minimum_temperature_c=-1.0,
            fitted_maximum_temperature_c=1.0,
            nominal_minimum_temperature_c=-1.0,
            nominal_maximum_temperature_c=1.0,
            priority_intervals=(
                OperatingPriorityInterval(-1.0, -0.25, 1.0),
                OperatingPriorityInterval(0.25, 1.0, 1.0),
            ),
        )


def test_moment_matrix_rejects_fitted_range_outside_nominal_domain() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="must lie inside the nominal-sensitivity domain",
    ):
        _sensitivity_weighted_moment_matrix(
            _ConstantSensitivityModel(1.0),
            degree=1,
            planning_reference_temperature_c=0.0,
            fitted_minimum_temperature_c=-2.0,
            fitted_maximum_temperature_c=2.0,
            nominal_minimum_temperature_c=-1.0,
            nominal_maximum_temperature_c=2.0,
            priority_intervals=(OperatingPriorityInterval(-2.0, 2.0, 1.0),),
        )


def test_moment_matrix_rejects_nonpositive_nominal_sensitivity() -> None:
    with pytest.raises(
        RTDExperimentDesignError,
        match="finite and strictly positive",
    ):
        _sensitivity_weighted_moment_matrix(
            _ConstantSensitivityModel(0.0),
            degree=1,
            planning_reference_temperature_c=0.0,
            fitted_minimum_temperature_c=-1.0,
            fitted_maximum_temperature_c=1.0,
            nominal_minimum_temperature_c=-1.0,
            nominal_maximum_temperature_c=1.0,
            priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 1.0),),
        )


def test_moment_matrix_resource_limit_fails_instead_of_relaxing_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rtd_sensor._experiment_design as _numerics

    monkeypatch.setattr(_numerics, "_MAX_MOMENT_INTERVAL_EVALUATIONS", 1)
    with pytest.raises(
        RTDExperimentDesignError,
        match="resource limit",
    ):
        _numerics._sensitivity_weighted_moment_matrix(
            _OscillatorySensitivityModel(1.0),
            degree=2,
            planning_reference_temperature_c=0.0,
            fitted_minimum_temperature_c=-1.0,
            fitted_maximum_temperature_c=1.0,
            nominal_minimum_temperature_c=-1.0,
            nominal_maximum_temperature_c=1.0,
            priority_intervals=(
                experiment_design.OperatingPriorityInterval(-1.0, 1.0, 1.0),
            ),
        )


def test_moment_matrix_adapts_deterministically_for_smooth_black_box() -> None:
    class SmoothModel(_ConstantSensitivityModel):
        def temperature_sensitivity_celsius_per_ohm(
            self,
            temperature_c: float,
        ) -> float:
            self.evaluated_temperatures.append(temperature_c)
            return 1.0 + 0.2 * math.sin(5.0 * temperature_c)

    model = SmoothModel(1.0)
    first = _sensitivity_weighted_moment_matrix(
        model,
        degree=4,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        nominal_minimum_temperature_c=-1.0,
        nominal_maximum_temperature_c=1.0,
        priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 1.0),),
    )
    second = _sensitivity_weighted_moment_matrix(
        SmoothModel(1.0),
        degree=4,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        nominal_minimum_temperature_c=-1.0,
        nominal_maximum_temperature_c=1.0,
        priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 1.0),),
    )

    assert first == second
    assert first.adaptive_subdivision_occurred is True
    assert first.accepted_subinterval_count == 2
    assert first.sensitivity_evaluation_count == 93
    assert len(model.evaluated_temperatures) == 93
    # The rejected parent contributes to neither factor. Both use the
    # accepted samples and reproduce the normalized Gram matrix.
    assert first.factor_reference_temperature_c == first.reference_temperature_c
    for factor in (first.kronrod_factor, first.gauss_factor):
        assert len(factor) == 5
        for i, row in enumerate(first.moment_matrix):
            for j, expected in enumerate(row):
                value = math.fsum(r[i] * r[j] for r in factor)
                assert value == pytest.approx(expected, rel=1e-12, abs=1e-15)


def test_trace_objective_matches_direct_piecewise_analytic_integral() -> None:
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-10.0, resistance_ohms=90.0),
            TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
            TabulatedRTDPoint(temperature_c=20.0, resistance_ohms=140.0),
        )
    )
    moment = _sensitivity_weighted_moment_matrix(
        model,
        degree=3,
        planning_reference_temperature_c=5.0,
        fitted_minimum_temperature_c=-10.0,
        fitted_maximum_temperature_c=20.0,
        nominal_minimum_temperature_c=-10.0,
        nominal_maximum_temperature_c=20.0,
        priority_intervals=(OperatingPriorityInterval(-10.0, 20.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )
    covariance = _prospective_polynomial_covariance(
        (-10.0, -2.0, 8.0, 20.0),
        (0.02, 0.015, 0.025, 0.018),
        degree=3,
        planning_reference_temperature_c=5.0,
    ).covariance_matrix

    trace_objective = math.fsum(
        covariance[row][column] * moment.moment_matrix[column][row]
        for row in range(4)
        for column in range(4)
    )
    exact_piecewise_moment = _piecewise_constant_sensitivity_moment(
        (
            (-10.0, 0.0, 1.0, 1.0),
            (0.0, 20.0, 1.0, 0.5),
        ),
        degree=3,
        reference_temperature_c=5.0,
    )
    direct_analytic_objective = math.fsum(
        covariance[row][column] * exact_piecewise_moment[row][column]
        for row in range(4)
        for column in range(4)
    )
    propagated_integration_error = math.fsum(
        abs(covariance[row][column])
        * moment.normalized_estimated_error_matrix[row][column]
        for row in range(4)
        for column in range(4)
    )

    assert abs(trace_objective - direct_analytic_objective) <= (
        propagated_integration_error + 8.0 * math.ulp(abs(direct_analytic_objective))
    )


def test_moment_matrix_is_deterministic() -> None:
    from rtd_sensor._experiment_design import (
        OperatingPriorityInterval,
        _sensitivity_weighted_moment_matrix,
    )

    priority_intervals = (
        OperatingPriorityInterval(-200.0, 0.0, 0.5),
        OperatingPriorityInterval(0.0, 850.0, 1.0),
    )
    first = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=5,
        planning_reference_temperature_c=325.0,
        fitted_minimum_temperature_c=-200.0,
        fitted_maximum_temperature_c=850.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=priority_intervals,
        sensitivity_breakpoints_c=(0.0,),
    )
    second = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=5,
        planning_reference_temperature_c=325.0,
        fitted_minimum_temperature_c=-200.0,
        fitted_maximum_temperature_c=850.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=priority_intervals,
        sensitivity_breakpoints_c=(0.0,),
    )

    assert second == first
    assert first.structural_partition_c == (-200.0, 0.0, 850.0)


def _test_covariance(
    covariance_matrix: tuple[tuple[float, ...], ...],
    *,
    reference_temperature_c: float,
) -> ProspectivePolynomialCovariance:
    # Give the analytical two-coefficient fixtures a matching triangular
    # factor. For R = ((a, b), (0, c)), q(x) = 1/a² + (x - b/a)²/c².
    (intercept, cross), (_, slope) = covariance_matrix
    a = 1 / math.sqrt(intercept - cross * cross / slope)
    b = -a * cross / slope
    c = 1 / math.sqrt(slope)
    return ProspectivePolynomialCovariance(
        covariance_matrix=covariance_matrix,
        parameter_names=tuple(f"a{power}" for power in range(len(covariance_matrix))),
        reference_temperature_c=reference_temperature_c,
        scaled_temperature_center_c=reference_temperature_c,
        scaled_temperature_half_range_c=1.0,
        scaled_system_condition_number=1.0,
        scaled_system_condition_limit=1.0e10,
        conditioning_method="test",
        solver="test",
        scaled_qr_upper=((a, b), (0.0, c)),
        minimum_standard_uncertainty_ohms=1.0,
    )


def test_full_range_maximum_is_not_established_for_black_box_model() -> None:
    model = _ConstantSensitivityModel(0.5)
    covariance = _test_covariance(
        ((1.0, 0.0), (0.0, 1.0)),
        reference_temperature_c=0.0,
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        covariance,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
    )

    assert result.status == "not_established"
    assert result.maximum_standard_uncertainty_c is None
    assert result.maximum_variance_c2 is None
    assert result.locations == ()
    assert result.method is None
    assert result.reason is not None
    assert "package-owned analytical sensitivity pieces" in result.reason
    assert model.evaluated_temperatures == []


def test_full_range_maximum_requires_shared_midpoint_planning_basis() -> None:
    covariance = _test_covariance(
        ((1.0, 0.0), (0.0, 1.0)),
        reference_temperature_c=0.25,
    )
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-1.0, resistance_ohms=99.0),
            TabulatedRTDPoint(temperature_c=1.0, resistance_ohms=101.0),
        )
    )

    with pytest.raises(
        RTDExperimentDesignError,
        match="fixed planning basis at the midpoint",
    ):
        _full_range_maximum_predicted_temperature_uncertainty(
            model,
            covariance,
            fitted_minimum_temperature_c=-1.0,
            fitted_maximum_temperature_c=1.0,
        )


def test_full_range_maximum_respects_narrowed_package_model_range() -> None:
    model = IEC60751RTDModel(
        r0_ohms=100.0,
        minimum_temperature_c=-50.0,
        maximum_temperature_c=50.0,
    )
    covariance = _test_covariance(
        ((1.0, 0.0), (0.0, 1.0)),
        reference_temperature_c=0.0,
    )

    with pytest.raises(
        RTDExperimentDesignError,
        match="inside the nominal-model range",
    ):
        _full_range_maximum_predicted_temperature_uncertainty(
            model,
            covariance,
            fitted_minimum_temperature_c=-100.0,
            fitted_maximum_temperature_c=100.0,
        )


def test_full_range_maximum_retains_exact_tied_endpoint_locations() -> None:
    covariance = _test_covariance(
        ((1.0, 0.0), (0.0, 1.0)),
        reference_temperature_c=0.0,
    )
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-1.0, resistance_ohms=99.0),
            TabulatedRTDPoint(temperature_c=1.0, resistance_ohms=101.0),
        )
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        covariance,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
    )

    assert result.status == "established"
    assert result.maximum_variance_c2 == pytest.approx(2.0, abs=math.ulp(2.0))
    assert result.maximum_standard_uncertainty_c == math.sqrt(2.0)
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(-1.0, "point"),
        experiment_design.MaximumUncertaintyLocation(1.0, "point"),
    )
    assert result.analytical_piece_count == 1
    assert result.stationary_root_count == 1


def test_full_range_maximum_checks_both_one_sided_tabulated_limits() -> None:
    covariance = _test_covariance(
        ((1.0, 0.1), (0.1, 0.02)),
        reference_temperature_c=0.0,
    )
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-1.0, resistance_ohms=99.99),
            TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
            TabulatedRTDPoint(temperature_c=1.0, resistance_ohms=101.0),
        )
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        covariance,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
    )

    # q(T) is increasing across the left interval and that interval has a
    # 0.01-ohm/°C slope. The supremum at the join therefore comes from the
    # left-hand sensitivity, even though the public tabulated convention routes
    # the exact knot through the right-hand interval.
    assert result.status == "established"
    assert result.maximum_variance_c2 == pytest.approx(10000.0)
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(0.0, "left_limit"),
    )
    assert result.analytical_piece_count == 2


def _endpoint_model(
    family: str, right_slope: float
) -> TabulatedRTDModel | PiecewisePolynomialRTDModel:
    """Unit slope below 10 °C, specified slope in ohms/°C at the knot."""
    if family == "table":
        return TabulatedRTDModel(
            points=(
                TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
                TabulatedRTDPoint(temperature_c=10, resistance_ohms=110),
                TabulatedRTDPoint(
                    temperature_c=20, resistance_ohms=110 + 10 * right_slope
                ),
            )
        )
    assert family == "polynomial"
    # At x = T - 8 = 2 the ratio is 1.1 and its derivative is s.
    s = right_slope / 100
    return PiecewisePolynomialRTDModel(
        reference_resistance_ohms=100,
        segments=(
            PiecewisePolynomialSegment(
                minimum_temperature_c=0,
                maximum_temperature_c=10,
                coefficients=(1, 0.01),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=10,
                maximum_temperature_c=20,
                temperature_origin_c=8,
                coefficients=(1.1 - 1.5 * s, s / 2, s / 8),
            ),
        ),
    )


@pytest.mark.parametrize("family", ["table", "polynomial"])
def test_planners_include_exact_upper_knot_without_weighting_it(family: str) -> None:
    model = _endpoint_model(family, 0.01)
    runs = (CalibrationRun(0, 0.01), CalibrationRun(10, 0.01))
    request = PolynomialDesignRequest(
        candidates=runs,
        degree=1,
        repeat_policy="repeats_allowed",
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=10,
        nominal_minimum_temperature_c=0,
        nominal_maximum_temperature_c=10,
        priority_intervals=(
            OperatingPriorityInterval(0, 5, 1),
            OperatingPriorityInterval(5, 10, 0),
        ),
    )
    complete = plan_complete_design(model, request, run_count=2)
    next_plan = plan_next_observation(model, request, existing_runs=runs[:1])
    profile = plan_run_budget_profile(
        model, request, minimum_run_count=2, maximum_run_count=3
    )
    # A two-point line interpolates the runs. At 10 °C, 0.01 Ω divided by
    # 0.01 Ω/°C gives 1 °C even though the whole upper half has zero priority.
    maximum = complete.full_range_maximum
    assert maximum.status == "established"
    assert maximum.maximum_standard_uncertainty_c == pytest.approx(1.0)
    assert maximum.maximum_variance_c2 == pytest.approx(1.0)
    assert maximum.locations == (
        experiment_design.MaximumUncertaintyLocation(10, "point"),
    )
    assert maximum.analytical_piece_count == 1
    assert maximum.stationary_root_count == 1
    assert next_plan.full_range_maximum == maximum
    assert next_plan.best_candidate == runs[1]
    assert profile.rows[0].plan == complete
    for row in profile.rows:
        assert row.plan is not None
        assert row.plan.evidence.moment is profile.moment
        # The third run still goes to the higher-priority lower endpoint,
        # even though repeating 10 °C would reduce the maximum more.
        assert row.plan.runs == (runs[0],) * (row.run_count - 1) + (runs[1],)
        assert row.plan.full_range_maximum.locations == maximum.locations
        assert row.plan.full_range_maximum.maximum_variance_c2 == pytest.approx(1.0)

    # Extending the source past 10 °C must leave the integration and ranking
    # identical to a model whose final interval ends at 10 °C.
    control = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=10, resistance_ohms=110),
        )
    )
    baseline = plan_complete_design(control, request, run_count=2)
    assert complete.runs == baseline.runs
    assert complete.objective_variance_c2 == baseline.objective_variance_c2
    moment = complete.evidence.moment
    assert moment.analytical_pieces is not None
    (piece,) = moment.analytical_pieces
    assert (
        piece.upper_endpoint_sensitivity_ohms_per_celsius
        == model.resistance_sensitivity_ohms_per_celsius(10)
    )
    assert (
        replace(
            moment,
            analytical_pieces=(
                replace(piece, upper_endpoint_sensitivity_ohms_per_celsius=None),
            ),
        )
        == baseline.evidence.moment
    )


@pytest.mark.parametrize("family", ["table", "polynomial"])
def test_upper_knot_can_be_maximal_only_from_the_left(family: str) -> None:
    # q(T) increases to 2.5. At the knot the slope doubles, so the point
    # variance drops to 0.625 and only the in-range left limit wins.
    result = _full_range_maximum_predicted_temperature_uncertainty(
        _endpoint_model(family, 2),
        _test_covariance(((1.0, 0.1), (0.1, 0.02)), reference_temperature_c=5),
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=10,
    )
    assert result.maximum_variance_c2 == pytest.approx(2.5)
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(10, "left_limit"),
    )


@pytest.mark.parametrize("scale", [1e-90, 1.0, 1e90])
def test_planners_retain_precise_run_variance_at_upper_knot(scale: float) -> None:
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-1, resistance_ohms=1),
            TabulatedRTDPoint(temperature_c=1, resistance_ohms=3),
            TabulatedRTDPoint(temperature_c=2, resistance_ohms=3.0000000001),
        )
    )
    runs = (CalibrationRun(-1, scale), CalibrationRun(1, scale * 1e-9))
    request = PolynomialDesignRequest(
        candidates=runs,
        degree=1,
        repeat_policy="distinct_only",
        fitted_minimum_temperature_c=-1,
        fitted_maximum_temperature_c=1,
        nominal_minimum_temperature_c=-1,
        nominal_maximum_temperature_c=2,
        priority_intervals=(OperatingPriorityInterval(-1, 1, 1),),
    )
    complete = plan_complete_design(model, request, run_count=2)
    next_plan = plan_next_observation(model, request, existing_runs=runs[:1])
    profile = plan_run_budget_profile(
        model, request, minimum_run_count=2, maximum_run_count=2
    )
    # A saturated line interpolates each observation. On [-1, 1) the
    # slope is 1 and the largest u is scale. The right-hand slope at 1
    # amplifies the much smaller u there to about 10 * scale.
    expected = runs[1].standard_uncertainty_ohms / (3.0000000001 - 3.0)
    maximum = complete.full_range_maximum
    assert maximum.status == "established"
    assert maximum.locations == (
        experiment_design.MaximumUncertaintyLocation(1, "point"),
    )
    assert maximum.maximum_standard_uncertainty_c == pytest.approx(
        expected, rel=5e-7, abs=0
    )
    assert maximum.maximum_variance_c2 == pytest.approx(expected**2, rel=5e-7, abs=0)
    assert complete.weighted_rms_standard_uncertainty_c == pytest.approx(
        math.hypot(scale, scale * 1e-9) / math.sqrt(3),
        rel=5e-7,
        abs=0,
    )
    assert next_plan.full_range_maximum == maximum
    assert profile.rows[0].plan == complete


def test_shifted_stationary_polynomial_resolves_narrow_zero_priority_peak() -> None:
    # With y = (T - origin)/d the second piece has r = d/8 * (1 + y²/16).
    # Linear interpolation through -1 and 1 gives
    # q/d² = (y+2)²/4 + (1 + d*(y+2)/2)².
    # At d -> 0 the derivative of q/r² has sign -(y-2)(y+4)².
    # The peak at y=2 shifts by O(d²) in Celsius, below one ulp here.
    d = 2.0**-30
    origin = 1 + 2 * d
    width = 2.0**-10
    join, upper = origin - width, origin + width
    linear, cubic = d / 16, 1 / (768 * d)
    model = PiecewisePolynomialRTDModel(
        reference_resistance_ohms=2,
        segments=(
            PiecewisePolynomialSegment(
                minimum_temperature_c=-1,
                maximum_temperature_c=join,
                coefficients=(1, 0.5),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=join,
                maximum_temperature_c=upper,
                temperature_origin_c=origin,
                coefficients=(
                    1 + join / 2 + width * (linear + width**2 * cubic),
                    linear,
                    0,
                    cubic,
                ),
            ),
        ),
    )
    request = PolynomialDesignRequest(
        candidates=(CalibrationRun(1, d),),
        degree=1,
        repeat_policy="distinct_only",
        fitted_minimum_temperature_c=-1,
        fitted_maximum_temperature_c=upper,
        nominal_minimum_temperature_c=-1,
        nominal_maximum_temperature_c=upper,
        priority_intervals=(
            OperatingPriorityInterval(-1, 0, 1),
            OperatingPriorityInterval(0, upper, 0),
        ),
    )
    plan = plan_next_observation(model, request, existing_runs=(CalibrationRun(-1, 1),))
    maximum = plan.full_range_maximum
    assert maximum.maximum_stationary_polynomial_degree == 3
    assert maximum.locations == (
        experiment_design.MaximumUncertaintyLocation(origin + 2 * d, "point"),
    )
    expected = (4 + (1 + 2 * d) ** 2) / (1.25 / 8) ** 2
    assert maximum.maximum_variance_c2 == pytest.approx(expected, rel=5e-7)


@pytest.mark.parametrize("scale", [1e-115, 1.0, 1e115])
def test_stationary_peak_is_invariant_to_common_resistance_scale(scale: float) -> None:
    # q = scale² (1 + T²)/2, r = scale (1 + 3T²). Including scale³
    # in h can erase every root or overflow despite v_T being unchanged.
    model = PolynomialRTDModel(
        reference_resistance_ohms=16 * scale,
        coefficients=(1 / 16, 0, 1 / 16),
        minimum_temperature_c=-2,
        maximum_temperature_c=2,
    )
    runs = (CalibrationRun(-1, scale), CalibrationRun(1, scale))
    maximum = _complete_unit_plan(runs, 2, model=model).full_range_maximum
    assert maximum.maximum_variance_c2 == pytest.approx(0.5, rel=1e-14)
    assert maximum.stationary_root_count == 1
    (location,) = maximum.locations
    assert location.side == "point"
    assert location.temperature_c == pytest.approx(0, abs=1e-14)


def test_maximum_requires_the_original_prediction_system() -> None:
    covariance = _prospective_polynomial_covariance(
        (-1, 1), (1, 1e-9), degree=1, planning_reference_temperature_c=0
    )
    piece = experiment_design.ResistanceSensitivityPiece(-1, 1, 0, (1.0,))
    for invalid in (
        replace(covariance, scaled_qr_upper=()),
        replace(covariance, scaled_qr_upper=((1.0, 1.0), (0.0, 0.0))),
        replace(covariance, scaled_qr_upper=((1.0, math.inf), (0.0, 1.0))),
        replace(covariance, minimum_standard_uncertainty_ohms=None),
        replace(covariance, minimum_standard_uncertainty_ohms=0.0),
        replace(covariance, scaled_temperature_half_range_c=0.0),
        replace(covariance, scaled_temperature_center_c=math.nan),
    ):
        with pytest.raises(RTDExperimentDesignError, match="complete QR"):
            _numerics._maximum_from_pieces(invalid, (piece,))
        assert _numerics._maximum_from_pieces(invalid, None).status == "not_established"


@pytest.mark.parametrize("slope", [1e-200, 1e200])
def test_maximum_rejects_unrepresentable_temperature_variance(slope: float) -> None:
    covariance = _prospective_polynomial_covariance(
        (-1, 1), (1, 1), degree=1, planning_reference_temperature_c=0
    )
    piece = experiment_design.ResistanceSensitivityPiece(-1, 1, 0, (slope,))
    with pytest.raises(RTDExperimentDesignError, match="temperature variance"):
        _numerics._maximum_from_pieces(covariance, (piece,))


@pytest.mark.parametrize("family", ["table", "polynomial"])
def test_lower_knot_excludes_the_out_of_range_left_limit(family: str) -> None:
    result = _full_range_maximum_predicted_temperature_uncertainty(
        _endpoint_model(family, 2),
        _test_covariance(((1.0, -0.1), (-0.1, 0.02)), reference_temperature_c=15),
        fitted_minimum_temperature_c=10,
        fitted_maximum_temperature_c=20,
    )
    assert result.maximum_variance_c2 == pytest.approx(2.5 / 4)
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(10, "point"),
    )


def test_exact_upper_knot_preserves_tied_endpoint_maxima() -> None:
    # q(0) = 4, q(10) = 1. The exact knot slope of 0.5 makes both maxima 4.
    result = _full_range_maximum_predicted_temperature_uncertainty(
        _endpoint_model("table", 0.5),
        _test_covariance(((1.25, -0.15), (-0.15, 0.05)), reference_temperature_c=5),
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=10,
    )
    assert result.maximum_variance_c2 == 4
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(0, "point"),
        experiment_design.MaximumUncertaintyLocation(10, "point"),
    )


@pytest.mark.parametrize("family", ["table", "polynomial"])
@pytest.mark.parametrize(
    ("upper", "right_slope"),
    [(math.nextafter(10.0, -math.inf), 0.01), (10.0, 1.0)],
    ids=["one-float-before-knot", "equal-slopes-at-knot"],
)
def test_upper_endpoint_without_a_slope_jump_is_one_point(
    family: str, upper: float, right_slope: float
) -> None:
    result = _full_range_maximum_predicted_temperature_uncertainty(
        _endpoint_model(family, right_slope),
        _test_covariance(((1.0, 0.1), (0.1, 0.02)), reference_temperature_c=upper / 2),
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=upper,
    )
    assert result.maximum_variance_c2 == pytest.approx(2.5)
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(upper, "point"),
    )


@pytest.mark.parametrize("slope", [0.0, -1.0, math.inf, math.nan])
def test_invalid_frozen_endpoint_sensitivity_cannot_establish_a_maximum(
    slope: float,
) -> None:
    piece = experiment_design.ResistanceSensitivityPiece(
        minimum_temperature_c=0,
        maximum_temperature_c=10,
        local_origin_temperature_c=5,
        coefficients_ohms_per_celsius=(1.0,),
        upper_endpoint_sensitivity_ohms_per_celsius=slope,
    )
    with pytest.raises(RTDExperimentDesignError, match="finite and strictly positive"):
        _numerics._maximum_from_pieces(
            _test_covariance(((1.0, 0.1), (0.1, 0.02)), reference_temperature_c=5),
            (piece,),
        )


def test_full_range_maximum_recognizes_builtin_cvd_module() -> None:
    covariance = _test_covariance(
        ((1.0, 0.0), (0.0, 1.0e-4)),
        reference_temperature_c=0.0,
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        pt100,
        covariance,
        fitted_minimum_temperature_c=-100.0,
        fitted_maximum_temperature_c=100.0,
    )

    assert result.status == "established"
    assert result.method == "analytical_sensitivity_stationary_polynomial"
    assert result.analytical_piece_count == 2
    assert result.maximum_variance_c2 is not None
    assert result.maximum_variance_c2 > 0.0


def test_analytical_maximum_requires_the_original_builtin_facade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Even a module with the same name and internal model is a separate object.
    copy = ModuleType(pt100.__name__)
    copy.__dict__.update(vars(pt100))
    bounds = dict(fitted_minimum_temperature_c=0.0, fitted_maximum_temperature_c=10.0)
    assert _numerics._package_sensitivity_pieces(copy, **bounds) is None
    assert _numerics._package_sensitivity_pieces(pt100, **bounds) is not None
    with monkeypatch.context() as patch:
        patch.setattr(pt100, "_MODEL", _models.PT500_IEC_60751)
        assert _numerics._package_sensitivity_pieces(pt100, **bounds) is None
    monkeypatch.setattr(
        pt100,
        "temperature_sensitivity_celsius_per_ohm",
        _ConstantSensitivityModel(1).temperature_sensitivity_celsius_per_ohm,
    )
    result = _unit_range_plan(
        [CalibrationRun(-1, 1)], [CalibrationRun(1, 1)], model=pt100
    )
    assert result.objective_variance_c2 == pytest.approx(2 / 3)
    assert result.full_range_maximum.status == "not_established"


def test_private_analytical_sources_also_require_exact_implementations() -> None:
    class DerivedAdapter(catalog._BuiltinRTDModelAdapter):
        """Even an unchanged subclass has no analytical contract."""

    class DerivedModel(_models.RTDModel):
        """A structural model inheriting internal metadata."""

    class DerivedCurve(_curves.PolynomialRTDCurve):
        """An unverified characteristic with polynomial metadata."""

    class DerivedSegment(_curves.PolynomialRTDSegment):
        """An unverified segment inside an otherwise ordinary curve."""

    base = _models.PT100_IEC_60751
    derived = DerivedModel(
        name="derived", reference_resistance_ohms=100, curve=base.curve
    )
    curve = DerivedCurve(
        name="derived",
        coefficients=(0.01,),
        reference_temperature_c=0,
        minimum_temperature_c=0,
        maximum_temperature_c=10,
    )
    piecewise = _curves.PiecewisePolynomialRTDCurve(
        name="piecewise",
        reference_temperature_c=0,
        segments=(
            DerivedSegment(
                minimum_temperature_c=0,
                maximum_temperature_c=10,
                coefficients=(1.0, 0.01),
            ),
        ),
    )
    for model in (
        DerivedAdapter(_model=base),
        derived,
        catalog._BuiltinRTDModelAdapter(_model=derived),
        replace(base, curve=curve),
        replace(base, curve=piecewise),
    ):
        assert (
            _numerics._package_sensitivity_pieces(
                model, fitted_minimum_temperature_c=0, fitted_maximum_temperature_c=10
            )
            is None
        )


def test_full_range_maximum_uses_piecewise_polynomial_sides() -> None:
    model = PiecewisePolynomialRTDModel(
        reference_resistance_ohms=100.0,
        segments=(
            PiecewisePolynomialSegment(
                minimum_temperature_c=-1.0,
                maximum_temperature_c=0.0,
                coefficients=(1.0, 0.001),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=0.0,
                maximum_temperature_c=1.0,
                coefficients=(1.0, 0.01),
            ),
        ),
        maximum_continuity_adjustment_ratio=0.01,
    )
    covariance = _test_covariance(
        ((1.0, 0.1), (0.1, 0.02)),
        reference_temperature_c=0.0,
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        covariance,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
    )

    assert result.status == "established"
    assert result.locations == (
        experiment_design.MaximumUncertaintyLocation(0.0, "left_limit"),
    )
    assert result.analytical_piece_count == 2


def test_degree_34_stationary_root_solver_against_high_precision_reference() -> None:
    # h(x)=x^34-1/2 is a direct top-degree validation of the recursive
    # derivative/Rolle partition used by the maximum diagnostic. Its two simple
    # roots are independently located below with Decimal bisection.
    coefficients = (-0.5, *(0.0 for _ in range(33)), 1.0)
    roots = _stationary_roots_in_interval(coefficients, -1.0, 1.0)

    with localcontext() as context:
        context.prec = 110
        lower = Decimal(0)
        upper = Decimal(1)
        target = Decimal("0.5")
        for _ in range(400):
            midpoint = (lower + upper) / 2
            if midpoint**34 < target:
                lower = midpoint
            else:
                upper = midpoint
        positive_reference = (lower + upper) / 2

    assert len(roots) == 2
    assert abs(Decimal.from_float(roots[0]) + positive_reference) < Decimal("5e-16")
    assert abs(Decimal.from_float(roots[1]) - positive_reference) < Decimal("5e-16")


def _decimal_polynomial_product(
    left: list[Decimal],
    right: list[Decimal],
) -> list[Decimal]:
    result = [Decimal(0)] * (len(left) + len(right) - 1)
    for left_power, left_coefficient in enumerate(left):
        for right_power, right_coefficient in enumerate(right):
            result[left_power + right_power] += left_coefficient * right_coefficient
    return result


def _decimal_polynomial_value(
    coefficients: list[Decimal],
    x: Decimal,
) -> Decimal:
    result = Decimal(0)
    for coefficient in reversed(coefficients):
        result = result * x + coefficient
    return result


def test_degree_12_fit_and_degree_12_nominal_model_maximum_high_precision() -> None:
    temperatures = _near_guardrail_temperatures(2.5e-6)
    covariance = _prospective_polynomial_covariance(
        temperatures,
        (0.01,) * 13,
        degree=12,
        planning_reference_temperature_c=0.0,
    )
    model = PolynomialRTDModel(
        reference_resistance_ohms=100.0,
        coefficients=(0.004, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0e-8),
        minimum_temperature_c=-1.0,
        maximum_temperature_c=1.0,
    )

    result = _full_range_maximum_predicted_temperature_uncertainty(
        model,
        covariance,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
    )

    assert (
        0.9 * covariance.scaled_system_condition_limit
        < (covariance.scaled_system_condition_number)
        < covariance.scaled_system_condition_limit
    )
    assert result.status == "established"
    assert result.maximum_stationary_polynomial_degree == 34
    assert result.stationary_root_count > 0
    assert result.maximum_variance_c2 is not None
    assert len(result.locations) == 1
    assert result.locations[0].side == "point"
    maximum_temperature = result.locations[0].temperature_c
    assert -0.96 < maximum_temperature < -0.93

    # Independent 120-digit arithmetic starts from the exact binary64 covariance
    # entries but does not reuse the production polynomial construction, root
    # search, or variance evaluation. The fixture exercises the reviewed worst
    # supported stationary degree: q has degree 24 and dR/dT degree 11, so h has
    # degree 34.
    with localcontext() as context:
        context.prec = 120
        decimal_covariance = [
            [Decimal.from_float(value) for value in row]
            for row in covariance.covariance_matrix
        ]
        q = [Decimal(0)] * 25
        for row in range(13):
            for column in range(13):
                q[row + column] += decimal_covariance[row][column]

        resistance_sensitivity = [Decimal(0)] * 12
        resistance_scale = Decimal.from_float(100.0)
        resistance_sensitivity[0] = resistance_scale * Decimal.from_float(0.004)
        resistance_sensitivity[11] = (
            resistance_scale * Decimal(12) * Decimal.from_float(1.0e-8)
        )
        q_prime = [Decimal(power) * q[power] for power in range(1, len(q))]
        r_prime = [
            Decimal(power) * resistance_sensitivity[power]
            for power in range(1, len(resistance_sensitivity))
        ]
        first = _decimal_polynomial_product(q_prime, resistance_sensitivity)
        second = _decimal_polynomial_product(q, r_prime)
        h = [Decimal(0)] * max(len(first), len(second))
        for power in range(len(h)):
            h[power] = (first[power] if power < len(first) else Decimal(0)) - Decimal(
                2
            ) * (second[power] if power < len(second) else Decimal(0))

        lower = Decimal("-0.96")
        upper = Decimal("-0.93")
        lower_value = _decimal_polynomial_value(h, lower)
        upper_value = _decimal_polynomial_value(h, upper)
        assert (lower_value < 0) != (upper_value < 0)
        for _ in range(500):
            midpoint = (lower + upper) / 2
            midpoint_value = _decimal_polynomial_value(h, midpoint)
            if (lower_value < 0) == (midpoint_value < 0):
                lower = midpoint
                lower_value = midpoint_value
            else:
                upper = midpoint
        reference_temperature = (lower + upper) / 2
        reference_q = _decimal_polynomial_value(q, reference_temperature)
        reference_r = _decimal_polynomial_value(
            resistance_sensitivity,
            reference_temperature,
        )
        reference_variance = reference_q / (reference_r * reference_r)

    root_error = abs(Decimal.from_float(maximum_temperature) - reference_temperature)
    relative_variance_error = (
        abs(Decimal.from_float(result.maximum_variance_c2) - reference_variance)
        / reference_variance
    )

    # On the reviewed near-guardrail fixture the binary64 root is within about
    # 1e-13 °C and the final variance within about 1e-12 relative of the
    # independent arithmetic. These are numerical regression envelopes, not
    # design-score tie thresholds or physical accuracy claims.
    assert root_error < Decimal("5e-12")
    assert relative_variance_error < Decimal("5e-11")


def test_trace_score_matches_canonical_manual_trace() -> None:
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-10.0, resistance_ohms=90.0),
            TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
            TabulatedRTDPoint(temperature_c=20.0, resistance_ohms=140.0),
        )
    )
    moment = _sensitivity_weighted_moment_matrix(
        model,
        degree=3,
        planning_reference_temperature_c=5.0,
        fitted_minimum_temperature_c=-10.0,
        fitted_maximum_temperature_c=20.0,
        nominal_minimum_temperature_c=-10.0,
        nominal_maximum_temperature_c=20.0,
        priority_intervals=(OperatingPriorityInterval(-10.0, 20.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )
    covariance = _prospective_polynomial_covariance(
        (-10.0, -2.0, 8.0, 20.0),
        (0.02, 0.015, 0.025, 0.018),
        degree=3,
        planning_reference_temperature_c=5.0,
    )

    trace = _sensitivity_weighted_trace_objective(covariance, moment)
    expected = math.fsum(
        covariance.covariance_matrix[row][column] * moment.moment_matrix[column][row]
        for row in range(4)
        for column in range(4)
    )

    assert trace.objective_variance_c2 == expected
    assert trace.weighted_rms_standard_uncertainty_c == math.sqrt(expected)
    assert trace.audit_difference_c2 <= trace.roundoff_audit_allowance_c2
    assert trace.moment_error_contribution_c2 >= 0.0
    assert trace.trace_method == "row_major_fsum"
    assert trace.audit_method == "row_blocked_fsum"


def test_trace_score_rejects_nonfinite_products() -> None:
    covariance = experiment_design.ProspectivePolynomialCovariance(
        covariance_matrix=((1.0e308, -1.0e308), (-1.0e308, 1.0e308)),
        parameter_names=("a0", "a1"),
        reference_temperature_c=0.0,
        scaled_temperature_center_c=0.0,
        scaled_temperature_half_range_c=1.0,
        scaled_system_condition_number=1.0,
        scaled_system_condition_limit=1.0e10,
        conditioning_method="infinity_norm_of_householder_r",
        solver="householder_qr",
    )
    moment = experiment_design.SensitivityWeightedMomentMatrix(
        moment_matrix=((2.0, 2.0), (2.0, 2.0)),
        normalized_estimated_error_matrix=((0.0, 0.0), (0.0, 0.0)),
        parameter_names=("a0", "a1"),
        reference_temperature_c=0.0,
        priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 0.5),),
        sensitivity_breakpoints_c=(),
        analytical_pieces=None,
        priority_normalization_c=1.0,
        structural_partition_c=(-1.0, 1.0),
        accepted_subinterval_count=1,
        sensitivity_evaluation_count=31,
        adaptive_subdivision_occurred=False,
        integration_method="adaptive_gauss_kronrod_15_31",
        relative_error_target=1.0e-12,
    )

    with pytest.raises(
        RTDExperimentDesignError,
        match="not finitely representable",
    ):
        _sensitivity_weighted_trace_objective(covariance, moment)


def test_trace_score_rejects_mismatched_fixed_basis() -> None:
    covariance = _prospective_polynomial_covariance(
        (-10.0, 0.0, 20.0),
        (0.01, 0.01, 0.01),
        degree=2,
        planning_reference_temperature_c=5.0,
    )
    moment = _sensitivity_weighted_moment_matrix(
        TabulatedRTDModel(
            points=(
                TabulatedRTDPoint(temperature_c=-10.0, resistance_ohms=90.0),
                TabulatedRTDPoint(temperature_c=20.0, resistance_ohms=120.0),
            )
        ),
        degree=2,
        planning_reference_temperature_c=4.0,
        fitted_minimum_temperature_c=-10.0,
        fitted_maximum_temperature_c=20.0,
        nominal_minimum_temperature_c=-10.0,
        nominal_maximum_temperature_c=20.0,
        priority_intervals=(OperatingPriorityInterval(-10.0, 20.0, 1.0),),
    )

    with pytest.raises(
        RTDExperimentDesignError,
        match="same reference temperature",
    ):
        _sensitivity_weighted_trace_objective(covariance, moment)


def test_polynomial_design_score_canonicalizes_runs_and_reports_span() -> None:
    moment = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=2,
        planning_reference_temperature_c=50.0,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=(OperatingPriorityInterval(0.0, 100.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )

    score = _score_polynomial_design(
        (80.0, 20.0, 50.0),
        (0.03, 0.01, 0.02),
        degree=2,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        moment=moment,
    )
    reversed_score = _score_polynomial_design(
        (50.0, 20.0, 80.0),
        (0.02, 0.01, 0.03),
        degree=2,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        moment=moment,
    )

    assert score == reversed_score
    assert score.run_temperatures_c == (20.0, 50.0, 80.0)
    assert score.standard_uncertainties_ohms == (0.01, 0.02, 0.03)
    assert score.parameter_rank == 3
    assert score.distinct_temperature_count == 3
    assert score.fitted_minimum_temperature_c == 0.0
    assert score.fitted_maximum_temperature_c == 100.0
    assert score.minimum_calibration_temperature_c == 20.0
    assert score.maximum_calibration_temperature_c == 80.0
    assert score.covers_complete_fitted_range is False
    assert score.criterion == "sensitivity_weighted_i_optimal"


def test_polynomial_design_score_requires_request_wide_midpoint_basis() -> None:
    moment = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=2,
        planning_reference_temperature_c=40.0,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=(OperatingPriorityInterval(0.0, 100.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )

    with pytest.raises(
        RTDExperimentDesignError,
        match="midpoint of the complete fitted range",
    ):
        _score_polynomial_design(
            (0.0, 50.0, 100.0),
            (0.01, 0.01, 0.01),
            degree=2,
            fitted_minimum_temperature_c=0.0,
            fitted_maximum_temperature_c=100.0,
            moment=moment,
        )


def test_polynomial_design_score_defers_nonranking_maximum_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moment = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=2,
        planning_reference_temperature_c=50.0,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=(OperatingPriorityInterval(0.0, 100.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )

    def fail_if_called(*args: object, **kwargs: object) -> object:
        raise AssertionError("full-range maximum must not participate in ranking")

    monkeypatch.setattr(
        _numerics,
        "_full_range_maximum_predicted_temperature_uncertainty",
        fail_if_called,
    )

    score = _score_polynomial_design(
        (0.0, 50.0, 100.0),
        (0.01, 0.01, 0.01),
        degree=2,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        moment=moment,
    )

    assert score.trace.objective_variance_c2 > 0.0


def test_selected_design_diagnostics_adds_full_range_maximum() -> None:
    moment = _sensitivity_weighted_moment_matrix(
        pt100,
        degree=2,
        planning_reference_temperature_c=50.0,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        nominal_minimum_temperature_c=-200.0,
        nominal_maximum_temperature_c=850.0,
        priority_intervals=(OperatingPriorityInterval(0.0, 100.0, 1.0),),
        sensitivity_breakpoints_c=(0.0,),
    )
    score = _score_polynomial_design(
        (0.0, 50.0, 100.0),
        (0.01, 0.01, 0.01),
        degree=2,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        moment=moment,
    )

    diagnostics = _selected_polynomial_design_diagnostics(score, moment)

    assert diagnostics.score is score
    assert diagnostics.full_range_maximum.status == "established"
    assert diagnostics.full_range_maximum.maximum_standard_uncertainty_c is not None
    assert diagnostics.full_range_maximum.maximum_standard_uncertainty_c > 0.0


@pytest.mark.parametrize("uncertainty", [1e-100, 1.0, 1e100])
def test_selected_maximum_consistency_check_is_relative(uncertainty: float) -> None:
    moment = _unit_interval_moment(1)
    score = _score_polynomial_design(
        (-1, 1),
        (uncertainty, uncertainty),
        degree=1,
        fitted_minimum_temperature_c=-1,
        fitted_maximum_temperature_c=1,
        moment=moment,
    )
    rms = score.trace.weighted_rms_standard_uncertainty_c

    def with_peak(ratio: float) -> experiment_design.SensitivityWeightedMomentMatrix:
        # For a line through two endpoint readings, peak u(T) = u(R) / slope.
        piece = experiment_design.ResistanceSensitivityPiece(
            -1, 1, 0, (uncertainty / (ratio * rms),)
        )
        return replace(moment, analytical_pieces=(piece,))

    # Permit small numerical disagreement without clamping either diagnostic.
    near = _selected_polynomial_design_diagnostics(score, with_peak(1 - 1e-7))
    peak = near.full_range_maximum.maximum_standard_uncertainty_c
    assert peak is not None and peak < rms
    assert peak / rms == pytest.approx(1 - 1e-7, rel=1e-14)
    with pytest.raises(RTDExperimentDesignError, match="below the weighted RMS"):
        _selected_polynomial_design_diagnostics(score, with_peak(1 - 1e-6))


def test_planners_reject_an_established_maximum_below_rms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Recreate the original inconsistency independently of model recognition.
    # The Pt100 analytical slope gives a smaller peak than the linear model's RMS.
    inherited = _numerics._package_sensitivity_pieces(
        pt100, fitted_minimum_temperature_c=-1, fitted_maximum_temperature_c=1
    )
    assert inherited is not None
    monkeypatch.setattr(
        _numerics, "_package_sensitivity_pieces", Mock(return_value=inherited)
    )
    model = _ConstantSensitivityModel(10)
    runs = (CalibrationRun(-1, 0.01), CalibrationRun(1, 0.01))
    with pytest.raises(RTDExperimentDesignError, match="below the weighted RMS"):
        _unit_range_plan(runs[:1], runs[1:], model=model)
    with pytest.raises(RTDExperimentDesignError, match="below the weighted RMS"):
        _complete_unit_plan(runs, 2, model=model)
    with pytest.raises(RTDExperimentDesignError, match="below the weighted RMS"):
        _unit_budget_profile(runs, 2, 3, model=model)


def test_trace_audit_differs_but_stays_bounded_near_guardrail() -> None:
    temperatures = _near_guardrail_temperatures(2.5e-6)
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-1.0, resistance_ohms=99.0),
            TabulatedRTDPoint(temperature_c=1.0, resistance_ohms=101.0),
        )
    )
    moment = _sensitivity_weighted_moment_matrix(
        model,
        degree=12,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        nominal_minimum_temperature_c=-1.0,
        nominal_maximum_temperature_c=1.0,
        priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 1.0),),
    )

    score = _score_polynomial_design(
        temperatures,
        (0.01,) * 13,
        degree=12,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        moment=moment,
    )

    assert (
        0.9 * score.covariance.scaled_system_condition_limit
        < score.covariance.scaled_system_condition_number
        < score.covariance.scaled_system_condition_limit
    )
    assert score.trace.audit_difference_c2 > 0.0
    assert score.trace.audit_difference_c2 <= score.trace.roundoff_audit_allowance_c2


def _unit_interval_moment(
    sensitivity_celsius_per_ohm: float,
) -> experiment_design.SensitivityWeightedMomentMatrix:
    return _sensitivity_weighted_moment_matrix(
        _ConstantSensitivityModel(sensitivity_celsius_per_ohm),
        degree=1,
        planning_reference_temperature_c=0.0,
        fitted_minimum_temperature_c=-1.0,
        fitted_maximum_temperature_c=1.0,
        nominal_minimum_temperature_c=-1.0,
        nominal_maximum_temperature_c=1.0,
        priority_intervals=(OperatingPriorityInterval(-1.0, 1.0, 1.0),),
    )


@pytest.mark.parametrize(
    ("sensitivity", "message"),
    [
        # s**2 underflows to exactly zero at every point.
        (1e-170, "integrand underflowed to zero"),
        # s**2 is subnormal: nonzero but without binary64 precision.
        (1e-160, "diagonal underflowed"),
    ],
)
def test_moment_matrix_rejects_underflowed_positive_moment(
    sensitivity: float,
    message: str,
) -> None:
    # The exact diagonals are s**2 and s**2/3, strictly positive.
    with pytest.raises(RTDExperimentDesignError, match=message):
        _unit_interval_moment(sensitivity)


def test_trace_objective_rejects_underflowed_positive_variance() -> None:
    # Moment ~1e-200 and covariance ~5e-221 are each representable, but the
    # strictly positive trace (~1e-420) is not; it must not be reported as 0.
    moment = _unit_interval_moment(1e-100)
    covariance = _prospective_polynomial_covariance(
        (-1.0, 1.0),
        (1e-110, 1e-110),
        degree=1,
        planning_reference_temperature_c=0.0,
    )
    with pytest.raises(RTDExperimentDesignError, match="objective underflowed"):
        _sensitivity_weighted_trace_objective(covariance, moment)


def test_trace_objective_for_small_but_representable_scale_is_positive() -> None:
    moment = _unit_interval_moment(1e-100)
    covariance = _prospective_polynomial_covariance(
        (-1.0, 1.0),
        (1e-50, 1e-50),
        degree=1,
        planning_reference_temperature_c=0.0,
    )
    result = _sensitivity_weighted_trace_objective(covariance, moment)
    # Analytic: diag(cov) ~ 5e-101 each; diag(M) = 1e-200, 1e-200/3.
    expected = 5e-101 * 1e-200 * (1.0 + 1.0 / 3.0)
    assert math.isclose(result.objective_variance_c2, expected, rel_tol=1e-9)


def _unit_range_plan(
    existing: Sequence[CalibrationRun],
    candidates: Sequence[CalibrationRun],
    *,
    degree: int = 1,
    repeat_policy: experiment_design.RepeatPolicy = "repeats_allowed",
    model: RTDUncertaintyModel | None = None,
    priorities: tuple[OperatingPriorityInterval, ...] = (
        OperatingPriorityInterval(-1, 1, 1),
    ),
    breakpoints: tuple[float, ...] = (),
) -> experiment_design.NextObservationPlan:
    return plan_next_observation(
        model if model is not None else _ConstantSensitivityModel(1.0),
        PolynomialDesignRequest(
            candidates=candidates,
            degree=degree,
            repeat_policy=repeat_policy,
            fitted_minimum_temperature_c=-1,
            fitted_maximum_temperature_c=1,
            nominal_minimum_temperature_c=-2,
            nominal_maximum_temperature_c=2,
            priority_intervals=priorities,
            sensitivity_breakpoints_c=breakpoints,
        ),
        existing_runs=existing,
    )


def _exact_linear_objective(runs: Sequence[CalibrationRun]) -> float:
    # For unit sensitivity and uniform priority on [-1,1], integrate the
    # weighted straight-line prediction variance (D - 2BT + AT²)/(AD - B²)
    # directly. A, B, D are the three independent information entries.
    a = b = d = Fraction(0)
    for run in runs:
        t = Fraction(run.temperature_c)
        w = 1 / Fraction(run.standard_uncertainty_ohms) ** 2
        a += w
        b += w * t
        d += w * t**2
    return float((d + a / 3) / (a * d - b**2))


@pytest.mark.parametrize("policy", ["repeats_allowed", "distinct_only"])
def test_next_observation_exhaustive_against_exact_linear_reference(
    policy: experiment_design.RepeatPolicy,
) -> None:
    # Replicates have different uncertainties. A third run at 1 competes
    # using its own prospective u(R), independent of both historical values.
    existing = [CalibrationRun(1, 3), CalibrationRun(-1, 1), CalibrationRun(1, 2)]
    candidates = [
        CalibrationRun(1, 0.5),
        CalibrationRun(2, 2),
        CalibrationRun(0, 1),
        CalibrationRun(-2, 1),
    ]
    plan = _unit_range_plan(existing, candidates, repeat_policy=policy)
    assert plan == _unit_range_plan(
        existing[::-1], candidates[::-1], repeat_policy=policy
    )
    evidence = plan.evidence
    assert evidence.existing_runs == tuple(sorted(existing))
    assert evidence.request.repeat_policy == policy
    assert evidence.request.degree == 1
    assert evidence.fitted_model_family == "polynomial"
    assert evidence.baseline.trace is not None
    baseline = _exact_linear_objective(existing)
    assert evidence.baseline.trace.objective_variance_c2 == pytest.approx(baseline)
    assert tuple(c.candidate for c in evidence.comparisons) == tuple(sorted(candidates))
    expected = {}
    for row in evidence.comparisons:
        assert row.is_repeat == (row.candidate.temperature_c == 1)
        augmented = row.augmented
        assert augmented.covers_complete_fitted_range
        assert augmented.distinct_temperature_count == (2 if row.is_repeat else 3)
        if row.is_repeat and policy == "distinct_only":
            assert augmented.rejection_reason == "repeat_disallowed"
            assert not augmented.admissible
            assert augmented.scaled_system_condition_number is None
            assert row.objective_reduction_c2 is row.rms_reduction_c is None
            continue
        objective = _exact_linear_objective([*existing, row.candidate])
        expected[row.candidate] = objective
        assert augmented.admissible
        assert augmented.rejection_reason is None
        assert augmented.scaled_system_condition_number is not None
        assert augmented.trace is not None
        assert augmented.trace.objective_variance_c2 == pytest.approx(
            objective, rel=1e-14
        )
        assert row.objective_reduction_c2 == pytest.approx(
            baseline - objective, rel=1e-14
        )
        assert row.rms_reduction_c == pytest.approx(
            math.sqrt(baseline) - math.sqrt(objective), rel=1e-14
        )
    assert plan.best_candidates == (min(expected, key=expected.__getitem__),)
    selected = evidence.selected.score
    if policy == "repeats_allowed":
        assert plan.best_candidates == (CalibrationRun(1, 0.5),)
        assert selected.standard_uncertainties_ohms == (1, 0.5, 2, 3)
    else:
        assert plan.best_candidates == (CalibrationRun(0, 1),)
    assert selected.trace.objective_variance_c2 == pytest.approx(min(expected.values()))


def test_next_observation_exact_ties_and_one_ulp_differences() -> None:
    # In exact arithmetic J=1/2 throughout [-1,1] for this augmentation.
    # In binary64 the center and right endpoint tie, despite different
    # conditioning and repeat status. An interior point scores one ULP lower.
    existing = (CalibrationRun(-1, 1), CalibrationRun(1, 1))
    center = CalibrationRun(0, 1)
    right = CalibrationRun(1, 1)
    tied = _unit_range_plan(existing, [right, center])
    assert tied.best_candidates == (center, right)
    assert tied == _unit_range_plan(existing[::-1], [center, right])
    assert tied.evidence.selected.score.run_temperatures_c == (-1, 0, 1)
    first, second = tied.evidence.comparisons
    assert first.augmented.scaled_system_condition_number != (
        second.augmented.scaled_system_condition_number
    )
    # A higher-temperature candidate can win by a single ULP as well.
    interior = CalibrationRun(0.1, 1)
    close = _unit_range_plan(existing, [center, interior, right])
    assert close.best_candidates == (interior,)
    assert close.evidence.selected.score.trace.objective_variance_c2 == math.nextafter(
        tied.evidence.selected.score.trace.objective_variance_c2, 0.0
    )


def test_next_observation_identifiability_and_incomplete_span() -> None:
    plan = _unit_range_plan(
        [CalibrationRun(0, 1), CalibrationRun(0, 2), CalibrationRun(-1, 1)],
        [CalibrationRun(0, 0.001), CalibrationRun(0.5, 1), CalibrationRun(2, 10)],
        degree=2,
    )
    evidence = plan.evidence
    assert evidence.baseline.rejection_reason == "insufficient_distinct_temperatures"
    repeat, incomplete, complete = evidence.comparisons
    assert repeat.is_repeat
    assert repeat.augmented.rejection_reason == "insufficient_distinct_temperatures"
    assert repeat.augmented.distinct_temperature_count == 2
    assert not repeat.augmented.admissible
    assert incomplete.augmented.admissible
    assert not incomplete.augmented.covers_complete_fitted_range
    assert complete.augmented.covers_complete_fitted_range
    assert all(
        row.objective_reduction_c2 is None and row.rms_reduction_c is None
        for row in evidence.comparisons
    )
    assert plan.best_candidates == (incomplete.candidate,)
    assert not evidence.selected.score.covers_complete_fitted_range
    assert evidence.selected.score.covariance.reference_temperature_c == 0
    assert evidence.selected.score.covariance.scaled_temperature_center_c == -0.25


def test_next_observation_can_repair_ill_conditioned_baseline() -> None:
    plan = _unit_range_plan(
        [CalibrationRun(t, 1) for t in (0, 1e-12, 1)],
        [CalibrationRun(1e-15, 1), CalibrationRun(0.5, 1)],
        degree=2,
    )
    rejected, repaired = plan.evidence.comparisons
    for design in (plan.evidence.baseline, rejected.augmented):
        assert design.rejection_reason == "ill_conditioned"
        assert design.scaled_system_condition_number is not None
        assert design.scaled_system_condition_number > 1e10
        assert design.trace is None
    assert plan.best_candidates == (repaired.candidate,)
    assert repaired.objective_reduction_c2 is repaired.rms_reduction_c is None


def test_next_observation_rejects_numerical_rank_loss_and_all_invalid() -> None:
    existing = [CalibrationRun(-1, 1), CalibrationRun(0, 1)]
    # The two distinct near-zero temperatures coincide after scaling.
    collapsed = CalibrationRun(-1e-24, 1)
    good = CalibrationRun(1, 1)
    plan = _unit_range_plan(existing, [collapsed, good], degree=2)
    assert plan.best_candidates == (good,)
    bad = plan.evidence.comparisons[0].augmented
    assert bad.distinct_temperature_count == 3
    assert bad.rejection_reason == "rank_deficient"
    assert bad.scaled_system_condition_number is None
    with pytest.raises(RTDExperimentDesignError, match="No candidate"):
        _unit_range_plan(existing, [collapsed, CalibrationRun(-1e-12, 1)], degree=2)


def test_next_observation_unscorable_candidate_fails_whole_search() -> None:
    # An arithmetic failure is not evidence that an earlier candidate won.
    with pytest.raises(RTDExperimentDesignError, match="weighting range"):
        _unit_range_plan(
            [CalibrationRun(-1, 1), CalibrationRun(1, 1)],
            [CalibrationRun(0, 1), CalibrationRun(1, 1e-200)],
        )


def test_next_observation_retains_external_history_and_freezes_evidence() -> None:
    model = _ConstantSensitivityModel(1)
    existing = [CalibrationRun(3, 1), CalibrationRun(-3, 2), CalibrationRun(0, 1)]
    candidates = [CalibrationRun(t, 1) for t in (-2, -1, 0, 1, 2)]
    expected = _exact_linear_objective(existing)
    plan = _unit_range_plan(existing, candidates, model=model, breakpoints=(-1.5, 0.25))
    evidence = plan.evidence
    assert evidence.existing_runs_outside_nominal_domain == (
        CalibrationRun(-3, 2),
        CalibrationRun(3, 1),
    )
    assert evidence.baseline.trace is not None
    assert evidence.baseline.trace.objective_variance_c2 == pytest.approx(expected)
    assert evidence.moment.sensitivity_breakpoints_c == (-1.5, 0.25)
    assert evidence.moment.structural_partition_c == (-1, 0.25, 1)
    assert evidence.moment.analytical_pieces is None
    assert evidence.selected.full_range_maximum.status == "not_established"
    assert len(model.evaluated_temperatures) == 62  # once per node for two pieces
    assert all(-1 <= t <= 1 for t in model.evaluated_temperatures)
    assert any("polynomial" in assumption for assumption in evidence.assumptions)
    assert any("independent" in assumption for assumption in evidence.assumptions)
    assert any(
        "Reference-temperature" in assumption for assumption in evidence.assumptions
    )
    frozen = hash(plan)
    existing.clear()
    candidates.clear()
    model.sensitivity_celsius_per_ohm = -1
    assert hash(plan) == frozen
    assert len(evidence.existing_runs) == 3
    assert len(evidence.comparisons) == 5
    assert evidence.moment.moment_matrix[0][0] == pytest.approx(1)
    with pytest.raises(FrozenInstanceError):
        evidence.request.degree = 2  # type: ignore[misc]


def test_next_observation_honors_priorities_and_known_knots() -> None:
    # The sensitivity changes at 0 without a caller-provided breakpoint.
    # With both endpoints observed, the local variance after repeating +1
    # is ((1-T)^2 + (1+T)^2/2)/4 before sensitivity weighting.
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-2, resistance_ohms=98),
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=2, resistance_ohms=101),
        )
    )
    existing = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    candidates = [*existing, CalibrationRun(0, 1)]
    plan = _unit_range_plan(existing, candidates, model=model)
    assert plan.best_candidates == (CalibrationRun(1, 1),)
    evidence = plan.evidence
    assert evidence.moment.structural_partition_c == (-1, 0, 1)
    assert evidence.moment.sensitivity_breakpoints_c == ()
    assert evidence.moment.sensitivity_evaluation_count == 62
    assert evidence.moment.analytical_pieces is not None
    assert len(evidence.moment.analytical_pieces) == 2
    # Integrals over the halves are 5/8 and 3/8 for unit sensitivity.
    assert evidence.selected.score.trace.objective_variance_c2 == pytest.approx(
        (5 / 8 + 4 * 3 / 8) / 2
    )
    priorities = (
        OperatingPriorityInterval(-1, 0, 3),
        OperatingPriorityInterval(0, 1, 0),
    )
    left = _unit_range_plan(existing, candidates, model=model, priorities=priorities)
    assert left.best_candidates == (CalibrationRun(-1, 1),)
    assert left.evidence.moment.priority_intervals == priorities
    assert left.evidence.moment.sensitivity_evaluation_count == 31
    assert left.evidence.selected.score.trace.objective_variance_c2 == pytest.approx(
        3 / 8
    )
    # The unoptimized right half still determines the full-range maximum.
    maximum = left.evidence.selected.full_range_maximum
    assert maximum.status == "established"
    assert maximum.maximum_standard_uncertainty_c == pytest.approx(2.0)
    assert maximum.locations[0].temperature_c == 1.0


def _exact_interpolation_objective(runs: Sequence[CalibrationRun]) -> Fraction:
    """Integrate the independent Lagrange prediction variance on [0, 1]."""
    precision: dict[Fraction, Fraction] = {}
    for run in runs:
        t = Fraction(run.temperature_c)
        precision[t] = (
            precision.get(t, Fraction(0))
            + 1 / Fraction(run.standard_uncertainty_ohms) ** 2
        )
    total = Fraction(0)
    for x, weight in precision.items():
        coefficients = [Fraction(1)]
        for y in precision:
            if y == x:
                continue
            # Multiply by (T - y) / (x - y) in ascending powers of T.
            coefficients = [
                (lower - y * current) / (x - y)
                for lower, current in zip(
                    [Fraction(0), *coefficients],
                    [*coefficients, Fraction(0)],
                    strict=True,
                )
            ]
        total += (
            sum(
                a * b / (i + j + 1)
                for i, a in enumerate(coefficients)
                for j, b in enumerate(coefficients)
            )
            / weight
        )
    return total


def _concentrated_request(
    degree: int, upper: int, weight: float = 1.0
) -> PolynomialDesignRequest:
    return PolynomialDesignRequest(
        degree=degree,
        candidates=tuple(CalibrationRun(t, 0.01) for t in (upper, upper + 1)),
        repeat_policy="distinct_only",
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=upper,
        nominal_minimum_temperature_c=0,
        nominal_maximum_temperature_c=upper + 1,
        priority_intervals=(
            OperatingPriorityInterval(0, 1, weight),
            OperatingPriorityInterval(1, upper, 0),
        ),
    )


@pytest.mark.parametrize(("degree", "upper"), [(12, 26), (8, 34), (5, 72)])
def test_concentrated_priority_ranking_matches_exact_interpolation(
    degree: int, upper: int
) -> None:
    existing = tuple(CalibrationRun(t, 0.01) for t in range(degree))
    request = _concentrated_request(degree, upper)
    expected = {
        candidate: _exact_interpolation_objective((*existing, candidate))
        for candidate in request.candidates
    }
    assert expected[request.candidates[1]] < expected[request.candidates[0]]
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=200, resistance_ohms=300),
        )
    )
    scores = []
    for weight in (1, 3):
        plan = plan_next_observation(
            model, _concentrated_request(degree, upper, weight), existing_runs=existing
        )
        assert plan.best_candidates == (request.candidates[1],)
        assert plan.evidence.moment.priority_normalization_c == weight
        for comparison in plan.evidence.comparisons:
            trace = comparison.augmented.trace
            assert trace is not None
            reference = float(expected[comparison.candidate])
            assert trace.trace_method == "qr_kronrod_squared_norm"
            assert trace.audit_method == "qr_gauss_squared_norm"
            assert trace.factor_audit_allowance_c2 is not None
            assert trace.audit_difference_c2 <= trace.factor_audit_allowance_c2
            assert trace.audit_objective_variance_c2 == pytest.approx(
                reference, rel=5e-7, abs=0
            )
            assert trace.objective_variance_c2 == pytest.approx(
                reference, rel=5e-7, abs=0
            )
            assert trace.weighted_rms_standard_uncertainty_c == math.sqrt(
                trace.objective_variance_c2
            )
        scores.append(plan.evidence.comparisons)
    assert scores[0] == scores[1]


@pytest.mark.parametrize("upper", [26, 27])
def test_covariance_recentered_near_end_of_observed_span(upper: int) -> None:
    # On a fitted interval of [0, 1] the trace terms have modest size, but
    # transforming C_scaled to 0.5 °C can itself wipe out the intercept variance.
    runs = tuple(CalibrationRun(t, 0.01) for t in (*range(12), upper))
    request = replace(
        _concentrated_request(12, upper),
        candidates=runs,
        fitted_maximum_temperature_c=1,
        priority_intervals=(OperatingPriorityInterval(0, 1, 1),),
    )
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=200, resistance_ohms=300),
        )
    )
    plan = plan_complete_design(model, request, run_count=len(runs))
    score = plan.evidence.selected.score
    with localcontext() as context:
        context.prec = 160
        covariance, objective = _decimal_degree_12_reference(
            score.run_temperatures_c,
            score.standard_uncertainties_ohms,
            reference_temperature_c=0.5,
            operating_half_range_c=0.5,
        )
    for i, row in enumerate(score.covariance.covariance_matrix):
        assert row[i] == pytest.approx(float(covariance[i][i]), rel=5e-7, abs=0)
    assert score.trace.trace_method == "qr_kronrod_squared_norm"
    assert _relative_objective_error(plan.objective_variance_c2, objective) < 5e-7
    assert plan.full_range_maximum.status == "established"


def test_factorized_score_with_multiple_weighted_sensitivity_intervals() -> None:
    # On [0, 0.5] the slope is 2 Ω/°C, then 1 Ω/°C. Densities 4 and 1
    # make w*s² constant despite the knot. The normalization is 2.5.
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=0.5, resistance_ohms=101),
            TabulatedRTDPoint(temperature_c=35, resistance_ohms=135.5),
        )
    )
    runs = tuple(CalibrationRun(t, 0.01) for t in (*range(8), 34))
    expected = float(_exact_interpolation_objective(runs) * Fraction(2, 5))
    traces = []
    for weight in (1, 3, 1e-200, 1e200):
        request = replace(
            _concentrated_request(8, 34),
            candidates=runs,
            priority_intervals=(
                OperatingPriorityInterval(0, 0.5, 4 * weight),
                OperatingPriorityInterval(0.5, 1, weight),
                OperatingPriorityInterval(1, 34, 0),
            ),
        )
        plan = plan_complete_design(model, request, run_count=9)
        assert plan.evidence.moment.sensitivity_evaluation_count == 62
        assert plan.objective_variance_c2 == pytest.approx(expected, rel=5e-7, abs=0)
        traces.append(plan.evidence.selected.score.trace)
    assert all(trace == traces[0] for trace in traces)


def test_concentrated_priority_complete_and_budget_optima_with_repeats() -> None:
    # At d+1 distinct temperatures the polynomial through the weighted means
    # is an interpolant, even with replicates and different uncertainties.
    runs = tuple(CalibrationRun(t, 0.01 + 0.001 * (t % 3)) for t in (*range(8), 34))
    request = replace(
        _concentrated_request(8, 34), candidates=runs, repeat_policy="repeats_allowed"
    )
    model = _ConstantSensitivityModel(0.5)
    profile = plan_run_budget_profile(
        model, request, minimum_run_count=9, maximum_run_count=10
    )
    assert len(model.evaluated_temperatures) == 31
    assert profile.moment is not None
    assert profile.moment.factor_reference_temperature_c == 0.5
    assert profile.moment.reference_temperature_c == 17
    for row in profile.rows:
        assert row.plan is not None
        expected = {
            tuple(sorted(runs + extra)): _exact_interpolation_objective(runs + extra)
            / 4
            for extra in combinations_with_replacement(runs, row.run_count - len(runs))
        }
        winner = min(expected, key=expected.__getitem__)
        assert row.plan.runs == winner
        assert row.plan.objective_variance_c2 == pytest.approx(
            float(expected[winner]), rel=5e-7, abs=0
        )
        assert row.plan == plan_complete_design(model, request, run_count=row.run_count)
        assert (
            row.plan.evidence.selected.score.trace.trace_method
            == "qr_kronrod_squared_norm"
        )


def test_cancellation_can_make_the_expanded_trace_negative() -> None:
    runs = tuple(CalibrationRun(t, 0.01) for t in (*range(7), 78))
    request = replace(_concentrated_request(7, 78), candidates=runs)
    plan = plan_complete_design(_ConstantSensitivityModel(1), request, run_count=8)
    trace = plan.evidence.selected.score.trace
    assert trace.expanded_trace_c2 is not None and trace.expanded_trace_c2 < 0
    assert trace.objective_variance_c2 == pytest.approx(
        float(_exact_interpolation_objective(runs)), rel=5e-7, abs=0
    )


def test_clustered_design_uses_qr_for_both_score_and_peak() -> None:
    runs = tuple(CalibrationRun(t, 0.01) for t in (*range(7), 78))
    request = replace(_concentrated_request(7, 78), candidates=runs)
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=1),
            TabulatedRTDPoint(temperature_c=78, resistance_ohms=79),
            TabulatedRTDPoint(temperature_c=79, resistance_ohms=79.000000000001),
        )
    )
    plan = plan_complete_design(model, request, run_count=8)
    assert plan.evidence.selected.score.trace.trace_method == "qr_kronrod_squared_norm"
    # Degree seven interpolates all eight runs. The expanded covariance
    # overstates the resistance variance at the isolated knot by two orders
    # of magnitude, even though the true value there is simply 0.01².
    expected = 0.01 / (79.000000000001 - 79)
    assert plan.full_range_maximum.locations == (
        experiment_design.MaximumUncertaintyLocation(78, "point"),
    )
    assert plan.full_range_maximum.maximum_variance_c2 == pytest.approx(
        expected**2, rel=5e-7
    )


def test_cancellation_requires_valid_consistent_frozen_factors() -> None:
    request = _concentrated_request(8, 34)
    model = _ConstantSensitivityModel(1)
    plan = plan_next_observation(
        model, request, existing_runs=tuple(CalibrationRun(t, 0.01) for t in range(8))
    )
    score = plan.evidence.selected.score
    moment = plan.evidence.moment
    model.sensitivity_celsius_per_ohm = 2
    assert (
        _sensitivity_weighted_trace_objective(score.covariance, moment) == score.trace
    )
    assert len(model.evaluated_temperatures) == 31
    with pytest.raises(RTDExperimentDesignError, match="complete QR"):
        _sensitivity_weighted_trace_objective(
            replace(score.covariance, scaled_qr_upper=()), moment
        )
    for scale, message in (
        (2.0, "disagree"),
        (math.inf, "not finitely"),
        (0.0, "underflowed"),
    ):
        corrupted = tuple(tuple(x * scale for x in row) for row in moment.gauss_factor)
        with pytest.raises(RTDExperimentDesignError, match=message):
            _sensitivity_weighted_trace_objective(
                score.covariance, replace(moment, gauss_factor=corrupted)
            )


def _uniform_priorities(
    density: float, parts: int, half_width: float = 1.0
) -> tuple[OperatingPriorityInterval, ...]:
    step = 2 * half_width / parts
    return tuple(
        OperatingPriorityInterval(
            i * step - half_width, (i + 1) * step - half_width, density
        )
        for i in range(parts)
    )


@pytest.mark.parametrize("parts", [1, 2, 4])
def test_priority_mass_overflow_has_one_error_across_planners(parts: int) -> None:
    # The unsplit product overflows. Splitting makes the individual products
    # finite, but their sum still exceeds the binary64 evidence range.
    priorities = _uniform_priorities(1e308, parts)
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    model = _ConstantSensitivityModel(1)
    message = "Operating-priority normalization is not finitely representable"
    with pytest.raises(RTDExperimentDesignError, match=message):
        _unit_range_plan(candidates[:1], candidates, priorities=priorities, model=model)
    with pytest.raises(RTDExperimentDesignError, match=message):
        _complete_unit_plan(candidates, 2, priorities=priorities, model=model)
    with pytest.raises(RTDExperimentDesignError, match=message):
        _unit_budget_profile(candidates, 2, 3, priorities=priorities, model=model)
    assert not model.evaluated_temperatures


@pytest.mark.parametrize("density", [math.ulp(0.0), sys.float_info.max / 2])
@pytest.mark.parametrize("parts", [1, 2, 4])
def test_representable_extreme_priority_mass_preserves_linear_design(
    density: float, parts: int
) -> None:
    # With four pieces, half a minimum subnormal rounds to zero on each
    # piece. The complete priority mass is still exactly representable.
    priorities = _uniform_priorities(density, parts)
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    plan = _complete_unit_plan(candidates, 2, priorities=priorities)
    moment = plan.evidence.moment
    assert moment.priority_intervals == priorities
    assert moment.priority_normalization_c == 2 * density
    assert moment.accepted_subinterval_count == parts
    assert plan.objective_variance_c2 == pytest.approx(2 / 3, rel=1e-14)


def test_priority_mass_recovers_from_rounded_product_overflow_in_sum() -> None:
    # The two rounded products sum to an overflow. Rounding only after
    # summing their exact values gives the largest finite binary64 number.
    low, high = 4.853771464128252e307, 1.587962269128379e308
    with localcontext() as context:
        context.prec = 350
        exact = Decimal.from_float(low) * Decimal("1.25") + Decimal.from_float(
            high
        ) * Decimal("0.75")
    assert float(exact) == sys.float_info.max
    plan = _complete_unit_plan(
        [CalibrationRun(-1, 1), CalibrationRun(1, 1)],
        2,
        priorities=(
            OperatingPriorityInterval(-1, 0.25, low),
            OperatingPriorityInterval(0.25, 1, high),
        ),
    )
    assert plan.evidence.moment.priority_normalization_c == float(exact)


def test_unrepresentable_positive_priority_mass_cannot_be_reported_as_zero() -> None:
    model = _ConstantSensitivityModel(1)
    with pytest.raises(RTDExperimentDesignError, match="priority normalization"):
        _complete_unit_plan(
            [CalibrationRun(-1, 1), CalibrationRun(1, 1)],
            2,
            model=model,
            priorities=(
                OperatingPriorityInterval(-1, -0.5, math.ulp(0.0)),
                OperatingPriorityInterval(-0.5, 1, 0),
            ),
        )
    assert not model.evaluated_temperatures


@pytest.mark.parametrize("parts", [1, 2, 4])
def test_moment_sum_overflow_is_a_planning_error(parts: int) -> None:
    # The unnormalized integral of (2.1e153 * T)² over [-4, 4] exceeds
    # binary64. Each half is finite, so splitting shifts failure to fsum.
    with pytest.raises(RTDExperimentDesignError, match="moment matrix") as caught:
        _sensitivity_weighted_moment_matrix(
            _ConstantSensitivityModel(2.1e153),
            degree=1,
            fitted_minimum_temperature_c=-4,
            fitted_maximum_temperature_c=4,
            nominal_minimum_temperature_c=-4,
            nominal_maximum_temperature_c=4,
            priority_intervals=_uniform_priorities(1, parts, half_width=4),
        )
    if parts > 1:
        assert isinstance(caught.value.__cause__, OverflowError)


def test_priority_normalization_preserves_third_party_overflow() -> None:
    failure = OverflowError("nominal model overflow")

    class FailingModel(_ConstantSensitivityModel):
        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            raise failure

    with pytest.raises(OverflowError) as caught:
        _complete_unit_plan(
            [CalibrationRun(-1, 1), CalibrationRun(1, 1)], 2, model=FailingModel(1)
        )
    assert caught.value is failure


def test_priority_rescaling_cannot_silently_drop_positive_mass() -> None:
    with pytest.raises(RTDExperimentDesignError, match="density underflowed"):
        _unit_range_plan(
            [CalibrationRun(-1, 1)],
            [CalibrationRun(1, 1)],
            priorities=(
                OperatingPriorityInterval(-1, 0, 1e-300),
                OperatingPriorityInterval(0, 1, 1e200),
            ),
        )


def test_next_observation_high_degree_against_decimal_enumeration() -> None:
    existing = [
        CalibrationRun(t, 0.01) for t in sorted(set(_near_guardrail_temperatures(0.0)))
    ]
    candidates = [CalibrationRun(t, 0.01) for t in (1e-8, 2.5e-6, 0.05, -0.1, 0.15)]
    plan = _unit_range_plan(existing, candidates, degree=12)
    objectives = {}
    for row in plan.evidence.comparisons:
        if row.candidate.temperature_c == 1e-8:
            assert row.augmented.rejection_reason == "ill_conditioned"
            continue
        runs = [*existing, row.candidate]
        with localcontext() as context:
            context.prec = 160
            _, objective = _decimal_degree_12_reference(
                tuple(r.temperature_c for r in runs),
                tuple(r.standard_uncertainty_ohms for r in runs),
                reference_temperature_c=0.0,
                operating_half_range_c=1.0,
            )
        objectives[row.candidate] = objective
        assert row.augmented.trace is not None
        assert (
            _relative_objective_error(
                row.augmented.trace.objective_variance_c2, objective
            )
            < 5e-7
        )
    assert plan.best_candidates == (min(objectives, key=objectives.__getitem__),)


@pytest.mark.parametrize(
    "temperature, uncertainty, error",
    [
        (math.inf, 1, ValueError),
        (10**400, 1, ValueError),
        (math.nan, 1, ValueError),
        (True, 1, TypeError),
        (1, 0, ValueError),
        (1, -1, ValueError),
        (1, math.nan, ValueError),
        (1, math.inf, ValueError),
        (1, False, TypeError),
    ],
)
def test_planning_run_requires_finite_temperature_and_positive_uncertainty(
    temperature: float,
    uncertainty: float,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        CalibrationRun(temperature, uncertainty)


@pytest.mark.parametrize(
    "existing, candidates, degree, policy, message",
    [
        ([], [1], 1, "repeats_allowed", "shortfall of 1"),
        ([0, 0], [1], 3, "repeats_allowed", "shortfall of 2"),
        ([0], [], 1, "repeats_allowed", "At least one candidate"),
        ([0], [-0.0, 0.0], 1, "repeats_allowed", "must be unique"),
        ([0], [0], 1, "repeats_allowed", "every candidate is a repeat"),
        ([0, 1], [1, 0], 1, "distinct_only", "every candidate is a repeat"),
        ([0], [-3, 1], 1, "repeats_allowed", "nominal-sensitivity domain"),
        ([0], [1, 3], 1, "repeats_allowed", "nominal-sensitivity domain"),
    ],
)
def test_next_observation_preflight_precedes_integration(
    existing: list[float],
    candidates: list[float],
    degree: int,
    policy: experiment_design.RepeatPolicy,
    message: str,
) -> None:
    model = _ConstantSensitivityModel(1)
    with pytest.raises(RTDExperimentDesignError, match=message):
        _unit_range_plan(
            [CalibrationRun(t, 1) for t in existing],
            [CalibrationRun(t, u) for u, t in enumerate(candidates, start=1)],
            degree=degree,
            repeat_policy=policy,
            model=model,
        )
    assert not model.evaluated_temperatures


def test_next_observation_rejects_invalid_policy_and_run_types() -> None:
    with pytest.raises(ValueError, match="repeat_policy"):
        _unit_range_plan([], [], repeat_policy="auto")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="CalibrationRun"):
        _unit_range_plan([], [(0, 1)])  # type: ignore[list-item]


def test_next_observation_respects_package_domain_and_third_party_errors() -> None:
    existing = [CalibrationRun(0, 1)]
    candidates = [CalibrationRun(1, 1)]
    narrowed = IEC60751RTDModel(
        r0_ohms=100, minimum_temperature_c=-1, maximum_temperature_c=1
    )
    with pytest.raises(RTDExperimentDesignError, match="nominal-model range"):
        _unit_range_plan(existing, candidates, model=narrowed)

    failure = ValueError("third-party sensitivity error")

    class BrokenModel(_ConstantSensitivityModel):
        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            raise failure

    with pytest.raises(ValueError) as caught:
        _unit_range_plan(existing, candidates, model=BrokenModel(1))
    assert caught.value is failure


def test_next_observation_cannot_win_with_underflowed_covariance() -> None:
    # u² rounds to the smallest subnormal. The two endpoint runs give
    # parameter variances u²/2, which must never be scored as zero.
    tiny = 2.3e-162
    with pytest.raises(RTDExperimentDesignError, match="covariance is not finitely"):
        _unit_range_plan([CalibrationRun(-1, tiny)], [CalibrationRun(1, tiny)])


def test_design_score_rejects_different_range_with_same_midpoint() -> None:
    with pytest.raises(
        RTDExperimentDesignError, match="match the complete fitted range"
    ):
        _score_polynomial_design(
            (-2, 2),
            (1, 1),
            degree=1,
            fitted_minimum_temperature_c=-2,
            fitted_maximum_temperature_c=2,
            moment=_unit_interval_moment(1),
        )


def test_next_observation_freezes_branches_and_computes_maximum_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    branches = Mock(wraps=_numerics._package_sensitivity_pieces)
    maximum = Mock(wraps=_numerics._maximum_from_pieces)
    monkeypatch.setattr(_numerics, "_package_sensitivity_pieces", branches)
    monkeypatch.setattr(_numerics, "_maximum_from_pieces", maximum)
    plan = _unit_range_plan(
        [CalibrationRun(-1, 1), CalibrationRun(1, 1)],
        [CalibrationRun(i / 10, 1) for i in range(-20, 21)],
        model=pt100,
    )
    evidence = plan.evidence
    assert len(evidence.comparisons) == 41
    assert evidence.moment.structural_partition_c == (-1, 0, 1)
    branches.assert_called_once()
    maximum.assert_called_once_with(
        evidence.selected.score.covariance, evidence.moment.analytical_pieces
    )


def _complete_unit_plan(
    candidates: Sequence[CalibrationRun],
    run_count: int,
    *,
    degree: int = 1,
    policy: experiment_design.RepeatPolicy = "repeats_allowed",
    model: RTDUncertaintyModel | None = None,
    priorities: tuple[OperatingPriorityInterval, ...] = (
        OperatingPriorityInterval(-1, 1, 1),
    ),
    breakpoints: tuple[float, ...] = (),
) -> experiment_design.CompleteDesignPlan:
    return plan_complete_design(
        model if model is not None else _ConstantSensitivityModel(1),
        PolynomialDesignRequest(
            candidates=candidates,
            degree=degree,
            repeat_policy=policy,
            fitted_minimum_temperature_c=-1,
            fitted_maximum_temperature_c=1,
            nominal_minimum_temperature_c=-2,
            nominal_maximum_temperature_c=2,
            priority_intervals=priorities,
            sensitivity_breakpoints_c=breakpoints,
        ),
        run_count=run_count,
    )


@pytest.mark.parametrize("policy", ["distinct_only", "repeats_allowed"])
def test_complete_design_matches_independent_weighted_linear_optimum(
    policy: experiment_design.RepeatPolicy,
) -> None:
    candidates = [
        CalibrationRun(-2, 0.5),
        CalibrationRun(-1, 0.25),
        CalibrationRun(-0.25, 1),
        CalibrationRun(0.5, 1.5),
        CalibrationRun(1, 2),
        CalibrationRun(2, 2),
    ]
    # Independently enumerate the raw space and integrate each variance
    # using exact rational arithmetic. These two optima are well separated.
    raw = list(
        combinations(candidates, 4)
        if policy == "distinct_only"
        else combinations_with_replacement(candidates, 4)
    )
    expected = sorted(
        (_exact_linear_objective(runs), runs)
        for runs in raw
        if runs[0].temperature_c <= -1 and runs[-1].temperature_c >= 1
    )
    plan = _complete_unit_plan(candidates, 4, policy=policy)
    assert plan == _complete_unit_plan(candidates[::-1], 4, policy=policy)
    assert plan.runs == expected[0][1]
    if policy == "repeats_allowed":
        assert plan.runs == (CalibrationRun(-1, 0.25),) + (CalibrationRun(2, 2),) * 3
    evidence = plan.evidence
    assert evidence.request.candidates == tuple(candidates)
    assert evidence.request.repeat_policy == policy
    assert evidence.fitted_model_family == "polynomial"
    assert evidence.request.degree == 1
    assert evidence.space.run_count == 4
    assert evidence.space.raw_count == len(raw)
    assert evidence.space.eligible_count == evidence.admissible_count == len(expected)
    assert evidence.rank_deficient_count == evidence.ill_conditioned_count == 0
    assert evidence.exact_tie_count == 1
    assert evidence.status == "globally_solved"
    assert evidence.search_method == "exhaustive"
    assert evidence.next_distinct_objective_variance_c2 == pytest.approx(
        expected[1][0], rel=1e-14
    )
    score = evidence.selected.score
    assert score.trace.objective_variance_c2 == pytest.approx(expected[0][0], rel=1e-14)
    assert score.trace.weighted_rms_standard_uncertainty_c == pytest.approx(
        math.sqrt(expected[0][0]), rel=1e-14
    )
    assert (
        score.covariance.reference_temperature_c
        == evidence.moment.reference_temperature_c
        == 0
    )
    assert score.parameter_rank == 2
    assert score.covers_complete_fitted_range
    assert score.run_temperatures_c == tuple(r.temperature_c for r in plan.runs)
    assert score.standard_uncertainties_ohms == tuple(
        r.standard_uncertainty_ohms for r in plan.runs
    )
    assert score.covariance.scaled_system_condition_number <= 1e10


def test_complete_design_quadratic_replication_matches_lagrange_optimum() -> None:
    # At three support points a quadratic interpolates the three sample means.
    # In x = (T - 50) / 30 the Lagrange polynomials are x(x-1)/2, 1-x²,
    # x(x+1)/2. Their mean squares on [-1, 1] are 2/15, 8/15, 2/15.
    # With unit noise and sensitivity, J is the sum of these weights divided
    # by their run counts. Counts proportional to the square roots minimize J
    # (Cauchy-Schwarz), and for eight runs the optimum is already integral.
    plan = plan_complete_design(
        _ConstantSensitivityModel(1),
        PolynomialDesignRequest(
            candidates=tuple(CalibrationRun(t, 1) for t in (20, 50, 80)),
            degree=2,
            repeat_policy="repeats_allowed",
            fitted_minimum_temperature_c=20,
            fitted_maximum_temperature_c=80,
            nominal_minimum_temperature_c=0,
            nominal_maximum_temperature_c=100,
            priority_intervals=(OperatingPriorityInterval(20, 80, 1),),
        ),
        run_count=8,
    )
    assert plan.evidence.admissible_count == math.comb(7, 2)
    assert plan.evidence.exact_tie_count == 1
    score = plan.evidence.selected.score
    assert score.run_temperatures_c == (20, 20, 50, 50, 50, 50, 80, 80)
    assert score.covariance.reference_temperature_c == 50
    assert score.trace.objective_variance_c2 == pytest.approx(4 / 15, rel=1e-14)


def test_complete_design_joint_optimum_can_replace_a_smaller_optimum() -> None:
    # For N=3 the center is useful. At N=4 the best allocation drops it
    # entirely. A greedy continuation of the N=3 plan cannot do that.
    candidates = [CalibrationRun(t, 1) for t in (-2, -1, 0, 1, 2)]
    small = _complete_unit_plan(candidates, 3)
    large = _complete_unit_plan(candidates, 4)
    assert small.evidence.selected.score.run_temperatures_c == (-2, 0, 2)
    assert large.evidence.selected.score.run_temperatures_c == (-2, -2, 2, 2)
    greedy_best = min(_exact_linear_objective((*small.runs, c)) for c in candidates)
    assert _exact_linear_objective(large.runs) < greedy_best


@pytest.mark.parametrize("policy", ["distinct_only", "repeats_allowed"])
def test_complete_design_preserves_exact_ties_and_canonical_first(
    policy: experiment_design.RepeatPolicy,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (2, -1, -2, 1)]
    plan = _complete_unit_plan(candidates, 3, policy=policy)
    assert plan == _complete_unit_plan(candidates[::-1], 3, policy=policy)
    # (-2, -1, 2) and (-2, 1, 2) both give the same computed minimum.
    assert plan.evidence.exact_tie_count == 2
    assert plan.evidence.selected.score.run_temperatures_c == (-2, -1, 2)
    assert plan.evidence.selected.score.trace.objective_variance_c2 == pytest.approx(
        5 / 13
    )


def test_complete_design_one_ulp_is_not_an_optimization_tie() -> None:
    plan = _complete_unit_plan([CalibrationRun(-1, 1), CalibrationRun(1, 1)], 5)
    # The mathematically symmetric 2+3 and 3+2 allocations differ by one
    # binary64 step after the canonical QR and trace evaluation.
    assert plan.evidence.exact_tie_count == 1
    assert plan.evidence.selected.score.run_temperatures_c == (-1, -1, 1, 1, 1)
    assert plan.evidence.next_distinct_objective_variance_c2 == math.nextafter(
        plan.evidence.selected.score.trace.objective_variance_c2, math.inf
    )


def test_complete_design_degree_12_skips_millions_of_unidentifiable_multisets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temperatures = _near_guardrail_temperatures(2.5e-6)
    candidates = tuple(CalibrationRun(t, 0.01) for t in temperatures)
    # At the exact ceiling the single identifiable support must still run.
    monkeypatch.setattr(experiment_design, "_MAX_COMPLETE_DESIGNS", 1)
    score = Mock(wraps=_numerics._score_canonical_runs)
    monkeypatch.setattr(_numerics, "_score_canonical_runs", score)
    plan = _complete_unit_plan(candidates, 13, degree=12)
    score.assert_called_once()
    assert plan.runs == candidates
    evidence = plan.evidence
    assert evidence.space.raw_count == 5_200_300
    assert evidence.space.eligible_count == evidence.search_limit == 1
    assert evidence.next_distinct_objective_variance_c2 is None
    selected = evidence.selected.score
    assert 9e9 < selected.covariance.scaled_system_condition_number < 1e10
    with localcontext() as context:
        context.prec = 160
        _, objective = _decimal_degree_12_reference(
            temperatures,
            (0.01,) * 13,
            reference_temperature_c=0,
            operating_half_range_c=1,
        )
        assert (
            _relative_objective_error(selected.trace.objective_variance_c2, objective)
            < 5e-7
        )


def test_complete_design_zero_priority_still_requires_full_span_and_maximum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, -0.5, 0, 0.5, 1)]
    priorities = (
        OperatingPriorityInterval(-1, 0, 0),
        OperatingPriorityInterval(0, 1, 3),
    )
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-2, resistance_ohms=98),
            TabulatedRTDPoint(temperature_c=2, resistance_ohms=102),
        )
    )
    moment = Mock(wraps=_numerics._integrate_moment)
    maximum = Mock(wraps=_numerics._maximum_from_pieces)
    monkeypatch.setattr(_numerics, "_integrate_moment", moment)
    monkeypatch.setattr(_numerics, "_maximum_from_pieces", maximum)
    plan = _complete_unit_plan(candidates, 4, model=model, priorities=priorities)
    moment.assert_called_once()
    maximum.assert_called_once()
    assert plan.evidence.moment.priority_intervals == priorities
    assert plan.evidence.selected.score.run_temperatures_c == (-1, 1, 1, 1)
    assert plan.evidence.selected.score.trace.objective_variance_c2 == pytest.approx(
        5 / 18
    )
    worst = plan.evidence.selected.full_range_maximum
    assert worst.maximum_standard_uncertainty_c == pytest.approx(1)
    assert worst.locations[0].temperature_c == -1
    with pytest.raises(RTDExperimentDesignError, match="low coverage"):
        _complete_unit_plan(candidates[1:], 4, model=model, priorities=priorities)


def test_complete_design_freezes_inputs_and_black_box_evidence() -> None:
    candidates = [CalibrationRun(t, 1) for t in (1, 0, -1)]
    model = _ConstantSensitivityModel(2)
    plan = _complete_unit_plan(candidates, 5, model=model, breakpoints=(-1.5, 0.25))
    original = hash(plan)
    candidates.clear()
    model.sensitivity_celsius_per_ohm = -1
    assert hash(plan) == original
    assert len(plan.evidence.request.candidates) == 3
    assert plan.evidence.moment.sensitivity_breakpoints_c == (-1.5, 0.25)
    assert plan.evidence.moment.structural_partition_c == (-1, 0.25, 1)
    assert plan.evidence.moment.moment_matrix[0][0] == pytest.approx(4)
    assert plan.evidence.selected.full_range_maximum.status == "not_established"
    assert len(model.evaluated_temperatures) == 62
    with pytest.raises(FrozenInstanceError):
        plan.evidence.space.run_count = 4  # type: ignore[misc]


@pytest.mark.parametrize(
    "temperatures, count, degree, policy, reason",
    [
        ((), 3, 1, "distinct_only", "At least one candidate"),
        ((-1, 1), 0, 1, "repeats_allowed", "at least 2 runs"),
        ((-1, 0, 1), 2, 2, "repeats_allowed", "at least 3 runs"),
        ((-1, 1), 3, 2, "repeats_allowed", "at least 3 distinct candidates"),
        ((-1, 1), 3, 1, "distinct_only", "cannot exceed"),
        ((-1, 0, 0, 1), 3, 2, "distinct_only", "must be unique"),
        ((-0.5, 1), 2, 1, "distinct_only", "low coverage"),
        ((-1, 0.5), 2, 1, "repeats_allowed", "high coverage"),
        ((-0.5, 0.5), 2, 1, "distinct_only", "low and high coverage"),
        ((-3, -1, 1), 2, 1, "repeats_allowed", "nominal-sensitivity domain"),
    ],
)
def test_complete_design_infeasible_before_integration(
    temperatures: tuple[float, ...],
    count: int,
    degree: int,
    policy: experiment_design.RepeatPolicy,
    reason: str,
) -> None:
    model = _ConstantSensitivityModel(1)
    with pytest.raises(RTDExperimentDesignError, match=reason):
        _complete_unit_plan(
            [CalibrationRun(t, u) for u, t in enumerate(temperatures, start=1)],
            count,
            degree=degree,
            policy=policy,
            model=model,
        )
    assert not model.evaluated_temperatures


def test_complete_design_rejects_invalid_request_types() -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    with pytest.raises(TypeError, match="Run count"):
        _complete_unit_plan(candidates, True)
    with pytest.raises(TypeError, match="Run count"):
        _complete_unit_plan(candidates, 2.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="repeat_policy"):
        _complete_unit_plan(candidates, 2, policy="auto")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must not exceed"):
        _complete_unit_plan(candidates, 14, degree=13)


def test_complete_design_limit_precedes_integration_and_enumeration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _ConstantSensitivityModel(1)
    generate = Mock(side_effect=AssertionError("unexpected search"))
    monkeypatch.setattr(CompleteDesignSpace, "_designs", generate)
    # With mandatory endpoints, allocate the other 11 runs freely.
    candidates = [CalibrationRun(i / 10, 1) for i in range(-10, 11)]
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as caught:
        _complete_unit_plan(candidates, 13, model=model)
    error = caught.value
    assert error.limit == experiment_design._MAX_COMPLETE_DESIGNS
    assert error.space.raw_count == math.comb(33, 13)
    assert error.space.eligible_count == math.comb(31, 11)
    for count in (error.limit, error.space.raw_count, error.space.eligible_count):
        assert str(count) in str(error)
    assert not model.evaluated_temperatures
    generate.assert_not_called()


def test_long_design_at_design_limit_is_rejected_before_numerical_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two mandatory endpoints have N-1 positive allocations. Each needs
    # N observation rows, even when the number of designs fits exactly.
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    model = _ConstantSensitivityModel(1)
    generate = Mock(side_effect=AssertionError("unexpected search"))
    monkeypatch.setattr(CompleteDesignSpace, "_designs", generate)
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as caught:
        _complete_unit_plan(candidates, 20_001, model=model)
    error = caught.value
    assert error.resource == "observation_rows"
    assert error.space.raw_count == 20_002
    assert error.space.eligible_count == 20_000
    assert error.space.observation_row_count == error.count == 400_020_000
    assert error.limit == 400_000
    for count in (20_002, 20_000, error.count, error.limit):
        assert str(count) in str(error)
    assert "observation rows" in str(error)
    assert not model.evaluated_temperatures
    generate.assert_not_called()


def test_row_limit_preserves_expanded_qr_and_binary64_ranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    # At seven runs grouping identical observations as u/sqrt(m) can
    # reverse the ranking of the 3+4 and 4+3 allocations in binary64.
    monkeypatch.setattr(experiment_design, "_MAX_OBSERVATION_ROWS", 42)
    qr = Mock(wraps=_householder_qr_upper)
    monkeypatch.setattr(_numerics, "_householder_qr_upper", qr)
    plan = _complete_unit_plan(candidates, 7)
    assert [len(call.args[0]) for call in qr.call_args_list] == [7] * 6
    assert (
        plan.evidence.observation_row_limit
        == plan.evidence.space.observation_row_count
        == 42
    )
    assert plan.runs == (candidates[0],) * 3 + (candidates[1],) * 4
    assert plan.evidence.exact_tie_count == 1


def test_complete_design_only_rejects_rank_and_conditioning_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every combination contains -1 and 1. Of the six pairs of interiors,
    # one loses rank, three are severely ill-conditioned, and two are usable.
    candidates = [CalibrationRun(t, 1) for t in (-1, -1 + 1e-12, 0, 1e-24, 0.5, 1)]
    trace = Mock(wraps=_numerics._sensitivity_weighted_trace_objective)
    monkeypatch.setattr(_numerics, "_sensitivity_weighted_trace_objective", trace)
    evidence = _complete_unit_plan(candidates, 4, degree=3).evidence
    assert evidence.space.eligible_count == 6
    assert evidence.rank_deficient_count == 1
    assert evidence.ill_conditioned_count == 3
    assert evidence.admissible_count == trace.call_count == 2
    assert evidence.exact_tie_count == 2
    assert evidence.selected.score.run_temperatures_c == (-1, 0, 0.5, 1)


def test_complete_design_no_numerical_solution_is_distinct_from_search_limit() -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, -1 + 1e-12, -1 + 2e-12, 1)]
    with pytest.raises(
        exceptions.RTDNoAdmissibleDesignError,
        match="2 eligible designs .*2 ill-conditioned",
    ):
        _complete_unit_plan(candidates, 3, degree=2)


def test_complete_design_cannot_silently_skip_arithmetic_failures() -> None:
    # (-1, 1) scores successfully before (-1, 2) fails. A partial winner
    # would falsely claim a global minimum over the entire finite set.
    candidates = [
        CalibrationRun(-1, 1),
        CalibrationRun(1, 1),
        CalibrationRun(2, 1e-200),
    ]
    with pytest.raises(RTDExperimentDesignError, match="weighting range"):
        _complete_unit_plan(candidates, 2)


def test_complete_design_refuses_partial_enumeration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        CompleteDesignSpace,
        "_designs",
        Mock(return_value=iter([((0, 0, 1), 2)])),
    )
    with pytest.raises(
        RTDExperimentDesignError, match="disagrees with structural preflight"
    ):
        _complete_unit_plan([CalibrationRun(-1, 1), CalibrationRun(1, 1)], 3)


@pytest.mark.parametrize(
    "policy, eligible",
    [
        ("distinct_only", (1, 4, 6, 4, 1)),
        ("repeats_allowed", (1, 6, 21, 56, 126)),
    ],
)
def test_complete_design_independent_budgets_and_search_limit_gaps(
    monkeypatch: pytest.MonkeyPatch,
    policy: experiment_design.RepeatPolicy,
    eligible: tuple[int, ...],
) -> None:
    # Exhaustively solve each budget independently. With distinct_only
    # a smaller search space becomes feasible again after the middle gap.
    candidates = [CalibrationRun(t, 1) for t in (-1, -0.8, -0.5, 0.5, 0.75, 1)]
    objective = math.inf
    for n, count in enumerate(eligible, start=2):
        evidence = _complete_unit_plan(candidates, n, policy=policy).evidence
        assert evidence.space.eligible_count == count
        assert evidence.selected.score.trace.objective_variance_c2 < objective
        objective = evidence.selected.score.trace.objective_variance_c2

    monkeypatch.setattr(experiment_design, "_MAX_COMPLETE_DESIGNS", 4)
    for n, count in enumerate(eligible, start=2):
        if count > 4:
            with pytest.raises(exceptions.RTDExperimentDesignLimitError):
                _complete_unit_plan(candidates, n, policy=policy)
        else:
            assert (
                _complete_unit_plan(candidates, n, policy=policy).evidence.search_limit
                == 4
            )


def test_complete_design_extreme_counts_retain_typed_limit_error() -> None:
    # Exceeds the default integer-to-decimal digit limit on CPython.
    n = 10**4500
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as caught:
        _complete_unit_plan([CalibrationRun(-1, 1), CalibrationRun(1, 1)], n)
    assert caught.value.space.raw_count == n + 1
    assert caught.value.space.eligible_count == n - 1
    assert caught.value.resource == "eligible_designs"
    assert caught.value.count == n - 1
    assert caught.value.space.observation_row_count == n * (n - 1)
    assert "structurally eligible designs" in str(caught.value)


def _unit_budget_profile(
    candidates: Sequence[CalibrationRun],
    minimum: int,
    maximum: int,
    *,
    degree: int = 1,
    policy: experiment_design.RepeatPolicy = "repeats_allowed",
    model: RTDUncertaintyModel | None = None,
    priorities: tuple[OperatingPriorityInterval, ...] = (
        OperatingPriorityInterval(-1, 1, 1),
    ),
    breakpoints: tuple[float, ...] = (),
) -> experiment_design.RunBudgetProfile:
    return plan_run_budget_profile(
        model if model is not None else _ConstantSensitivityModel(1),
        PolynomialDesignRequest(
            candidates=candidates,
            degree=degree,
            repeat_policy=policy,
            fitted_minimum_temperature_c=-1,
            fitted_maximum_temperature_c=1,
            nominal_minimum_temperature_c=-2,
            nominal_maximum_temperature_c=2,
            priority_intervals=priorities,
            sensitivity_breakpoints_c=breakpoints,
        ),
        minimum_run_count=minimum,
        maximum_run_count=maximum,
    )


@pytest.mark.parametrize("policy", ["distinct_only", "repeats_allowed"])
def test_budget_profile_matches_independent_exact_enumeration(
    policy: experiment_design.RepeatPolicy,
) -> None:
    candidates = [
        CalibrationRun(-2, 0.5),
        CalibrationRun(-1, 0.25),
        CalibrationRun(-0.25, 1),
        CalibrationRun(0.5, 1.5),
        CalibrationRun(1, 2),
        CalibrationRun(2, 2),
    ]
    profile = _unit_budget_profile(candidates, 2, 6, policy=policy)
    assert profile == _unit_budget_profile(candidates[::-1], 2, 6, policy=policy)
    assert profile.minimum_run_count == 2
    assert profile.maximum_run_count == 6
    assert profile.request.repeat_policy == policy
    assert profile.request.candidates == tuple(candidates)
    assert profile.search_limit == experiment_design._MAX_COMPLETE_DESIGNS
    assert profile.relative_monotonicity_allowance == 1e-6
    assert len(profile.rows) == 5
    previous = None
    for n, row in enumerate(profile.rows, start=2):
        raw = (
            combinations(candidates, n)
            if policy == "distinct_only"
            else combinations_with_replacement(candidates, n)
        )
        exact = min(
            _exact_linear_objective(runs)
            for runs in raw
            if runs[0].temperature_c <= -1 and runs[-1].temperature_c >= 1
        )
        assert row.run_count == n
        assert row.status == "globally_solved"
        assert row.plan is not None
        assert row.plan == _complete_unit_plan(candidates, n, policy=policy)
        assert row.plan.evidence.space == row.space
        assert row.plan.evidence.moment is profile.moment
        assert row.blocked_extension_run_counts == ()
        assert row.search_limit_through_run_count is None
        assert _exact_linear_objective(row.plan.runs) == exact
        trace = row.plan.evidence.selected.score.trace
        assert trace.objective_variance_c2 == pytest.approx(exact, rel=1e-14)
        assert trace.weighted_rms_standard_uncertainty_c == pytest.approx(
            math.sqrt(exact), rel=1e-14
        )
        if previous is None:
            assert row.objective_reduction_c2 is row.rms_reduction_c is None
        else:
            assert previous.objective_variance_c2 >= trace.objective_variance_c2
            assert row.objective_reduction_c2 == (
                previous.objective_variance_c2 - trace.objective_variance_c2
            )
            assert row.rms_reduction_c == (
                previous.weighted_rms_standard_uncertainty_c
                - trace.weighted_rms_standard_uncertainty_c
            )
        previous = trace


def test_budget_profile_reoptimizes_and_retains_exact_tie_evidence() -> None:
    candidates = [CalibrationRun(t, 1) for t in (-2, -1, 0, 1, 2)]
    small, large = _unit_budget_profile(candidates, 3, 4).rows
    assert small.plan is not None and large.plan is not None
    assert small.plan.evidence.selected.score.run_temperatures_c == (-2, 0, 2)
    assert large.plan.evidence.selected.score.run_temperatures_c == (-2, -2, 2, 2)
    tied = _unit_budget_profile([r for r in candidates if r.temperature_c], 3, 3)
    assert len(tied.rows) == 1
    row = tied.rows[0]
    assert row.plan is not None
    assert row.plan.evidence.exact_tie_count == 2
    assert row.plan.evidence.selected.score.run_temperatures_c == (-2, -1, 2)
    assert row.objective_reduction_c2 is row.rms_reduction_c is None


def test_budget_profile_freezes_criterion_once_and_keeps_each_maximum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, 0, 1)]
    priorities = (
        OperatingPriorityInterval(-1, 0, 0),
        OperatingPriorityInterval(0, 1, 3),
    )
    moment = Mock(wraps=_numerics._integrate_moment)
    maximum = Mock(wraps=_numerics._maximum_from_pieces)
    monkeypatch.setattr(_numerics, "_integrate_moment", moment)
    monkeypatch.setattr(_numerics, "_maximum_from_pieces", maximum)
    profile = _unit_budget_profile(
        candidates, 2, 5, model=pt100, priorities=priorities, breakpoints=(0.5,)
    )
    moment.assert_called_once()
    assert maximum.call_count == 4
    assert profile.moment is not None
    assert profile.moment.structural_partition_c == (-1, 0, 0.5, 1)
    assert profile.request.priority_intervals == priorities
    assert profile.request.sensitivity_breakpoints_c == (0.5,)
    for row in profile.rows:
        assert row.plan is not None
        assert row.plan.evidence.moment is profile.moment
        assert row.plan.evidence.selected.full_range_maximum.status == "established"
        assert row.plan.evidence.selected.score.covers_complete_fitted_range
    model = _ConstantSensitivityModel(2)
    frozen = _unit_budget_profile(candidates, 2, 4, model=model)
    original = hash(frozen)
    model.sensitivity_celsius_per_ohm = -1
    candidates.clear()
    assert len(model.evaluated_temperatures) == 31
    assert hash(frozen) == original
    assert frozen.moment is not None
    assert frozen.moment.moment_matrix[0][0] == pytest.approx(4)
    with pytest.raises(FrozenInstanceError):
        frozen.rows[0].objective_reduction_c2 = 1  # type: ignore[misc]


def test_budget_profile_resumes_after_distinct_search_limit_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, -0.8, -0.5, 0.5, 0.75, 1)]
    monkeypatch.setattr(experiment_design, "_MAX_COMPLETE_DESIGNS", 4)
    score = Mock(wraps=_numerics._score_canonical_runs)
    monkeypatch.setattr(_numerics, "_score_canonical_runs", score)
    rows = _unit_budget_profile(candidates, 2, 6, policy="distinct_only").rows
    assert [row.space.eligible_count for row in rows] == [1, 4, 6, 4, 1]
    assert score.call_count == 10
    assert [row.status for row in rows] == [
        "globally_solved",
        "globally_solved",
        "search_limit_exceeded",
        "globally_solved",
        "globally_solved",
    ]
    assert rows[2].plan is None
    assert rows[2].search_limit_through_run_count == 4
    for i in (0, 2, 3):
        assert rows[i].objective_reduction_c2 is rows[i].rms_reduction_c is None
    for i in (1, 4):
        assert rows[i].objective_reduction_c2 is not None
        assert rows[i].rms_reduction_c is not None
    # Starting in the gap still permits the later budgets to be solved.
    assert (
        _unit_budget_profile(candidates, 4, 6, policy="distinct_only").rows == rows[2:]
    )


def test_budget_profile_proves_entire_repeated_tail_without_iterating_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, 0, 1)]
    monkeypatch.setattr(experiment_design, "_MAX_COMPLETE_DESIGNS", 3)
    count = Mock(wraps=_complete_design_space)
    monkeypatch.setattr(experiment_design, "_complete_design_space", count)
    profile = _unit_budget_profile(candidates, 2, 10**30)
    assert count.call_count == 3
    assert [r.space.eligible_count for r in profile.rows] == [1, 3, 6]
    last = profile.rows[-1]
    assert last.status == "search_limit_exceeded"
    assert last.limit_reason == "eligible_designs"
    assert last.space.raw_count == 15
    assert last.run_count == 4
    assert last.search_limit_through_run_count == profile.maximum_run_count == 10**30
    assert last.plan is None
    assert last.objective_reduction_c2 is last.rms_reduction_c is None
    model = _ConstantSensitivityModel(1)
    skipped = _unit_budget_profile(candidates, 4, 10**30, model=model)
    assert skipped.rows == (last,)
    assert skipped.moment is None
    assert skipped.request.candidates == tuple(candidates)
    assert skipped.assumptions == profile.assumptions
    assert skipped.criterion == "sensitivity_weighted_i_optimal"
    assert skipped.fitted_model_family == "polynomial"
    assert not model.evaluated_temperatures


def test_profile_row_limit_proves_repeat_tail_without_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    model = _ConstantSensitivityModel(1)
    generate = Mock(side_effect=AssertionError("unexpected search"))
    monkeypatch.setattr(CompleteDesignSpace, "_designs", generate)
    profile = _unit_budget_profile(candidates, 633, 10**30, model=model)
    (row,) = profile.rows
    assert row.status == "search_limit_exceeded"
    assert row.limit_reason == "observation_rows"
    assert row.run_count == 633
    assert row.space.observation_row_count == 400_056
    assert row.search_limit_through_run_count == 10**30
    assert row.plan is None and profile.moment is None
    assert profile.searched_observation_rows == 0
    assert not model.evaluated_temperatures
    generate.assert_not_called()


def test_profile_rejects_cumulative_work_before_first_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sum N(N-1) for N=2..144 is 995,280. The next small budget crosses
    # the profile ceiling even though it meets both per-budget ceilings.
    model = _ConstantSensitivityModel(1)
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    generate = Mock(side_effect=AssertionError("unexpected search"))
    monkeypatch.setattr(CompleteDesignSpace, "_designs", generate)
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as caught:
        _unit_budget_profile(candidates, 2, 10**30, model=model)
    error = caught.value
    assert error.resource == "profile_observation_rows"
    assert error.limit == 1_000_000
    assert error.count == 1_016_160
    assert error.space.run_count == 145
    assert error.space.observation_row_count == 20_880
    assert "profile" in str(error) and "145" in str(error)
    assert str(error.count) in str(error) and str(error.limit) in str(error)
    assert not model.evaluated_temperatures
    generate.assert_not_called()


def test_profile_work_resumes_after_distinct_gap_and_excludes_skipped_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, -0.8, -0.5, 0.5, 0.75, 1)]
    # C(4,N-2) * N gives 2, 12, 24, 20, 6. Exclude only the gap.
    monkeypatch.setattr(experiment_design, "_MAX_OBSERVATION_ROWS", 20)
    monkeypatch.setattr(experiment_design, "_MAX_PROFILE_OBSERVATION_ROWS", 40)
    profile = _unit_budget_profile(candidates, 2, 6, policy="distinct_only")
    assert profile.observation_row_limit == 20
    assert (
        profile.searched_observation_rows == profile.profile_observation_row_limit == 40
    )
    assert [row.limit_reason for row in profile.rows] == [
        None,
        None,
        "observation_rows",
        None,
        None,
    ]
    gap, resumed, last = profile.rows[2:]
    assert gap.status == "search_limit_exceeded"
    assert gap.search_limit_through_run_count == 4
    assert resumed.plan == _complete_unit_plan(candidates, 5, policy="distinct_only")
    assert resumed.objective_reduction_c2 is None
    assert last.objective_reduction_c2 is not None
    monkeypatch.setattr(experiment_design, "_MAX_PROFILE_OBSERVATION_ROWS", 39)
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as caught:
        _unit_budget_profile(candidates, 2, 6, policy="distinct_only")
    assert caught.value.space.run_count == 6
    assert caught.value.count == 40


def test_profile_counts_qr_rejections_toward_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1e12)]
    monkeypatch.setattr(experiment_design, "_MAX_PROFILE_OBSERVATION_ROWS", 8)
    profile = _unit_budget_profile(candidates, 2, 3)
    assert all(row.status == "no_admissible_design" for row in profile.rows)
    assert profile.searched_observation_rows == 8


def test_budget_profile_numeric_unavailability_can_recover() -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1.1e10)]
    two, three, four = _unit_budget_profile(candidates, 2, 4).rows
    assert two.status == "no_admissible_design"
    assert two.ill_conditioned_count == two.space.eligible_count == 1
    assert two.rank_deficient_count == 0
    assert two.plan is None
    assert two.search_limit_through_run_count is None
    assert three.plan is not None and four.plan is not None
    assert three.ill_conditioned_count == 1
    assert three.plan.evidence.selected.score.run_temperatures_c == (-1, 1, 1)
    for row in (two, three):
        assert row.objective_reduction_c2 is row.rms_reduction_c is None
    assert four.objective_reduction_c2 is not None and four.objective_reduction_c2 > 0
    unusable = _unit_budget_profile([candidates[0], CalibrationRun(1, 1e12)], 2, 4)
    assert all(r.status == "no_admissible_design" for r in unusable.rows)


def test_budget_profile_permits_genuine_binary64_plateau() -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(0, 1e10), CalibrationRun(1, 1)]
    last = _unit_budget_profile(candidates, 2, 3, policy="distinct_only").rows[-1]
    assert last.objective_reduction_c2 == last.rms_reduction_c == 0
    assert last.blocked_extension_run_counts == ()


def test_budget_profile_detects_loss_of_every_admissible_extension() -> None:
    # Rescaling the design to the exterior points makes both extensions of
    # the precise central pair fail the QR guard. Each surviving triple has
    # only one central observation. With both exterior points the four-run
    # design passes the conditioning check again.
    h = 1e-10
    candidates = [
        CalibrationRun(-2, 1.1e10),
        CalibrationRun(-h, 1),
        CalibrationRun(h, 1),
        CalibrationRun(2, 1.1e10),
    ]
    profile = plan_run_budget_profile(
        _ConstantSensitivityModel(1),
        PolynomialDesignRequest(
            candidates=candidates,
            degree=1,
            repeat_policy="distinct_only",
            fitted_minimum_temperature_c=-h,
            fitted_maximum_temperature_c=h,
            nominal_minimum_temperature_c=-2,
            nominal_maximum_temperature_c=2,
            priority_intervals=(OperatingPriorityInterval(-h, h, 1),),
        ),
        minimum_run_count=2,
        maximum_run_count=4,
    )
    two, three, four = profile.rows
    assert two.plan is not None and three.plan is not None and four.plan is not None
    assert two.plan.runs == tuple(candidates[1:3])
    assert three.ill_conditioned_count == 2
    assert three.blocked_extension_run_counts == (2,)
    assert four.blocked_extension_run_counts == ()
    assert four.ill_conditioned_count == 0
    # Integrate analytically in x=T/h, with observations at +/-1 and +/-2e10.
    # The triple has one precise point, and two weak symmetric exterior points.
    triple = _exact_linear_objective(
        [
            CalibrationRun(-2e10, 1.1e10),
            CalibrationRun(1, 1),
            CalibrationRun(2e10, 1.1e10),
        ]
    )
    assert three.objective_reduction_c2 == pytest.approx(2 / 3 - triple)
    assert three.rms_reduction_c == pytest.approx(math.sqrt(2 / 3) - math.sqrt(triple))
    assert four.plan.evidence.selected.score.trace.objective_variance_c2 < 2 / 3


@pytest.mark.parametrize("policy", ["distinct_only", "repeats_allowed"])
def test_budget_invariant_requires_every_exact_minimizer_to_be_blocked(
    monkeypatch: pytest.MonkeyPatch,
    policy: experiment_design.RepeatPolicy,
) -> None:
    # Two tied minima at N=3. Simulate a larger objective at N=4, with a QR
    # rejection for every extension of the canonical winner only. The other
    # minimizer still has an admissible extension, so the increase must fail.
    candidates = [CalibrationRun(t, 1 if t else 1e8) for t in (-2, -1, 0, 1, 2)]
    _force_budget_objectives(monkeypatch, {4: 1.0})
    original = _numerics._score_canonical_runs
    blocked = [{-2, -1, 2}]

    def score(
        runs: tuple[CalibrationRun, ...],
        distinct: int,
        moment: experiment_design.SensitivityWeightedMomentMatrix,
    ) -> experiment_design.PolynomialDesignScore:
        if len(runs) == 4:
            support = {r.temperature_c for r in runs}
            if any(winner <= support for winner in blocked):
                raise _numerics._InadmissibleDesign(RTDFitError("rank loss"))
        return original(runs, distinct, moment)

    monkeypatch.setattr(_numerics, "_score_canonical_runs", score)
    with pytest.raises(RTDExperimentDesignError, match="monotonicity invariant"):
        _unit_budget_profile(candidates, 3, 4, policy=policy)
    blocked.append({-2, 1, 2})
    first, last = _unit_budget_profile(candidates, 3, 4, policy=policy).rows
    assert first.plan is not None and first.plan.evidence.exact_tie_count == 2
    assert last.blocked_extension_run_counts == (3,)
    assert last.rank_deficient_count > 0


def _force_budget_objectives(
    monkeypatch: pytest.MonkeyPatch, objectives: dict[int, float]
) -> None:
    original = _numerics._score_canonical_runs

    def score(
        runs: tuple[CalibrationRun, ...],
        distinct: int,
        moment: experiment_design.SensitivityWeightedMomentMatrix,
    ) -> experiment_design.PolynomialDesignScore:
        result = original(runs, distinct, moment)
        if len(runs) not in objectives:
            return result
        value = objectives[len(runs)]
        return replace(
            result,
            trace=replace(
                result.trace,
                objective_variance_c2=value,
                weighted_rms_standard_uncertainty_c=math.sqrt(value),
            ),
        )

    monkeypatch.setattr(_numerics, "_score_canonical_runs", score)


@pytest.mark.parametrize("scale", [1e-250, 1.0, 1e250])
def test_budget_invariant_fixed_relative_margin_never_clamps_scores(
    monkeypatch: pytest.MonkeyPatch, scale: float
) -> None:
    candidates = [CalibrationRun(-1, 1), CalibrationRun(1, 1)]
    boundary = scale - 1e-6 * scale
    objectives = {2: math.nextafter(boundary, math.inf), 3: scale}
    _force_budget_objectives(monkeypatch, objectives)
    small, large = _unit_budget_profile(candidates, 2, 3).rows
    assert small.plan is not None and large.plan is not None
    assert (
        small.plan.evidence.selected.score.trace.objective_variance_c2 == objectives[2]
    )
    assert large.plan.evidence.exact_tie_count == 2
    assert large.objective_reduction_c2 == objectives[2] - scale < 0
    assert large.rms_reduction_c == math.sqrt(objectives[2]) - math.sqrt(scale) < 0
    assert large.blocked_extension_run_counts == ()
    objectives[2] = math.nextafter(boundary, 0)
    with pytest.raises(RTDExperimentDesignError, match="monotonicity invariant"):
        _unit_budget_profile(candidates, 2, 3)


def test_budget_invariant_checks_across_gaps_and_accumulated_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, -0.5, 0, 0.5, 1)]
    objectives = {2: 1.0, 3: 1.0000006, 4: 1.0000012, 5: 2.0}
    _force_budget_objectives(monkeypatch, objectives)
    with pytest.raises(RTDExperimentDesignError, match="between 2 and 4 runs"):
        _unit_budget_profile(candidates, 2, 4)
    monkeypatch.setattr(experiment_design, "_MAX_COMPLETE_DESIGNS", 1)
    with pytest.raises(RTDExperimentDesignError, match="between 2 and 5 runs"):
        _unit_budget_profile(candidates, 2, 5, policy="distinct_only")


@pytest.mark.parametrize("delta", [2.5e-6, 2.5000001e-6])
def test_budget_degree_12_end_to_end_allowance_against_decimal(
    monkeypatch: pytest.MonkeyPatch, delta: float
) -> None:
    # Compare every QR-admissible computed score to an independent 160-digit
    # information inverse and closed-form integral. These nearly coincident
    # candidate pairs exercise the 1e10 guard and close-score regime.
    candidates = [CalibrationRun(t, 0.01) for t in _near_guardrail_temperatures(delta)]
    original = _numerics._score_canonical_runs
    references: dict[int, list[Decimal]] = {13: [], 14: [], 15: []}

    def checked_score(
        runs: tuple[CalibrationRun, ...],
        distinct: int,
        moment: experiment_design.SensitivityWeightedMomentMatrix,
    ) -> experiment_design.PolynomialDesignScore:
        score = original(runs, distinct, moment)
        with localcontext() as context:
            context.prec = 160
            _, reference = _decimal_degree_12_reference(
                tuple(r.temperature_c for r in runs),
                tuple(r.standard_uncertainty_ohms for r in runs),
                reference_temperature_c=0,
                operating_half_range_c=1,
            )
            references[len(runs)].append(reference)
            assert (
                _relative_objective_error(score.trace.objective_variance_c2, reference)
                < 5e-7
            )
        return score

    monkeypatch.setattr(_numerics, "_score_canonical_runs", checked_score)
    profile = _unit_budget_profile(candidates, 13, 15, degree=12)
    assert [r.space.eligible_count for r in profile.rows] == [1, 13, 91]
    assert [len(values) for values in references.values()] == [1, 9, 50]
    previous = Decimal("Infinity")
    for row in profile.rows:
        assert row.plan is not None
        assert row.blocked_extension_run_counts == ()
        minimum = min(references[row.run_count])
        assert minimum < previous
        previous = minimum
        actual = row.plan.evidence.selected.score.trace.objective_variance_c2
        assert _relative_objective_error(actual, minimum) < 5e-7


@pytest.mark.parametrize(
    "minimum, maximum, error, reason",
    [
        (True, 3, TypeError, "integer"),
        (2, False, TypeError, "integer"),
        (2.0, 3, TypeError, "integer"),
        (2, 3.0, TypeError, "integer"),
        (3, 2, ValueError, "cannot exceed"),
        (2, 4, RTDExperimentDesignError, "cannot exceed"),
        (1, 3, RTDExperimentDesignError, "at least 2 runs"),
    ],
)
def test_budget_profile_rejects_invalid_bounds_before_search(
    minimum: int, maximum: int, error: type[Exception], reason: str
) -> None:
    candidates = [CalibrationRun(t, 1) for t in (-1, 0, 1)]
    model = _ConstantSensitivityModel(1)
    with pytest.raises(error, match=reason):
        _unit_budget_profile(
            candidates, minimum, maximum, policy="distinct_only", model=model
        )
    assert not model.evaluated_temperatures


def test_budget_profile_propagates_later_arithmetic_and_model_failures() -> None:
    # The first budget succeeds. The only triple includes an unrepresentable
    # weight, so the comparison cannot safely return a partial profile.
    candidates = [
        CalibrationRun(-1, 1),
        CalibrationRun(0, 1e-200),
        CalibrationRun(1, 1),
    ]
    with pytest.raises(RTDExperimentDesignError, match="weighting range"):
        _unit_budget_profile(candidates, 2, 3, policy="distinct_only")
    failure = ValueError("failure in a third-party model")
    model = Mock(spec=_ConstantSensitivityModel)
    model.temperature_sensitivity_celsius_per_ohm.side_effect = failure
    with pytest.raises(ValueError) as caught:
        _unit_budget_profile(candidates, 2, 3, model=model)
    assert caught.value is failure
