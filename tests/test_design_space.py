# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Independent finite-space checks for complete calibration experiments."""

from __future__ import annotations

import math
from itertools import combinations, combinations_with_replacement

import pytest

from rtd_sensor._design_space import _complete_design_space


@pytest.mark.parametrize("repeats", [False, True])
@pytest.mark.parametrize("m", range(2, 9))
def test_enumeration_matches_independent_raw_search(m: int, repeats: bool) -> None:
    # Unlike production, materialize even the ineligible multisets. Exercise
    # every placement of the two disjoint endpoint groups for each small M.
    indices = range(m)
    temperatures = tuple(float(i) for i in indices)
    for n in range(2, 8):
        if n > m and not repeats:
            continue
        raw = list(
            combinations_with_replacement(indices, n)
            if repeats
            else combinations(indices, n)
        )
        for lower, upper in combinations(indices, 2):
            spanning = [
                (runs, len(set(runs)))
                for runs in raw
                if runs[0] <= lower and runs[-1] >= upper
            ]
            for degree in range(1, min(m, n)):
                expected = [row for row in spanning if row[1] > degree]
                space = _complete_design_space(
                    temperatures,
                    run_count=n,
                    degree=degree,
                    repeats_allowed=repeats,
                    fitted_minimum_temperature_c=lower,
                    fitted_maximum_temperature_c=upper,
                )
                assert space.low_count == lower + 1
                assert space.high_count == m - upper
                assert space.raw_count == len(raw)
                assert space.eligible_count == len(expected)
                assert space.observation_row_count == sum(
                    len(runs) for runs, _ in expected
                )
                assert list(space._designs()) == expected


def test_explicit_stack_handles_single_design_beyond_recursion_depth() -> None:
    temperatures = tuple(float(i) for i in range(1500))
    space = _complete_design_space(
        temperatures,
        run_count=1500,
        degree=1,
        repeats_allowed=False,
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=1499,
    )
    assert space.raw_count == space.eligible_count == 1
    assert list(space._designs()) == [(tuple(range(1500)), 1500)]


def test_repeat_preflight_matches_positive_composition_sum_for_large_counts() -> None:
    m, n = 70, 96
    # The first and last candidates are mandatory, so choose k-2 interiors
    # and place k-1 separators in the N-1 gaps between the ordered runs.
    space = _complete_design_space(
        tuple(float(i) for i in range(m)),
        run_count=n,
        degree=12,
        repeats_allowed=True,
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=m - 1,
    )
    assert space.raw_count == math.comb(m + n - 1, n)
    assert space.eligible_count == sum(
        math.comb(m - 2, k - 2) * math.comb(n - 1, k - 1) for k in range(13, m + 1)
    )
    assert space.eligible_count > 2**64
