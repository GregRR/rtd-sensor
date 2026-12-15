# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Public exceptions for RTD fitting, model selection, configuration, and
range failures.

The hierarchy is intentionally small. Acquisition-layer exceptions from hardware
readers are not translated into these types, and third-party RTD model exceptions
continue to propagate unchanged.
"""

from __future__ import annotations

from ._design_space import CompleteDesignSpace as _CompleteDesignSpace

__all__ = [
    "InvalidPortableModelDefinitionError",
    "InvalidRTDModelError",
    "RTDError",
    "RTDExperimentDesignError",
    "RTDExperimentDesignLimitError",
    "RTDNoAdmissibleDesignError",
    "RTDFitError",
    "RTDModelSelectionError",
    "RTDOutOfRangeError",
    "UnknownRTDModelError",
]


class RTDError(Exception):
    """Base class for package-owned RTD domain errors."""


class UnknownRTDModelError(RTDError, KeyError):
    """Raised when a canonical built-in RTD model ID is unknown."""

    def __str__(self) -> str:
        """Render the message without KeyError's repr-style quoting."""
        return Exception.__str__(self)


class RTDOutOfRangeError(RTDError, ValueError):
    """Raised when a temperature or resistance lies outside a model range."""


class InvalidPortableModelDefinitionError(RTDError, ValueError):
    """Raised when a portable RTD model artifact is invalid or unsupported."""


class InvalidRTDModelError(RTDError, ValueError):
    """Raised when a custom RTD model configuration is mathematically invalid."""


class RTDExperimentDesignError(RTDError, ValueError):
    """Raised when calibration experiment planning cannot produce a valid design."""


class RTDExperimentDesignLimitError(RTDExperimentDesignError):
    """The exact structurally eligible count exceeds the search budget."""

    def __init__(self, space: _CompleteDesignSpace, limit: int) -> None:
        self.space = space
        self.limit = limit
        super().__init__(space, limit)

    def __str__(self) -> str:
        space = self.space
        try:
            eligible, raw = str(space.eligible_count), str(space.raw_count)
        except ValueError:
            # Python limits decimal conversion of huge integers. Keep exact
            # counts without changing the interpreter's process-wide limit.
            eligible, raw = hex(space.eligible_count), hex(space.raw_count)
        return (
            "Exhaustive search not attempted: "
            f"{eligible} structurally eligible designs "
            f"({raw} raw) exceed the limit of {self.limit}"
        )


class RTDNoAdmissibleDesignError(RTDExperimentDesignError):
    """Every structurally eligible design failed the fitter's QR guardrails."""

    def __init__(
        self,
        space: _CompleteDesignSpace,
        rank_deficient_count: int,
        ill_conditioned_count: int,
    ) -> None:
        self.space = space
        self.rank_deficient_count = rank_deficient_count
        self.ill_conditioned_count = ill_conditioned_count
        super().__init__(space, rank_deficient_count, ill_conditioned_count)

    def __str__(self) -> str:
        return (
            f"No numerically admissible design among {self.space.eligible_count} "
            f"eligible designs ({self.rank_deficient_count} rank deficient, "
            f"{self.ill_conditioned_count} ill-conditioned)"
        )


class RTDFitError(RTDError, ValueError):
    """Raised when calibration fitting cannot produce a valid RTD model."""


class RTDModelSelectionError(RTDError, ValueError):
    """Raised when reader/model selection declarations are invalid or ambiguous."""
