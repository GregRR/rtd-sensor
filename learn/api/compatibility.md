---
title: Compatibility and deprecation
description: How to construct inputs, use scientific results and interpret diagnostics across rtd-sensor releases.
---

# Compatibility and deprecation

The Python compatibility commitment begins with **1.0**. During the 0.9.0
review, use the [interface inventory](https://github.com/GregRR/rtd-sensor/blob/main/docs/API_COMPATIBILITY.md)
to check which classes support direct construction and which results come from
calculations. The review introduces no deprecations.

## Use the result returned by the calculation

Construct observations, models and requests using their documented signatures.
After fitting, you can inspect the model and the evidence, then pass the
original result to the uncertainty calculation.

```python
from rtd_sensor import fitting, uncertainty

observations = [
    fitting.CalibrationObservation(t, r, standard_uncertainty_ohms=0.01)
    for t, r in [(0.0, 100.0), (25.0, 109.73), (50.0, 119.40)]
]
fit = fitting.fit_polynomial(observations, degree=1)
print(fit.evidence.residuals_ohms)

prediction = uncertainty.propagate_fit_covariance_to_resistance(25.0, fit_result=fit)
print(prediction.resistance_standard_uncertainty_ohms)
```

You can rely on the documented units and sign convention. Each residual here
is the observed resistance minus the fitted resistance, in ohms. Reversing
that sign would be a breaking change even if the field name stayed the same.

Reconstructing the evidence from its displayed fields can lose numerical
information used in propagation. Keep the original fit during analysis. For
later reproduction, record the observations, settings and package version.
[Portable model definitions](portable.md) preserve supported model behavior
but do not contain the full fit evidence.

## Use structured diagnostics

Branch on documented statuses, warning codes and exception types. For example,
the [run-budget profile](experiment-design.md#operations) distinguishes
`search_limit_exceeded` from `no_admissible_design`. The former means the
budget exceeded a search limit. The latter means the search completed and
every eligible design failed the numerical checks.

Human-readable explanations can change. For extensible identifiers such as
solver names, allow for unfamiliar values. A missing quantity represented by
`None` must not be treated as zero.

For calibration planning, the [five numerical audit fields](experiment-design.md#auditing-the-numerical-factors)
preserve the weights, coordinates and factors used to check the selected
design. The planner keeps its cancellation checks private. To find the
standard uncertainty of coefficient `i`, take the square root of
`plan.evidence.selected.score.covariance.covariance_matrix[i][i]` in the
fitted midpoint basis.

## Plan for upgrades

From 1.0, look for deprecations in the
[changelog](https://github.com/GregRR/rtd-sensor/blob/main/CHANGELOG.md)
and the relevant API page. Planned removals require a major release, at least
two subsequent minor releases and at least six months of notice. A documented
numerical correction may change calculated values sooner. Check the release
notes to see whether earlier results need to be recomputed.
