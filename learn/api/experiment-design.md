---
title: experiment_design API
description: Choose a complete polynomial RTD calibration, plan one additional observation, or compare exact run budgets using a frozen design request.
---

# `rtd_sensor.experiment_design`

**Target release 0.9.0 · Unreleased**

The [calibration planning guide](../documentation/custom-models/calibration-fitting.md#plan-a-calibration)
walks through a Pt100 example. Start by importing the module and a nominal model.

```python
from rtd_sensor import experiment_design as ed, pt100

request = ed.PolynomialDesignRequest(
    candidates=ed.candidate_grid(0, 100, spacing_c=25, standard_uncertainty_ohms=0.01),
    degree=2,
    repeat_policy="repeats_allowed",
    fitted_minimum_temperature_c=0,
    fitted_maximum_temperature_c=100,
    nominal_minimum_temperature_c=0,
    nominal_maximum_temperature_c=100,
    priority_intervals=[ed.OperatingPriorityInterval(0, 100, 1)],
)
plan = ed.plan_complete_design(pt100, request, run_count=6)
print(plan.runs)
print(plan.weighted_rms_standard_uncertainty_c)
```

## Inputs

```text
CalibrationRun(temperature_c, standard_uncertainty_ohms)
OperatingPriorityInterval(minimum_temperature_c, maximum_temperature_c,
                          relative_weight_density)
candidate_grid(minimum_temperature_c, maximum_temperature_c, *,
               spacing_c, standard_uncertainty_ohms) -> tuple[CalibrationRun, ...]
RepeatPolicy = Literal["distinct_only", "repeats_allowed"]
```

`CalibrationRun` describes one independent observation. Supply a finite
temperature and a positive absolute resistance standard uncertainty in ohms.
Each candidate temperature must be unique. Completed runs may repeat and
carry different uncertainties. Measured resistances and residuals play no
role in planning.

`candidate_grid` assigns the same uncertainty to each candidate and includes
both endpoints. The range must have positive width and spacing must be positive.
For 0 through 10 °C with spacing 4 °C it returns 0, 4, 8 and 10 °C. Each
position is calculated from the shortest decimal representations of the
validated floats and rounded once. The helper rejects grids above 100,001
candidates and spacings that yield duplicate binary64 temperatures. The
exhaustive search has separate limits.

### `PolynomialDesignRequest`

```text
PolynomialDesignRequest(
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
)
```

All three operations accept the same frozen request. Construction copies the
sequences into tuples, sorts candidates by temperature and checks the shared
constraints. The request retains the midpoint as `planning_reference_temperature_c`.

| Setting | Meaning |
| --- | --- |
| `degree` | Polynomial degree 1–12. Identification requires at least `degree + 1` distinct run temperatures. |
| `repeat_policy` | Choose whether new runs can repeat a temperature. Each replicate uses the candidate's per-run uncertainty. |
| Fitted limits | Full interval over which the polynomial is intended for use. A complete design must bracket it. |
| Nominal limits | Declared sensitivity domain. It must cover the fitted range and every candidate, and stay inside any package model's range. |
| `priority_intervals` | Ordered partition of the fitted range with positive widths, no gaps or overlaps, finite nonnegative densities per °C and at least one positive density. |
| `sensitivity_breakpoints_c` | Strictly increasing interior points of the nominal domain where the sensitivity formula or continuity changes. Package model boundaries are detected automatically. |

The planner scales priorities by their largest density for integration.
`moment.priority_normalization_c` records the original sum of density
times interval width. If that total overflows or rounds to zero, planning
raises `RTDExperimentDesignError`. Rescale all densities by the same
positive factor to keep the total representable while preserving their
ratios. For example, a uniform density of 1 gives the same priority to
each temperature as a uniform density of `1e308` over −1 to 1 °C, and its
total is 2.

Pass the model separately. Built-in modules, catalog models, configurable
models and objects satisfying `uncertainty.RTDUncertaintyModel` are supported.
For third-party models the caller asserts finite positive `dT/dR` throughout
the declared domain and continuity between declared breakpoints. Only evaluated
values are checked. Each call captures fresh numerical evidence, so use a
consistent nominal model when comparing independent calls.

**Subclasses of package models follow the third-party rules.** Declare the
domain and all sensitivity breakpoints for the characteristic you actually
use, even if the subclass inherits its parent's methods unchanged. The
planner calls `temperature_sensitivity_celsius_per_ohm` for scoring and
leaves `moment.analytical_pieces` as `None`. The objective, RMS and run
recommendations remain available. The maximum has status `not_established`.

## Operations

### `plan_complete_design(model, request, *, run_count)`

Returns a `CompleteDesignPlan` for exactly `run_count` observations. `runs`
is a temperature-sorted tuple with replicates adjacent. This order is for
display. `evidence` is a `CompleteDesignEvidence` with the requested count,
`space`, `search_limit`, `observation_row_limit`, numerical rejection counts, `admissible_count`,
`exact_tie_count` and `next_distinct_objective_variance_c2` when available.
The representative is the lexicographically first exact minimum.

Two inclusive limits apply to each budget, in this order.

| Evidence field | Maximum | Quantity in `evidence.space` |
| --- | ---: | --- |
| `search_limit` | 20,000 | `eligible_count`, the structurally eligible designs |
| `observation_row_limit` | 400,000 | `observation_row_count`, equal to `run_count × eligible_count` |

Each replicate contributes a separate row. `CompleteDesignSpace` also
records the raw design count, run and candidate counts, minimum support
size and the two endpoint group sizes. QR rejects rank
loss or a scaled Householder R infinity-norm condition number above `1e10`.
No heuristic fallback is used.

### `plan_next_observation(model, request, *, existing_runs)`

Supply a sequence of `CalibrationRun` values. The `NextObservationPlan` retains
all exact `best_candidates` and the lowest-temperature representative as
`best_candidate`. `NextObservationEvidence` includes the baseline, existing
runs, `existing_runs_outside_nominal_domain` and one `CandidateComparison` per
candidate. Each comparison identifies repeats, the augmented `DesignAssessment`
and signed objective and RMS reductions if both scores exist. An assessment
includes admissibility, rejection reason, condition number when available,
distinct count, span coverage and the trace when admissible.

`distinct_only` constrains only the new run. Existing observations outside
the nominal domain remain in the fit geometry and are flagged. The polynomial
must be justified across their span. The selected augmentation may still
leave the fitted range incompletely covered.

### `plan_run_budget_profile(model, request, *, minimum_run_count, maximum_run_count)`

Returns a `RunBudgetProfile` with the inclusive bounds, request, frozen moment
when evaluated, search limits, monotonicity allowance and a tuple of `RunBudgetRow`
values. Both integer bounds must allow identification. For `distinct_only` the
upper bound cannot exceed the candidate count.

| `row.status` | Evidence |
| --- | --- |
| `globally_solved` | `row.plan` holds the independently optimized complete design. |
| `search_limit_exceeded` | `row.limit_reason` is `eligible_designs` or `observation_rows`. `row.space` gives counts at the starting budget. `search_limit_through_run_count` gives the inclusive end of the represented interval. With repeats this covers the remaining budgets. Distinct-only searches resume after gaps. |
| `no_admissible_design` | Every eligible tuple failed QR. The row retains rank and conditioning rejection counts. Later budgets are still considered. |

`profile.search_limit` and `profile.observation_row_limit` apply to each
budget. Across the profile, `searched_observation_rows` includes every
eligible design in searched budgets, including QR rejections. Skipped
budgets contribute zero. If the sum would exceed `profile_observation_row_limit`
(1,000,000 rows), the request raises `RTDExperimentDesignLimitError` before
any integration or search. Request a narrower interval to reduce the total.
Separate calls audit monotonicity only within each returned profile.

`objective_reduction_c2` and `rms_reduction_c` compare the preceding run
count with the current one only when both are solved. A missing reduction is
`None`. Plateaus and signed differences are preserved. A rise beyond the
relative audit allowance of `1e-6` triggers a check against every earlier
solved budget. `blocked_extension_run_counts` identifies earlier optima whose
every extension failed QR. An unexplained increase fails the profile.

## Reading a plan

Both plan types expose `objective_variance_c2`, its square root
`weighted_rms_standard_uncertainty_c` and `full_range_maximum`. Each plan's
`evidence.request` retains the input settings. Numerical evidence is immutable.

| Path under `plan.evidence` | Type and interpretation |
| --- | --- |
| `moment` | `SensitivityWeightedMomentMatrix` holds the normalized matrix, basis, priority and breakpoint data, quadrature error estimates and optional analytical `ResistanceSensitivityPiece` values. |
| `selected` | `SelectedPolynomialDesignDiagnostics` combines the score and the separate maximum diagnostic. |
| `selected.score` | `PolynomialDesignScore` records run temperatures, uncertainties, parameter rank, distinct count, fitted and observed ranges and `covers_complete_fitted_range`. |
| `selected.score.covariance` | `ProspectivePolynomialCovariance` holds coefficient covariance in the common midpoint basis, scaling, solver and conditioning evidence. |
| `selected.score.trace` | `SensitivityWeightedTraceObjective` includes the objective, RMS, integration error contribution, scoring method and numerical audit. |
| `selected.full_range_maximum` | `MaximumPredictedTemperatureUncertainty` reports `established` with `MaximumUncertaintyLocation` values, including one-sided limits, or `not_established` with a reason for black-box models. |

The maximum includes both fitted endpoints, even in regions of zero priority.
If the upper endpoint is an interior table or polynomial knot, the segment
on the right defines the value at the point. The last `ResistanceSensitivityPiece`
stores that slope in `upper_endpoint_sensitivity_ohms_per_celsius`. Its polynomial
gives the slope approaching from the left. When the slopes differ, check
`location.side` to see whether the maximum occurs at the `point` or is
approached as a `left_limit`. The isolated point carries no integration weight.

The planner uses the original QR factor from the selected calibration runs
to locate interior peaks and evaluate uncertainty at each candidate for the
maximum. This matters when one observation is much more precise than the
others. Rounding in the published coefficient covariance can hide a small
resistance uncertainty that becomes a large temperature uncertainty where
the sensor's resistance changes very little per degree. Use
`full_range_maximum` for the peak and its locations.

An established maximum must cover the weighted RMS standard uncertainty
within a relative numerical allowance of `5e-7`. A larger shortfall raises
`RTDExperimentDesignError`. This check runs after selection and leaves
the exact ranking and tie rules unchanged.

The criterion is **sensitivity-weighted I-optimality**. It minimizes
priority-weighted mean fitted-curve temperature variance over a continuous
range. [Atkinson (2015)](https://doi.org/10.1002/9781118445112.stat04090.pub2)
also uses the name V-optimality. [NIST](https://www.itl.nist.gov/div898/handbook/pri/section5/pri52.htm)
uses V-optimality for an average over specified points. Only exactly equal
computed binary64 objectives tie. A tiny difference may have no practical
experimental significance.

### Interpreting the numerical audit

Use `trace.objective_variance_c2` for comparisons. When large terms cancel,
the expanded covariance and moment matrices can lose too many digits to
rank designs reliably. The planner then uses the original QR factor and
the frozen quadrature factors to sum squared prediction contributions.

| `trace.trace_method` | How the score is checked |
| --- | --- |
| `row_major_fsum` | A second summation by row checks the expanded trace against `roundoff_audit_allowance_c2`. |
| `qr_kronrod_squared_norm` | The embedded Gauss estimate checks the Kronrod score against `factor_audit_allowance_c2`. |

`trace.expanded_trace_c2` retains the original matrix calculation, which can
even be negative under severe cancellation. The matrix roundoff allowance
and `moment_error_contribution_c2` describe that calculation. A failed audit
raises `RTDExperimentDesignError`. Neither allowance determines ties.

### Auditing the numerical factors

The planner keeps five [public evidence fields](compatibility.md#use-structured-diagnostics)
that let you check a selected design without calling the nominal model again.
They are available on both scoring paths, including for third-party models.
Use `row.plan` for a solved run budget. A profile with every budget above
the search limits has `profile.moment is None`.

| Field | Meaning |
| --- | --- |
| `covariance.scaled_qr_upper` | The upper triangular QR factor R of the weighted calibration runs. Each repeat contributes a row to the design. |
| `covariance.minimum_standard_uncertainty_ohms` | The smallest resistance standard uncertainty among those runs, including completed observations. Unselected candidates have no effect. |
| `moment.factor_reference_temperature_c` | The midpoint from the start of the first positive-priority interval to the end of the last. This can fall in a zero-priority gap. |
| `moment.kronrod_factor` | The factor for the 31-point Kronrod rule used for the factorized score. |
| `moment.gauss_factor` | The factor for the embedded 15-point Gauss check on the same accepted subintervals. |

For example, check how much weight the selected runs carry. The first
design column contains the square root of each run's normalized weight.
QR preserves its squared length. Continuing the example above,
all six runs have the same uncertainty, so their weights sum to six.

```python
import math

score = plan.evidence.selected.score
covariance = score.covariance
moment = plan.evidence.moment
u_min = covariance.minimum_standard_uncertainty_ohms
assert u_min is not None
weight_sum = math.fsum((u_min / u) ** 2 for u in score.standard_uncertainties_ohms)
qr_sum = math.fsum(row[0] ** 2 for row in covariance.scaled_qr_upper)
assert math.isclose(qr_sum, weight_sum, rel_tol=1e-12)
print(weight_sum, moment.factor_reference_temperature_c)  # 6.0 50.0
```

All three factors are immutable upper triangular matrices of size
`degree + 1`. Their columns follow ascending powers, starting at power zero.
Check the coordinates before comparing matrices.

- R uses `(T - scaled_temperature_center_c) / scaled_temperature_half_range_c`
  from the selected runs.
- Each quadrature factor F uses `T - factor_reference_temperature_c`.
  The matrix product FᵀF gives that rule's normalized estimate of
  the sensitivity-weighted moment in these local powers.
- `covariance_matrix` and `moment_matrix` use `T - reference_temperature_c`
  at the fitted midpoint. For a fitted range of 0–100 °C with priority
  only from 0–10 °C, the midpoint is 50 °C and the quadrature factors use 5 °C.

The [factorized score calculation](https://github.com/GregRR/rtd-sensor/blob/main/docs/DESIGN.md#cancellation-and-factorized-prediction-variance)
shows how to align these bases. Compare the resulting quantities within
numerical tolerance. Equivalent factors can differ in row signs or rounding.

## Errors

Invalid scalar inputs and value objects raise `TypeError` or `ValueError`.
Catch [`exceptions.RTDExperimentDesignError`](exceptions.md) for infeasibility,
integration failures and numerical audit failures.
`RTDExperimentDesignLimitError` carries `resource`, `count`, `limit` and
`space`. For a single design the resource is `eligible_designs` or
`observation_rows`. For `profile_observation_rows`, `space` identifies the
first budget that crossed the limit and `count` is the cumulative number
of rows through that budget.
`RTDNoAdmissibleDesignError` carries `space`, `rank_deficient_count` and
`ill_conditioned_count`. Both inherit from `RTDExperimentDesignError`.
Exceptions from third-party model calls propagate unchanged.
