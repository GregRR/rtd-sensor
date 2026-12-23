# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from rtd_sensor import fitting, portable
from rtd_sensor.exceptions import (
    InvalidPortableModelDefinitionError,
    RTDOutOfRangeError,
)
from rtd_sensor.models import (
    CallendarVanDusenRTDModel,
    IEC60751RTDModel,
    PiecewisePolynomialRTDModel,
    PiecewisePolynomialSegment,
    PolynomialRTDModel,
    TabulatedRTDModel,
    TabulatedRTDPoint,
)


def _round_trip(model: portable.PortableRTDModel) -> portable.PortableModelDefinition:
    artifact = portable.model_to_portable_definition(model)
    encoded = json.dumps(artifact, allow_nan=False)
    decoded = json.loads(encoded)
    return portable.model_from_portable_definition(decoded)


def _assert_behavior_matches(
    original: portable.PortableRTDModel,
    reconstructed: portable.PortableRTDModel,
    temperatures_c: list[float],
) -> None:
    assert type(reconstructed) is type(original)
    for temperature_c in temperatures_c:
        original_resistance = original.celsius_to_resistance(temperature_c)
        reconstructed_resistance = reconstructed.celsius_to_resistance(temperature_c)
        assert reconstructed_resistance == pytest.approx(original_resistance, rel=1e-14)
        reconstructed_temperature = reconstructed.resistance_to_celsius(
            reconstructed_resistance
        )
        assert reconstructed_temperature == pytest.approx(temperature_c, abs=1e-10)
        assert reconstructed.resistance_sensitivity_ohms_per_celsius(
            temperature_c
        ) == original.resistance_sensitivity_ohms_per_celsius(temperature_c)
        assert reconstructed.temperature_sensitivity_celsius_per_ohm(
            temperature_c
        ) == original.temperature_sensitivity_celsius_per_ohm(temperature_c)


def test_characterized_iec_model_round_trip_preserves_behavior_and_range() -> None:
    model = IEC60751RTDModel(
        r0_ohms=100.017,
        minimum_temperature_c=-50.0,
        maximum_temperature_c=250.0,
    )

    loaded = _round_trip(model)

    assert isinstance(loaded.model, IEC60751RTDModel)
    assert loaded.model.r0_ohms == 100.017
    assert loaded.model.minimum_temperature_c == -50.0
    assert loaded.model.maximum_temperature_c == 250.0
    _assert_behavior_matches(model, loaded.model, [-50.0, 0.0, 100.0, 250.0])
    for endpoint in (-50.0, 250.0):
        resistance = model.celsius_to_resistance(endpoint)
        assert loaded.model.resistance_to_celsius(resistance) == endpoint


def test_portable_iec_rejects_indistinguishable_resistance_limits() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(100))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["minimum_temperature_c"] = 25.0
    definition["maximum_temperature_c"] = math.nextafter(25.0, math.inf)
    with pytest.raises(
        InvalidPortableModelDefinitionError, match="endpoint resistances"
    ):
        portable.model_from_portable_definition(artifact)


def test_fitted_iec_r0_can_be_reconstructed_without_refitting() -> None:
    source_model = IEC60751RTDModel(r0_ohms=100.037)
    observations = (
        fitting.CalibrationObservation(
            temperature_c=0.0,
            resistance_ohms=source_model.celsius_to_resistance(0.0),
        ),
        fitting.CalibrationObservation(
            temperature_c=100.0,
            resistance_ohms=source_model.celsius_to_resistance(100.0),
        ),
    )
    fit = fitting.fit_iec60751_r0(
        observations,
        minimum_temperature_c=-50.0,
        maximum_temperature_c=250.0,
    )

    artifact = portable.model_to_portable_definition(fit.model)
    loaded = portable.model_from_portable_definition(json.loads(json.dumps(artifact)))

    assert isinstance(loaded.model, IEC60751RTDModel)
    assert loaded.model.r0_ohms == fit.model.r0_ohms
    assert loaded.model.minimum_temperature_c == -50.0
    assert loaded.model.maximum_temperature_c == 250.0
    _assert_behavior_matches(fit.model, loaded.model, [-50.0, 0.0, 100.0, 250.0])


def test_custom_cvd_round_trip_preserves_behavior() -> None:
    model = CallendarVanDusenRTDModel(
        r0_ohms=100.025,
        a=3.91e-3,
        b=-5.8e-7,
        c=-4.2e-12,
        minimum_temperature_c=-100.0,
        maximum_temperature_c=250.0,
    )

    loaded = _round_trip(model)

    assert isinstance(loaded.model, CallendarVanDusenRTDModel)
    assert loaded.model.c == -4.2e-12
    _assert_behavior_matches(model, loaded.model, [-100.0, 0.0, 100.0, 250.0])


def test_positive_only_cvd_omits_unused_c() -> None:
    model = CallendarVanDusenRTDModel(
        r0_ohms=100.0,
        a=-6.0e-4,
        b=1.0e-5,
        minimum_temperature_c=50.0,
        maximum_temperature_c=100.0,
    )

    artifact = portable.model_to_portable_definition(model)
    definition = artifact["definition"]

    assert isinstance(definition, dict)
    assert "c" not in definition
    loaded = portable.model_from_portable_definition(artifact)
    assert isinstance(loaded.model, CallendarVanDusenRTDModel)
    assert loaded.model.c is None


def test_polynomial_round_trip_preserves_behavior_and_parameters() -> None:
    model = PolynomialRTDModel(
        reference_resistance_ohms=1000.0,
        reference_temperature_c=25.0,
        coefficients=(0.004, 1e-6),
        minimum_temperature_c=-20.0,
        maximum_temperature_c=120.0,
    )

    loaded = _round_trip(model)

    assert isinstance(loaded.model, PolynomialRTDModel)
    assert loaded.model.reference_resistance_ohms == 1000.0
    assert loaded.model.reference_temperature_c == 25.0
    assert loaded.model.coefficients == (0.004, 1e-6)
    _assert_behavior_matches(model, loaded.model, [-20.0, 25.0, 80.0, 120.0])


def test_fitted_polynomial_can_be_reconstructed_without_refitting() -> None:
    observations = (
        fitting.CalibrationObservation(temperature_c=0.0, resistance_ohms=100.0),
        fitting.CalibrationObservation(temperature_c=50.0, resistance_ohms=119.5),
        fitting.CalibrationObservation(temperature_c=100.0, resistance_ohms=139.0),
        fitting.CalibrationObservation(temperature_c=150.0, resistance_ohms=158.5),
    )
    fit = fitting.fit_polynomial(observations, degree=1)

    artifact = portable.model_to_portable_definition(fit.model)
    loaded = portable.model_from_portable_definition(json.loads(json.dumps(artifact)))

    assert isinstance(loaded.model, PolynomialRTDModel)
    assert loaded.model.coefficients == fit.model.coefficients
    assert loaded.model.reference_resistance_ohms == fit.model.reference_resistance_ohms
    _assert_behavior_matches(fit.model, loaded.model, [0.0, 75.0, 150.0])


def test_piecewise_round_trip_rederives_same_continuity_adjustments() -> None:
    model = PiecewisePolynomialRTDModel(
        reference_resistance_ohms=100.0,
        segments=(
            PiecewisePolynomialSegment(
                minimum_temperature_c=-10.0,
                maximum_temperature_c=0.0,
                coefficients=(1.0, 0.01),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=0.0,
                maximum_temperature_c=10.0,
                coefficients=(1.0, 0.01),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=10.0,
                maximum_temperature_c=20.0,
                coefficients=(0.999999, 0.01),
            ),
        ),
        maximum_continuity_adjustment_ratio=2e-6,
    )

    artifact = portable.model_to_portable_definition(model)
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    assert "continuity_adjustments" not in definition

    loaded = portable.model_from_portable_definition(artifact)
    assert isinstance(loaded.model, PiecewisePolynomialRTDModel)
    assert loaded.model.continuity_adjustments == model.continuity_adjustments
    _assert_behavior_matches(model, loaded.model, [-10.0, 0.0, 10.0, 20.0])


def test_metadata_is_preserved_without_affecting_model_construction() -> None:
    model = IEC60751RTDModel(r0_ohms=100.017)
    metadata = {
        "source": "calibration record 2026-08",
        "nested": {"lab": "Example", "flags": [True, None, 3]},
    }

    artifact = portable.model_to_portable_definition(model, metadata=metadata)
    loaded = portable.model_from_portable_definition(json.loads(json.dumps(artifact)))

    assert loaded.metadata == metadata
    assert loaded.model.name == "IEC 60751 RTD"


def test_model_names_and_python_provenance_are_not_serialized_implicitly() -> None:
    model = PolynomialRTDModel(
        reference_resistance_ohms=100.0,
        reference_temperature_c=0.0,
        coefficients=(0.004,),
        minimum_temperature_c=-20.0,
        maximum_temperature_c=100.0,
        name="Probe serial 123",
        coefficient_source="Private calibration certificate",
    )

    artifact = portable.model_to_portable_definition(model)

    assert "metadata" not in artifact
    assert "Probe serial 123" not in json.dumps(artifact)
    assert "Private calibration certificate" not in json.dumps(artifact)


def test_tabulated_artifact_separates_source_notes_and_snapshots_rows() -> None:
    model = TabulatedRTDModel(
        name="Private probe",
        table_source="Example table",
        source_precision="0.1 Ω",
        points=(
            TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
            TabulatedRTDPoint(temperature_c=50, resistance_ohms=119.4),
        ),
    )
    assert portable.model_to_portable_definition(model) == {
        "artifact_type": "portable_model_definition",
        "format_version": 1,
        "model_kind": "tabulated",
        "definition": {
            "interpolation_method": "linear",
            "points": [
                {"temperature_c": 0, "resistance_ohms": 100},
                {"temperature_c": 50, "resistance_ohms": 119.4},
            ],
        },
    }
    notes = {
        "table_source": model.table_source,
        "source_precision": model.source_precision,
        "interpolation_method": "cubic",
    }
    artifact: dict[str, Any] = portable.model_to_portable_definition(
        model, metadata=notes
    )
    loaded = portable.model_from_portable_definition(artifact)
    artifact["definition"]["points"][1]["resistance_ohms"] = 999
    assert loaded.metadata == notes
    assert isinstance(loaded.model, TabulatedRTDModel)
    assert loaded.model.table_source is None
    assert loaded.model.source_precision is None
    assert loaded.model.interpolation_method == "linear"
    assert loaded.model.points == model.points
    assert loaded.model.celsius_to_resistance(50) == 119.4


def test_tabulated_round_trip_preserves_source_rows_and_local_behavior() -> None:
    model = TabulatedRTDModel(
        points=(
            TabulatedRTDPoint(temperature_c=-16.0, resistance_ohms=92.0),
            TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
            TabulatedRTDPoint(temperature_c=25.0, resistance_ohms=106.25),
        )
    )
    loaded = _round_trip(model).model
    assert isinstance(loaded, TabulatedRTDModel)
    assert loaded.points == model.points
    assert loaded.interpolation_method == "linear"
    assert (loaded.minimum_temperature_c, loaded.maximum_temperature_c) == (-16, 25)
    # Dyadic values let us check both intervals and the one-sided knot exactly.
    for temperature, resistance, slope in (
        (-16, 92, 0.5),
        (-8, 96, 0.5),
        (0, 100, 0.25),
        (12.5, 103.125, 0.25),
        (25, 106.25, 0.25),
    ):
        assert loaded.celsius_to_resistance(temperature) == resistance
        assert loaded.resistance_to_celsius(resistance) == temperature
        assert loaded.resistance_sensitivity_ohms_per_celsius(temperature) == slope
        assert loaded.temperature_sensitivity_celsius_per_ohm(temperature) == 1 / slope

    for point, direction in (
        (model.points[0], -math.inf),
        (model.points[-1], math.inf),
    ):
        with pytest.raises(RTDOutOfRangeError):
            loaded.celsius_to_resistance(math.nextafter(point.temperature_c, direction))
        with pytest.raises(RTDOutOfRangeError):
            loaded.resistance_to_celsius(
                math.nextafter(point.resistance_ohms, direction)
            )


@pytest.mark.parametrize(
    ("t0", "r0", "t1", "r1"),
    [
        (0, 100, 0, 101),
        (1, 101, 0, 100),
        (0, 100, 1, 100),
        (0, 101, 1, 100),
        (2**53, 100, 2**53 + 1, 101),  # distinct integers collapse in binary64
        (0, 100, math.ulp(0.0), 101),  # infinite slope
        (0, 1, 1e308, math.nextafter(1.0, math.inf)),  # slope rounds to zero
        (0, 1, 1e308, 1.25),  # slope is finite and positive, reciprocal overflows
    ],
)
def test_tabulated_loader_rejects_invalid_intervals(
    t0: float, r0: float, t1: float, r1: float
) -> None:
    artifact = {
        "artifact_type": "portable_model_definition",
        "format_version": 1,
        "model_kind": "tabulated",
        "definition": {
            "interpolation_method": "linear",
            "points": [
                {"temperature_c": t0, "resistance_ohms": r0},
                {"temperature_c": t1, "resistance_ohms": r1},
            ],
        },
    }
    with pytest.raises(
        InvalidPortableModelDefinitionError, match="scientifically invalid"
    ):
        portable.model_from_portable_definition(artifact)


def test_unsupported_model_is_rejected_by_serializer() -> None:
    with pytest.raises(TypeError, match="Portable model definitions support"):
        portable.model_to_portable_definition(object())  # type: ignore[arg-type]


def test_serializer_rejects_overridden_behavior_even_with_metadata() -> None:
    class SeriesPair(IEC60751RTDModel):
        """Two identical elements at the same temperature, with R0 per element."""

        def celsius_to_resistance(self, temperature_c: float) -> float:
            return 2 * super().celsius_to_resistance(temperature_c)

        def resistance_to_celsius(self, resistance_ohms: float) -> float:
            return super().resistance_to_celsius(resistance_ohms / 2)

        def resistance_sensitivity_ohms_per_celsius(
            self, temperature_c: float
        ) -> float:
            return 2 * super().resistance_sensitivity_ohms_per_celsius(temperature_c)

        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            return super().temperature_sensitivity_celsius_per_ohm(temperature_c) / 2

    pair = SeriesPair(r0_ohms=100)
    single = IEC60751RTDModel(r0_ohms=pair.r0_ohms)
    assert pair.celsius_to_resistance(0) == 200
    assert pair.resistance_to_celsius(200) == 0
    assert single.celsius_to_resistance(0) == 100
    assert pair.resistance_sensitivity_ohms_per_celsius(0) == (
        2 * single.resistance_sensitivity_ohms_per_celsius(0)
    )
    assert pair.temperature_sensitivity_celsius_per_ohm(0) == (
        single.temperature_sensitivity_celsius_per_ohm(0) / 2
    )
    with pytest.raises(TypeError, match="subclasses"):
        portable.model_to_portable_definition(pair, metadata={"series_count": 2})

    # The caller can explicitly export the supported single-element model.
    assert _round_trip(single).model.celsius_to_resistance(0) == 100


def test_loader_rejects_non_mapping_input() -> None:
    with pytest.raises(TypeError, match="must be a mapping"):
        portable.model_from_portable_definition([])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("artifact_type", "model_fixture_catalog", "artifact_type"),
        ("format_version", 2, "format_version"),
        ("format_version", True, "must be an integer"),
        ("model_kind", "unknown", "model_kind"),
    ],
)
def test_loader_rejects_unsupported_top_level_semantics(
    field: str,
    value: object,
    message: str,
) -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    artifact[field] = value

    with pytest.raises(InvalidPortableModelDefinitionError, match=message):
        portable.model_from_portable_definition(artifact)


def test_loader_accepts_integral_float_format_version() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    artifact["format_version"] = 1.0

    loaded = portable.model_from_portable_definition(artifact)

    assert isinstance(loaded.model, IEC60751RTDModel)


def test_loader_rejects_non_string_mapping_keys_cleanly() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    malformed: dict[object, object] = {}
    malformed.update(artifact)
    malformed[1] = "not a JSON object key"

    with pytest.raises(
        InvalidPortableModelDefinitionError,
        match="object keys must be strings",
    ):
        portable.model_from_portable_definition(malformed)  # type: ignore[arg-type]


def test_loader_rejects_missing_and_unknown_top_level_fields() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    del artifact["definition"]

    with pytest.raises(InvalidPortableModelDefinitionError, match="missing required"):
        portable.model_from_portable_definition(artifact)

    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    artifact["expected_status"] = "ok"
    with pytest.raises(InvalidPortableModelDefinitionError, match="unsupported field"):
        portable.model_from_portable_definition(artifact)


def test_loader_rejects_unknown_behavior_changing_definition_field() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["extrapolate"] = True

    with pytest.raises(InvalidPortableModelDefinitionError, match="unsupported field"):
        portable.model_from_portable_definition(artifact)


def test_loader_rejects_unsupported_characteristic_id() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["characteristic_id"] = "future_characteristic"

    with pytest.raises(InvalidPortableModelDefinitionError, match="characteristic_id"):
        portable.model_from_portable_definition(artifact)


def test_loader_wraps_scientifically_invalid_model_definition() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["reference_resistance_ohms"] = -1.0

    with pytest.raises(
        InvalidPortableModelDefinitionError,
        match="scientifically invalid",
    ):
        portable.model_from_portable_definition(artifact)


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf])
def test_loader_rejects_nonfinite_behavioral_number(bad_value: float) -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["reference_resistance_ohms"] = bad_value

    with pytest.raises(InvalidPortableModelDefinitionError, match="must be finite"):
        portable.model_from_portable_definition(artifact)


def test_loader_rejects_boolean_behavioral_number() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["reference_resistance_ohms"] = True

    with pytest.raises(InvalidPortableModelDefinitionError, match="JSON number"):
        portable.model_from_portable_definition(artifact)


def test_loader_rejects_nonfinite_polynomial_coefficient() -> None:
    model = PolynomialRTDModel(
        reference_resistance_ohms=100.0,
        coefficients=(0.004,),
        minimum_temperature_c=0.0,
        maximum_temperature_c=100.0,
    )
    artifact = portable.model_to_portable_definition(model)
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["coefficients"] = [math.nan]

    with pytest.raises(
        InvalidPortableModelDefinitionError,
        match=r"coefficients\[0\].*finite",
    ):
        portable.model_from_portable_definition(artifact)


def test_loader_rejects_oversized_polynomial_coefficients() -> None:
    model = PolynomialRTDModel(
        reference_resistance_ohms=100.0,
        coefficients=(0.004,),
        minimum_temperature_c=0.0,
        maximum_temperature_c=100.0,
    )
    artifact = portable.model_to_portable_definition(model)
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["coefficients"] = [0.001] * 13

    with pytest.raises(
        InvalidPortableModelDefinitionError,
        match="scientifically invalid",
    ):
        portable.model_from_portable_definition(artifact)


def _piecewise_artifact() -> dict[str, object]:
    model = PiecewisePolynomialRTDModel(
        reference_resistance_ohms=100.0,
        reference_temperature_c=0.0,
        segments=(
            PiecewisePolynomialSegment(
                minimum_temperature_c=-10.0,
                maximum_temperature_c=0.0,
                coefficients=(1.0, 0.01),
            ),
            PiecewisePolynomialSegment(
                minimum_temperature_c=0.0,
                maximum_temperature_c=10.0,
                coefficients=(1.0, 0.01),
            ),
        ),
    )
    return portable.model_to_portable_definition(model)


def test_loader_rejects_empty_piecewise_segments() -> None:
    artifact = _piecewise_artifact()
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    definition["segments"] = []

    with pytest.raises(
        InvalidPortableModelDefinitionError,
        match="scientifically invalid",
    ):
        portable.model_from_portable_definition(artifact)


@pytest.mark.parametrize(
    ("second_minimum_temperature_c", "message"),
    [(1.0, "gaps"), (-1.0, "overlap")],
)
def test_loader_rejects_piecewise_gap_or_overlap(
    second_minimum_temperature_c: float,
    message: str,
) -> None:
    artifact = _piecewise_artifact()
    definition = artifact["definition"]
    assert isinstance(definition, dict)
    segments = definition["segments"]
    assert isinstance(segments, list)
    second = segments[1]
    assert isinstance(second, dict)
    second["minimum_temperature_c"] = second_minimum_temperature_c

    with pytest.raises(InvalidPortableModelDefinitionError, match=message):
        portable.model_from_portable_definition(artifact)


def test_portable_result_fields_are_frozen() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(r0_ohms=100.0))
    loaded = portable.model_from_portable_definition(artifact)

    with pytest.raises(AttributeError):
        loaded.__setattr__("model", IEC60751RTDModel(r0_ohms=100.1))


def test_metadata_must_be_json_compatible_and_finite() -> None:
    model = IEC60751RTDModel(r0_ohms=100.0)

    with pytest.raises(InvalidPortableModelDefinitionError, match="JSON-compatible"):
        portable.model_to_portable_definition(model, metadata={"bad": object()})

    with pytest.raises(InvalidPortableModelDefinitionError, match="must be finite"):
        portable.model_to_portable_definition(model, metadata={"bad": math.nan})


def test_metadata_input_is_normalized_without_aliasing_nested_values() -> None:
    model = IEC60751RTDModel(r0_ohms=100.0)
    nested = [1, {"value": 2}]
    metadata: dict[str, Any] = {"nested": nested}

    artifact = portable.model_to_portable_definition(model, metadata=metadata)
    nested.append(3)

    assert artifact["metadata"] == {"nested": [1, {"value": 2}]}


def _oversized_artifact(field: str) -> dict[str, Any]:
    huge = 10**400
    model: portable.PortableRTDModel = (
        PolynomialRTDModel(
            reference_resistance_ohms=100.0,
            coefficients=(1.0, 0.004),
            minimum_temperature_c=0.0,
            maximum_temperature_c=100.0,
        )
        if field == "coefficients"
        else IEC60751RTDModel(100.0)
    )
    artifact: dict[str, Any] = json.loads(
        json.dumps(portable.model_to_portable_definition(model))
    )
    if field == "coefficients":
        artifact["definition"]["coefficients"] = [1, huge]
    elif field == "format_version":
        artifact["format_version"] = huge
    else:
        artifact["definition"][field] = huge
    # Standard JSON decoding accepts 401-digit integers.
    decoded = json.loads(json.dumps(artifact))
    assert isinstance(decoded, dict)
    return decoded


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("format_version", "Unsupported portable format_version"),
        ("reference_resistance_ohms", "reference_resistance_ohms is outside"),
        ("coefficients", r"coefficients\[1\] is outside"),
    ],
)
def test_oversized_json_integers_raise_documented_error(
    field: str,
    message: str,
) -> None:
    with pytest.raises(InvalidPortableModelDefinitionError, match=message):
        portable.model_from_portable_definition(_oversized_artifact(field))


def test_integral_float_format_version_is_still_accepted() -> None:
    artifact = portable.model_to_portable_definition(IEC60751RTDModel(100.0))
    artifact["format_version"] = 1.0
    loaded = portable.model_from_portable_definition(artifact)
    assert loaded.model == IEC60751RTDModel(100.0)


@pytest.mark.parametrize("r0_ohms", [1e308, 5e-324])
def test_portable_rejects_unrepresentable_scaled_model(r0_ohms: float) -> None:
    artifact: dict[str, Any] = portable.model_to_portable_definition(
        IEC60751RTDModel(100.0)
    )
    artifact["definition"]["reference_resistance_ohms"] = r0_ohms
    with pytest.raises(
        InvalidPortableModelDefinitionError, match="scientifically invalid"
    ):
        portable.model_from_portable_definition(artifact)


def test_portable_rejects_interior_scaled_sensitivity_overflow() -> None:
    model = PolynomialRTDModel(
        reference_resistance_ohms=100,
        coefficients=(2.0, 0.0, -40.0),
        minimum_temperature_c=-0.1,
        maximum_temperature_c=0.1,
    )
    artifact: dict[str, Any] = portable.model_to_portable_definition(model)
    artifact["definition"]["reference_resistance_ohms"] = 1e308
    with pytest.raises(
        InvalidPortableModelDefinitionError, match="scientifically invalid"
    ):
        portable.model_from_portable_definition(artifact)
