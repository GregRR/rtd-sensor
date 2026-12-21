# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Plan polynomial RTD calibrations using sensitivity-weighted I-optimality.

Use plan_complete_design for a fixed run count, plan_next_observation for an
experiment in progress, and plan_run_budget_profile to compare run counts.
All operations require a finite candidate set, absolute resistance standard
uncertainties, a nominal sensitivity model and domain, a fitted range, an
explicit operating-priority partition and an explicit repeat policy.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations, combinations_with_replacement
from math import ceil
from typing import Literal

from . import _experiment_design as _numerics
from ._design_space import CompleteDesignSpace, _complete_design_space
from ._experiment_design import (
    CalibrationRun,
    MaximumPredictedTemperatureUncertainty,
    MaximumUncertaintyLocation,
    OperatingPriorityInterval,
    PolynomialDesignScore,
    ProspectivePolynomialCovariance,
    ResistanceSensitivityPiece,
    SelectedPolynomialDesignDiagnostics,
    SensitivityWeightedMomentMatrix,
    SensitivityWeightedTraceObjective,
)
from ._protocols import RTDUncertaintyModel
from .exceptions import (
    RTDExperimentDesignError,
    RTDExperimentDesignLimitError,
    RTDNoAdmissibleDesignError,
)
from .fitting import _validate_degree

__all__ = [
    "CalibrationRun",
    "CandidateComparison",
    "CompleteDesignEvidence",
    "CompleteDesignPlan",
    "CompleteDesignSpace",
    "DesignAssessment",
    "MaximumPredictedTemperatureUncertainty",
    "MaximumUncertaintyLocation",
    "NextObservationEvidence",
    "NextObservationPlan",
    "OperatingPriorityInterval",
    "PolynomialDesignRequest",
    "PolynomialDesignScore",
    "ProspectivePolynomialCovariance",
    "RepeatPolicy",
    "ResistanceSensitivityPiece",
    "RunBudgetProfile",
    "RunBudgetRow",
    "SelectedPolynomialDesignDiagnostics",
    "SensitivityWeightedMomentMatrix",
    "SensitivityWeightedTraceObjective",
    "candidate_grid",
    "plan_complete_design",
    "plan_next_observation",
    "plan_run_budget_profile",
]


RepeatPolicy = Literal["distinct_only", "repeats_allowed"]


# Bound accidental grid allocations independently of exhaustive search.
# 100,001 runs cover 1,000 °C at 0.01 °C spacing (about 8 MB on CPython arm64).
_MAX_GRID_CANDIDATES = 100_001


def candidate_grid(
    minimum_temperature_c: float,
    maximum_temperature_c: float,
    *,
    spacing_c: float,
    standard_uncertainty_ohms: float,
) -> tuple[CalibrationRun, ...]:
    """Materialize ascending calibration candidates with a common absolute u(R).

    Both endpoints are included. The final interval can be shorter than
    spacing_c. Positions use the shortest decimal spellings of the validated
    floats, with one rounding per position. No repeated floating-point addition
    or approximate endpoint comparison is used. Requests above 100,001 points
    or with indistinguishable binary64 temperatures fail before planning.
    """
    first = CalibrationRun(minimum_temperature_c, standard_uncertainty_ohms)
    upper = _numerics._as_planning_float(
        maximum_temperature_c, name="Maximum candidate temperature"
    )
    spacing = _numerics._as_planning_float(spacing_c, name="Candidate spacing")
    if upper <= first.temperature_c:
        raise ValueError("Candidate range must have positive width")
    if spacing <= 0:
        raise ValueError("Candidate spacing must be positive")

    start = Fraction(str(first.temperature_c))
    step = Fraction(str(spacing))
    intervals = ceil((Fraction(str(upper)) - start) / step)
    if intervals + 1 > _MAX_GRID_CANDIDATES:
        raise RTDExperimentDesignError(
            f"Candidate grid exceeds the limit of {_MAX_GRID_CANDIDATES} points"
        )
    runs = [first]
    for i in range(1, intervals + 1):
        temperature = upper if i == intervals else float(start + i * step)
        if temperature <= runs[-1].temperature_c:
            raise RTDExperimentDesignError(
                "Grid spacing does not produce distinct binary64 temperatures"
            )
        runs.append(CalibrationRun(temperature, first.standard_uncertainty_ohms))
    return tuple(runs)


def _ordered_planning_runs(
    runs: Sequence[CalibrationRun],
) -> tuple[CalibrationRun, ...]:
    materialized = tuple(runs)
    if not all(isinstance(run, CalibrationRun) for run in materialized):
        raise TypeError("Existing runs and candidates must be CalibrationRun values")
    return tuple(sorted(materialized))


@dataclass(frozen=True, slots=True, init=False)
class PolynomialDesignRequest:
    """Reusable scientific inputs for a polynomial calibration experiment.

    Candidates and intervals are copied into immutable tuples. Each candidate
    supplies absolute resistance standard uncertainty for one independent run.
    The fitted range and candidates must lie in the declared nominal domain.
    Priorities partition the fitted range, with a nonnegative density per °C.
    A zero density excludes a region from the objective but preserves coverage
    and maximum checks. The nominal model is supplied separately at call time.
    For third-party models, including subclasses of package models, declare
    every sensitivity breakpoint. The full-range maximum is not established.
    """

    candidates: tuple[CalibrationRun, ...]
    degree: int
    repeat_policy: RepeatPolicy
    fitted_minimum_temperature_c: float
    fitted_maximum_temperature_c: float
    nominal_minimum_temperature_c: float
    nominal_maximum_temperature_c: float
    priority_intervals: tuple[OperatingPriorityInterval, ...]
    sensitivity_breakpoints_c: tuple[float, ...]
    planning_reference_temperature_c: float = field(init=False)

    def __init__(
        self,
        *,
        candidates: Sequence[CalibrationRun],
        degree: int,
        repeat_policy: RepeatPolicy,
        fitted_minimum_temperature_c: float,
        fitted_maximum_temperature_c: float,
        nominal_minimum_temperature_c: float,
        nominal_maximum_temperature_c: float,
        priority_intervals: Sequence[OperatingPriorityInterval],
        sensitivity_breakpoints_c: Sequence[float] = (),
    ) -> None:
        degree = _validate_degree(degree)
        if repeat_policy not in ("distinct_only", "repeats_allowed"):
            raise ValueError(
                "repeat_policy must be 'distinct_only' or 'repeats_allowed'"
            )
        choices = _ordered_planning_runs(candidates)
        if not choices:
            raise RTDExperimentDesignError("At least one candidate is required")
        if len({run.temperature_c for run in choices}) != len(choices):
            raise RTDExperimentDesignError("Candidate temperatures must be unique")
        lower, upper, midpoint = _numerics._fitted_range(
            fitted_minimum_temperature_c, fitted_maximum_temperature_c
        )
        nominal_minimum, nominal_maximum = _numerics._nominal_domain(
            nominal_minimum_temperature_c, nominal_maximum_temperature_c
        )
        if lower < nominal_minimum or upper > nominal_maximum:
            raise RTDExperimentDesignError(
                "The complete fitted range must lie inside the "
                "nominal-sensitivity domain"
            )
        if (
            choices[0].temperature_c < nominal_minimum
            or choices[-1].temperature_c > nominal_maximum
        ):
            raise RTDExperimentDesignError(
                "Every candidate must lie inside the nominal-sensitivity domain"
            )
        priorities = _numerics._validated_priority_partition(
            priority_intervals,
            fitted_minimum_temperature_c=lower,
            fitted_maximum_temperature_c=upper,
        )
        breakpoints = _numerics._validated_sensitivity_breakpoints(
            sensitivity_breakpoints_c,
            nominal_minimum_temperature_c=nominal_minimum,
            nominal_maximum_temperature_c=nominal_maximum,
        )
        object.__setattr__(self, "candidates", choices)
        object.__setattr__(self, "degree", degree)
        object.__setattr__(self, "repeat_policy", repeat_policy)
        object.__setattr__(self, "fitted_minimum_temperature_c", lower)
        object.__setattr__(self, "fitted_maximum_temperature_c", upper)
        object.__setattr__(self, "nominal_minimum_temperature_c", nominal_minimum)
        object.__setattr__(self, "nominal_maximum_temperature_c", nominal_maximum)
        object.__setattr__(self, "priority_intervals", priorities)
        object.__setattr__(self, "sensitivity_breakpoints_c", breakpoints)
        object.__setattr__(self, "planning_reference_temperature_c", midpoint)

    def _moment(self, model: RTDUncertaintyModel) -> SensitivityWeightedMomentMatrix:
        return _numerics._integrate_moment(
            model,
            degree=self.degree,
            reference=self.planning_reference_temperature_c,
            fitted_minimum=self.fitted_minimum_temperature_c,
            fitted_maximum=self.fitted_maximum_temperature_c,
            priorities=self.priority_intervals,
            breakpoints=self.sensitivity_breakpoints_c,
        )


def _check_model(model: RTDUncertaintyModel, request: PolynomialDesignRequest) -> None:
    if not isinstance(request, PolynomialDesignRequest):
        raise TypeError("request must be a PolynomialDesignRequest")
    if not callable(getattr(model, "temperature_sensitivity_celsius_per_ohm", None)):
        raise TypeError(
            "Nominal model must provide temperature_sensitivity_celsius_per_ohm"
        )
    _numerics._resolve_package_model(
        model,
        request.nominal_minimum_temperature_c,
        request.nominal_maximum_temperature_c,
    )


@dataclass(frozen=True, slots=True)
class DesignAssessment:
    """Compact feasibility and criterion evidence for one run multiset."""

    distinct_temperature_count: int
    covers_complete_fitted_range: bool
    scaled_system_condition_number: float | None
    rejection_reason: str | None
    trace: SensitivityWeightedTraceObjective | None

    @property
    def admissible(self) -> bool:
        return self.trace is not None


@dataclass(frozen=True, slots=True)
class CandidateComparison:
    """Feasibility and marginal change for one possible next observation."""

    candidate: CalibrationRun
    is_repeat: bool
    augmented: DesignAssessment
    objective_reduction_c2: float | None
    rms_reduction_c: float | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _PlanningAssumptions:
    """Retain the scientific assumptions even if no budget can be solved."""

    request: PolynomialDesignRequest
    fitted_model_family: Literal["polynomial"] = "polynomial"
    criterion: str = _numerics._I_OPTIMAL_CRITERION
    assumptions: tuple[str, ...] = (
        "The objective is first-order mean fitted-curve temperature variance "
        "weighted by operating priority. Zero-weight regions are not optimized.",
        "Resistance observations are conditionally independent given absolute "
        "standard uncertainties. Shared systematic effects can reduce repeat gains.",
        "Reference-temperature uncertainty and model inadequacy are excluded. "
        "One polynomial must be appropriate across all included runs.",
        "For third-party models the caller asserts positive finite sensitivity "
        "and continuity between declared breakpoints. Only evaluated values "
        "are checked.",
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _PlanningEvidence(_PlanningAssumptions):
    """Frozen moments and diagnostics for the selected design."""

    moment: SensitivityWeightedMomentMatrix
    selected: SelectedPolynomialDesignDiagnostics


@dataclass(frozen=True, slots=True)
class NextObservationEvidence(_PlanningEvidence):
    """Frozen request and exhaustive comparison, including inadmissible choices."""

    existing_runs: tuple[CalibrationRun, ...]
    existing_runs_outside_nominal_domain: tuple[CalibrationRun, ...]
    baseline: DesignAssessment
    comparisons: tuple[CandidateComparison, ...]


class _SelectedPlan:
    """Read scalar results directly from the authoritative frozen evidence."""

    __slots__ = ()
    evidence: _PlanningEvidence

    @property
    def objective_variance_c2(self) -> float:
        """Priority-weighted mean fitted-curve temperature variance in °C²."""
        return self.evidence.selected.score.trace.objective_variance_c2

    @property
    def weighted_rms_standard_uncertainty_c(self) -> float:
        """Square root of the objective, in °C."""
        return self.evidence.selected.score.trace.weighted_rms_standard_uncertainty_c

    @property
    def full_range_maximum(self) -> MaximumPredictedTemperatureUncertainty:
        """Full fitted-range uncertainty diagnostic, including zero-weight regions."""
        return self.evidence.selected.full_range_maximum


@dataclass(frozen=True, slots=True)
class NextObservationPlan(_SelectedPlan):
    """All exact minimizers, with diagnostics for the lowest-temperature one."""

    best_candidates: tuple[CalibrationRun, ...]
    evidence: NextObservationEvidence

    @property
    def best_candidate(self) -> CalibrationRun:
        """Canonical representative of the exact minimizers, for display."""
        return self.best_candidates[0]


def _assess_design(
    moment: SensitivityWeightedMomentMatrix,
    runs: tuple[CalibrationRun, ...],
    distinct: int,
    *,
    forbidden_repeat: bool = False,
) -> tuple[DesignAssessment, PolynomialDesignScore | None]:
    reason = None
    condition = None
    score = None
    if distinct < len(moment.parameter_names):
        reason = "insufficient_distinct_temperatures"
    elif forbidden_repeat:
        reason = "repeat_disallowed"
    else:
        try:
            score = _numerics._score_canonical_runs(runs, distinct, moment)
            condition = score.covariance.scaled_system_condition_number
        except _numerics._InadmissibleDesign as error:
            # Only rank/conditioning failures disqualify an otherwise eligible
            # design. A failed trace or covariance computation must stop the
            # search rather than silently discard a potential winner.
            condition = error.condition_number
            reason = "rank_deficient" if condition is None else "ill_conditioned"
    return DesignAssessment(
        distinct_temperature_count=distinct,
        covers_complete_fitted_range=(
            runs[0].temperature_c <= moment.structural_partition_c[0]
            and runs[-1].temperature_c >= moment.structural_partition_c[-1]
        ),
        scaled_system_condition_number=condition,
        rejection_reason=reason,
        trace=score.trace if score is not None else None,
    ), score


def plan_next_observation(
    model: RTDUncertaintyModel,
    request: PolynomialDesignRequest,
    *,
    existing_runs: Sequence[CalibrationRun],
) -> NextObservationPlan:
    """Minimize computed J_T over exactly one additional independent run.

    Candidates use their prospective uncertainty, even at previously visited
    temperatures. The repeat policy applies only to the added run. The result
    retains every exact minimizer and all individual candidate assessments.

    See docs/DESIGN.md (next-observation planning) and docs/REFERENCES.md
    (Atkinson 2015 and NIST 5.1.4, 5.5.2). The exhaustive comparison and
    exact binary64 tie rule are project choices. Repeating this operation
    greedily does not solve the joint multi-run design problem.

    Completed runs contribute only to polynomial information. Retain and flag
    any outside the nominal domain, where dT/dR is never evaluated. The caller
    must justify a common polynomial across the full observation span.
    """

    _check_model(model, request)
    choices = request.candidates
    degree = request.degree
    repeat_policy = request.repeat_policy
    existing = _ordered_planning_runs(existing_runs)
    temperatures = {run.temperature_c for run in existing}
    count = len(temperatures)
    if count < degree:
        raise RTDExperimentDesignError(
            f"Polynomial degree {degree} requires {degree + 1} distinct temperatures. "
            f"With {count} existing, one run leaves a shortfall of {degree - count}"
        )
    if (count == degree or repeat_policy == "distinct_only") and all(
        run.temperature_c in temperatures for run in choices
    ):
        raise RTDExperimentDesignError(
            "A new distinct temperature is required but every candidate is a repeat"
        )

    moment = request._moment(model)
    baseline, _ = _assess_design(moment, existing, count)
    comparisons: list[CandidateComparison] = []
    best: PolynomialDesignScore | None = None
    winners: list[CalibrationRun] = []
    for candidate in choices:
        repeat = candidate.temperature_c in temperatures
        index = bisect_left(existing, candidate)
        augmented, score = _assess_design(
            moment,
            existing[:index] + (candidate,) + existing[index:],
            count if repeat else count + 1,
            forbidden_repeat=repeat and repeat_policy == "distinct_only",
        )
        delta_j = delta_rms = None
        if score is not None:
            trace = score.trace
            if baseline.trace is not None:
                # DESIGN.md, Diminishing returns (see docs/REFERENCES.md).
                # An independent row adds positive semidefinite information.
                # Retain the computed changes in J_T and sqrt(J_T) separately,
                # without rounding, clamping, or using either to break ties.
                delta_j, delta_rms = baseline.trace.reductions_to(trace)
            if (
                best is None
                or trace.objective_variance_c2 < best.trace.objective_variance_c2
            ):
                best = score
                winners = [candidate]
            elif trace.objective_variance_c2 == best.trace.objective_variance_c2:
                winners.append(candidate)
        comparisons.append(
            CandidateComparison(candidate, repeat, augmented, delta_j, delta_rms)
        )

    if best is None:
        raise RTDExperimentDesignError(
            "No candidate yields an identifiable, numerically admissible augmentation"
        )
    return NextObservationPlan(
        best_candidates=tuple(winners),
        evidence=NextObservationEvidence(
            request=request,
            existing_runs=existing,
            existing_runs_outside_nominal_domain=tuple(
                run
                for run in existing
                if not request.nominal_minimum_temperature_c
                <= run.temperature_c
                <= request.nominal_maximum_temperature_c
            ),
            moment=moment,
            baseline=baseline,
            comparisons=tuple(comparisons),
            selected=_numerics._selected_polynomial_design_diagnostics(best, moment),
        ),
    )


# Resource policy for the exhaustive search. See the benchmarks in DESIGN.md.
_MAX_COMPLETE_DESIGNS = 20_000
_MAX_OBSERVATION_ROWS = 400_000
_MAX_PROFILE_OBSERVATION_ROWS = 1_000_000


@dataclass(frozen=True, slots=True)
class CompleteDesignEvidence(_PlanningEvidence):
    """Complete request and bounded evidence of a globally solved search."""

    space: CompleteDesignSpace
    search_limit: int
    observation_row_limit: int = field(kw_only=True, default=_MAX_OBSERVATION_ROWS)
    admissible_count: int
    rank_deficient_count: int
    ill_conditioned_count: int
    exact_tie_count: int
    next_distinct_objective_variance_c2: float | None
    search_method: Literal["exhaustive"] = "exhaustive"
    status: Literal["globally_solved"] = "globally_solved"

    @property
    def run_count(self) -> int:
        """Number of requested observations, including replicates."""
        return self.space.run_count


@dataclass(frozen=True, slots=True)
class CompleteDesignPlan(_SelectedPlan):
    """The lexicographically first minimizer, in display order only."""

    runs: tuple[CalibrationRun, ...]
    evidence: CompleteDesignEvidence


def plan_complete_design(
    model: RTDUncertaintyModel,
    request: PolynomialDesignRequest,
    *,
    run_count: int,
) -> CompleteDesignPlan:
    """Jointly minimize the computed J_T over the finite admissible run multisets.

    The design must span the entire fitted range. Distinct candidates must
    identify the requested polynomial degree (1 through 12). Each occurrence
    of a repeated candidate contributes an independent observation. A search
    above the eligible-design or observation-row limit raises
    RTDExperimentDesignLimitError.
    Exhausted searches with no valid design raise RTDNoAdmissibleDesignError.

    See docs/DESIGN.md (Exhaustive complete-design search) and docs/REFERENCES.md
    (Atkinson 2015 and NIST 5.5.2.1). Exhaustive search, strict binary64 ordering
    and the resource ceiling are project policies. No intermediate design is
    fixed by a greedy decision, and the returned tuple implies no run order.
    """
    profile = plan_run_budget_profile(
        model, request, minimum_run_count=run_count, maximum_run_count=run_count
    )
    row = profile.rows[0]
    if row.limit_reason is not None:
        limit = (
            profile.search_limit
            if row.limit_reason == "eligible_designs"
            else profile.observation_row_limit
        )
        raise RTDExperimentDesignLimitError(row.space, limit, row.limit_reason)
    if row.plan is None:
        raise RTDNoAdmissibleDesignError(
            row.space, row.rank_deficient_count, row.ill_conditioned_count
        )
    return row.plan


# Two independently computed objectives, each with a 5e-7 relative regression
# envelope. See DESIGN.md (Deterministic floating-point ordering and ties).
_BUDGET_RELATIVE_ALLOWANCE = 1.0e-6


@dataclass(frozen=True, slots=True)
class RunBudgetRow:
    """One budget, or the first over-limit budget of a proven over-limit tail."""

    space: CompleteDesignSpace
    status: Literal["globally_solved", "search_limit_exceeded", "no_admissible_design"]
    plan: CompleteDesignPlan | None = None
    rank_deficient_count: int = 0
    ill_conditioned_count: int = 0
    objective_reduction_c2: float | None = None
    rms_reduction_c: float | None = None
    blocked_extension_run_counts: tuple[int, ...] = ()
    search_limit_through_run_count: int | None = None
    limit_reason: Literal["eligible_designs", "observation_rows"] | None = None

    @property
    def run_count(self) -> int:
        return self.space.run_count


@dataclass(frozen=True, slots=True)
class RunBudgetProfile(_PlanningAssumptions):
    """Independent exact-budget searches with a single frozen planning criterion."""

    rows: tuple[RunBudgetRow, ...]
    minimum_run_count: int
    maximum_run_count: int
    moment: SensitivityWeightedMomentMatrix | None
    search_limit: int
    relative_monotonicity_allowance: float = _BUDGET_RELATIVE_ALLOWANCE
    observation_row_limit: int = _MAX_OBSERVATION_ROWS
    profile_observation_row_limit: int = _MAX_PROFILE_OBSERVATION_ROWS

    @property
    def searched_observation_rows(self) -> int:
        """Rows submitted to QR, including those in rejected designs."""
        return sum(
            row.space.observation_row_count
            for row in self.rows
            if row.status != "search_limit_exceeded"
        )


@dataclass(slots=True)
class _BudgetOptimum:
    """Temporary audit state. The result retains only the canonical winner."""

    run_count: int
    trace: SensitivityWeightedTraceObjective
    winners: list[tuple[int, ...]]


def _check_budget_increases(
    previous: list[_BudgetOptimum],
    space: CompleteDesignSpace,
    repeat_policy: RepeatPolicy,
    objective: float,
    rejected: set[tuple[int, ...]],
) -> tuple[int, ...]:
    """Check even nonadjacent budgets against the same frozen criterion.

    DESIGN.md, Diminishing returns, and REFERENCES.md (Higham). An independent
    row adds positive semidefinite information, so any admissible extension of
    any earlier optimum suffices to bound the new minimum. The fitter's QR
    guard can exclude every such extension. Verify that exception using the
    actual rejected tuples, without a second QR solve or a greedy search.
    """
    blocked: list[int] = []
    for earlier in previous:
        increase = objective - earlier.trace.objective_variance_c2
        if increase <= _BUDGET_RELATIVE_ALLOWANCE * objective:
            continue
        extra = space.run_count - earlier.run_count
        candidates = range(space.candidate_count)
        for winner in earlier.winners:
            additions: Iterator[tuple[int, ...]]
            if repeat_policy == "repeats_allowed":
                additions = combinations_with_replacement(candidates, extra)
            else:
                used = set(winner)
                additions = combinations(
                    (i for i in candidates if i not in used), extra
                )
            for addition in additions:
                if tuple(sorted(winner + addition)) not in rejected:
                    raise RTDExperimentDesignError(
                        "Budget monotonicity invariant failed between "
                        f"{earlier.run_count} and {space.run_count} runs despite "
                        "an admissible extension"
                    )
        blocked.append(earlier.run_count)
    return tuple(blocked)


def _search_complete_design(
    space: CompleteDesignSpace,
    request: PolynomialDesignRequest,
    moment: SensitivityWeightedMomentMatrix,
    previous: list[_BudgetOptimum] | None,
) -> RunBudgetRow:
    """Solve one budget independently. Earlier optima only audit the result."""
    choices = request.candidates
    best: PolynomialDesignScore | None = None
    winners: list[tuple[int, ...]] = []
    rejected: set[tuple[int, ...]] = set()
    runner_up: float | None = None
    admissible = rank_deficient = ill_conditioned = ties = 0
    for indices, distinct in space._designs():
        runs = tuple(choices[i] for i in indices)
        try:
            score = _numerics._score_canonical_runs(runs, distinct, moment)
        except _numerics._InadmissibleDesign as error:
            # Only QR rejections exclude a design. Arithmetic or audit errors
            # must abort the search because they could hide a better score.
            if previous:
                rejected.add(indices)
            if error.condition_number is None:
                rank_deficient += 1
            else:
                ill_conditioned += 1
            continue
        admissible += 1
        objective = score.trace.objective_variance_c2
        if best is None or objective < best.trace.objective_variance_c2:
            if best is not None:
                runner_up = best.trace.objective_variance_c2
            best, winners, ties = score, [indices], 1
        elif objective == best.trace.objective_variance_c2:
            # Enumeration is lexicographic, so the first minimizer remains canonical.
            ties += 1
            if previous is not None:
                winners.append(indices)
        elif runner_up is None or objective < runner_up:
            runner_up = objective

    if admissible + rank_deficient + ill_conditioned != space.eligible_count:
        raise RTDExperimentDesignError(
            "Enumeration disagrees with structural preflight"
        )
    if best is None:
        return RunBudgetRow(
            space=space,
            status="no_admissible_design",
            rank_deficient_count=rank_deficient,
            ill_conditioned_count=ill_conditioned,
        )

    plan = CompleteDesignPlan(
        runs=tuple(choices[i] for i in winners[0]),
        evidence=CompleteDesignEvidence(
            request=request,
            moment=moment,
            selected=_numerics._selected_polynomial_design_diagnostics(best, moment),
            space=space,
            search_limit=_MAX_COMPLETE_DESIGNS,
            observation_row_limit=_MAX_OBSERVATION_ROWS,
            admissible_count=admissible,
            rank_deficient_count=rank_deficient,
            ill_conditioned_count=ill_conditioned,
            exact_tie_count=ties,
            next_distinct_objective_variance_c2=runner_up,
        ),
    )
    delta_j = delta_rms = None
    blocked: tuple[int, ...] = ()
    if previous is not None:
        trace = best.trace
        blocked = _check_budget_increases(
            previous,
            space,
            request.repeat_policy,
            trace.objective_variance_c2,
            rejected,
        )
        # DESIGN.md, Diminishing returns. Only consecutive solved budgets
        # define a one-run reduction. Preserve plateaus and signed differences.
        if previous and previous[-1].run_count == space.run_count - 1:
            delta_j, delta_rms = previous[-1].trace.reductions_to(trace)
        previous.append(_BudgetOptimum(space.run_count, trace, winners))

    return RunBudgetRow(
        space=space,
        status="globally_solved",
        plan=plan,
        rank_deficient_count=rank_deficient,
        ill_conditioned_count=ill_conditioned,
        objective_reduction_c2=delta_j,
        rms_reduction_c=delta_rms,
        blocked_extension_run_counts=blocked,
    )


def _preflight_budgets(
    request: PolynomialDesignRequest, minimum_run_count: int, maximum_run_count: int
) -> list[CompleteDesignSpace | RunBudgetRow]:
    """Retain exact spaces or definitive gaps before doing any numerical work."""
    choices = request.candidates
    repeat_policy = request.repeat_policy
    for count in (minimum_run_count, maximum_run_count):
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("Run count must be an integer")
    if minimum_run_count > maximum_run_count:
        raise ValueError("Minimum run count cannot exceed maximum run count")
    if repeat_policy == "distinct_only" and maximum_run_count > len(choices):
        raise RTDExperimentDesignError(
            "Run count cannot exceed the candidate count under distinct_only"
        )

    temperatures = tuple(run.temperature_c for run in choices)
    budgets: list[CompleteDesignSpace | RunBudgetRow] = []
    total_rows = 0
    for count in range(minimum_run_count, maximum_run_count + 1):
        space = _complete_design_space(
            temperatures,
            run_count=count,
            degree=request.degree,
            repeats_allowed=repeat_policy == "repeats_allowed",
            fitted_minimum_temperature_c=request.fitted_minimum_temperature_c,
            fitted_maximum_temperature_c=request.fitted_maximum_temperature_c,
        )
        reason: Literal["eligible_designs", "observation_rows"]
        if space.eligible_count > _MAX_COMPLETE_DESIGNS:
            reason = "eligible_designs"
        elif space.observation_row_count > _MAX_OBSERVATION_ROWS:
            reason = "observation_rows"
        else:
            # Count every QR input, including eventual numerical rejections.
            total_rows += space.observation_row_count
            if total_rows > _MAX_PROFILE_OBSERVATION_ROWS:
                raise RTDExperimentDesignLimitError(
                    space,
                    _MAX_PROFILE_OBSERVATION_ROWS,
                    "profile_observation_rows",
                    total_rows,
                )
            budgets.append(space)
            continue

        # With repeats both E(N) and N*E(N) increase. A distinct-only
        # search can become affordable again after either limit is crossed.
        tail = repeat_policy == "repeats_allowed"
        budgets.append(
            RunBudgetRow(
                space=space,
                status="search_limit_exceeded",
                limit_reason=reason,
                search_limit_through_run_count=maximum_run_count if tail else count,
            )
        )
        if tail:
            break
    return budgets


def plan_run_budget_profile(
    model: RTDUncertaintyModel,
    request: PolynomialDesignRequest,
    *,
    minimum_run_count: int,
    maximum_run_count: int,
) -> RunBudgetProfile:
    """Optimize each exact run count in the inclusive, structurally feasible range.

    Each solved row contains a complete plan. Signed reductions compare only
    adjacent solved budgets. Unavailable rows record the reason and counts.
    A terminal search_limit_through_run_count covers the indicated interval.

    See DESIGN.md (Diminishing returns and Exhaustive complete-design search).
    Apply both limits separately to each budget. Never skip later distinct
    designs after a gap. With repeats, a single over-limit row certifies the
    remaining interval by monotonicity of the positive allocation counts.
    If searchable budgets together exceed the profile observation-row limit,
    raise RTDExperimentDesignLimitError before attempting any search.
    """
    _check_model(model, request)
    budgets = _preflight_budgets(request, minimum_run_count, maximum_run_count)
    rows: list[RunBudgetRow] = []
    previous: list[_BudgetOptimum] | None = (
        [] if minimum_run_count < maximum_run_count else None
    )
    moment = None
    for budget in budgets:
        if isinstance(budget, RunBudgetRow):
            rows.append(budget)
            continue
        if moment is None:
            moment = request._moment(model)
        rows.append(_search_complete_design(budget, request, moment, previous))

    return RunBudgetProfile(
        request=request,
        rows=tuple(rows),
        minimum_run_count=minimum_run_count,
        maximum_run_count=maximum_run_count,
        moment=moment,
        search_limit=_MAX_COMPLETE_DESIGNS,
        observation_row_limit=_MAX_OBSERVATION_ROWS,
        profile_observation_row_limit=_MAX_PROFILE_OBSERVATION_ROWS,
    )
