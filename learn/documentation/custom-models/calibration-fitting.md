---
title: Calibration fitting
description: Fit characterized IEC 60751 R0 values, selected custom CVD parameters, or validated polynomial RTD models from calibration observations with auditable covariance and diagnostics.
---

# Calibration fitting

`rtd_sensor.fitting` fits RTD models from measured **temperature/resistance
calibration observations** without requiring NumPy. The 0.6.0 API introduced
polynomial fitting; 0.7.0 adds fitting of a characterized IEC 60751 PT-385
reference resistance and selected custom Callendar–Van Dusen parameters.

The API deliberately returns two things together:

1. the numerical model you can use for conversion; and
2. immutable evidence describing how that fit was obtained and how well it
   matched the observations.

**Available since:** rtd-sensor 0.6.0.

## Plan a calibration

**Target release 0.9.0 · Unreleased**

Suppose you have six independent resistance observations available for a
quadratic calibration over 0 to 100 °C. Your bath can operate at 25 °C
increments and you expect a resistance standard uncertainty of 0.01 Ω per
run. Use the Pt100 characteristic for nominal sensitivity and give every
degree of the operating range equal priority.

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
print([run.temperature_c for run in plan.runs])
print(plan.weighted_rms_standard_uncertainty_c)
```

The result assigns one run to 0 °C, three to 50 °C and two to 100 °C. This is
an allocation. You choose the acquisition order. The predicted RMS standard
uncertainty of the fitted curve is about 0.01593 °C. The maximum over the full
range is about 0.02559 °C at 0 °C. This illustrates why checking the maximum
can matter even when average precision is the objective.

### Reuse the request

If two runs have already been completed, keep their actual temperatures and
best current absolute resistance standard uncertainties. To choose just one
more run, use the same frozen request.

```python
completed = [ed.CalibrationRun(0, 0.01), ed.CalibrationRun(100, 0.01)]
next_run = ed.plan_next_observation(pt100, request, existing_runs=completed)
print(next_run.best_candidate.temperature_c)  # 50.0
print(next_run.evidence.selected.score.covers_complete_fitted_range)
```

Those two temperatures alone cannot identify a quadratic. The planner can
recommend the third temperature, but a reduction from the two-run baseline
is undefined. Inspect `next_run.evidence.comparisons` for the reason each
candidate qualified or was rejected. Runs outside the nominal domain remain
in the polynomial calculation and are flagged. Check that one polynomial is
appropriate for the entire observation span.

To compare how many runs to fund **before starting**, ask for independent
allocations at several budgets. The following calculation starts from scratch
at each run count, so a later optimum may drop points from an earlier one.

```python
profile = ed.plan_run_budget_profile(
    pt100, request, minimum_run_count=3, maximum_run_count=7
)
for row in profile.rows:
    if row.plan is None:
        print(row.run_count, row.status, row.search_limit_through_run_count)
    else:
        print(
            row.run_count,
            row.plan.weighted_rms_standard_uncertainty_c,
            row.rms_reduction_c,
        )
```

Here the sixth run reduces RMS by about 0.00138 °C, and the seventh by about
0.00145 °C. Marginal gains need not decrease at every step. Compare them with
your application requirements and cost per observation. Repeatedly choosing
one next run cannot guarantee the jointly optimal allocation.

### Define the scientific question

The planner minimizes the mean fitted-curve temperature variance across the
fitted range, weighted by your priority density. At each temperature, it
multiplies fitted resistance variance by the square of the nominal `dT/dR`.
The square root of the resulting weighted mean is the reported RMS standard
uncertainty. It excludes model inadequacy, reference-temperature uncertainty
and the uncertainty of a future resistance reading. Shared systematic effects
can reduce the benefit of repeated observations. After acquisition, check the
fit and its residuals with the observed resistances.

- For different prospective uncertainties, supply a sequence of
  `CalibrationRun` values directly. The optional `candidate_grid` helper
  includes both endpoints, shortening the last step when necessary.
- Use `distinct_only` when a new run must visit a new temperature. Historical
  repeats still contribute individually.
- To prioritize 20–40 °C twice as much per degree, use consecutive intervals
  [0, 20], [20, 40] and [40, 100] with densities 1, 2 and 1. Densities
  3, 6 and 3 give the same result because the planner normalizes their
  common scale. A zero-density region still requires coverage and contributes
  to the maximum diagnostic.
- Each operation takes a separate nominal model. A request freezes inputs,
  and each result freezes the model-derived numerical evidence at call time.
  Keep the nominal model consistent when comparing separate calls.
- If you subclass a package model, supply the sensitivity domain and any
  breakpoints yourself. The planner can compare designs using your sensitivity
  function. It reports `not_established` for the maximum because the inherited
  curve may describe a different sensor.

When priority is concentrated near one end of the range, large terms in
the prediction variance can nearly cancel. Use the plan's
`objective_variance_c2` for comparisons. The [numerical audit](../../api/experiment-design.md#interpreting-the-numerical-audit)
explains why summing products from the displayed matrices can give a
different answer.

### I-optimal versus V-optimal terminology

Optimal-design terminology is not perfectly uniform. [Atkinson
(2015)](https://doi.org/10.1002/9781118445112.stat04090.pub2) explicitly notes that
designs minimizing **average prediction variance over a region** are variously
called **I-optimal** or **V-optimal**. [NIST's Engineering Statistics
Handbook](https://www.itl.nist.gov/div898/handbook/pri/section5/pri52.htm) uses
**V-optimal** for an average-prediction-variance criterion over a specified set of
points.

`rtd-sensor` uses **I-optimal** for its continuous fitted-range integral.
The RTD sensitivity and operating-priority weights define the particular
criterion used by this package.

### Exhaustive search limits

The complete planner searches up to 20,000 eligible designs and 400,000
observation rows per budget. Each design uses one row per run.
It first excludes designs that lack enough distinct temperatures or fail to
bracket the fitted range. For example, 19 equally spaced candidates including
both endpoints yield 12,376 eligible designs for a degree-12 fit with 13 runs.
A twentieth candidate raises the count to 31,824. A budget profile records a
gap in that case. A single complete search raises `RTDExperimentDesignLimitError`.

Long experiments can reach the row limit with few candidates. With only
the two endpoints, a linear fit and repeats allowed, 633 runs give 632
allocations. They require 400,056 rows. A profile also checks the total
across searchable budgets before starting. If the total exceeds 1,000,000
rows, request a narrower interval. The one-step planner examines each
candidate once and has separate resource requirements.

See the [experiment design API](../../api/experiment-design.md) for result
fields, failure handling and the treatment of gaps and conditioning.

## Fit a characterized IEC 60751 `R0`

**Introduced in:** rtd-sensor 0.7.0.

When the probe is assumed to retain the standard IEC 60751 PT-385 curve and you
only want to estimate its individual reference resistance, fit `R0` directly:

```python
from rtd_sensor import fitting

observations = (
    fitting.CalibrationObservation(0.0, 100.037),
    fitting.CalibrationObservation(100.0, 138.556),
)

fit = fitting.fit_iec60751_r0(observations)
print(fit.model.r0_ohms)
```

The returned numerical model is an ordinary `IEC60751RTDModel`; the calibration
process does not create a second model kind. The evidence retains the observations
and residuals separately.

With two or more distinct temperatures, the model range defaults to the observed
span. A single-temperature observation can identify `R0`, but you must then
declare a nonzero applicability range explicitly:

```python
fit = fitting.fit_iec60751_r0(
    (fitting.CalibrationObservation(0.0, 100.037),),
    minimum_temperature_c=-50.0,
    maximum_temperature_c=250.0,
)
```

An explicitly declared range describes where you intend to use the fitted model,
not where calibration observations were collected. With an independent basis it
may be broader, narrower, or even disjoint from the observation span. The fit
evidence keeps those two ranges separate so the applicability declaration is not
mistaken for calibration evidence. Fitting `R0` does not by itself establish IEC
tolerance-class conformance or prove physical accuracy away from the calibration
points.

## Fit selected Callendar–Van Dusen parameters

**Introduced in:** rtd-sensor 0.7.0.

When calibration observations are intended to define a custom platinum CVD curve,
select exactly which parameters should be estimated and supply the others as fixed
inputs:

```python
from rtd_sensor import fitting

observations = (
    fitting.CalibrationObservation(-50.0, 80.31),
    fitting.CalibrationObservation(0.0, 100.025),
    fitting.CalibrationObservation(100.0, 138.56),
    fitting.CalibrationObservation(200.0, 175.90),
)

fit = fitting.fit_callendar_van_dusen(
    observations,
    fit_parameters=("r0_ohms", "a", "b", "c"),
)
```

The API does not guess which parameters are identifiable. `fit_parameters` is
explicit, and the scaled least-squares system must be full-rank and below the
project's severe-conditioning limit. `C` cannot be fitted without at least one
negative-temperature observation because its basis term is zero at and above
0 °C. You can also fit a subset while holding other values fixed—for example,
fit `A` and `B` while using a previously characterized `R0`.

Narrowing the model range keeps all observations in the fit. For example,
if you include a reading at −50 °C but plan to use the model only from
0 to 100 °C, the −50 °C reading still depends on `C`. Supply `c` or include
`"c"` in `fit_parameters`. If you have only nonnegative readings and the
model must cover temperatures below zero, supply a fixed `c`.

Internally, a joint `R0/A/B/C` fit uses the exact algebraic linearization
`(R0, R0*A, R0*B, R0*C)` and then transforms the coefficient estimates back into the public CVD parameter
basis. When `R0` and shape coefficients are fitted jointly, the public
coefficient covariance uses a first-order Jacobian/delta-method transformation from
the exact linearized-fit covariance, and that transformation is recorded in the
covariance evidence. No generic nonlinear
optimizer is introduced for this model. The evidence records the linearized
parameter names, design-column scales, and scaled-system condition diagnostic so
identifiability remains inspectable.

If any shape coefficient (`A`, `B`, or `C`) is estimated, the model range may be
narrowed but not extended beyond the observation span. An `R0`-only fit with all
shape coefficients fixed follows the characterized-model rule instead and may use
an independently justified explicit applicability interval.

## Polynomial fit

```python
from rtd_sensor import fitting

observations = (
    fitting.CalibrationObservation(temperature_c=0.0, resistance_ohms=100.02),
    fitting.CalibrationObservation(temperature_c=50.0, resistance_ohms=119.43),
    fitting.CalibrationObservation(temperature_c=100.0, resistance_ohms=138.56),
)

fit = fitting.fit_polynomial(observations, degree=2)
model = fit.model

print(fit.evidence.rms_residual_ohms)
print(fit.evidence.max_absolute_residual_ohms)
```

## What the evidence contains

All three fit families retain immutable observations, residuals, weighting and
uncertainty treatment, optional calibration provenance, and fit diagnostics.
Model-specific evidence adds the parameterization details needed to audit that fit.
For example, `PolynomialFitEvidence` retains information including:

- the original observations;
- per-point resistance residuals;
- polynomial degree;
- observation and fitted-parameter counts;
- residual degrees of freedom;
- fitting temperature range;
- unweighted RMS and maximum absolute residual;
- weighting method and normalized effective weights when used;
- weighted residual diagnostics when applicable;
- fitted-parameter covariance when the statistical basis supports it;
- covariance-derived parameter standard uncertainties and correlations;
- chi-square and reduced-chi-square diagnostics when absolute resistance standard uncertainties are supplied;
- scaled-system conditioning/identifiability diagnostics where applicable;
- solver and scaling information.

Residuals are **observed resistance minus fitted resistance**.

The reported RMS is descriptive `sqrt(sum(residual²) / observation_count)`. It
is not a degrees-of-freedom-adjusted uncertainty estimate. A nearly saturated
fit can therefore have very small residuals without proving good predictive
performance.

## Weighted fits with explicit weights

Every observation must use the same weighting convention:

```python
observations = (
    fitting.CalibrationObservation(0.0, 100.02, weight=1.0),
    fitting.CalibrationObservation(50.0, 119.43, weight=2.0),
    fitting.CalibrationObservation(100.0, 138.56, weight=1.0),
)

fit = fitting.fit_polynomial(observations, degree=2)
```

Weights must be positive. The package normalizes them so the largest effective
weight is 1.0; the overall scale of a relative least-squares weight set does not
change the fitted objective.

## Weighted fits from resistance uncertainty

Instead of relative weights, every observation may provide a positive
`standard_uncertainty_ohms`:

```python
observations = (
    fitting.CalibrationObservation(0.0, 100.02, standard_uncertainty_ohms=0.01),
    fitting.CalibrationObservation(50.0, 119.43, standard_uncertainty_ohms=0.02),
    fitting.CalibrationObservation(100.0, 138.56, standard_uncertainty_ohms=0.01),
)
```

These values are converted to normalized inverse-variance weights. Temperature is
treated as the independent variable. If a calibration/reference temperature also
has a standard uncertainty, record it separately with
`standard_uncertainty_temperature_c`. Current fitters reject that field by default
rather than silently translating it into resistance uncertainty.

If you intentionally need to preserve that information while still performing the
existing exact-temperature least-squares fit, opt in explicitly:

```python
fit = fitting.fit_polynomial(
    observations,
    degree=2,
    temperature_uncertainty_handling="retain_not_used",
)
```

The returned observations retain the temperature uncertainties and the evidence
reports `temperature_uncertainty_treatment == "retained_not_used"`, but those
uncertainties did **not** affect the coefficients, weighting, chi-square, or
parameter covariance. This is not errors-in-variables regression. It is an explicit
record that the independent-variable uncertainty is known but not modeled. NIST
calibration literature uses errors-in-variables methods when uncertainty in the
applied/reference independent variable cannot reasonably be ignored.

## Calibration provenance

Calibration context can be retained with the fit without changing the numerical
model:

```python
provenance = fitting.CalibrationProvenance(
    certificate_identifier="CERT-42",
    calibration_date="2026-08-20",
    laboratory="Example Calibration Lab",
    reference_standard="PRT-17",
)

fit = fitting.fit_iec60751_r0(
    observations,
    provenance=provenance,
)
```

This provenance belongs to the fit evidence. It is not automatically copied into
`coefficient_source` or portable-model metadata, so a calibration record cannot
silently change model behavior or acquire a downstream deployment meaning.

## Fitted-parameter covariance

In 0.7.0, IEC `R0`, selected custom CVD, and polynomial fitting retain parameter
covariance when the regression assumptions provide enough information to estimate
it:

```python
covariance = fit.evidence.parameter_covariance
if covariance is not None:
    print(covariance.parameter_names)
    print(covariance.covariance_matrix)
```

For an unweighted fit, or one using only relative weights, the overall residual
variance is not supplied externally. The fitter estimates that scale from residual
scatter and residual degrees of freedom. A saturated fit therefore cannot report
parameter covariance from those data alone; the evidence records the reason instead
of returning a zero matrix just because the fitted curve passes through every point.

When every observation supplies `standard_uncertainty_ohms`, those values have an
absolute physical scale. Under the fit assumptions they define the parameter
covariance directly, so covariance can remain available even when residual degrees
of freedom are zero. The observed residuals remain a separate diagnostic and do not
silently rescale the supplied uncertainties.

Custom CVD covariance is reported in the fitted subset of the public `R0`, `A`,
`B`, `C` basis. Polynomial covariance is reported for the resistance-space power
series at the returned model's reference temperature:
`R(T) = a0 + a1*x + a2*x² + ...`. This is fit evidence, not additional state
embedded into the portable model. In 0.7.0, supported fitted covariance can be
propagated into predicted resistance uncertainty with
`uncertainty.propagate_fit_covariance_to_resistance()` or into first-order inferred
temperature uncertainty with
`uncertainty.propagate_fit_covariance_to_temperature()`.

See [Fitted-model covariance propagation](../measurement-uncertainty/fitted-model-propagation.md).

## Fit range

Range semantics depend on what the calibration observations actually determine.
Polynomial fits and CVD fits that estimate any shape coefficient (`A`, `B`, or `C`)
may not extend the deployable model beyond the observed calibration span. You may
narrow them inside that span:

```python
fit = fitting.fit_polynomial(
    observations,
    degree=2,
    minimum_temperature_c=10.0,
    maximum_temperature_c=90.0,
)
```

IEC `R0` fitting, and CVD `R0`-only fitting with independently fixed shape
coefficients, are different: the standard/fixed curve shape is not inferred from
the observations, so an explicitly justified applicability range may be broader,
narrower, or disjoint from the observation span within the underlying model's
supported domain. Fit evidence retains the observation span separately so that an
applicability declaration is not mistaken for calibration evidence.

## When fitting fails

`RTDFitError` is raised rather than returning an unsafe model for conditions
such as rank-deficient observations, severe ill-conditioning, or a fitted curve
that becomes non-positive or non-monotonic over its declared range.

This is an important distinction: a least-squares solver producing coefficients
does not automatically mean those coefficients define a usable invertible RTD
model.

## Save the fitted model

The numerical model returned by any supported IEC `R0`, custom CVD, or polynomial
fit can be passed directly to [portable model definitions](portable-definitions.md)
so another process or language can reconstruct the deployable model without
rerunning the fit. Fit evidence, covariance, and calibration provenance remain
separate from that portable numerical definition.

## Related features

- [Characterized IEC 60751 models](characterized-iec60751.md)
- [Callendar–Van Dusen models](callendar-van-dusen.md)
- [Polynomial models](polynomial.md)
- [Portable model definitions](portable-definitions.md)
- [Fitted-model covariance propagation](../measurement-uncertainty/fitted-model-propagation.md)
