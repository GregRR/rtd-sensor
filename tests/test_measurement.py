# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import pytest

from rtd_sensor import catalog, measurement, models, pt100, pt500, pt1000, simulation
from rtd_sensor.exceptions import RTDModelSelectionError


def _accept_resistance_reader(
    reader: measurement.ResistanceReader,
) -> measurement.ResistanceReader:
    """Static regression: third-party readers satisfy the public protocol."""
    return reader


def test_third_party_reader_structurally_satisfies_protocol() -> None:
    class ThirdPartyReader:
        def read_resistance_ohms(self) -> float:
            return 123.456

    reader = _accept_resistance_reader(ThirdPartyReader())

    assert reader.read_resistance_ohms() == 123.456


def test_simulation_reexports_neutral_measurement_api() -> None:
    assert simulation.ResistanceReader is measurement.ResistanceReader
    assert simulation.read_temperature_celsius is measurement.read_temperature_celsius


def test_resistance_reader_is_owned_by_neutral_module() -> None:
    assert measurement.ResistanceReader.__module__ == "rtd_sensor.measurement"


def test_read_temperature_accepts_catalog_model() -> None:
    class Reader:
        def read_resistance_ohms(self) -> float:
            return pt1000.celsius_to_resistance(65.0)

    temperature_c = measurement.read_temperature_celsius(
        Reader(),
        model=catalog.get_model("pt1000"),
    )

    assert temperature_c == pytest.approx(65.0, abs=1e-9)


def test_read_temperature_accepts_characterized_model() -> None:
    model = models.IEC60751RTDModel(r0_ohms=100.037)

    class Reader:
        def read_resistance_ohms(self) -> float:
            return model.celsius_to_resistance(65.0)

    assert measurement.read_temperature_celsius(Reader(), model=model) == pytest.approx(
        65.0, abs=1e-9
    )


def test_read_temperature_accepts_third_party_structural_model() -> None:
    class ThirdPartyModel:
        def celsius_to_resistance(self, temperature_c: float) -> float:
            return 100.0 + temperature_c

        def resistance_to_celsius(self, resistance_ohms: float) -> float:
            return resistance_ohms - 100.0

        def resistance_sensitivity_ohms_per_celsius(
            self, temperature_c: float
        ) -> float:
            return 1.0

        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            return 1.0

    class Reader:
        def read_resistance_ohms(self) -> float:
            return 165.0

    model: models.RTDModel = ThirdPartyModel()
    assert measurement.read_temperature_celsius(Reader(), model=model) == 65.0


def test_read_temperature_retains_builtin_type_convenience() -> None:
    class Reader:
        def read_resistance_ohms(self) -> float:
            return pt1000.celsius_to_resistance(65.0)

    assert measurement.read_temperature_celsius(
        Reader(), rtd_type="pt1000"
    ) == pytest.approx(65.0, abs=1e-9)


def test_untyped_reader_retains_pt100_default() -> None:
    class Reader:
        def read_resistance_ohms(self) -> float:
            return pt100.celsius_to_resistance(65.0)

    assert measurement.read_temperature_celsius(Reader()) == pytest.approx(
        65.0, abs=1e-9
    )


class _DynamicReader:
    def __init__(self, declaration: object) -> None:
        self.declaration = declaration
        self.events: list[str] = []

    def __getattr__(self, name: str) -> object:
        if name != "rtd_type":
            raise AttributeError(name)
        self.events.append("declare")
        return self.declaration

    def read_resistance_ohms(self) -> float:
        self.events.append("read")
        return 100.0


@pytest.mark.parametrize("explicit", [None, "pt500"])
def test_dynamic_identity_selects_pt500_once_before_reading(
    explicit: str | None,
) -> None:
    reader = _DynamicReader("pt500")
    temperature = measurement.read_temperature_celsius(reader, rtd_type=explicit)
    # The same 100 ohms would give exactly 0 °C with the Pt100 default.
    assert temperature == pt500.resistance_to_celsius(100.0)
    assert reader.events == ["declare", "read"]


def test_property_identity_is_read_once_per_call_without_caching() -> None:
    events: list[str] = []
    declarations = iter(("pt500", "pt100"))

    class Reader:
        @property
        def rtd_type(self) -> str:
            events.append("declare")
            return next(declarations)

        def read_resistance_ohms(self) -> float:
            events.append("read")
            return 100.0

    reader = Reader()
    assert measurement.read_temperature_celsius(reader) == pt500.resistance_to_celsius(
        100.0
    )
    assert measurement.read_temperature_celsius(reader) == 0.0
    assert events == ["declare", "read", "declare", "read"]


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        (None, "must be a string"),
        (500, "must be a string"),
        ("", "Unsupported RTD type"),
        ("cu10", "Unsupported RTD type"),
    ],
)
def test_invalid_dynamic_identity_cannot_be_overridden(
    declaration: object, message: str
) -> None:
    reader = _DynamicReader(declaration)
    with pytest.raises(RTDModelSelectionError, match=message):
        measurement.read_temperature_celsius(reader, rtd_type="pt500")
    assert reader.events == ["declare"]


def test_dynamic_identity_conflicts_do_not_consume_a_reading() -> None:
    reader = _DynamicReader("pt500")
    with pytest.raises(RTDModelSelectionError, match="conflicts with"):
        measurement.read_temperature_celsius(reader, rtd_type="pt100")
    with pytest.raises(RTDModelSelectionError, match="explicit RTD model"):
        measurement.read_temperature_celsius(reader, model=pt500)
    assert reader.events == ["declare", "declare"]


@pytest.mark.parametrize(
    "failure", [AttributeError("missing sensor"), OSError("offline")]
)
def test_property_failure_propagates_before_acquisition(failure: Exception) -> None:
    class Reader:
        @property
        def rtd_type(self) -> str:
            raise failure

        def read_resistance_ohms(self) -> float:
            raise AssertionError("A failed declaration must stop acquisition")

    with pytest.raises(type(failure)) as caught:
        measurement.read_temperature_celsius(Reader())
    assert caught.value is failure


def test_dynamic_lookup_preserves_failure_of_another_attribute() -> None:
    class Reader:
        def __getattr__(self, name: str) -> str:
            if name == "rtd_type":
                return self.sensor_id
            raise AttributeError(name)

        def read_resistance_ohms(self) -> float:
            raise AssertionError("A failed declaration must stop acquisition")

    with pytest.raises(AttributeError, match="sensor_id"):
        measurement.read_temperature_celsius(Reader())


def test_untyped_dynamic_reader_accepts_default_and_explicit_model() -> None:
    class Reader:
        def __getattr__(self, name: str) -> object:
            raise AttributeError(name)

        def read_resistance_ohms(self) -> float:
            return 100.0

    reader = Reader()
    assert measurement.read_temperature_celsius(reader) == 0.0
    assert measurement.read_temperature_celsius(reader, model=pt500) == (
        pt500.resistance_to_celsius(100.0)
    )


def test_uninitialized_identity_slot_cannot_trigger_pt100_default() -> None:
    class Reader:
        __slots__ = ("rtd_type",)
        rtd_type: str

        def read_resistance_ohms(self) -> float:
            raise AssertionError("An unset identity slot must stop acquisition")

    with pytest.raises(AttributeError, match="rtd_type"):
        measurement.read_temperature_celsius(Reader())


def test_explicit_model_and_rtd_type_are_mutually_exclusive() -> None:
    class Reader:
        def read_resistance_ohms(self) -> float:
            raise AssertionError("Selection conflict must fail before reading")

    with pytest.raises(ValueError, match="either model or rtd_type"):
        measurement.read_temperature_celsius(
            Reader(),
            model=catalog.get_model("pt100"),
            rtd_type="pt100",
        )


def test_explicit_model_rejects_reader_declared_identity() -> None:
    reader = simulation.TemperatureSequenceReader([65.0], rtd_type="pt100")

    with pytest.raises(
        ValueError, match="Cannot combine an explicit RTD model with reader-declared"
    ):
        measurement.read_temperature_celsius(
            reader,
            model=catalog.get_model("pt100"),
        )

    # Reject ambiguity before consuming the source reading.
    assert measurement.read_temperature_celsius(reader) == pytest.approx(65.0, abs=1e-9)


def test_invalid_reader_declaration_cannot_be_bypassed_by_model() -> None:
    class Reader:
        rtd_type = "cu10"

        def read_resistance_ohms(self) -> float:
            raise AssertionError("Invalid declaration must fail before reading")

    with pytest.raises(ValueError, match="Unsupported RTD type"):
        measurement.read_temperature_celsius(
            Reader(),
            model=catalog.get_model("pt100"),
        )


def test_non_string_reader_declaration_is_rejected_before_reading() -> None:
    class Reader:
        rtd_type = None

        def read_resistance_ohms(self) -> float:
            raise AssertionError("Invalid declaration must fail before reading")

    with pytest.raises(ValueError, match="Reader-declared RTD type must be a string"):
        measurement.read_temperature_celsius(
            Reader(),
            model=catalog.get_model("pt100"),
        )


def test_reader_and_model_exceptions_propagate_without_translation() -> None:
    class HardwareError(RuntimeError):
        pass

    class FailedReader:
        def read_resistance_ohms(self) -> float:
            raise HardwareError("ADC unavailable")

    with pytest.raises(HardwareError, match="ADC unavailable"):
        measurement.read_temperature_celsius(
            FailedReader(), model=catalog.get_model("pt100")
        )

    class RejectingModel:
        def celsius_to_resistance(self, temperature_c: float) -> float:
            return temperature_c

        def resistance_to_celsius(self, resistance_ohms: float) -> float:
            raise ValueError("model rejected resistance")

        def resistance_sensitivity_ohms_per_celsius(
            self, temperature_c: float
        ) -> float:
            return 1.0

        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            return 1.0

    class Reader:
        def read_resistance_ohms(self) -> float:
            return 100.0

    model: models.RTDModel = RejectingModel()
    with pytest.raises(ValueError, match="model rejected resistance"):
        measurement.read_temperature_celsius(Reader(), model=model)
