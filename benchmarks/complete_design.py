# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Time complete searches end to end. See docs/DESIGN.md for the measured envelope."""

from __future__ import annotations

import platform
from time import perf_counter

from rtd_sensor import pt100
from rtd_sensor._experiment_design import (
    _MAX_COMPLETE_DESIGNS,
    _OperatingPriorityInterval,
    _plan_complete_design,
    _PlanningRun,
    _RepeatPolicy,
)

# Candidate count, run count, degree, repeat policy.
_CASES: tuple[tuple[int, int, int, _RepeatPolicy], ...] = (
    (20, 8, 3, "distinct_only"),
    (8, 12, 3, "repeats_allowed"),
    (19, 13, 12, "repeats_allowed"),
)


def main() -> None:
    print(platform.python_version(), platform.system(), platform.machine())
    print(f"Limit: {_MAX_COMPLETE_DESIGNS} structurally eligible designs")
    for m, n, degree, policy in _CASES:
        candidates = tuple(_PlanningRun(100.0 * i / (m - 1), 0.01) for i in range(m))
        start = perf_counter()
        plan = _plan_complete_design(
            pt100,
            candidates=candidates,
            run_count=n,
            degree=degree,
            repeat_policy=policy,
            fitted_minimum_temperature_c=0.0,
            fitted_maximum_temperature_c=100.0,
            nominal_minimum_temperature_c=0.0,
            nominal_maximum_temperature_c=100.0,
            priority_intervals=(_OperatingPriorityInterval(0.0, 100.0, 1.0),),
        )
        elapsed = perf_counter() - start
        evidence = plan.evidence
        print(
            f"{m=} {n=} {degree=} {policy}: raw={evidence.space.raw_count} "
            f"eligible={evidence.space.eligible_count} "
            f"admissible={evidence.admissible_count} "
            f"J={evidence.selected.score.trace.objective_variance_c2:.17g} "
            f"time={elapsed:.3f}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
