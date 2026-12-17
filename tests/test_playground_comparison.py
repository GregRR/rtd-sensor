# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Validation corpus for the fixed-model Playground experiment."""

import math
import runpy
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from rtd_sensor import catalog
from rtd_sensor.exceptions import UnknownRTDModelError
from rtd_sensor.models import IEC60751RTDModel

if TYPE_CHECKING:
    from learn.experiments.compare_curves import compare, show
else:
    # Exercise the downloadable script without installing Learn as a package.
    _root = Path(__file__).resolve().parents[1]
    _script = _root / "learn/experiments/compare_curves.py"
    _experiment = runpy.run_path(str(_script))
    compare, show = _experiment["compare"], _experiment["show"]

_CANDIDATES = ("pt1000", "ni1000", "ni1000_tk5000")


@pytest.mark.parametrize(
    ("resistance", "expected"),
    [
        (1194.0, "pt1000"),  # Italcoppie Sensori, Pt1000 resistance chart
        (1291.1, "ni1000"),  # TE Connectivity, Ni1000SOT data sheet, p. 4
        (1234.98, "ni1000_tk5000"),  # E+E Elektronik, Ni1000 TK5000 table
    ],
)
def test_independent_published_rows_resolve_zero_degree_tie(
    resistance: float, expected: str
) -> None:
    # These are rounded independent table values, not simulated measurements.
    # See docs/REFERENCES.md for the source documents.
    zero = [(0.0, 1000.0)]
    initial = compare(zero, _CANDIDATES, limit_ohms=0.0)
    assert initial.outcome == "ambiguous"
    assert initial.within_limit == tuple(sorted(_CANDIDATES))
    result = compare([*zero, (50.0, resistance)], _CANDIDATES, limit_ohms=0.1)
    assert result.outcome == "one within limit"
    assert result.within_limit == (expected,)
    assert (
        result.comparisons[0].characteristic_id
        == catalog.model_info(expected).characteristic_id
    )


def test_unique_smallest_residual_still_ambiguous() -> None:
    pairs = [(0.1, 1000.44)]
    result = compare(pairs, _CANDIDATES, limit_ohms=0.10)
    assert result.outcome == "ambiguous"
    assert result.within_limit == ("ni1000_tk5000", "pt1000")
    assert [row.checks[0].residual_ohms for row in result.comparisons] == pytest.approx(
        [-0.002751725585, 0.049175775, -0.1085665], abs=1e-10
    )
    assert compare(pairs, _CANDIDATES[::-1], limit_ohms=0.10) == result
    assert compare(pairs, _CANDIDATES, limit_ohms=0.01).within_limit == (
        "ni1000_tk5000",
    )
    assert compare(
        pairs, _CANDIDATES, limit_ohms=0.11
    ).within_limit == result.within_limit + ("ni1000",)


def test_fixed_noise_and_single_perturbation_preserve_all_evidence() -> None:
    # Alternating deterministic offsets on the E+E table, including a repeat.
    pairs = [(0.0, 999.98), (20.0, 1090.69), (20.0, 1090.62), (50.0, 1235.01)]
    result = compare(pairs, _CANDIDATES, limit_ohms=0.1)
    assert result.within_limit == ("ni1000_tk5000",)
    best = result.comparisons[0]
    assert best.maximum_absolute_residual_ohms == pytest.approx(0.03652)
    assert [c.observed_ohms for c in best.checks] == [r for _, r in pairs]
    pairs[1] = (20.0, 1091.0)
    changed = compare(pairs, _CANDIDATES, limit_ohms=0.1)
    assert changed.outcome == "none within limit"
    assert changed.within_limit == ()
    assert changed.comparisons[0].maximum_absolute_residual_ohms == pytest.approx(
        0.34652
    )
    assert changed.comparisons[0].checks[1].predicted_ohms == pytest.approx(1090.65348)
    assert best.checks[1].observed_ohms == 1090.69


def test_asserted_nickel_curve_fails_even_when_alternative_is_missing() -> None:
    result = compare([(50, 1234.98)], ["pt1000", "ni1000"], limit_ohms=0.1)
    assert result.outcome == "none within limit"
    assert result.comparisons[1].model_id == "ni1000"
    assert result.comparisons[1].checks[0].residual_ohms == pytest.approx(-56.07)


def test_reference_resistance_shift_can_mimic_a_different_material() -> None:
    platinum = IEC60751RTDModel(r0_ohms=1000.05)
    warm = (0.1, platinum.celsius_to_resistance(0.1))
    assert warm[1] == pytest.approx(1000.4408437662112, abs=1e-10)
    assert compare([warm], _CANDIDATES, limit_ohms=0.01).within_limit == (
        "ni1000_tk5000",
    )
    both = [warm, (0.0, 1000.05)]
    assert compare(both, _CANDIDATES, limit_ohms=0.01).outcome == "none within limit"


def test_same_characteristic_different_scale() -> None:
    result = compare([(0, 500)], ["pt1000", "pt100", "pt500"], limit_ohms=0)
    assert result.within_limit == ("pt500",)
    assert {row.characteristic_id for row in result.comparisons} == {"iec60751_pt385"}


def test_mixed_ranges_never_rank_partial_data(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pairs = [(0.0, 1000.0), (300.0, 2120.5)]
    result = compare(pairs, _CANDIDATES, limit_ohms=0.1)
    assert result.outcome == "incomplete"
    assert result.within_limit == ("pt1000",)
    for row in result.comparisons[1:]:
        assert row.maximum_absolute_residual_ohms is None
        assert row.checks[0].residual_ohms == 0
        assert row.checks[1].predicted_ohms is None
        assert row.checks[1].residual_ohms is None
    show(result)
    output = capsys.readouterr().out
    assert "out of range" in output and "incomplete" in output
    outside = compare([(851.0, 4000.0)], _CANDIDATES, limit_ohms=10000)
    assert outside.outcome == "incomplete"
    assert outside.within_limit == ()


def test_inclusive_limit_is_applied_before_display_rounding() -> None:
    pairs = [(0, 1000.125)]
    assert compare(pairs, _CANDIDATES, limit_ohms=0.125).outcome == "ambiguous"
    below = math.nextafter(0.125, 0)
    assert compare(pairs, _CANDIDATES, limit_ohms=below).outcome == "none within limit"


@pytest.mark.parametrize("ids", [(), ("pt100",), ("pt100", "pt100")])
def test_requires_distinct_candidates(ids: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        compare([(0, 100)], ids, limit_ohms=0.1)


def test_unknown_id_never_silently_skipped() -> None:
    with pytest.raises(UnknownRTDModelError):
        compare([(0, 100)], ["pt100", "unknown"], limit_ohms=0.1)
    with pytest.raises(TypeError):
        compare([(0, 100)], "pt100", limit_ohms=0.1)


@pytest.mark.parametrize(
    "pairs",
    [[], [(0, 0)], [(1, -1)], [(math.nan, 100)], [(0, math.inf)], [(10**400, 100)]],
)
def test_rejects_invalid_pairs(pairs: list[tuple[float, float]]) -> None:
    with pytest.raises(ValueError):
        compare(pairs, _CANDIDATES, limit_ohms=1)


@pytest.mark.parametrize("limit", [-1, math.inf, math.nan])
def test_rejects_invalid_limit(limit: float) -> None:
    with pytest.raises(ValueError):
        compare([(0, 1000)], _CANDIDATES, limit_ohms=limit)


@pytest.mark.parametrize("t,r,limit", [(True, 1000, 1), (0, True, 1), (0, 1000, False)])
def test_rejects_booleans(t: float, r: float, limit: float) -> None:
    with pytest.raises(TypeError):
        compare([(t, r)], _CANDIDATES, limit_ohms=limit)


def test_unknown_scale_can_absorb_one_observation_for_every_shape() -> None:
    # Research counterexample, separate from the fixed-model experiment.
    t, r = 50.0, 1234.98
    for model_id in _CANDIDATES:
        model = catalog.get_model(model_id)
        ratio = model.celsius_to_resistance(t) / model.celsius_to_resistance(0.0)
        implied_r0 = r / ratio
        assert implied_r0 * ratio == pytest.approx(r, rel=1e-15)
        assert (abs(implied_r0 - 1000.0) <= 0.1) == (model_id == "ni1000_tk5000")


def test_temperature_uncertainty_changes_close_case_interpretation() -> None:
    # Research calculation only. Independent errors, fixed curves, first order.
    # NIST TN 1297 Appendix A. No acceptance rule follows from these ratios.
    u_r, u_t = 0.01, 0.02
    result = compare([(0.1, 1000.44)], _CANDIDATES, limit_ohms=0.1)
    expected = {
        "pt1000": (4.918, 0.624),
        "ni1000": (-10.857, -0.985),
        "ni1000_tk5000": (-0.275, -0.031),
    }
    for row in result.comparisons:
        model = catalog.get_model(row.model_id)
        check = row.checks[0]
        slope = model.resistance_sensitivity_ohms_per_celsius(check.temperature_c)
        residual = check.residual_ohms
        assert residual is not None
        ratios = residual / u_r, residual / math.hypot(u_r, slope * u_t)
        assert ratios == pytest.approx(expected[row.model_id], abs=0.0005)
