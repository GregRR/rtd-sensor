# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Hardware-neutral RTD resistance measurement and model composition.

Acquisition code is responsible for producing the best available estimate of
sensor-element resistance in ohms. That may include converter-specific
calculations, lead-wire compensation, or other hardware-side corrections.
This module defines the small structural boundary consumed by rtd-sensor and
combines it with an independently selected RTD model; it does not define how
hardware obtains resistance.
"""

from __future__ import annotations

from inspect import getattr_static
from typing import Protocol

from . import catalog as _catalog
from ._protocols import RTDModel as _RTDModel
from .exceptions import RTDModelSelectionError, UnknownRTDModelError

__all__ = ["ResistanceReader", "read_temperature_celsius"]


class ResistanceReader(Protocol):
    """Structural interface for a source of RTD resistance measurements.

    Implementations do not need to inherit from an rtd-sensor base class. A
    compatible object only needs to provide :meth:`read_resistance_ohms`.
    """

    def read_resistance_ohms(self) -> float:
        """Return one sensor-element resistance value in ohms."""
        ...


_MISSING = object()


def _reader_rtd_type(reader: ResistanceReader) -> str | None:
    """Read the optional identity once, including dynamic declarations."""
    attribute = "rtd_type"
    try:
        value: object = getattr(reader, attribute)
    except AttributeError as error:
        # A missing dependency or a failed descriptor is not an untyped
        # reader. Static inspection here never calls the getter a second time.
        if error.name not in (None, attribute) or (
            getattr_static(reader, attribute, _MISSING) is not _MISSING
        ):
            raise
        return None

    if not isinstance(value, str):
        raise RTDModelSelectionError(
            f"Reader-declared RTD type must be a string; got {type(value).__name__}"
        )
    return value


def read_temperature_celsius(
    reader: ResistanceReader,
    *,
    model: _RTDModel | None = None,
    rtd_type: str | None = None,
) -> float:
    """Read compensated resistance and convert it to Celsius.

    ``model`` is the preferred composition path for new application and
    hardware code because any object satisfying :class:`rtd_sensor.models.RTDModel`
    may be supplied. ``rtd_type`` retains the canonical built-in string-ID
    convenience used by existing simulation integrations.

    Readers without a declared RTD type default to Pt100 when neither selection
    argument is supplied, preserving the historical simulation behavior. A
    reader-declared built-in type is read once per call before acquisition,
    including declarations supplied by a property or ``__getattr__``. It must
    agree with an explicitly supplied ``rtd_type``. A declared ``None`` is invalid.

    An explicit model cannot be combined with ``rtd_type`` or with a reader
    that declares ``rtd_type``. The structural RTDModel protocol deliberately
    carries no identity metadata, so such combinations cannot be proven
    consistent and are rejected rather than risking conversion with a
    contradictory characteristic.

    Hardware/acquisition exceptions from ``reader`` and conversion exceptions
    from ``model`` propagate unchanged; this layer does not translate hardware
    failures into model failures or vice versa.

    Raises:
        RTDModelSelectionError: If model-selection declarations conflict or are
            ambiguous, or if a selected built-in RTD type is unsupported.
    """
    # Validate the declaration even when the caller supplies a selection.
    declared_type = _reader_rtd_type(reader)
    declared_model = (
        _model_for_rtd_type(declared_type) if declared_type is not None else None
    )

    if model is not None and rtd_type is not None:
        raise RTDModelSelectionError("Specify either model or rtd_type, not both")

    if model is not None:
        if declared_type is not None:
            raise RTDModelSelectionError(
                "Cannot combine an explicit RTD model with reader-declared "
                f"RTD type {declared_type!r}; use a neutral ResistanceReader "
                "when selecting a model object directly"
            )
        selected_model = model
    elif rtd_type is not None:
        selected_model = _model_for_rtd_type(rtd_type)
        if declared_type is not None and rtd_type != declared_type:
            raise RTDModelSelectionError(
                f"Explicit RTD type {rtd_type!r} conflicts with "
                f"reader-declared RTD type {declared_type!r}"
            )
    elif declared_model is not None:
        selected_model = declared_model
    else:
        selected_model = _model_for_rtd_type("pt100")

    resistance = reader.read_resistance_ohms()
    return selected_model.resistance_to_celsius(resistance)


def _model_for_rtd_type(rtd_type: str) -> _RTDModel:
    try:
        return _catalog.get_model(rtd_type)
    except UnknownRTDModelError as error:
        supported = ", ".join(sorted(_catalog.supported_models()))
        raise RTDModelSelectionError(
            f"Unsupported RTD type {rtd_type!r}; expected one of: {supported}"
        ) from error
