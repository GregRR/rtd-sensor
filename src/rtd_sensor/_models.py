# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Internal RTD model definitions."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import InitVar, dataclass
from types import MappingProxyType

from . import _definitions
from ._curves import BUILTIN_RTD_CURVES, RTDCurve
from ._validation import as_float as _as_float
from .exceptions import RTDOutOfRangeError

__all__ = [
    "PT100_IEC_60751",
    "PT500_IEC_60751",
    "NI1000_6180",
    "NI1000_TK5000",
    "NI120_6720",
    "PT1000_IEC_60751",
    "RTDModel",
]


@dataclass(frozen=True, slots=True)
class RTDModel:
    """Combine a normalized RTD curve with its reference resistance.

    The curve defines the temperature at which its normalized ratio is 1.
    Keeping that reference temperature in the curve allows the same scaling
    model to represent traditional ``R0`` characteristics referenced at
    0 °C as well as future characteristics referenced at another temperature.
    """

    name: str
    reference_resistance_ohms: float
    curve: RTDCurve
    identity: str | None = None
    # Temperature interval over which scaled outputs must be representable.
    # Defaults to the curve's full range; wrappers that narrow the supported
    # range (for example IEC 60751 models) pass their declared interval so a
    # configuration that is safe over its declared domain is not rejected.
    validation_range_c: InitVar[tuple[float, float] | None] = None

    def __post_init__(self, validation_range_c: tuple[float, float] | None) -> None:
        reference_resistance_ohms = _as_float(
            self.reference_resistance_ohms,
            name="Reference resistance",
        )
        if not math.isfinite(reference_resistance_ohms):
            raise ValueError("Reference resistance must be finite")
        if reference_resistance_ohms <= 0.0:
            raise ValueError("Reference resistance must be greater than zero")
        object.__setattr__(self, "reference_resistance_ohms", reference_resistance_ohms)

        if self.identity is not None and not isinstance(self.identity, str):
            raise TypeError("RTD model identity must be a string")
        if self.identity is not None and (
            not self.identity or self.identity != self.identity.strip()
        ):
            raise ValueError("RTD model identity must be a non-empty, trimmed string")

        if validation_range_c is None:
            validation_range_c = (
                self.curve.minimum_temperature_c,
                self.curve.maximum_temperature_c,
            )
        self._validate_scaled_outputs(*validation_range_c)

    def _validate_scaled_outputs(
        self,
        minimum_temperature_c: float,
        maximum_temperature_c: float,
    ) -> None:
        """Reject reference resistances whose scaled outputs are unusable.

        The reference resistance and normalized curve are each validated on
        their own, but their product must also be representable: a finite,
        strictly positive resistance at both range limits (the curve is
        monotonic, so interior values lie between them) and a finite, strictly
        positive sensitivity with a finite reciprocal at both limits.
        """
        for temperature_c in (minimum_temperature_c, maximum_temperature_c):
            resistance = self.reference_resistance_ohms * self.curve.resistance_ratio(
                temperature_c
            )
            if not math.isfinite(resistance) or resistance <= 0.0:
                raise ValueError(
                    "Reference resistance produces a resistance that is not a "
                    "finite positive number within the model range"
                )
            normalized_slope = self.curve.resistance_ratio_slope(temperature_c)
            if not (math.isfinite(normalized_slope) and normalized_slope > 0.0):
                continue
            sensitivity = self.reference_resistance_ohms * normalized_slope
            if (
                not math.isfinite(sensitivity)
                or sensitivity <= 0.0
                or not math.isfinite(1.0 / sensitivity)
            ):
                raise ValueError(
                    "Reference resistance produces a sensitivity that is not "
                    "finitely representable within the model range"
                )

    @property
    def reference_temperature_c(self) -> float:
        """Return the curve temperature associated with the reference resistance."""
        return self.curve.reference_temperature_c

    @property
    def r0_ohms(self) -> float:
        """Return the reference resistance for 0 °C-based characteristics.

        This compatibility property supports the existing Pt100/Pt500/Pt1000
        and configurable CVD APIs, all of which are referenced at 0 °C. New
        generic code should prefer ``reference_resistance_ohms``.
        """
        if self.reference_temperature_c != 0.0:
            raise AttributeError("This RTD model is not referenced at 0 °C")
        return self.reference_resistance_ohms

    @property
    def minimum_temperature_c(self) -> float:
        """Return the model's minimum supported temperature."""
        return self.curve.minimum_temperature_c

    @property
    def maximum_temperature_c(self) -> float:
        """Return the model's maximum supported temperature."""
        return self.curve.maximum_temperature_c

    def celsius_to_resistance(self, temperature_c: float) -> float:
        """Convert Celsius to ideal RTD resistance in ohms."""
        resistance_ratio = self.curve.resistance_ratio(temperature_c)
        return self.reference_resistance_ohms * resistance_ratio

    def resistance_to_celsius(self, resistance_ohms: float) -> float:
        """Convert RTD resistance in ohms to Celsius."""
        resistance = _as_float(resistance_ohms, name="Resistance")
        self._validate_resistance(resistance)
        resistance_ratio = resistance / self.reference_resistance_ohms
        return self.curve.temperature_from_resistance_ratio(resistance_ratio)

    def resistance_sensitivity_ohms_per_celsius(
        self,
        temperature_c: float,
    ) -> float:
        """Return the exact local resistance sensitivity dR/dT."""
        slope = self.curve.resistance_ratio_slope(temperature_c)
        sensitivity = self.reference_resistance_ohms * slope
        if not math.isfinite(sensitivity):
            raise ValueError(
                f"Resistance sensitivity is not finitely representable for {self.name}"
            )
        return sensitivity

    def temperature_sensitivity_celsius_per_ohm(
        self,
        temperature_c: float,
    ) -> float:
        """Return the exact local inverse sensitivity dT/dR."""
        resistance_sensitivity = self.resistance_sensitivity_ohms_per_celsius(
            temperature_c
        )
        if resistance_sensitivity == 0.0:
            raise ValueError(
                f"Temperature sensitivity is undefined for {self.name} "
                "where dR/dT is zero"
            )
        inverse_sensitivity = 1.0 / resistance_sensitivity
        if not math.isfinite(inverse_sensitivity):
            raise ValueError(
                f"Temperature sensitivity is not finitely representable for {self.name}"
            )
        return inverse_sensitivity

    def _validate_resistance(self, resistance_ohms: float) -> None:
        if not math.isfinite(resistance_ohms):
            raise ValueError("Resistance must be finite")
        if resistance_ohms <= 0.0:
            raise ValueError("Resistance must be greater than zero")

        minimum_resistance = self.celsius_to_resistance(self.minimum_temperature_c)
        maximum_resistance = self.celsius_to_resistance(self.maximum_temperature_c)

        if resistance_ohms < minimum_resistance:
            raise RTDOutOfRangeError(
                f"Resistance is below the supported {self.name} range"
            )
        if resistance_ohms > maximum_resistance:
            raise RTDOutOfRangeError(
                f"Resistance is above the supported {self.name} range"
            )


_BUILTIN_RTD_MODELS: dict[str, RTDModel] = {}


def _built_in_model(
    *,
    identity: str,
    name: str,
    reference_resistance_ohms: float,
    curve: RTDCurve,
) -> RTDModel:
    """Create and register one built-in model under its simulation identity.

    Built-in identity originates in the authoritative definition registry.
    Registration here creates the runtime identity-to-model view used by
    simulation, public catalog discovery, and the built-in sensor modules
    without duplicating scientific model metadata.
    """
    if not isinstance(identity, str):
        raise TypeError("RTD model identity must be a string")
    if identity in _BUILTIN_RTD_MODELS:
        raise RuntimeError(f"Duplicate built-in RTD identity: {identity!r}")

    model = RTDModel(
        name=name,
        reference_resistance_ohms=reference_resistance_ohms,
        curve=curve,
        identity=identity,
    )
    _BUILTIN_RTD_MODELS[identity] = model
    return model


for _definition in _definitions.BUILTIN_MODEL_DEFINITIONS.values():
    _built_in_model(
        identity=_definition.model_id,
        name=_definition.display_name,
        reference_resistance_ohms=_definition.reference_resistance_ohms,
        curve=BUILTIN_RTD_CURVES[_definition.characteristic_id],
    )


# Expose an immutable internal view so every consumer uses the same registry.
# There is intentionally no public registration API yet: this is a closed set
# of verified built-ins, not a plugin mechanism for arbitrary user models.
BUILTIN_RTD_MODELS: Mapping[str, RTDModel] = MappingProxyType(_BUILTIN_RTD_MODELS)

PT100_IEC_60751 = BUILTIN_RTD_MODELS["pt100"]
PT500_IEC_60751 = BUILTIN_RTD_MODELS["pt500"]
PT1000_IEC_60751 = BUILTIN_RTD_MODELS["pt1000"]
NI1000_6180 = BUILTIN_RTD_MODELS["ni1000"]
NI1000_TK5000 = BUILTIN_RTD_MODELS["ni1000_tk5000"]
NI120_6720 = BUILTIN_RTD_MODELS["ni120"]
