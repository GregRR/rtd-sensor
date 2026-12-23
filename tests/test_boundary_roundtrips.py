# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import math
import random

import pytest

from rtd_sensor._curves import IEC_60751_PT385
from rtd_sensor._models import RTDModel
from rtd_sensor.exceptions import InvalidRTDModelError, RTDOutOfRangeError
from rtd_sensor.models import (
    CallendarVanDusenRTDModel,
    IEC60751RTDModel,
    TabulatedRTDModel,
    TabulatedRTDPoint,
)

IEC_A = 3.9083e-3
IEC_B = -5.775e-7
IEC_C = -4.183e-12


def _generic_iec_model(r0_ohms: float) -> RTDModel:
    return RTDModel(
        name="boundary test RTD",
        reference_resistance_ohms=r0_ohms,
        curve=IEC_60751_PT385,
    )


@pytest.mark.parametrize(
    ("r0_ohms", "temperature_c"),
    [
        (768.7896875216958, -200.0),
        (755.0950204485852, 850.0),
    ],
)
def test_regression_characterized_r0_exact_boundary_round_trip(
    r0_ohms: float,
    temperature_c: float,
) -> None:
    """Regression for R0 values that previously rounded outside the curve."""
    model = IEC60751RTDModel(r0_ohms=r0_ohms)

    resistance = model.celsius_to_resistance(temperature_c)

    assert model.resistance_to_celsius(resistance) == temperature_c


@pytest.mark.parametrize(
    ("r0", "lower", "upper"),
    [
        (100.0, 0.0, 25.0),
        (100.0, -100.0, -25.0),
        (100.017, -50.0, 250.0),
        (1000.24, 17.625, 180.75),
        (500.0, -200.0, -12.5),
        (100.0, 42.25, 850.0),
        (1e308, -100.0, 0.0),
        (1.6e-306, -200.0, 0.0),
    ],
)
def test_declared_iec_endpoints_are_exact_and_strict_in_ohms(
    r0: float, lower: float, upper: float
) -> None:
    model = IEC60751RTDModel(
        r0, minimum_temperature_c=lower, maximum_temperature_c=upper
    )
    for endpoint, outside in ((lower, -math.inf), (upper, math.inf)):
        resistance = model.celsius_to_resistance(endpoint)
        assert model.resistance_to_celsius(resistance) == endpoint
        with pytest.raises(RTDOutOfRangeError, match="declared model range"):
            model.resistance_to_celsius(math.nextafter(resistance, outside))


@pytest.mark.parametrize(("lower", "upper"), [(20.0, 26.0), (-117.0, 5.0)])
def test_iec_inward_resistance_neighbors_remain_in_range(
    lower: float, upper: float
) -> None:
    # These inward neighbors round to the same normalized ratios as the
    # endpoints. The full IEC inverse drifts outside at both ends.
    model = IEC60751RTDModel(
        100, minimum_temperature_c=lower, maximum_temperature_c=upper
    )
    for endpoint, inside in ((lower, math.inf), (upper, -math.inf)):
        resistance = math.nextafter(model.celsius_to_resistance(endpoint), inside)
        temperature = model.resistance_to_celsius(resistance)
        assert lower <= temperature <= upper
        assert temperature == pytest.approx(endpoint, abs=1e-12)


def test_restricted_iec_keeps_resolvable_interior_neighbors() -> None:
    model = IEC60751RTDModel(100, minimum_temperature_c=0, maximum_temperature_c=25)
    full = IEC60751RTDModel(100)
    for endpoint, inside in ((0.0, math.inf), (25.0, -math.inf)):
        resistance = math.nextafter(model.celsius_to_resistance(endpoint), inside)
        temperature = model.resistance_to_celsius(resistance)
        assert 0 < temperature < 25
        assert temperature == full.resistance_to_celsius(resistance)


def test_iec_rejects_indistinguishable_declared_endpoints() -> None:
    lower = 25.0
    upper = math.nextafter(lower, math.inf)
    model = IEC60751RTDModel(100)
    assert model.celsius_to_resistance(lower) == model.celsius_to_resistance(upper)
    with pytest.raises(InvalidRTDModelError, match="endpoint resistances"):
        IEC60751RTDModel(100, minimum_temperature_c=lower, maximum_temperature_c=upper)


def test_iec_endpoint_distinction_is_checked_after_scaling() -> None:
    # Adjacent temperatures have distinct ratios here, but multiplying
    # those ratios by 500 rounds both to the same binary64 resistance.
    lower = 78.0
    upper = math.nextafter(lower, math.inf)
    model = IEC60751RTDModel(
        1, minimum_temperature_c=lower, maximum_temperature_c=upper
    )
    low_r = model.celsius_to_resistance(lower)
    high_r = model.celsius_to_resistance(upper)
    assert low_r < high_r
    assert model.resistance_to_celsius(low_r) == lower
    assert model.resistance_to_celsius(high_r) == upper
    assert 500 * low_r == 500 * high_r
    with pytest.raises(InvalidRTDModelError, match="endpoint resistances"):
        IEC60751RTDModel(500, minimum_temperature_c=lower, maximum_temperature_c=upper)


def test_restricted_iec_round_trips_independently_varied_limits_and_r0() -> None:
    rng = random.Random(6075109)
    for _ in range(256):
        lower, upper = sorted((rng.uniform(-200, 850), rng.uniform(-200, 850)))
        model = IEC60751RTDModel(
            10 ** rng.uniform(-3, 6),
            minimum_temperature_c=lower,
            maximum_temperature_c=upper,
        )
        for endpoint in (lower, upper):
            resistance = model.celsius_to_resistance(endpoint)
            assert model.resistance_to_celsius(resistance) == endpoint


def test_iec_boundaries_round_trip_across_seeded_r0_sample() -> None:
    """Exercise endpoint round trips over many deterministic R0 scalings."""
    random_generator = random.Random(20260809)

    for _ in range(1024):
        # Span well beyond normal Pt100/Pt1000 R0 values so the test exercises
        # floating-point scaling rather than a few fortunate decimal values.
        r0_ohms = 10.0 ** random_generator.uniform(-3.0, 6.0)
        model = _generic_iec_model(r0_ohms)

        for temperature_c in (
            model.minimum_temperature_c,
            model.maximum_temperature_c,
        ):
            resistance = model.celsius_to_resistance(temperature_c)
            converted = model.resistance_to_celsius(resistance)
            assert converted == pytest.approx(temperature_c, abs=1e-12)


@pytest.mark.parametrize(
    ("temperature_c", "direction"),
    [
        (-200.0, -math.inf),
        (850.0, math.inf),
    ],
)
def test_curve_accepts_only_one_outward_ulp_at_ratio_boundary(
    temperature_c: float,
    direction: float,
) -> None:
    """The normalization margin is exactly one representable float."""
    boundary_ratio = IEC_60751_PT385.resistance_ratio(temperature_c)
    one_ulp_outside = math.nextafter(boundary_ratio, direction)
    two_ulps_outside = math.nextafter(one_ulp_outside, direction)

    assert (
        IEC_60751_PT385.temperature_from_resistance_ratio(one_ulp_outside)
        == temperature_c
    )

    with pytest.raises(ValueError, match="supported range"):
        IEC_60751_PT385.temperature_from_resistance_ratio(two_ulps_outside)


@pytest.mark.parametrize(
    ("temperature_c", "direction"),
    [
        (-200.0, -math.inf),
        (850.0, math.inf),
    ],
)
def test_public_model_still_rejects_resistance_beyond_boundary(
    temperature_c: float,
    direction: float,
) -> None:
    """Ratio normalization must not widen the public resistance range."""
    model = _generic_iec_model(755.0950204485852)
    boundary_resistance = model.celsius_to_resistance(temperature_c)
    outside_resistance = math.nextafter(boundary_resistance, direction)

    with pytest.raises(ValueError, match="supported .* range"):
        model.resistance_to_celsius(outside_resistance)


def test_custom_cvd_boundaries_round_trip_across_seeded_parameter_space() -> None:
    """Stress declared boundaries across varied valid custom CVD models."""
    random_generator = random.Random(60751)

    for index in range(300):
        r0_ohms = 10.0 ** random_generator.uniform(-3.0, 6.0)
        a = IEC_A * random_generator.uniform(0.97, 1.03)
        b = IEC_B * random_generator.uniform(0.90, 1.10)
        c = IEC_C * random_generator.uniform(0.90, 1.10)

        range_kind = index % 3
        if range_kind == 0:
            minimum_temperature_c = random_generator.uniform(-200.0, -1.0)
            maximum_temperature_c = random_generator.uniform(1.0, 850.0)
            model_c: float | None = c
        elif range_kind == 1:
            minimum_temperature_c = random_generator.uniform(0.0, 100.0)
            maximum_temperature_c = random_generator.uniform(101.0, 850.0)
            model_c = None
        else:
            minimum_temperature_c = random_generator.uniform(-200.0, -101.0)
            maximum_temperature_c = random_generator.uniform(-100.0, -0.001)
            model_c = c

        model = CallendarVanDusenRTDModel(
            r0_ohms=r0_ohms,
            a=a,
            b=b,
            c=model_c,
            minimum_temperature_c=minimum_temperature_c,
            maximum_temperature_c=maximum_temperature_c,
        )

        for temperature_c in (
            minimum_temperature_c,
            maximum_temperature_c,
        ):
            resistance = model.celsius_to_resistance(temperature_c)
            converted = model.resistance_to_celsius(resistance)
            assert converted == pytest.approx(temperature_c, abs=1e-9)


def test_tabulated_source_knots_round_trip_across_seeded_tables() -> None:
    """Exercise exact source-knot round trips over varied monotonic tables."""
    random_generator = random.Random(20260816)

    for _ in range(256):
        temperatures_c = [random_generator.uniform(-200.0, 0.0)]
        resistances_ohms = [10.0 ** random_generator.uniform(-2.0, 4.0)]

        for _ in range(2):
            temperatures_c.append(
                temperatures_c[-1] + 10.0 ** random_generator.uniform(-3.0, 3.0)
            )
            resistances_ohms.append(
                resistances_ohms[-1] + 10.0 ** random_generator.uniform(-6.0, 4.0)
            )

        points = tuple(
            TabulatedRTDPoint(temperature_c=temperature_c, resistance_ohms=resistance)
            for temperature_c, resistance in zip(
                temperatures_c, resistances_ohms, strict=True
            )
        )
        model = TabulatedRTDModel(points=points)

        for point in points:
            resistance = model.celsius_to_resistance(point.temperature_c)
            temperature = model.resistance_to_celsius(point.resistance_ohms)
            assert resistance == point.resistance_ohms
            assert temperature == point.temperature_c
            assert model.resistance_to_celsius(resistance) == point.temperature_c
            assert model.celsius_to_resistance(temperature) == point.resistance_ohms
