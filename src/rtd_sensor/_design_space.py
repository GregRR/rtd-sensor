# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Structural preflight and enumeration for complete polynomial designs."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from math import comb


@dataclass(frozen=True, slots=True)
class CompleteDesignSpace:
    """Counts and index bounds in the sorted table of unique candidates."""

    candidate_count: int
    run_count: int
    minimum_distinct: int
    low_count: int
    high_count: int
    raw_count: int
    eligible_count: int

    @property
    def observation_row_count(self) -> int:
        """Exact number of rows across eligible designs, including replicates."""
        return self.eligible_count * self.run_count

    def _designs(self) -> Iterator[tuple[tuple[int, ...], int]]:
        """Yield each eligible sorted index tuple and support size exactly once.

        A prefix needs room for the missing distinct temperatures both in
        its remaining slots and above its last index. The first and last
        indices enforce coverage. Depth-first traversal in ascending order
        gives lexicographic order without sorting or storing the search space.
        """
        m = self.candidate_count
        first_stop = min(self.low_count, m - self.minimum_distinct + 1)
        prefix: list[int] = []
        # Each frame holds the next index choices and the prefix's support
        # size. An explicit stack also handles long single-design requests.
        stack = [(iter(range(first_stop)), 0)]
        while stack:
            choices, distinct = stack[-1]
            index = next(choices, None)
            if index is None:
                stack.pop()
                if prefix:
                    prefix.pop()
                continue

            if not prefix or index != prefix[-1]:
                distinct += 1
            remaining = self.run_count - len(prefix) - 1
            if not remaining:
                yield (*prefix, index), distinct
                continue

            missing = max(0, self.minimum_distinct - distinct)
            # When every remaining slot must add a temperature, skip repeats.
            # This also enforces distinct_only when minimum_distinct == N.
            start = index + 1 if remaining == missing else index
            if remaining == 1:
                start = max(start, m - self.high_count)
            stop = m - max(0, missing - 1)
            prefix.append(index)
            stack.append((iter(range(start, stop)), distinct))


def _complete_design_space(
    temperatures_c: tuple[float, ...],
    *,
    run_count: int,
    degree: int,
    repeats_allowed: bool,
    fitted_minimum_temperature_c: float,
    fitted_maximum_temperature_c: float,
) -> CompleteDesignSpace:
    """Count feasible supports before quadrature or QR, using exact integers.

    See docs/DESIGN.md, Exhaustive complete-design search, and the finite
    candidate-set sources in docs/REFERENCES.md. These counts implement the
    project's span and distinct-temperature requirements. The caller supplies
    validated, strictly increasing temperatures and a positive-width range.
    """
    from .exceptions import RTDExperimentDesignError

    if isinstance(run_count, bool) or not isinstance(run_count, int):
        raise TypeError("Run count must be an integer")
    m = len(temperatures_c)
    p = degree + 1
    if run_count < p:
        raise RTDExperimentDesignError(
            f"Polynomial degree {degree} requires at least {p} runs"
        )
    if m < p:
        raise RTDExperimentDesignError(
            f"Polynomial degree {degree} requires at least {p} distinct candidates"
        )
    if not repeats_allowed and run_count > m:
        raise RTDExperimentDesignError(
            "Run count cannot exceed the candidate count under distinct_only"
        )

    low = bisect_right(temperatures_c, fitted_minimum_temperature_c)
    high = m - bisect_left(temperatures_c, fitted_maximum_temperature_c)
    if not low or not high:
        missing = " and ".join(
            side for side, count in (("low", low), ("high", high)) if not count
        )
        raise RTDExperimentDesignError(
            f"Candidate span lacks {missing} coverage of the complete fitted range"
        )

    def missing_endpoint_count(size: int, k: int) -> int:
        # Inclusion-exclusion counts designs missing either endpoint group.
        return comb(size - low, k) + comb(size - high, k) - comb(size - low - high, k)

    # Stars and bars gives C(M+N-1,N) multisets. Removing a temperature
    # reduces the upper argument by one under either repeat policy.
    size = m + run_count - 1 if repeats_allowed else m
    raw = comb(size, run_count)
    eligible = raw - missing_endpoint_count(size, run_count)
    if repeats_allowed:
        # Subtract unidentifiable spanning supports with C(N-1,k-1) positive
        # allocations each. This evaluates the DESIGN sum by complement in
        # at most p-2 terms, since a spanning support has at least two members.
        for k in range(2, p):
            spanning_supports = comb(m, k) - missing_endpoint_count(m, k)
            eligible -= spanning_supports * comb(run_count - 1, k - 1)

    return CompleteDesignSpace(
        candidate_count=m,
        run_count=run_count,
        minimum_distinct=p if repeats_allowed else run_count,
        low_count=low,
        high_count=high,
        raw_count=raw,
        eligible_count=eligible,
    )
