# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Playground experiment for fixed nominal curves. Run with Python 3.11+.

Edit the examples at the bottom. The limit is an exercise setting in ohms.
No reference resistance is fitted and no physical sensor identity is inferred.
"""

from collections.abc import Sequence
from math import inf, isfinite
from typing import NamedTuple

from rtd_sensor import catalog
from rtd_sensor.exceptions import RTDOutOfRangeError


class Check(NamedTuple):
    temperature_c: float
    observed_ohms: float
    predicted_ohms: float | None
    residual_ohms: float | None


class Comparison(NamedTuple):
    model_id: str
    characteristic_id: str
    checks: tuple[Check, ...]
    maximum_absolute_residual_ohms: float | None


class Experiment(NamedTuple):
    limit_ohms: float
    comparisons: tuple[Comparison, ...]

    @property
    def within_limit(self) -> tuple[str, ...]:
        return tuple(
            row.model_id
            for row in self.comparisons
            if row.maximum_absolute_residual_ohms is not None
            and row.maximum_absolute_residual_ohms <= self.limit_ohms
        )

    @property
    def outcome(self) -> str:
        if any(row.maximum_absolute_residual_ohms is None for row in self.comparisons):
            return "incomplete"
        count = len(self.within_limit)
        if count == 0:
            return "none within limit"
        return "one within limit" if count == 1 else "ambiguous"


def _number(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("Use numbers for temperatures, resistances and the limit")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError("Number outside the floating-point range") from error
    if not isfinite(number):
        raise ValueError("All numbers must be finite")
    return number


def compare(
    observations: Sequence[tuple[float, float]],
    candidate_ids: Sequence[str],
    *,
    limit_ohms: float,
) -> Experiment:
    """Compare each fixed catalog model at every supplied reference temperature."""
    limit = _number(limit_ohms)
    if limit < 0:
        raise ValueError("The resistance limit must be nonnegative")
    pairs = tuple((_number(t), _number(r)) for t, r in observations)
    if not pairs or any(r <= 0 for _, r in pairs):
        raise ValueError("Supply at least one pair with positive resistance")
    ids = tuple(candidate_ids)
    if isinstance(candidate_ids, str) or not all(isinstance(i, str) for i in ids):
        raise TypeError("Supply a sequence of catalog IDs")
    if len(ids) < 2 or len(set(ids)) != len(ids):
        raise ValueError("Supply at least two distinct catalog IDs")

    rows = []
    for model_id in ids:
        info = catalog.model_info(model_id)
        model = catalog.get_model(model_id)
        checks = []
        for temperature, observed in pairs:
            try:
                predicted = model.celsius_to_resistance(temperature)
            except RTDOutOfRangeError:
                checks.append(Check(temperature, observed, None, None))
            else:
                checks.append(
                    Check(temperature, observed, predicted, observed - predicted)
                )

        # Never rank a candidate on a smaller subset of the observations.
        errors = [abs(c.residual_ohms) for c in checks if c.residual_ohms is not None]
        score = max(errors) if len(errors) == len(pairs) else None
        rows.append(Comparison(model_id, info.characteristic_id, tuple(checks), score))

    # The ID breaks display ties only. Every qualifying candidate is retained.
    def order(row: Comparison) -> tuple[float, str]:
        error = row.maximum_absolute_residual_ohms
        return (inf if error is None else error, row.model_id)

    return Experiment(limit, tuple(sorted(rows, key=order)))


def show(experiment: Experiment) -> None:
    """Print signed differences in observation order, rounding only for display."""
    print(f"\nLimit ±{experiment.limit_ohms:g} Ω")
    print("Model             Observed − predicted (Ω)      Largest |difference| (Ω)")
    for row in experiment.comparisons:
        differences = ", ".join(
            "out of range" if c.residual_ohms is None else f"{c.residual_ohms:+.5f}"
            for c in row.checks
        )
        score = row.maximum_absolute_residual_ohms
        largest = "unscored" if score is None else f"{score:.5f}"
        print(f"{row.model_id:17} {differences:30} {largest}")
    print(experiment.outcome, "·", ", ".join(experiment.within_limit) or "—")


if __name__ == "__main__":
    candidates = ["pt1000", "ni1000", "ni1000_tk5000"]
    # Pairs are (reference temperature in °C, observed resistance in Ω).
    # The final pair is from E+E's Ni1000 TK5000 table. See docs/REFERENCES.md.
    for sample in (
        [(0.0, 1000.0)],
        [(0.1, 1000.44)],
        [(0.0, 1000.0), (50.0, 1234.98)],
    ):
        print("\nObservations", sample)
        show(compare(sample, candidates, limit_ohms=0.10))
