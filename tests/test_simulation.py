# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import math
import random
from decimal import Decimal

import pytest

from rtd_sensor import (
    catalog,
    ni120,
    ni1000,
    ni1000_tk5000,
    pt100,
    pt500,
    pt1000,
    simulation,
)
from rtd_sensor.exceptions import RTDOutOfRangeError

_CONFLICTING_RTD_TYPE_PAIRS = tuple(
    (declared_type, explicit_type)
    for declared_type in simulation.SUPPORTED_RTD_TYPES
    for explicit_type in simulation.SUPPORTED_RTD_TYPES
    if declared_type != explicit_type
)


def test_fixed_resistance_reader_repeats_value() -> None:
    reader = simulation.FixedResistanceReader(119.3971)

    assert reader.read_resistance_ohms() == 119.3971
    assert reader.read_resistance_ohms() == 119.3971


@pytest.mark.parametrize(
    "resistance_ohms",
    [
        0.0,
        -1.0,
        18.0,
        391.0,
        math.inf,
        -math.inf,
        math.nan,
    ],
)
def test_fixed_reader_rejects_invalid_resistance(
    resistance_ohms: float,
) -> None:
    with pytest.raises(ValueError):
        simulation.FixedResistanceReader(resistance_ohms)


def test_fixed_reader_supports_pt1000_resistance() -> None:
    resistance = pt1000.celsius_to_resistance(65.0)
    reader = simulation.FixedResistanceReader(
        resistance,
        rtd_type="pt1000",
    )

    assert simulation.read_temperature_celsius(reader) == pytest.approx(65.0, abs=1e-9)


def test_fixed_reader_supports_pt500_resistance() -> None:
    resistance = pt500.celsius_to_resistance(65.0)
    reader = simulation.FixedResistanceReader(
        resistance,
        rtd_type="pt500",
    )

    assert simulation.read_temperature_celsius(reader) == pytest.approx(65.0, abs=1e-9)


def test_resistance_sequence_returns_values_in_order() -> None:
    reader = simulation.ResistanceSequenceReader([100.0, 109.734656, 119.397125])

    assert reader.read_resistance_ohms() == 100.0
    assert reader.read_resistance_ohms() == 109.734656
    assert reader.read_resistance_ohms() == 119.397125


def test_resistance_sequence_stops_when_exhausted() -> None:
    reader = simulation.ResistanceSequenceReader([100.0])

    assert reader.read_resistance_ohms() == 100.0

    with pytest.raises(StopIteration):
        reader.read_resistance_ohms()


def test_resistance_sequence_can_repeat() -> None:
    reader = simulation.ResistanceSequenceReader(
        [100.0, 119.397125],
        repeat=True,
    )

    assert reader.read_resistance_ohms() == 100.0
    assert reader.read_resistance_ohms() == 119.397125
    assert reader.read_resistance_ohms() == 100.0
    assert reader.read_resistance_ohms() == 119.397125


def test_resistance_sequence_can_repeat_pt1000_values() -> None:
    readings = [
        pt1000.celsius_to_resistance(0.0),
        pt1000.celsius_to_resistance(100.0),
    ]
    reader = simulation.ResistanceSequenceReader(
        readings,
        repeat=True,
        rtd_type="pt1000",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]

    assert temperatures == pytest.approx(
        [0.0, 100.0, 0.0, 100.0],
        abs=1e-9,
    )


def test_resistance_sequence_rejects_empty_sequence() -> None:
    with pytest.raises(ValueError):
        simulation.ResistanceSequenceReader([])


def test_resistance_sequence_rejects_invalid_reading() -> None:
    with pytest.raises(ValueError):
        simulation.ResistanceSequenceReader([100.0, 0.0])


def test_temperature_sequence_generates_pt100_resistance() -> None:
    reader = simulation.TemperatureSequenceReader([0.0, 25.0, 50.0])

    assert reader.read_resistance_ohms() == pytest.approx(
        pt100.celsius_to_resistance(0.0)
    )
    assert reader.read_resistance_ohms() == pytest.approx(
        pt100.celsius_to_resistance(25.0)
    )
    assert reader.read_resistance_ohms() == pytest.approx(
        pt100.celsius_to_resistance(50.0)
    )


def test_temperature_sequence_generates_pt1000_resistance() -> None:
    reader = simulation.TemperatureSequenceReader(
        [0.0, 25.0, 50.0],
        rtd_type="pt1000",
    )

    assert reader.read_resistance_ohms() == pytest.approx(
        pt1000.celsius_to_resistance(0.0)
    )
    assert reader.read_resistance_ohms() == pytest.approx(
        pt1000.celsius_to_resistance(25.0)
    )
    assert reader.read_resistance_ohms() == pytest.approx(
        pt1000.celsius_to_resistance(50.0)
    )


def test_temperature_sequence_can_repeat() -> None:
    reader = simulation.TemperatureSequenceReader(
        [0.0, 100.0],
        repeat=True,
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]

    assert temperatures == pytest.approx(
        [0.0, 100.0, 0.0, 100.0],
        abs=1e-9,
    )


def test_pt1000_temperature_sequence_can_repeat() -> None:
    reader = simulation.TemperatureSequenceReader(
        [0.0, 100.0],
        repeat=True,
        rtd_type="pt1000",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]

    assert temperatures == pytest.approx(
        [0.0, 100.0, 0.0, 100.0],
        abs=1e-9,
    )


def test_temperature_sequence_rejects_empty_sequence() -> None:
    with pytest.raises(ValueError):
        simulation.TemperatureSequenceReader([])


def test_temperature_sequence_rejects_invalid_temperature() -> None:
    with pytest.raises(ValueError):
        simulation.TemperatureSequenceReader([0.0, 851.0])


def test_read_temperature_celsius_uses_reader_interface() -> None:
    resistance = pt100.celsius_to_resistance(65.0)
    reader = simulation.FixedResistanceReader(resistance)

    assert simulation.read_temperature_celsius(reader) == pytest.approx(
        65.0,
        abs=1e-9,
    )


def test_read_temperature_celsius_accepts_explicit_pt500_type() -> None:
    class Reader:
        def read_resistance_ohms(self) -> float:
            return pt500.celsius_to_resistance(65.0)

    assert simulation.read_temperature_celsius(
        Reader(),
        rtd_type="pt500",
    ) == pytest.approx(65.0, abs=1e-9)


def test_read_temperature_celsius_accepts_explicit_pt1000_type() -> None:
    class BareResistanceReader:
        def read_resistance_ohms(self) -> float:
            return pt1000.celsius_to_resistance(65.0)

    reader = BareResistanceReader()

    assert simulation.read_temperature_celsius(
        reader,
        rtd_type="pt1000",
    ) == pytest.approx(65.0, abs=1e-9)


def test_untyped_external_reader_defaults_to_pt100() -> None:
    class BareResistanceReader:
        def read_resistance_ohms(self) -> float:
            return pt100.celsius_to_resistance(65.0)

    reader = BareResistanceReader()

    assert simulation.read_temperature_celsius(reader) == pytest.approx(65.0, abs=1e-9)


def test_zero_noise_returns_exact_temperature() -> None:
    reader = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.0,
        seed=12345,
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(5)]

    assert temperatures == pytest.approx(
        [65.0] * 5,
        abs=1e-9,
    )


def test_pt1000_zero_noise_returns_exact_temperature() -> None:
    reader = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.0,
        seed=12345,
        rtd_type="pt1000",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(5)]

    assert temperatures == pytest.approx(
        [65.0] * 5,
        abs=1e-9,
    )


def test_seeded_noise_is_reproducible() -> None:
    first = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.1,
        seed=12345,
    )
    second = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.1,
        seed=12345,
    )

    first_readings = [first.read_resistance_ohms() for _ in range(10)]
    second_readings = [second.read_resistance_ohms() for _ in range(10)]

    assert first_readings == second_readings


def test_different_seeds_produce_different_sequences() -> None:
    first = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.1,
        seed=1,
    )
    second = simulation.NoisyTemperatureReader(
        temperature_c=65.0,
        noise_standard_deviation_c=0.1,
        seed=2,
    )

    first_readings = [first.read_resistance_ohms() for _ in range(5)]
    second_readings = [second.read_resistance_ohms() for _ in range(5)]

    assert first_readings != second_readings


@pytest.mark.parametrize(
    "standard_deviation",
    [
        -0.1,
        math.inf,
        -math.inf,
        math.nan,
    ],
)
def test_noisy_reader_rejects_invalid_standard_deviation(
    standard_deviation: float,
) -> None:
    with pytest.raises(ValueError):
        simulation.NoisyTemperatureReader(
            temperature_c=65.0,
            noise_standard_deviation_c=standard_deviation,
        )


@pytest.mark.parametrize(
    "temperature_c",
    [
        -201.0,
        851.0,
        math.inf,
        -math.inf,
        math.nan,
    ],
)
def test_noisy_reader_rejects_invalid_temperature(
    temperature_c: float,
) -> None:
    with pytest.raises(ValueError):
        simulation.NoisyTemperatureReader(temperature_c=temperature_c)


def test_pt500_temperature_sequence_round_trip() -> None:
    reader = simulation.TemperatureSequenceReader(
        [-100.0, 0.0, 123.5],
        rtd_type="pt500",
    )

    assert simulation.read_temperature_celsius(reader) == pytest.approx(
        -100.0, abs=1e-9
    )
    assert simulation.read_temperature_celsius(reader) == pytest.approx(0.0, abs=1e-9)
    assert simulation.read_temperature_celsius(reader) == pytest.approx(123.5, abs=1e-9)


def test_ni1000_temperature_sequence_round_trip() -> None:
    reader = simulation.TemperatureSequenceReader(
        [-60.0, 0.0, 100.0, 250.0],
        rtd_type="ni1000",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]
    assert temperatures == pytest.approx(
        [-60.0, 0.0, 100.0, 250.0],
        abs=1e-9,
    )


def test_explicit_ni1000_type_converts_bare_reader() -> None:
    class BareResistanceReader:
        def read_resistance_ohms(self) -> float:
            return ni1000.celsius_to_resistance(65.0)

    assert simulation.read_temperature_celsius(
        BareResistanceReader(),
        rtd_type="ni1000",
    ) == pytest.approx(65.0, abs=1e-9)


def test_ni1000_tk5000_temperature_sequence_round_trip() -> None:
    reader = simulation.TemperatureSequenceReader(
        [-60.0, 0.0, 100.0, 250.0],
        rtd_type="ni1000_tk5000",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]
    assert temperatures == pytest.approx(
        [-60.0, 0.0, 100.0, 250.0],
        abs=1e-9,
    )


def test_explicit_ni1000_tk5000_type_converts_bare_reader() -> None:
    class BareResistanceReader:
        def read_resistance_ohms(self) -> float:
            return ni1000_tk5000.celsius_to_resistance(65.0)

    assert simulation.read_temperature_celsius(
        BareResistanceReader(),
        rtd_type="ni1000_tk5000",
    ) == pytest.approx(65.0, abs=1e-9)


def test_ni120_temperature_sequence_round_trip() -> None:
    reader = simulation.TemperatureSequenceReader(
        [-80.0, 0.0, 100.0, 260.0],
        rtd_type="ni120",
    )

    temperatures = [simulation.read_temperature_celsius(reader) for _ in range(4)]
    assert temperatures == pytest.approx(
        [-80.0, 0.0, 100.0, 260.0],
        abs=1e-9,
    )


def test_explicit_ni120_type_converts_bare_reader() -> None:
    class BareResistanceReader:
        def read_resistance_ohms(self) -> float:
            return ni120.celsius_to_resistance(65.0)

    assert simulation.read_temperature_celsius(
        BareResistanceReader(),
        rtd_type="ni120",
    ) == pytest.approx(65.0, abs=1e-9)


def test_unsupported_rtd_type_is_rejected() -> None:
    unsupported: simulation.RTDType = "cu10"

    with pytest.raises(ValueError, match="Unsupported RTD type"):
        simulation.TemperatureSequenceReader(
            [0.0],
            rtd_type=unsupported,
        )


@pytest.mark.parametrize(
    ("declared_type", "explicit_type"),
    _CONFLICTING_RTD_TYPE_PAIRS,
)
def test_model_aware_reader_rejects_conflicting_explicit_type(
    declared_type: simulation.RTDType,
    explicit_type: simulation.RTDType,
) -> None:
    reader = simulation.TemperatureSequenceReader(
        [65.0],
        rtd_type=declared_type,
    )

    with pytest.raises(
        ValueError,
        match="conflicts with reader-declared RTD type",
    ):
        simulation.read_temperature_celsius(
            reader,
            rtd_type=explicit_type,
        )

    # Reject the mismatch before consuming the source reading.
    assert simulation.read_temperature_celsius(reader) == pytest.approx(
        65.0,
        abs=1e-9,
    )


@pytest.mark.parametrize("rtd_type", simulation.SUPPORTED_RTD_TYPES)
def test_model_aware_reader_accepts_matching_explicit_type(
    rtd_type: simulation.RTDType,
) -> None:
    reader = simulation.TemperatureSequenceReader(
        [65.0],
        rtd_type=rtd_type,
    )

    assert simulation.read_temperature_celsius(
        reader,
        rtd_type=rtd_type,
    ) == pytest.approx(65.0, abs=1e-9)


@pytest.mark.parametrize(
    ("declared_type", "explicit_type"),
    _CONFLICTING_RTD_TYPE_PAIRS,
)
def test_external_model_aware_reader_rejects_conflicting_type(
    declared_type: simulation.RTDType,
    explicit_type: simulation.RTDType,
) -> None:
    class DeclaredReader:
        def __init__(self, rtd_type: simulation.RTDType) -> None:
            self.rtd_type = rtd_type

        def read_resistance_ohms(self) -> float:
            raise AssertionError("Conflicting model must fail before reading")

    reader = DeclaredReader(declared_type)

    with pytest.raises(
        ValueError,
        match="conflicts with reader-declared RTD type",
    ):
        simulation.read_temperature_celsius(
            reader,
            rtd_type=explicit_type,
        )


def test_external_model_aware_reader_rejects_unsupported_declaration() -> None:
    class InvalidDeclaredReader:
        rtd_type: simulation.RTDType = "cu10"

        def read_resistance_ohms(self) -> float:
            return pt100.celsius_to_resistance(65.0)

    with pytest.raises(ValueError, match="Unsupported RTD type"):
        simulation.read_temperature_celsius(InvalidDeclaredReader())


@pytest.mark.parametrize("rtd_type", simulation.SUPPORTED_RTD_TYPES)
def test_builtin_reader_rtd_identity_is_read_only(
    rtd_type: simulation.RTDType,
) -> None:
    replacement_type = next(
        candidate
        for candidate in simulation.SUPPORTED_RTD_TYPES
        if candidate != rtd_type
    )
    reference_reader = simulation.TemperatureSequenceReader(
        [0.0],
        rtd_type=rtd_type,
    )
    reference_resistance_ohms = reference_reader.read_resistance_ohms()

    readers = (
        simulation.FixedResistanceReader(
            reference_resistance_ohms,
            rtd_type=rtd_type,
        ),
        simulation.ResistanceSequenceReader(
            [reference_resistance_ohms],
            rtd_type=rtd_type,
        ),
        simulation.TemperatureSequenceReader(
            [0.0],
            rtd_type=rtd_type,
        ),
        simulation.NoisyTemperatureReader(
            0.0,
            noise_standard_deviation_c=0.0,
            rtd_type=rtd_type,
        ),
    )

    for reader in readers:
        assert reader.rtd_type == rtd_type

        with pytest.raises(
            AttributeError,
            match="read-only after reader construction",
        ):
            reader.rtd_type = replacement_type

        assert reader.rtd_type == rtd_type


@pytest.mark.parametrize("rtd_type", simulation.SUPPORTED_RTD_TYPES)
def test_builtin_reader_rtd_identity_cannot_be_deleted(
    rtd_type: simulation.RTDType,
) -> None:
    reference_resistance_ohms = simulation.TemperatureSequenceReader(
        [0.0], rtd_type=rtd_type
    ).read_resistance_ohms()
    readers = (
        simulation.FixedResistanceReader(reference_resistance_ohms, rtd_type=rtd_type),
        simulation.ResistanceSequenceReader(
            [reference_resistance_ohms], rtd_type=rtd_type
        ),
        simulation.TemperatureSequenceReader([0.0], rtd_type=rtd_type),
        simulation.NoisyTemperatureReader(
            0.0, noise_standard_deviation_c=0.0, rtd_type=rtd_type
        ),
    )

    for reader in readers:
        with pytest.raises(AttributeError, match="read-only after reader construction"):
            del reader.rtd_type
        assert reader.rtd_type == rtd_type


def test_deleting_identity_cannot_redirect_conversion() -> None:
    reader = simulation.TemperatureSequenceReader([0.0], rtd_type="pt500", repeat=True)
    assert simulation.read_temperature_celsius(reader) == 0.0

    with pytest.raises(AttributeError):
        del reader.rtd_type
    with pytest.raises(AttributeError):
        reader.rtd_type = "pt1000"

    assert simulation.read_temperature_celsius(reader) == 0.0


def test_noisy_reader_accepts_decimal_temperature() -> None:
    reader = simulation.NoisyTemperatureReader(
        Decimal("25"),  # type: ignore[arg-type]
        noise_standard_deviation_c=0.0,
    )

    assert isinstance(reader.temperature_c, float)
    assert reader.read_resistance_ohms() == pt100.celsius_to_resistance(25.0)


def test_temperature_sequence_repeat_is_live_configuration() -> None:
    reader = simulation.TemperatureSequenceReader([0.0], repeat=False)
    reader.repeat = True
    expected = pt100.celsius_to_resistance(0.0)

    assert reader.read_resistance_ohms() == expected
    assert reader.read_resistance_ohms() == expected

    reader.repeat = False
    with pytest.raises(StopIteration):
        reader.read_resistance_ohms()


@pytest.mark.parametrize(
    "temperatures", [False, True], ids=["resistance", "temperature"]
)
def test_sequence_uses_one_immutable_snapshot(temperatures: bool) -> None:
    source = [Decimal("100.1"), Decimal("101.2")]
    reader: simulation.TemperatureSequenceReader | simulation.ResistanceSequenceReader
    if temperatures:
        reader = simulation.TemperatureSequenceReader(source, repeat=True)  # type: ignore[arg-type]
        name = "temperatures_c"
        expected = (
            pt100.celsius_to_resistance(100.1),
            pt100.celsius_to_resistance(101.2),
        )
    else:
        reader = simulation.ResistanceSequenceReader(source, repeat=True)  # type: ignore[arg-type]
        name = "readings_ohms"
        expected = (100.1, 101.2)

    source[0] = Decimal("125")
    source.append(Decimal("150"))
    snapshot = getattr(reader, name)
    assert snapshot == (100.1, 101.2)
    assert all(isinstance(value, float) for value in snapshot)
    assert reader.read_resistance_ohms() == expected[0]
    with pytest.raises(TypeError):
        snapshot[0] = 110.0
    with pytest.raises(AttributeError, match=name):
        delattr(reader, name)
    with pytest.raises(AttributeError, match=name):
        setattr(reader, name, [111.0])
    source.clear()
    assert getattr(reader, name) == (100.1, 101.2)
    assert reader.read_resistance_ohms() == expected[1]
    assert reader.read_resistance_ohms() == expected[0]


@pytest.mark.parametrize(
    "temperatures", [False, True], ids=["resistance", "temperature"]
)
def test_repeat_changes_only_affect_sequence_boundaries(temperatures: bool) -> None:
    reader = (
        simulation.TemperatureSequenceReader([0.0, 10.0])
        if temperatures
        else simulation.ResistanceSequenceReader(
            [100.0, pt100.celsius_to_resistance(10.0)]
        )
    )
    assert reader.read_resistance_ohms() == 100.0
    reader.repeat = True
    assert reader.read_resistance_ohms() == pt100.celsius_to_resistance(10.0)
    assert reader.read_resistance_ohms() == 100.0
    reader.repeat = False
    assert reader.read_resistance_ohms() == pt100.celsius_to_resistance(10.0)
    with pytest.raises(StopIteration):
        reader.read_resistance_ohms()
    reader.repeat = True
    assert reader.read_resistance_ohms() == 100.0


@pytest.mark.parametrize("seed", [None, 42])
def test_noisy_reader_seed_cannot_be_replaced_or_deleted(seed: int | None) -> None:
    reader = simulation.NoisyTemperatureReader(20.0, seed=seed)
    with pytest.raises(AttributeError, match="seed"):
        del reader.seed
    with pytest.raises(AttributeError, match="seed"):
        reader.seed = 123
    assert reader.seed == seed


def test_mutable_seed_input_cannot_change_recorded_seed_or_stream() -> None:
    seed = bytearray(b"experiment")
    reference = random.Random(seed)
    reader = simulation.NoisyTemperatureReader(25.0, 0.1, seed=seed)  # type: ignore[arg-type]
    seed.clear()
    recorded: object = reader.seed
    assert isinstance(recorded, bytes)
    assert recorded == b"experiment"
    assert reader.read_resistance_ohms() == pt100.celsius_to_resistance(
        reference.gauss(25.0, 0.1)
    )


def test_required_live_settings_cannot_be_deleted() -> None:
    fixed = simulation.FixedResistanceReader(100.0)
    noisy = simulation.NoisyTemperatureReader(20.0, 0.1)
    for reader, name in (
        (fixed, "resistance_ohms"),
        (noisy, "temperature_c"),
        (noisy, "noise_standard_deviation_c"),
        (simulation.TemperatureSequenceReader([0.0]), "repeat"),
        (simulation.ResistanceSequenceReader([100.0]), "repeat"),
    ):
        original = getattr(reader, name)
        with pytest.raises(AttributeError, match=name):
            delattr(reader, name)
        assert getattr(reader, name) == original


def test_temperature_snapshot_and_conversion_use_same_numeric_value() -> None:
    class ChangingTemperature:
        calls = 0

        def __float__(self) -> float:
            self.calls += 1
            return 25.0 if self.calls == 1 else 900.0

    temperature = ChangingTemperature()
    sequence = simulation.TemperatureSequenceReader([temperature])  # type: ignore[list-item]
    assert sequence.temperatures_c == (25.0,)
    assert sequence.read_resistance_ohms() == pt100.celsius_to_resistance(25.0)
    assert temperature.calls == 1

    noisy = simulation.NoisyTemperatureReader(ChangingTemperature(), 0.0)  # type: ignore[arg-type]
    assert noisy.temperature_c == 25.0
    noisy.temperature_c = ChangingTemperature()  # type: ignore[assignment]
    assert noisy.temperature_c == 25.0
    assert noisy.read_resistance_ohms() == pt100.celsius_to_resistance(25.0)


@pytest.mark.parametrize("rtd_type", simulation.SUPPORTED_RTD_TYPES)
def test_live_settings_respect_selected_model_endpoints(rtd_type: str) -> None:
    model = catalog.get_model(rtd_type)
    info = catalog.model_info(rtd_type)
    fixed = simulation.FixedResistanceReader(model.celsius_to_resistance(0.0), rtd_type)
    noisy = simulation.NoisyTemperatureReader(0.0, 0.0, 123, rtd_type)
    for endpoint, direction in (
        (info.minimum_temperature_c, -math.inf),
        (info.maximum_temperature_c, math.inf),
    ):
        resistance = model.celsius_to_resistance(endpoint)
        fixed.resistance_ohms = resistance
        noisy.temperature_c = endpoint
        with pytest.raises(RTDOutOfRangeError):
            fixed.resistance_ohms = math.nextafter(resistance, direction)
        with pytest.raises(RTDOutOfRangeError):
            noisy.temperature_c = math.nextafter(endpoint, direction)
        assert fixed.resistance_ohms == resistance
        assert noisy.temperature_c == endpoint
        assert (
            fixed.read_resistance_ohms() == noisy.read_resistance_ohms() == resistance
        )


@pytest.mark.parametrize(
    ("setting", "valid"),
    [
        ("resistance_ohms", 100.0),
        ("temperature_c", 25.0),
        ("noise_standard_deviation_c", 0.1),
    ],
)
@pytest.mark.parametrize(
    ("invalid", "error"),
    [
        (True, TypeError),
        (False, TypeError),
        (math.inf, ValueError),
        (-math.inf, ValueError),
        (math.nan, ValueError),
        ("bad", ValueError),
        (None, TypeError),
    ],
)
def test_invalid_live_setting_matches_construction_and_preserves_value(
    setting: str, valid: float, invalid: object, error: type[Exception]
) -> None:
    reader: simulation.FixedResistanceReader | simulation.NoisyTemperatureReader
    if setting == "resistance_ohms":
        reader = simulation.FixedResistanceReader(valid)
        with pytest.raises(error) as initial:
            simulation.FixedResistanceReader(invalid)  # type: ignore[arg-type]
    elif setting == "temperature_c":
        reader = simulation.NoisyTemperatureReader(valid)
        with pytest.raises(error) as initial:
            simulation.NoisyTemperatureReader(invalid)  # type: ignore[arg-type]
    else:
        reader = simulation.NoisyTemperatureReader(25.0, valid)
        with pytest.raises(error) as initial:
            simulation.NoisyTemperatureReader(25.0, invalid)  # type: ignore[arg-type]

    with pytest.raises(error) as update:
        setattr(reader, setting, invalid)
    assert type(update.value) is type(initial.value)
    assert str(update.value) == str(initial.value)
    assert getattr(reader, setting) == valid


@pytest.mark.parametrize("resistance", [0.0, -1.0])
def test_fixed_reader_rejects_nonpositive_update(resistance: float) -> None:
    reader = simulation.FixedResistanceReader(100.0)
    with pytest.raises(ValueError, match="greater than zero"):
        reader.resistance_ohms = resistance
    assert reader.read_resistance_ohms() == 100.0


def test_live_settings_normalize_decimal_and_preserve_random_stream() -> None:
    fixed = simulation.FixedResistanceReader(100.0)
    fixed.resistance_ohms = Decimal("119.3971")  # type: ignore[assignment]
    assert isinstance(fixed.resistance_ohms, float)
    assert fixed.read_resistance_ohms() == 119.3971

    reader = simulation.NoisyTemperatureReader(25.0, 0.1, seed=42)
    reference = random.Random(42)

    def check_next(mean: float, deviation: float) -> None:
        expected = pt100.celsius_to_resistance(reference.gauss(mean, deviation))
        assert reader.read_resistance_ohms() == expected

    check_next(25.0, 0.1)
    reader.temperature_c = Decimal("40.5")  # type: ignore[assignment]
    reader.noise_standard_deviation_c = Decimal("0.2")  # type: ignore[assignment]
    assert isinstance(reader.temperature_c, float)
    assert isinstance(reader.noise_standard_deviation_c, float)
    check_next(40.5, 0.2)
    with pytest.raises(ValueError, match="cannot be negative"):
        reader.noise_standard_deviation_c = -0.1
    with pytest.raises(RTDOutOfRangeError):
        reader.temperature_c = 900.0
    with pytest.raises(AttributeError, match="seed"):
        reader.seed = 19
    check_next(40.5, 0.2)
    reader.noise_standard_deviation_c = 0.0
    check_next(40.5, 0.0)
    reader.noise_standard_deviation_c = 0.5
    check_next(40.5, 0.5)


def test_noisy_sample_outside_range_is_neither_clipped_nor_resampled() -> None:
    reader = simulation.NoisyTemperatureReader(25.0, 1.0, seed=1)
    reader.temperature_c = 850.0
    reference = random.Random(1)
    assert reference.gauss(850.0, 1.0) > 850.0
    with pytest.raises(RTDOutOfRangeError):
        reader.read_resistance_ohms()
    reader.temperature_c = 25.0
    assert reader.read_resistance_ohms() == pt100.celsius_to_resistance(
        reference.gauss(25.0, 1.0)
    )
