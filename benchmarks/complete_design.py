# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Time complete searches end to end. See docs/DESIGN.md for the measured envelope."""

from __future__ import annotations

import platform
from argparse import ArgumentParser
from time import perf_counter

from rtd_sensor import pt100
from rtd_sensor.experiment_design import (
    CalibrationRun,
    OperatingPriorityInterval,
    PolynomialDesignRequest,
    RepeatPolicy,
    plan_complete_design,
    plan_run_budget_profile,
)

# Candidate count, run count, degree, repeat policy.
_CASES: tuple[tuple[int, int, int, RepeatPolicy], ...] = (
    (20, 8, 3, "distinct_only"),
    (8, 12, 3, "repeats_allowed"),
    (19, 13, 12, "repeats_allowed"),
)


def _request(m: int, degree: int, policy: RepeatPolicy) -> PolynomialDesignRequest:
    return PolynomialDesignRequest(
        candidates=tuple(CalibrationRun(100.0 * i / (m - 1), 0.01) for i in range(m)),
        degree=degree,
        repeat_policy=policy,
        fitted_minimum_temperature_c=0.0,
        fitted_maximum_temperature_c=100.0,
        nominal_minimum_temperature_c=0.0,
        nominal_maximum_temperature_c=100.0,
        priority_intervals=(OperatingPriorityInterval(0.0, 100.0, 1.0),),
    )


def _benchmark_work() -> None:
    # Keep the same nominal model and uncertainty as the original cases.
    # Exercise long designs, many small budgets and a high-degree search.
    for m, degree, first, last in ((2, 1, 632, 632), (2, 1, 2, 144), (13, 12, 19, 19)):
        start = perf_counter()
        profile = plan_run_budget_profile(
            pt100,
            _request(m, degree, "repeats_allowed"),
            minimum_run_count=first,
            maximum_run_count=last,
        )
        elapsed = perf_counter() - start
        if any(row.plan is None for row in profile.rows):
            raise RuntimeError("Benchmark requires every budget to be solved")
        print(
            f"{m=} {degree=} N={first}..{last} "
            f"eligible={sum(r.space.eligible_count for r in profile.rows)} "
            f"rows={profile.searched_observation_rows} "
            f"time={elapsed:.3f}s",
            flush=True,
        )


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--work", action="store_true", help="time row-heavy searches")
    print(platform.python_version(), platform.system(), platform.machine())
    if parser.parse_args().work:
        _benchmark_work()
        return
    for m, n, degree, policy in _CASES:
        start = perf_counter()
        plan = plan_complete_design(
            pt100,
            _request(m, degree, policy),
            run_count=n,
        )
        elapsed = perf_counter() - start
        evidence = plan.evidence
        print(
            f"{m=} {n=} {degree=} {policy}: raw={evidence.space.raw_count} "
            f"eligible={evidence.space.eligible_count} limit={evidence.search_limit} "
            f"admissible={evidence.admissible_count} "
            f"J={plan.objective_variance_c2:.17g} "
            f"time={elapsed:.3f}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
