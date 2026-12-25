# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Simulation tools for RTD-based applications.

All simulated readers expose resistance in ohms. This allows application
code to use the same interface for simulated data and physical hardware. The
hardware-neutral :class:`rtd_sensor.measurement.ResistanceReader` protocol and
model-composition helper are re-exported here for compatibility with existing
simulation imports.

Simulation defaults to Pt100 for backward compatibility. Pass an explicit
``rtd_type`` to select Pt500, Pt1000, the built-in former-DIN Ni1000
6180 characteristic, Ni1000 TK5000, or North American Ni120.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TypeAlias, cast

from . import _models
from ._protocols import RTDModel as _RTDModelProtocol
from ._validation import as_float as _as_float
from .exceptions import RTDModelSelectionError
from .measurement import ResistanceReader, read_temperature_celsius

__all__ = [
    "FixedResistanceReader",
    "NoisyTemperatureReader",
    "RTDType",
    "ResistanceReader",
    "ResistanceSequenceReader",
    "SUPPORTED_RTD_TYPES",
    "TemperatureSequenceReader",
    "read_temperature_celsius",
]


RTDType: TypeAlias = str

# Python's type system cannot derive a Literal[...] union from a runtime
# registry. Keep the public spelling as strings and make the immutable model
# registry the authoritative source of what is actually supported. This avoids
# duplicating every new built-in identity in both a type alias and a lookup
# table while retaining strict runtime validation.
SUPPORTED_RTD_TYPES: tuple[RTDType, ...] = tuple(_models.BUILTIN_RTD_MODELS)


_READ_ONLY_SETTINGS = frozenset({"rtd_type", "seed", "temperatures_c", "readings_ohms"})
_LIVE_SETTINGS = frozenset(
    {"repeat", "resistance_ohms", "temperature_c", "noise_standard_deviation_c"}
)


class _ReaderConfiguration:
    """Keep construction-only settings consistent with the generated stream."""

    __slots__ = ()

    def __setattr__(self, name: str, value: object) -> None:
        if name in _READ_ONLY_SETTINGS and hasattr(self, name):
            raise AttributeError(f"{name} is read-only after reader construction")
        # Random also accepts mutable bytearray seeds from untyped callers.
        if name == "seed" and isinstance(value, bytearray):
            value = bytes(value)
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        if name in _READ_ONLY_SETTINGS:
            raise AttributeError(f"{name} is read-only after reader construction")
        if name in _LIVE_SETTINGS:
            raise AttributeError(f"{name} cannot be deleted")
        object.__delattr__(self, name)


class _AdjustableReader(_ReaderConfiguration):
    """Validate live numeric settings before storing them."""

    __slots__ = ()
    _model: _RTDModelProtocol
    rtd_type: RTDType

    def _initialize_settings(self, *names: str) -> None:
        # Dataclass initialization supplies the numeric inputs before rtd_type.
        # Once the model is available, use the same path as later assignments.
        self._model = _model_for_rtd_type(self.rtd_type)
        for name in names:
            setattr(self, name, getattr(self, name))

    def __setattr__(self, name: str, value: object) -> None:
        if name in _LIVE_SETTINGS and hasattr(self, "_model"):
            number = cast(float, value)
            if name == "resistance_ohms":
                value = _validate_resistance(number, self._model)
            elif name == "temperature_c":
                value = _as_float(number, name="Temperature")
                self._model.celsius_to_resistance(value)
            elif name == "noise_standard_deviation_c":
                value = _validate_noise_standard_deviation(number)
        super().__setattr__(name, value)


@dataclass(slots=True)
class FixedResistanceReader(_AdjustableReader):
    """Return the configured resistance until a new valid value is assigned."""

    resistance_ohms: float
    rtd_type: RTDType = "pt100"
    _model: _RTDModelProtocol = field(
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        self._initialize_settings("resistance_ohms")

    def read_resistance_ohms(self) -> float:
        """Return the configured resistance."""
        return self.resistance_ohms


@dataclass(slots=True)
class _SequenceReader(_ReaderConfiguration):
    """Advance one position per reading and consult repeat only at exhaustion."""

    _index: int = field(init=False, default=0, repr=False)

    def _next_reading(self, readings: Sequence[float], repeat: bool) -> float:
        if self._index >= len(readings):
            if not repeat:
                raise StopIteration("No simulated resistance readings remain")
            self._index = 0

        resistance = readings[self._index]
        self._index += 1
        return resistance


@dataclass(slots=True)
class ResistanceSequenceReader(_SequenceReader):
    """Read a fixed tuple of validated resistances with adjustable repetition."""

    readings_ohms: Sequence[float]
    repeat: bool = False
    rtd_type: RTDType = "pt100"

    def __post_init__(self) -> None:
        model = _model_for_rtd_type(self.rtd_type)
        readings = tuple(_validate_resistance(r, model) for r in self.readings_ohms)
        if not readings:
            raise ValueError("At least one resistance reading is required")
        object.__setattr__(self, "readings_ohms", readings)

    def read_resistance_ohms(self) -> float:
        """Return the next resistance or raise StopIteration when exhausted."""
        return self._next_reading(self.readings_ohms, self.repeat)


@dataclass(slots=True)
class TemperatureSequenceReader(_SequenceReader):
    """Convert a fixed tuple of temperatures once, with adjustable repetition."""

    temperatures_c: Sequence[float]
    repeat: bool = False
    rtd_type: RTDType = "pt100"
    _readings: tuple[float, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        model = _model_for_rtd_type(self.rtd_type)
        temperatures = tuple(
            _as_float(value, name="Temperature") for value in self.temperatures_c
        )
        if not temperatures:
            raise ValueError("At least one simulated temperature is required")
        self._readings = tuple(model.celsius_to_resistance(t) for t in temperatures)
        object.__setattr__(self, "temperatures_c", temperatures)

    def read_resistance_ohms(self) -> float:
        """Return the next resistance or raise StopIteration when exhausted."""
        return self._next_reading(self._readings, self.repeat)


@dataclass(slots=True)
class NoisyTemperatureReader(_AdjustableReader):
    """Simulate a temperature with reproducible Gaussian noise.

    Noise is applied in degrees Celsius before the simulated temperature
    is converted into ideal resistance for the selected RTD type.

    The seed is fixed at construction. Changing the temperature or standard
    deviation preserves the random stream. Reproduce readings by using the same
    integer seed, settings and sequence of changes at the same sample positions.
    """

    temperature_c: float
    noise_standard_deviation_c: float = 0.05
    seed: int | None = None
    rtd_type: RTDType = "pt100"
    _model: _RTDModelProtocol = field(
        init=False,
        repr=False,
    )
    _random: random.Random = field(
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        self._initialize_settings("temperature_c", "noise_standard_deviation_c")
        self._random = random.Random(self.seed)

    def read_resistance_ohms(self) -> float:
        """Return one noisy simulated RTD resistance reading."""
        simulated_temperature = self._random.gauss(
            self.temperature_c,
            self.noise_standard_deviation_c,
        )

        return self._model.celsius_to_resistance(simulated_temperature)


def _model_for_rtd_type(rtd_type: RTDType) -> _RTDModelProtocol:
    try:
        return _models.BUILTIN_RTD_MODELS[rtd_type]
    except KeyError as error:
        supported = ", ".join(sorted(SUPPORTED_RTD_TYPES))
        raise RTDModelSelectionError(
            f"Unsupported RTD type {rtd_type!r}; expected one of: {supported}"
        ) from error


def _validate_noise_standard_deviation(value: float) -> float:
    deviation = _as_float(value, name="Noise standard deviation")
    if not math.isfinite(deviation):
        raise ValueError("Noise standard deviation must be finite")
    if deviation < 0.0:
        raise ValueError("Noise standard deviation cannot be negative")
    return deviation


def _validate_resistance(
    resistance_ohms: float,
    model: _RTDModelProtocol,
) -> float:
    resistance = _as_float(resistance_ohms, name="Resistance")

    # The selected model checks finiteness, positivity and its own range.
    model.resistance_to_celsius(resistance)
    return resistance
