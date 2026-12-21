# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Public planning contracts, using only installed-package imports."""

from __future__ import annotations

import inspect
import math
from dataclasses import FrozenInstanceError, fields, is_dataclass, replace
from decimal import localcontext
from typing import get_args, get_type_hints

import pytest

import rtd_sensor
from rtd_sensor import catalog, exceptions, fitting, models, pt100
from rtd_sensor import experiment_design as ed
from rtd_sensor.uncertainty import RTDUncertaintyModel


def _plan(
    model: RTDUncertaintyModel, candidates: tuple[ed.CalibrationRun, ...], n: int
) -> ed.CompleteDesignPlan:
    return ed.plan_complete_design(
        model,
        ed.PolynomialDesignRequest(
            candidates=candidates,
            degree=2,
            repeat_policy="repeats_allowed",
            fitted_minimum_temperature_c=0,
            fitted_maximum_temperature_c=100,
            nominal_minimum_temperature_c=0,
            nominal_maximum_temperature_c=100,
            priority_intervals=[ed.OperatingPriorityInterval(0, 100, 1)],
        ),
        run_count=n,
    )


def test_public_annotations_resolve_and_require_explicit_assumptions() -> None:
    assert get_args(ed.RepeatPolicy) == ("distinct_only", "repeats_allowed")
    for operation, result in (
        (ed.plan_complete_design, ed.CompleteDesignPlan),
        (ed.plan_next_observation, ed.NextObservationPlan),
        (ed.plan_run_budget_profile, ed.RunBudgetProfile),
    ):
        assert get_type_hints(operation)["return"] is result
        assert get_type_hints(operation)["request"] is ed.PolynomialDesignRequest
        parameters = inspect.signature(operation).parameters
        assert list(parameters)[:2] == ["model", "request"]
        for extra in list(parameters.values())[2:]:
            assert extra.kind == inspect.Parameter.KEYWORD_ONLY
            assert extra.default is inspect.Parameter.empty
    parameters = inspect.signature(ed.PolynomialDesignRequest).parameters
    for name, parameter in parameters.items():
        assert parameter.kind == inspect.Parameter.KEYWORD_ONLY
        if name != "sensitivity_breakpoints_c":
            assert parameter.default is inspect.Parameter.empty
    for name in ed.__all__:
        value = getattr(ed, name)
        if is_dataclass(value):
            # The type of each nested evidence field must be accessible without
            # importing an internal module, including unions and tuples.
            hints = get_type_hints(value)
            for field in fields(value):
                stack = [hints[field.name]]
                while stack:
                    annotation = stack.pop()
                    if isinstance(annotation, type) and is_dataclass(annotation):
                        assert getattr(ed, annotation.__name__) is annotation
                    stack.extend(get_args(annotation))


@pytest.mark.parametrize(
    "lower, upper, spacing, expected",
    [
        (0, 0.3, 0.1, (0, 0.1, 0.2, 0.3)),
        (-0.3, 0.3, 0.1, (-0.3, -0.2, -0.1, 0, 0.1, 0.2, 0.3)),
        (0.1, 0.4, 0.1, (0.1, 0.2, 0.3, 0.4)),
        (-5, 6, 4, (-5, -1, 3, 6)),
        (20, 21, 5, (20, 21)),
        (0, math.nextafter(1, 2), 1, (0, 1, math.nextafter(1, 2))),
    ],
)
def test_candidate_grid_materializes_precise_endpoints(
    lower: float, upper: float, spacing: float, expected: tuple[float, ...]
) -> None:
    with localcontext() as context:
        context.prec = 2
        grid = ed.candidate_grid(
            lower, upper, spacing_c=spacing, standard_uncertainty_ohms=0.01
        )
    assert grid == tuple(ed.CalibrationRun(t, 0.01) for t in expected)
    assert all(isinstance(r.temperature_c, float) for r in grid)
    with pytest.raises(FrozenInstanceError):
        grid[0].temperature_c = 42  # type: ignore[misc]


@pytest.mark.parametrize(
    "lower, upper, step, uncertainty, error",
    [
        (True, 1, 1, 1, TypeError),
        (0, False, 1, 1, TypeError),
        (0, 1, True, 1, TypeError),
        (0, 1, 1, True, TypeError),
        (1, 1, 1, 1, ValueError),
        (2, 1, 1, 1, ValueError),
        (0, 1, 0, 1, ValueError),
        (0, 1, -1, 1, ValueError),
        (0, 1, 1, 0, ValueError),
        (0, math.inf, 1, 1, ValueError),
        (0, 1, math.nan, 1, ValueError),
        (0, 1, 1, math.inf, ValueError),
        (0, 1, math.ulp(0.0), 1, exceptions.RTDExperimentDesignError),
        (1e16, 1e16 + 4, 1, 1, exceptions.RTDExperimentDesignError),
    ],
)
def test_grid_rejects_invalid_or_unrepresentable_inputs(
    lower: float, upper: float, step: float, uncertainty: float, error: type[Exception]
) -> None:
    with pytest.raises(error):
        ed.candidate_grid(
            lower, upper, spacing_c=step, standard_uncertainty_ohms=uncertainty
        )


@pytest.mark.parametrize(
    "lower, upper, density, error",
    [
        (0, 0, 1, ValueError),
        (1, 0, 1, ValueError),
        (0, 1, -1, ValueError),
        (math.nan, 1, 1, ValueError),
        (0, math.inf, 1, ValueError),
        (0, 1, math.nan, ValueError),
        (True, 2, 1, TypeError),
        (0, True, 1, TypeError),
        (0, 1, False, TypeError),
    ],
)
def test_priority_interval_validates_at_construction(
    lower: float, upper: float, density: float, error: type[Exception]
) -> None:
    with pytest.raises(error):
        ed.OperatingPriorityInterval(lower, upper, density)


@pytest.mark.parametrize("key", catalog.supported_models())
def test_catalog_and_module_have_identical_frozen_diagnostics(key: str) -> None:
    model = getattr(rtd_sensor, key)
    candidates = ed.candidate_grid(0, 100, spacing_c=25, standard_uncertainty_ohms=0.01)
    plan = _plan(catalog.get_model(key), candidates, 6)
    assert plan == _plan(model, candidates, 6)
    assert plan.full_range_maximum.status == "established"
    assert plan.evidence.run_count == 6
    assert plan.evidence.request.candidates == candidates
    assert plan.evidence.selected.full_range_maximum is plan.full_range_maximum
    assert plan.weighted_rms_standard_uncertainty_c == math.sqrt(
        plan.objective_variance_c2
    )
    maximum = plan.full_range_maximum.maximum_standard_uncertainty_c
    assert maximum is not None and maximum >= plan.weighted_rms_standard_uncertainty_c


def _linear_request() -> ed.PolynomialDesignRequest:
    return ed.PolynomialDesignRequest(
        candidates=[ed.CalibrationRun(t, 0.01) for t in (0, 10)],
        degree=1,
        repeat_policy="repeats_allowed",
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=10,
        nominal_minimum_temperature_c=0,
        nominal_maximum_temperature_c=10,
        priority_intervals=[ed.OperatingPriorityInterval(0, 10, 1)],
    )


@pytest.mark.parametrize(
    "model",
    [
        models.IEC60751RTDModel(r0_ohms=100),
        models.CallendarVanDusenRTDModel(
            r0_ohms=100,
            a=0.0039,
            b=-5.8e-7,
            minimum_temperature_c=0,
            maximum_temperature_c=10,
        ),
        models.PolynomialRTDModel(
            reference_resistance_ohms=100,
            coefficients=(0.01,),
            minimum_temperature_c=0,
            maximum_temperature_c=10,
        ),
        models.PiecewisePolynomialRTDModel(
            reference_resistance_ohms=100,
            segments=(
                models.PiecewisePolynomialSegment(
                    minimum_temperature_c=0,
                    maximum_temperature_c=10,
                    coefficients=(1, 0.01),
                ),
            ),
        ),
        models.TabulatedRTDModel(
            points=(
                models.TabulatedRTDPoint(temperature_c=0, resistance_ohms=100),
                models.TabulatedRTDPoint(temperature_c=10, resistance_ohms=110),
            )
        ),
    ],
    ids=["iec", "cvd", "polynomial", "piecewise", "table"],
)
def test_analytical_recognition_is_not_inherited(model: RTDUncertaintyModel) -> None:
    # Even a subclass with identical inputs and no overrides is structural.
    assert is_dataclass(model)
    inherited = type("Inherited", (type(model),), {})
    inputs = {f.name: getattr(model, f.name) for f in fields(model) if f.init}
    request = _linear_request()
    original = ed.plan_complete_design(model, request, run_count=2)
    derived = ed.plan_complete_design(inherited(**inputs), request, run_count=2)
    assert original.full_range_maximum.status == "established"
    assert original.evidence.moment.analytical_pieces is not None
    assert derived.full_range_maximum.status == "not_established"
    assert derived.evidence.moment.analytical_pieces is None
    assert derived.objective_variance_c2 == original.objective_variance_c2


class _LinearIECSubclass(models.IEC60751RTDModel):
    """A third-party characteristic R(T) = 100 + 0.1 T in ohms."""

    def celsius_to_resistance(self, temperature_c: float) -> float:
        return 100 + 0.1 * temperature_c

    def resistance_to_celsius(self, resistance_ohms: float) -> float:
        return 10 * (resistance_ohms - 100)

    def resistance_sensitivity_ohms_per_celsius(self, temperature_c: float) -> float:
        return 0.1

    def temperature_sensitivity_celsius_per_ohm(self, temperature_c: float) -> float:
        return 10.0


def test_subclass_planning_never_combines_overrides_with_inherited_curve() -> None:
    model = _LinearIECSubclass(r0_ohms=100)
    request = _linear_request()
    complete = ed.plan_complete_design(model, request, run_count=2)
    next_run = ed.plan_next_observation(
        model, request, existing_runs=request.candidates[:1]
    )
    profile = ed.plan_run_budget_profile(
        model, request, minimum_run_count=2, maximum_run_count=3
    )
    # The line interpolates two independent 0.01 Ω readings. Its mean
    # variance is 2/3 of the endpoint variance (0.01 Ω * 10 °C/Ω)².
    assert complete.weighted_rms_standard_uncertainty_c == pytest.approx(
        0.1 * math.sqrt(2 / 3)
    )
    assert next_run.best_candidate == request.candidates[1]
    assert next_run.objective_variance_c2 == complete.objective_variance_c2
    assert profile.rows[0].plan == complete
    for plan in (complete, next_run, *(row.plan for row in profile.rows)):
        assert plan is not None
        assert plan.evidence.moment.analytical_pieces is None
        maximum = plan.full_range_maximum
        assert maximum.status == "not_established"
        assert maximum.reason
        assert maximum.maximum_standard_uncertainty_c is None
        assert maximum.maximum_variance_c2 is None
        assert maximum.locations == ()
        assert maximum.analytical_piece_count == maximum.stationary_root_count == 0


def test_subclass_uses_declared_domain_and_propagates_sensitivity_errors() -> None:
    # The inherited IEC range describes a different curve. The new linear
    # characteristic remains valid over the complete declared interval.
    model = _LinearIECSubclass(
        r0_ohms=100, minimum_temperature_c=0, maximum_temperature_c=5
    )
    plan = ed.plan_complete_design(model, _linear_request(), run_count=2)
    assert plan.full_range_maximum.status == "not_established"
    failure = ValueError("third-party calibration range")

    class Restricted(_LinearIECSubclass):
        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            if temperature_c > 5:
                raise failure
            return super().temperature_sensitivity_celsius_per_ohm(temperature_c)

    with pytest.raises(ValueError) as caught:
        ed.plan_complete_design(Restricted(r0_ohms=100), _linear_request(), run_count=2)
    assert caught.value is failure


def test_tabulated_subclass_uses_only_declared_breakpoints() -> None:
    class DifferentSensitivity(models.TabulatedRTDModel):
        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            return 1.0 if temperature_c < 6 else 2.0

    points = tuple(
        models.TabulatedRTDPoint(temperature_c=t, resistance_ohms=r)
        for t, r in ((0, 100), (3, 101), (10, 108))
    )
    request = replace(_linear_request(), sensitivity_breakpoints_c=(6,))
    plan = ed.plan_complete_design(
        DifferentSensitivity(points=points), request, run_count=2
    )
    assert plan.evidence.moment.structural_partition_c == (0, 6, 10)
    assert plan.evidence.moment.moment_matrix[0][0] == pytest.approx((6 + 4 * 4) / 10)
    assert plan.full_range_maximum.status == "not_established"
    original = ed.plan_complete_design(
        models.TabulatedRTDModel(points=points), request, run_count=2
    )
    assert original.evidence.moment.structural_partition_c == (0, 3, 6, 10)
    assert original.full_range_maximum.status == "established"


def test_public_plan_to_polynomial_fit_preserves_replicates_and_covariance() -> None:
    candidates = ed.candidate_grid(0, 100, spacing_c=25, standard_uncertainty_ohms=0.01)
    plan = _plan(pt100, candidates, 6)
    assert tuple(r.temperature_c for r in plan.runs) == (0, 50, 50, 50, 100, 100)
    assert plan.weighted_rms_standard_uncertainty_c == pytest.approx(0.01593277)
    fit = fitting.fit_polynomial(
        [
            fitting.CalibrationObservation(
                run.temperature_c,
                pt100.celsius_to_resistance(run.temperature_c),
                standard_uncertainty_ohms=run.standard_uncertainty_ohms,
            )
            for run in plan.runs
        ],
        degree=plan.evidence.request.degree,
    )
    covariance = fit.evidence.parameter_covariance
    assert covariance is not None
    score = plan.evidence.selected.score
    assert len(fit.evidence.observations) == len(plan.runs)
    assert covariance.parameter_names == score.covariance.parameter_names
    for actual, expected in zip(
        covariance.covariance_matrix, score.covariance.covariance_matrix, strict=True
    ):
        assert actual == pytest.approx(expected, rel=1e-12, abs=1e-24)


def test_public_next_observation_uses_separate_historical_uncertainties() -> None:
    candidates = list(
        ed.candidate_grid(0, 100, spacing_c=25, standard_uncertainty_ohms=0.01)
    )
    priorities = [ed.OperatingPriorityInterval(0, 100, 1)]
    existing = [ed.CalibrationRun(-5, 0.02), ed.CalibrationRun(100, 0.03)]
    plan = ed.plan_next_observation(
        pt100,
        ed.PolynomialDesignRequest(
            candidates=candidates,
            degree=2,
            repeat_policy="distinct_only",
            fitted_minimum_temperature_c=0,
            fitted_maximum_temperature_c=100,
            nominal_minimum_temperature_c=0,
            nominal_maximum_temperature_c=100,
            priority_intervals=priorities,
        ),
        existing_runs=existing,
    )
    assert plan.best_candidate == plan.best_candidates[0]
    assert plan.evidence.existing_runs_outside_nominal_domain == (existing[0],)
    assert plan.evidence.request.candidates == tuple(candidates)
    assert plan.evidence.existing_runs == tuple(existing)
    assert plan.evidence.comparisons[-1].is_repeat
    assert not plan.evidence.comparisons[-1].augmented.admissible
    assert plan.evidence.baseline.trace is None
    assert (
        plan.objective_variance_c2
        == plan.evidence.selected.score.trace.objective_variance_c2
    )
    candidates.clear()
    priorities.clear()
    existing.clear()
    assert len(plan.evidence.comparisons) == 5
    assert len(plan.evidence.moment.priority_intervals) == 1
    assert len(plan.evidence.existing_runs) == 2


def test_exhaustive_limit_and_no_admissible_design_are_distinguishable() -> None:
    candidates = ed.candidate_grid(0, 100, spacing_c=5, standard_uncertainty_ohms=0.01)
    with pytest.raises(exceptions.RTDExperimentDesignLimitError) as limited:
        _plan(pt100, candidates, 10)
    assert isinstance(limited.value, exceptions.RTDExperimentDesignError)
    assert limited.value.resource == "eligible_designs"
    assert (
        limited.value.space.eligible_count == limited.value.count > limited.value.limit
    )
    assert limited.value.space.raw_count == math.comb(30, 10)
    with pytest.raises(exceptions.RTDNoAdmissibleDesignError) as rejected:
        _plan(pt100, (candidates[0], ed.CalibrationRun(1e-12, 0.01), candidates[-1]), 3)
    assert isinstance(rejected.value, exceptions.RTDExperimentDesignError)
    assert rejected.value.space.eligible_count == 1
    assert rejected.value.ill_conditioned_count == 1
    assert rejected.value.rank_deficient_count == 0


def test_grid_guard_is_separate_from_complete_search_limit() -> None:
    grid = ed.candidate_grid(0, 1000, spacing_c=0.01, standard_uncertainty_ohms=0.1)
    assert len(grid) == 100_001
    assert grid[-1].temperature_c == 1000
    with pytest.raises(exceptions.RTDExperimentDesignError, match="100001"):
        ed.candidate_grid(0, 1000.01, spacing_c=0.01, standard_uncertainty_ohms=0.1)


def test_catalog_model_checks_declared_domain_beyond_the_fitted_interval() -> None:
    with pytest.raises(
        exceptions.RTDExperimentDesignError, match="nominal-model range"
    ):
        ed.plan_next_observation(
            catalog.get_model("pt100"),
            ed.PolynomialDesignRequest(
                candidates=[ed.CalibrationRun(100, 1)],
                degree=1,
                repeat_policy="distinct_only",
                fitted_minimum_temperature_c=0,
                fitted_maximum_temperature_c=100,
                nominal_minimum_temperature_c=-201,
                nominal_maximum_temperature_c=100,
                priority_intervals=[ed.OperatingPriorityInterval(0, 100, 1)],
            ),
            existing_runs=[ed.CalibrationRun(0, 1)],
        )


def test_public_budget_profile_handles_real_default_limit_gap() -> None:
    # With 20 equally spaced candidates and mandatory endpoints, the middle
    # budgets require more than 20,000 designs. At N=14 search resumes.
    candidates = tuple(ed.CalibrationRun(100 * i / 19, 0.01) for i in range(20))
    profile = ed.plan_run_budget_profile(
        pt100,
        ed.PolynomialDesignRequest(
            candidates=candidates,
            repeat_policy="distinct_only",
            degree=1,
            fitted_minimum_temperature_c=0,
            fitted_maximum_temperature_c=100,
            nominal_minimum_temperature_c=0,
            nominal_maximum_temperature_c=100,
            priority_intervals=[ed.OperatingPriorityInterval(0, 100, 1)],
        ),
        minimum_run_count=9,
        maximum_run_count=14,
    )
    assert profile.search_limit == 20_000
    assert profile.observation_row_limit == 400_000
    assert profile.profile_observation_row_limit == 1_000_000
    assert profile.searched_observation_rows == 14 * 18_564
    assert [row.run_count for row in profile.rows] == list(range(9, 15))
    for row in profile.rows[:-1]:
        assert row.status == "search_limit_exceeded"
        assert row.limit_reason == "eligible_designs"
        assert row.space.eligible_count == math.comb(18, row.run_count - 2)
        assert row.plan is None
    last = profile.rows[-1]
    assert last.plan is not None
    assert last.limit_reason is None
    assert last.plan.evidence.observation_row_limit == profile.observation_row_limit
    assert last.space.eligible_count == 18_564
    assert last.plan.evidence.moment is profile.moment
    assert last.objective_reduction_c2 is last.rms_reduction_c is None


def test_one_frozen_request_is_reusable_across_all_operations() -> None:
    candidates = list(
        reversed(
            ed.candidate_grid(0, 100, spacing_c=25, standard_uncertainty_ohms=0.01)
        )
    )
    priorities = [ed.OperatingPriorityInterval(0, 100, 1)]
    knots = [30.0, 70.0]
    request = ed.PolynomialDesignRequest(
        candidates=candidates,
        degree=2,
        repeat_policy="repeats_allowed",
        fitted_minimum_temperature_c=0,
        fitted_maximum_temperature_c=100,
        nominal_minimum_temperature_c=-10,
        nominal_maximum_temperature_c=120,
        priority_intervals=priorities,
        sensitivity_breakpoints_c=knots,
    )
    before = hash(request)
    candidates.clear()
    priorities.clear()
    knots.clear()
    assert hash(request) == before
    assert request.planning_reference_temperature_c == 50
    assert [x.temperature_c for x in request.candidates] == [0, 25, 50, 75, 100]
    assert request.sensitivity_breakpoints_c == (30, 70)
    assert request.priority_intervals == (ed.OperatingPriorityInterval(0, 100, 1),)
    with pytest.raises(FrozenInstanceError):
        request.degree = 1  # type: ignore[misc]
    complete = ed.plan_complete_design(pt100, request, run_count=6)
    next_run = ed.plan_next_observation(
        pt100, request, existing_runs=[request.candidates[0], request.candidates[-1]]
    )
    profile = ed.plan_run_budget_profile(
        pt100, request, minimum_run_count=3, maximum_run_count=6
    )
    assert (
        complete.evidence.request
        is next_run.evidence.request
        is profile.request
        is request
    )
    assert next_run.best_candidate.temperature_c == 50
    assert profile.rows[-1].plan == complete
    assert next_run.evidence.moment == profile.moment == complete.evidence.moment
    assert profile.moment is not None
    assert profile.moment.structural_partition_c == (0, 30, 70, 100)
    assert all(
        row.plan is not None and row.plan.evidence.request is request
        for row in profile.rows
    )


def test_reusing_request_samples_model_afresh_but_keeps_earlier_evidence() -> None:
    class Model:
        sensitivity = 1.0

        def temperature_sensitivity_celsius_per_ohm(
            self, temperature_c: float
        ) -> float:
            return self.sensitivity

        def resistance_to_celsius(self, resistance_ohms: float) -> float:
            raise AssertionError("planning needs only local sensitivity")

    request = ed.PolynomialDesignRequest(
        candidates=[ed.CalibrationRun(-1, 1), ed.CalibrationRun(1, 1)],
        degree=1,
        repeat_policy="distinct_only",
        fitted_minimum_temperature_c=-1,
        fitted_maximum_temperature_c=1,
        nominal_minimum_temperature_c=-1,
        nominal_maximum_temperature_c=1,
        priority_intervals=[ed.OperatingPriorityInterval(-1, 1, 1)],
    )
    model = Model()
    first = ed.plan_complete_design(model, request, run_count=2)
    model.sensitivity = 2.0
    second = ed.plan_complete_design(model, request, run_count=2)
    assert first.objective_variance_c2 == pytest.approx(2 / 3)
    assert second.objective_variance_c2 == pytest.approx(8 / 3)
    assert first.full_range_maximum.status == "not_established"
    assert first.full_range_maximum.maximum_standard_uncertainty_c is None
    assert first.evidence.request is second.evidence.request is request
    with pytest.raises(TypeError, match="PolynomialDesignRequest"):
        ed.plan_complete_design(model, None, run_count=2)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Nominal model"):
        ed.plan_complete_design(None, request, run_count=2)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "problem", ["candidate", "fitted", "duplicate", "overlap", "zero", "knots"]
)
def test_request_rejects_invalid_geometry_before_a_model_is_supplied(
    problem: str,
) -> None:
    lower = -2 if problem == "fitted" else -1
    candidates = [
        ed.CalibrationRun(-2 if problem == "candidate" else -1, 1),
        ed.CalibrationRun(1, 1),
    ]
    if problem == "duplicate":
        candidates.append(ed.CalibrationRun(1, 2))
    density = 0 if problem == "zero" else 1
    priorities = [
        ed.OperatingPriorityInterval(lower, 0, density),
        ed.OperatingPriorityInterval(-0.5 if problem == "overlap" else 0, 1, density),
    ]
    with pytest.raises(ValueError):
        ed.PolynomialDesignRequest(
            candidates=candidates,
            degree=1,
            repeat_policy="distinct_only",
            fitted_minimum_temperature_c=lower,
            fitted_maximum_temperature_c=1,
            nominal_minimum_temperature_c=-1,
            nominal_maximum_temperature_c=1,
            priority_intervals=priorities,
            sensitivity_breakpoints_c=(0.2, 0.1) if problem == "knots" else (),
        )
