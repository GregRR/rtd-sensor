# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import math
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from rtd_sensor import pt100, pt1000
from rtd_sensor.exceptions import InvalidRTDModelError
from rtd_sensor.models import (
    CallendarVanDusenRTDModel,
    IEC60751RTDModel,
    PiecewisePolynomialRTDModel,
    PiecewisePolynomialSegment,
    PolynomialRTDModel,
)


@pytest.mark.parametrize(
    "temperature_c",
    [-200.0, -100.0, 0.0, 25.0, 100.0, 850.0],
)
def test_nominal_100_ohm_model_matches_pt100(
    temperature_c: float,
) -> None:
    model = IEC60751RTDModel(r0_ohms=100.0)

    assert model.celsius_to_resistance(temperature_c) == pytest.approx(
        pt100.celsius_to_resistance(temperature_c)
    )


@pytest.mark.parametrize(
    "temperature_c",
    [-200.0, -100.0, 0.0, 25.0, 100.0, 850.0],
)
def test_nominal_1000_ohm_model_matches_pt1000(
    temperature_c: float,
) -> None:
    model = IEC60751RTDModel(r0_ohms=1000.0)

    assert model.celsius_to_resistance(temperature_c) == pytest.approx(
        pt1000.celsius_to_resistance(temperature_c)
    )


def test_characterized_r0_is_exact_at_zero_celsius() -> None:
    model = IEC60751RTDModel(r0_ohms=100.017)

    assert model.celsius_to_resistance(0.0) == 100.017
    assert model.resistance_to_celsius(100.017) == 0.0


def test_characterized_r0_scales_standard_curve() -> None:
    model = IEC60751RTDModel(r0_ohms=100.017)
    nominal_ratio = pt100.celsius_to_resistance(100.0) / 100.0

    assert model.celsius_to_resistance(100.0) == pytest.approx(
        100.017 * nominal_ratio,
        abs=1e-12,
    )


def test_declared_range_can_be_narrower_than_standard_curve() -> None:
    model = IEC60751RTDModel(
        r0_ohms=100.017,
        minimum_temperature_c=20.0,
        maximum_temperature_c=120.0,
    )

    assert model.resistance_to_celsius(
        model.celsius_to_resistance(20.0)
    ) == pytest.approx(20.0, abs=1e-9)
    assert model.resistance_to_celsius(
        model.celsius_to_resistance(120.0)
    ) == pytest.approx(120.0, abs=1e-9)

    with pytest.raises(ValueError):
        model.celsius_to_resistance(19.999)
    with pytest.raises(ValueError):
        model.celsius_to_resistance(120.001)


def test_declared_range_rejects_resistance_outside_range() -> None:
    model = IEC60751RTDModel(
        r0_ohms=100.0,
        minimum_temperature_c=-50.0,
        maximum_temperature_c=250.0,
    )

    below = pt100.celsius_to_resistance(-50.001)
    above = pt100.celsius_to_resistance(250.001)

    with pytest.raises(ValueError):
        model.resistance_to_celsius(below)
    with pytest.raises(ValueError):
        model.resistance_to_celsius(above)


@pytest.mark.parametrize(
    "r0_ohms",
    [0.0, -1.0, math.inf, -math.inf, math.nan],
)
def test_model_rejects_invalid_r0(r0_ohms: float) -> None:
    with pytest.raises(ValueError):
        IEC60751RTDModel(r0_ohms=r0_ohms)


@pytest.mark.parametrize("r0_ohms", [1e308, 5e-324])
def test_model_rejects_r0_with_unrepresentable_scaled_outputs(r0_ohms: float) -> None:
    with pytest.raises(InvalidRTDModelError, match="finite positive"):
        IEC60751RTDModel(r0_ohms=r0_ohms)


def test_model_scaling_check_uses_declared_narrowed_range() -> None:
    # Over the full PT-385 range this R0 overflows at 850 °C, but the declared
    # range keeps every output representable.
    model = IEC60751RTDModel(r0_ohms=1e308, maximum_temperature_c=0.0)

    assert model.celsius_to_resistance(0.0) == 1e308
    assert model.resistance_to_celsius(1e308) == 0.0
    assert math.isfinite(model.temperature_sensitivity_celsius_per_ohm(0.0))


def test_iec_scaled_reciprocal_uses_only_declared_slope_range() -> None:
    # The reciprocal overflows at 850 °C but stays finite below zero.
    with pytest.raises(InvalidRTDModelError, match="sensitivity"):
        IEC60751RTDModel(r0_ohms=1.6e-306)
    model = IEC60751RTDModel(r0_ohms=1.6e-306, maximum_temperature_c=0)
    assert math.isfinite(model.temperature_sensitivity_celsius_per_ohm(0))


def test_scaled_sensitivity_checks_multiple_stationary_points() -> None:
    # r'(x) = 1 + 400x² - 40000x⁴ is 1 at both endpoints and the origin.
    # It reaches 2 at x = ±sqrt(0.005), overflowing only away from all three.
    with pytest.raises(InvalidRTDModelError, match="sensitivity"):
        PolynomialRTDModel(
            reference_resistance_ohms=1e308,
            coefficients=(1.0, 0.0, 400 / 3, 0.0, -8000.0),
            minimum_temperature_c=-0.1,
            maximum_temperature_c=0.1,
        )


@pytest.mark.parametrize("piecewise", [False, True])
@pytest.mark.parametrize(
    ("coefficients", "invalid_scale", "valid_scale"),
    [
        # r'(x) = 2 - 120x². Both endpoints are safe, the peak overflows.
        ((2.0, 0.0, -40.0), 1e308, 8e307),
        # r'(x) = 0.4 + 60x². At the minimum only the reciprocal overflows.
        ((0.4, 0.0, 20.0), 1e-308, 2e-308),
    ],
)
def test_polynomial_scaling_checks_interior_slope_extrema(
    piecewise: bool,
    coefficients: tuple[float, ...],
    invalid_scale: float,
    valid_scale: float,
) -> None:
    # The stationary point is neither the interval midpoint nor zero Celsius.
    origin = 12.5
    lower, upper = origin - 0.1, origin + 0.09

    def build(scale: float) -> PolynomialRTDModel | PiecewisePolynomialRTDModel:
        if piecewise:
            return PiecewisePolynomialRTDModel(
                reference_resistance_ohms=scale,
                reference_temperature_c=origin,
                segments=(
                    PiecewisePolynomialSegment(
                        minimum_temperature_c=lower,
                        maximum_temperature_c=upper,
                        temperature_origin_c=origin,
                        coefficients=(1.0, *coefficients),
                    ),
                ),
            )
        return PolynomialRTDModel(
            reference_resistance_ohms=scale,
            reference_temperature_c=origin,
            coefficients=coefficients,
            minimum_temperature_c=lower,
            maximum_temperature_c=upper,
        )

    with pytest.raises(InvalidRTDModelError, match="sensitivity"):
        build(invalid_scale)
    model = build(valid_scale)
    assert (
        model.resistance_sensitivity_ohms_per_celsius(origin)
        == valid_scale * coefficients[0]
    )
    assert math.isfinite(model.temperature_sensitivity_celsius_per_ohm(origin))


@pytest.mark.parametrize(
    ("a", "b", "c", "scale"),
    [
        (1.5, -10.0, 0.65, 1e308),
        (0.8, 8.0, -0.53, 1e-308),
        # Same scaled slope, but squaring the raw coefficients underflows.
        (0.8e-200, 8e-200, -0.53e-200, 1e-108),
    ],
)
def test_cvd_scaling_checks_negative_branch_extremum(
    a: float, b: float, c: float, scale: float
) -> None:
    # An interior witness suffices to prove each failure independently of
    # the production quadratic solver for the exact extremum.
    def usable(t: float) -> bool:
        slope = scale * (a + 2 * b * t + c * t**2 * (4 * t - 300))
        return math.isfinite(slope) and slope > 0 and math.isfinite(1 / slope)

    assert usable(-0.1) and usable(0) and not usable(-0.05)
    with pytest.raises(InvalidRTDModelError, match="sensitivity"):
        CallendarVanDusenRTDModel(
            r0_ohms=scale,
            a=a,
            b=b,
            c=c,
            minimum_temperature_c=-0.1,
            maximum_temperature_c=0,
        )


def test_cvd_extremum_survives_large_finite_coefficients() -> None:
    # Squaring 600C would overflow even though both sensitivities are finite.
    model = CallendarVanDusenRTDModel(
        r0_ohms=8e247,
        a=1.5e60,
        b=-1e121,
        c=6.5e179,
        minimum_temperature_c=-1e-61,
        maximum_temperature_c=0,
    )
    assert model.resistance_sensitivity_ohms_per_celsius(-5e-62) == pytest.approx(
        8e307 * (1.5 + 1 - 0.4875)
    )


@pytest.mark.parametrize("side", ["left", "right"])
def test_scaled_sensitivity_checks_both_piecewise_join_limits(side: str) -> None:
    # Slopes rise from 1 to 2 on the left or fall from 2 to 1 on the
    # right. Both outer endpoints are safe with the chosen reference.
    left = (1.0, 2.0, 5.0) if side == "left" else (1.0, 1.0)
    right = (1.0, 2.0, -5.0) if side == "right" else (1.0, 1.0)
    segments = (
        PiecewisePolynomialSegment(
            minimum_temperature_c=-0.1, maximum_temperature_c=0, coefficients=left
        ),
        PiecewisePolynomialSegment(
            minimum_temperature_c=0, maximum_temperature_c=0.1, coefficients=right
        ),
    )
    with pytest.raises(InvalidRTDModelError, match="sensitivity"):
        PiecewisePolynomialRTDModel(reference_resistance_ohms=1e308, segments=segments)
    model = PiecewisePolynomialRTDModel(
        reference_resistance_ohms=8e307, segments=segments
    )
    assert model.resistance_sensitivity_ohms_per_celsius(0) == 8e307 * right[1]


@pytest.mark.parametrize(
    "build",
    [
        lambda r0: CallendarVanDusenRTDModel(
            r0_ohms=r0,
            a=3.9083e-3,
            b=-5.775e-7,
            minimum_temperature_c=0.0,
            maximum_temperature_c=500.0,
        ),
        lambda r0: PolynomialRTDModel(
            reference_resistance_ohms=r0,
            coefficients=(1.0, 0.004),
            minimum_temperature_c=0.0,
            maximum_temperature_c=100.0,
        ),
    ],
)
def test_custom_models_reject_unrepresentable_scaling(build: Any) -> None:
    with pytest.raises(InvalidRTDModelError):
        build(1.7e308)
    with pytest.raises(InvalidRTDModelError):
        build(5e-324)
    assert math.isclose(build(100.0).celsius_to_resistance(0.0), 100.0)


@pytest.mark.parametrize(
    ("minimum_temperature_c", "maximum_temperature_c"),
    [
        (-201.0, 100.0),
        (-100.0, 851.0),
        (100.0, 100.0),
        (101.0, 100.0),
        (math.nan, 100.0),
        (-100.0, math.inf),
    ],
)
def test_model_rejects_invalid_declared_range(
    minimum_temperature_c: float,
    maximum_temperature_c: float,
) -> None:
    with pytest.raises(ValueError):
        IEC60751RTDModel(
            r0_ohms=100.0,
            minimum_temperature_c=minimum_temperature_c,
            maximum_temperature_c=maximum_temperature_c,
        )


def test_model_is_immutable() -> None:
    model = IEC60751RTDModel(r0_ohms=100.0)

    with pytest.raises(FrozenInstanceError):
        model.r0_ohms = 101.0  # type: ignore[misc]
