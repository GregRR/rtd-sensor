# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Independent references for fitted polynomial prediction uncertainty."""

import inspect
import math
from dataclasses import FrozenInstanceError
from fractions import Fraction

import pytest

from rtd_sensor.fitting import (
    CalibrationObservation,
    PolynomialFitResult,
    fit_polynomial,
)
from rtd_sensor.uncertainty import (
    propagate_fit_covariance_to_resistance,
    propagate_fit_covariance_to_temperature,
)


def _interpolation_variance(
    nodes: tuple[float, ...], uncertainties: tuple[float, ...], t: float
) -> float:
    # Saturated fits interpolate the observations. Compute the sum of squared
    # Lagrange contributions exactly for the binary64 inputs, independently
    # of the fitted coefficients, covariance, QR and basis transformations.
    points = tuple(map(Fraction, nodes))
    variance = Fraction(0)
    for x, u in zip(points, uncertainties, strict=True):
        basis = math.prod((Fraction(t) - y) / (x - y) for y in points if y != x)
        variance += (Fraction(u) * basis) ** 2
    return float(variance)


_CLUSTERED = tuple(10 * i / 6 for i in range(7)) + (100.0,)
_DEGREE_12 = (-1.0, -0.8, -0.6, -0.4, -0.2, 0.0, 2.5e-6, 0.2, 0.4, 0.6, 0.8, 0.9, 1.0)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("nodes", "uncertainties", "interior"),
    [
        (_CLUSTERED, (0.01,) * 8, (0.25, 5.125, 50.0)),
        (_DEGREE_12, (0.01,) * 13, (-0.7, 1.25e-6, 0.3)),
        ((-1.0, 1.0), (1e-9, 1.0), (-0.75, 0.0, 0.75)),
        ((-4.0, -1.0, 0.0, 2.0, 3.0), (0.02, 0.04, 0.01, 0.005, 0.03), (-2.0, 0.5)),
    ],
)
def test_saturated_predictions_match_exact_interpolation(
    nodes: tuple[float, ...],
    uncertainties: tuple[float, ...],
    interior: tuple[float, ...],
    reverse: bool,
) -> None:
    observations = [
        CalibrationObservation(t, 100 + 0.4 * t, standard_uncertainty_ohms=u)
        for t, u in zip(nodes, uncertainties, strict=True)
    ]
    if reverse:
        observations.reverse()
    fit = fit_polynomial(observations, degree=len(nodes) - 1)
    assert fit.evidence.residual_degrees_of_freedom == 0
    if nodes == _DEGREE_12:
        assert fit.evidence.scaled_system_condition_number > 9e9
    for t in nodes + interior:
        forward = propagate_fit_covariance_to_resistance(t, fit_result=fit)
        expected = _interpolation_variance(nodes, uncertainties, t)
        assert forward.resistance_variance_ohms_squared == pytest.approx(
            expected, rel=5e-7, abs=0
        )
        assert forward.resistance_standard_uncertainty_ohms == pytest.approx(
            math.sqrt(expected), rel=5e-7, abs=0
        )
        inverse = propagate_fit_covariance_to_temperature(
            forward.resistance_ohms, fit_result=fit
        )
        # Inversion can round to a different temperature. Use that coordinate
        # and the fitted slope, including any small departure from 0.4 ohm/°C.
        expected_t = _interpolation_variance(
            nodes, uncertainties, inverse.temperature_c
        )
        expected_t /= (
            fit.model.resistance_sensitivity_ohms_per_celsius(inverse.temperature_c)
            ** 2
        )
        assert inverse.temperature_variance_celsius_squared == pytest.approx(
            expected_t, rel=5e-7, abs=0
        )
        assert inverse.temperature_standard_uncertainty_c == pytest.approx(
            math.sqrt(expected_t), rel=5e-7, abs=0
        )


def test_narrowed_interval_preserves_reference_covariance() -> None:
    # Moving the reference to 0.5 °C shifts it far from the QR center of 50 °C.
    fit = fit_polynomial(
        [
            CalibrationObservation(t, 100 + 0.4 * t, standard_uncertainty_ohms=0.01)
            for t in _CLUSTERED
        ],
        degree=7,
        minimum_temperature_c=0,
        maximum_temperature_c=1,
    )
    covariance = fit.evidence.parameter_covariance
    assert covariance is not None
    assert fit.evidence.scaled_temperature_center_c == 50.0
    assert fit.model.reference_temperature_c == 0.5
    expected = _interpolation_variance(_CLUSTERED, (0.01,) * 8, 0.5)
    assert covariance.covariance_matrix[0][0] == pytest.approx(
        expected, rel=5e-7, abs=0
    )
    for t in (0.0, 0.5, 1.0):
        result = propagate_fit_covariance_to_resistance(t, fit_result=fit)
        assert result.parameter_covariance is covariance
        assert result.parameter_sensitivity_vector == tuple(
            (t - 0.5) ** i for i in range(8)
        )
        assert result.resistance_variance_ohms_squared == pytest.approx(
            _interpolation_variance(_CLUSTERED, (0.01,) * 8, t), rel=5e-7, abs=0
        )


@pytest.mark.parametrize("weight_scale", [None, 1.0, 1e-80, 1e80])
def test_residual_scale_includes_weights_and_degrees_of_freedom(
    weight_scale: float | None,
) -> None:
    # Each end has two readings 1 ohm either side of its mean. The fit is
    # 102 + 2T, and the endpoint means are independent. With raw end weights
    # 1 and w, SSE = 2 + 2w and residual df = 2. The variances of the means
    # are (1+w)/2 and (1+w)/(2w), unchanged under common rescaling.
    w = 1 if weight_scale is None else 4
    observations = [
        CalibrationObservation(
            t,
            102 + 2 * t + delta,
            weight=None if weight_scale is None else weight_scale * (1 if t < 0 else w),
        )
        for t in (-1.0, 1.0)
        for delta in (-1.0, 1.0)
    ]
    fit = fit_polynomial(observations, degree=1)
    covariance = fit.evidence.parameter_covariance
    assert covariance is not None
    assert covariance.estimation_method == "residual_variance_scaled_least_squares"
    for t in (-1.0, -0.5, 0.0, 1.0):
        variance = (1 + w) / 8 * ((1 - t) ** 2 + (1 + t) ** 2 / w)
        result = propagate_fit_covariance_to_resistance(t, fit_result=fit)
        assert result.resistance_variance_ohms_squared == pytest.approx(
            variance, rel=1e-12
        )
        inverse = propagate_fit_covariance_to_temperature(
            result.resistance_ohms, fit_result=fit
        )
        assert inverse.temperature_variance_celsius_squared == pytest.approx(
            variance / 4, rel=1e-12
        )


def _replicated_line(u: float | None, slope: float = 1.0) -> PolynomialFitResult:
    # This arrangement gives exactly zero residuals in the Householder solve.
    return fit_polynomial(
        [
            CalibrationObservation(t, (4 + t) * slope, standard_uncertainty_ohms=u)
            for t in (-1.0, -1.0, 1.0, 1.0)
        ],
        degree=1,
    )


@pytest.mark.parametrize("u", [None, 1e-150, 0.01, 1e150])
def test_zero_residuals_preserve_the_absolute_uncertainty_scale(
    u: float | None,
) -> None:
    fit = _replicated_line(u)
    assert not any(fit.evidence.residuals_ohms)
    # At the midpoint, the prediction is the average of all four readings.
    expected = 0.0 if u is None else u / 2
    prediction = propagate_fit_covariance_to_resistance(0, fit_result=fit)
    assert prediction.resistance_standard_uncertainty_ohms == pytest.approx(
        expected, abs=0, rel=1e-14
    )
    inverse = propagate_fit_covariance_to_temperature(
        prediction.resistance_ohms, fit_result=fit
    )
    assert inverse.temperature_variance_celsius_squared == pytest.approx(
        expected**2, abs=0, rel=1e-14
    )


@pytest.mark.parametrize("weight", [None, 2.0])
def test_saturated_fit_without_absolute_scale_has_no_prediction(
    weight: float | None,
) -> None:
    fit = fit_polynomial(
        [CalibrationObservation(t, 4 + t, weight=weight) for t in (-1.0, 1.0)], degree=1
    )
    reason = "residual_variance_requires_positive_degrees_of_freedom"
    assert fit.evidence.parameter_covariance_unavailable_reason == reason
    with pytest.raises(ValueError, match=reason):
        propagate_fit_covariance_to_resistance(0, fit_result=fit)
    with pytest.raises(ValueError, match=reason):
        propagate_fit_covariance_to_temperature(4, fit_result=fit)


@pytest.mark.parametrize("u", [1e-200, 2.3e-162, 1e200])
def test_unrepresentable_absolute_covariance_preserves_conversion(u: float) -> None:
    # At 2.3e-162 u² is positive, but u²/4 rounds to zero.
    fit = _replicated_line(u)
    assert fit.model.celsius_to_resistance(0) == pytest.approx(4)
    assert fit.evidence.parameter_covariance is None
    with pytest.raises(ValueError, match="covariance_not_finitely_representable"):
        propagate_fit_covariance_to_resistance(0, fit_result=fit)


def test_underflowed_residual_variance_cannot_claim_a_perfect_fit() -> None:
    fit = fit_polynomial(
        [
            CalibrationObservation(t, r * 1e-170)
            for t, r in ((-1, 3), (0, 4.25), (1, 5))
        ],
        degree=1,
    )
    assert any(fit.evidence.residuals_ohms)
    assert fit.evidence.parameter_covariance is None
    assert (
        fit.evidence.parameter_covariance_unavailable_reason
        == "covariance_not_finitely_representable"
    )


@pytest.mark.parametrize(("u", "slope"), [(1e-150, 2.0**70), (1e150, 2.0**-70)])
def test_unrepresentable_temperature_variance_fails_explicitly(
    u: float, slope: float
) -> None:
    fit = _replicated_line(u, slope)
    forward = propagate_fit_covariance_to_resistance(0, fit_result=fit)
    assert forward.resistance_variance_ohms_squared > 0
    with pytest.raises(ValueError, match="variance is not finitely representable"):
        propagate_fit_covariance_to_temperature(forward.resistance_ohms, fit_result=fit)


def test_prediction_reuses_immutable_private_factor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rtd_sensor import fitting

    fit = _replicated_line(0.02)
    factor = fit.evidence._prediction_qr
    assert factor is not None
    assert "_prediction_qr" not in repr(fit)
    assert (
        "_prediction_qr"
        not in inspect.signature(fitting.PolynomialFitEvidence).parameters
    )
    with pytest.raises(FrozenInstanceError):
        setattr(factor, "scale", 1.0)  # noqa: B010
    assert isinstance(factor.upper, tuple)
    assert all(isinstance(row, tuple) for row in factor.upper)

    def unexpected_solve(*args: object, **kwargs: object) -> None:
        pytest.fail("Prediction must not refit the observations")

    monkeypatch.setattr(fitting, "_householder_qr_upper", unexpected_solve)
    for t in (-0.5, 0.0, 0.5):
        result = propagate_fit_covariance_to_resistance(t, fit_result=fit)
        assert result.resistance_variance_ohms_squared == pytest.approx(
            0.0001 * (1 + t * t)
        )
    assert fit.evidence._prediction_qr is factor
