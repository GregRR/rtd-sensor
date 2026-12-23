# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Polynomial design rows and covariance projections shared by fitting and planning.

See docs/DESIGN.md, fitted-covariance resistance propagation and calibration
experiment design, and the least-squares references in docs/REFERENCES.md.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass

# Switch before an expanded calculation risks losing half its significant digits.
CANCELLATION_SCREEN = math.sqrt(sys.float_info.epsilon)


def power_basis(x: float, degree: int) -> list[float]:
    """Return the powers in the same order and precision as the design rows."""
    row = [1.0]
    for _ in range(degree):
        row.append(row[-1] * x)
    return row


def weighted_row(z: float, degree: int, row_scale: float) -> list[float]:
    """Apply sqrt(normalized weight) to the scaled temperature powers."""
    return [value * row_scale for value in power_basis(z, degree)]


@dataclass(frozen=True, slots=True)
class PolynomialQR:
    """Original weighted Householder factor and standard uncertainty scale."""

    upper: tuple[tuple[float, ...], ...]
    scale: float

    def project(self, rhs: Sequence[float], first: int = 0) -> list[float]:
        """Solve R.T y = rhs, skipping known leading zeros, then return scale * y."""
        upper = self.upper
        y = [0.0] * len(upper)
        for j in range(first, len(upper)):
            projection = math.fsum(upper[k][j] * y[k] for k in range(first, j))
            y[j] = (rhs[j] - projection) / upper[j][j]
        return [self.scale * value for value in y]

    def prediction_uncertainty(self, z: float) -> float:
        """Evaluate sqrt(phi.T C phi) in the original scaled QR coordinate."""
        basis = power_basis(z, len(self.upper) - 1)
        try:
            uncertainty = math.hypot(*self.project(basis))
        except (OverflowError, ValueError) as error:
            raise ValueError(
                "Polynomial prediction is not finitely representable"
            ) from error
        if not math.isfinite(uncertainty) or (self.scale > 0 and uncertainty == 0):
            raise ValueError("Polynomial uncertainty is not finitely representable")
        return uncertainty


def shift_transform(
    coefficient_count: int,
    *,
    scaled_center_c: float,
    scaled_half_range_c: float,
    reference_temperature_c: float,
) -> tuple[tuple[float, ...], ...]:
    """Map scaled polynomial coefficients to powers about a given temperature."""
    alpha = (reference_temperature_c - scaled_center_c) / scaled_half_range_c
    beta = 1.0 / scaled_half_range_c
    return tuple(
        tuple(
            (
                math.comb(scaled_power, shifted_power)
                * alpha ** (scaled_power - shifted_power)
                * beta**shifted_power
                if scaled_power >= shifted_power
                else 0.0
            )
            for scaled_power in range(coefficient_count)
        )
        for shifted_power in range(coefficient_count)
    )
