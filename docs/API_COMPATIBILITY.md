# Python API compatibility and deprecation

**Effective with 1.0.0.** This is the policy for the first stable Python API.
The inventory below describes the 0.9.0 development branch. During 0.x, review
changes against this policy, record incompatibilities and migration advice in
the changelog, and resolve or explicitly defer provisional interfaces before
1.0. The post-1.0 notice period does not apply retroactively. This document
introduces no deprecations.

Use the [Learn API reference](../learn/api/index.md) for signatures and
examples, [DESIGN](DESIGN.md) for scientific definitions and
[RELEASING](RELEASING.md) for release checks.

## What applications can rely on

The four levels describe how an interface is used. Levels 1–3 all carry
compatibility guarantees. A scientific diagnostic can be just as important
to an application as the primary result.

| Level | Supported use | What stays compatible within a major version |
| --- | --- | --- |
| 1. Operations and construction | Call functions, construct documented inputs and models, implement protocols, catch exceptions | Public import paths, parameter names and positions, defaults, input meanings, documented validation, mutability, protocol requirements, exception categories and inheritance |
| 2. Scientific results | Obtain a result from a documented operation, read it and pass it to compatible downstream operations | Public type, named attributes and properties, units, definitions, ordering, availability and documented immutability |
| 3. Evidence and diagnostics | Inspect how a result was obtained and branch on structured values | Public access paths, dimensions, conventions, assumptions, uncertainty interpretation and documented code meanings |
| 4. Implementation and presentation | Inspect internals for development or display text to a person | Internal representation, private names, message wording and formatting may change |

These levels apply to individual uses. For example, `fit_polynomial` is an
operation, its `PolynomialFitResult` is a result, and the covariance reached
through `result.evidence.parameter_covariance` is evidence. A documented
diagnostic retains its meaning even if the calculation that produces it changes.

### Construction and reconstruction

Construct the Level 1 input and model classes below using their documented
signatures. Obtain Level 2 and 3 objects through their producing operations
unless the table also lists Level 1 construction. An exported result type is
available for annotations, inspection and type checks. A generated constructor
alone does not establish a supported way to synthesize a scientific result.

Use the original result when another operation requires it. For example,
polynomial prediction uncertainty uses the private QR factor retained by the
fitter. Rebuilding the evidence with `dataclasses.replace` can drop that factor
even when the rebuilt object compares equal. When prediction requires the
missing factor, propagation raises `ValueError`. Keep the observations, fitting
settings and software version to reproduce the fit.

Rely on named access and documented sequence order. The compatibility promise
excludes dataclass storage order, positional pattern matching, hashes, `repr`,
`asdict` output and pickle layout. Documented positional calls remain supported.
A frozen record can still reference a mutable object. For example,
`PortableModelDefinition.metadata` is a dictionary, and a self-heating result
retains the supplied model alongside frozen numerical evidence.

## Public interface inventory

The package exports 18 modules. The tables cover their 171 entries in
`__all__`, including the two measurement re-exports in `simulation`.
Names are relative to `rtd_sensor`. The public path is the exporting module,
even for a type implemented in an underscore-prefixed module. Incidental
imports, private helpers and the order of `__all__` are outside the contract.
The counts describe this review and may grow.

### Operations, constants, aliases, protocols and exceptions

Each row is Level 1. For exceptions this protects catching and documented
inheritance. Structured exception attributes are also Level 3. For protocols
it protects the required behavior of compatible third-party objects, without
requiring inheritance. Type aliases describe supported values.

| Module | Public names |
| --- | --- |
| `pt100`, `pt500`, `pt1000`, `ni1000`, `ni1000_tk5000`, `ni120` | `R0_OHMS`, `MIN_TEMPERATURE_C`, `MAX_TEMPERATURE_C`, `celsius_to_resistance`, `resistance_to_celsius`, `resistance_sensitivity_ohms_per_celsius`, `temperature_sensitivity_celsius_per_ohm` |
| `batch` | `celsius_to_resistance`, `resistance_to_celsius` |
| `catalog` | `supported_models`, `model_info`, `get_model` |
| `exceptions` | `RTDError`, `RTDOutOfRangeError`, `InvalidRTDModelError`, `UnknownRTDModelError`, `RTDModelSelectionError`, `RTDFitError`, `InvalidPortableModelDefinitionError`, `RTDExperimentDesignError`, `RTDExperimentDesignLimitError`, `RTDNoAdmissibleDesignError` |
| `experiment_design` | `RepeatPolicy`, `candidate_grid`, `plan_next_observation`, `plan_complete_design`, `plan_run_budget_profile` |
| `fitting` | `CalibrationTemperatureUncertaintyHandling`, `CallendarVanDusenFitParameter`, `fit_iec60751_r0`, `fit_callendar_van_dusen`, `fit_polynomial` |
| `measurement` | `ResistanceReader`, `read_temperature_celsius` |
| `models` | `RTDModel` |
| `portable` | `PortableRTDModel`, `model_to_portable_definition`, `model_from_portable_definition` |
| `self_heating` | `extrapolate_zero_power_resistance`, `evaluate_two_current_temperatures`, `propagate_two_current_zero_power_uncertainty`, `propagate_two_current_temperature_uncertainty` |
| `self_heating` | `fit_zero_power_resistance`, `estimate_zero_power_fit_uncertainty`, `evaluate_zero_power_fit_temperatures`, `propagate_zero_power_fit_temperature_uncertainty`, `evaluate_self_heating_coefficient`, `propagate_self_heating_coefficient_uncertainty`, `assess_zero_power_extrapolation` |
| `simulation` | `RTDType`, `SUPPORTED_RTD_TYPES`, `ResistanceReader`, `read_temperature_celsius` |
| `tolerance` | `RTDConstruction`, `ThermometerToleranceClass`, `PlatinumResistorToleranceClass`, `thermometer_tolerance_c`, `platinum_resistor_tolerance_c` |
| `uncertainty` | `RTDUncertaintyModel`, `BoundDistribution`, `EvaluationMethod`, `standard_uncertainty_from_bound`, `standard_uncertainty_from_expanded`, `combine_independent_standard_uncertainties`, `expanded_uncertainty`, `propagate_resistance_uncertainty`, `propagate_fit_covariance_to_resistance`, `propagate_fit_covariance_to_temperature`, `temperature_uncertainty_budget` |

The two `simulation` re-exports retain the corresponding `measurement`
interfaces. Existing built-in IDs retain their meaning. Discovery may gain
entries. Select models by ID and allow the catalog to grow.

### Classes for construction, results and evidence

These rows classify all 67 exported dataclasses by their primary use.
The 25 classes listed at Level 1 support direct construction. The 42 others
are classified for use through their producing operations, subject to the
[open questions](#decisions-still-open-before-10). The catalog records and
portable wrapper have explicit constructor signatures in Learn, so those
signatures are covered even though the classes also carry returned data.
Creating a record does not register a model or validate a portable artifact.

| Module | Level | Public names |
| --- | --- | --- |
| `catalog` | 1, 2 | `BuiltinRTDModelInfo` |
| `catalog` | 1, 3 | `RTDSourceReference` |
| `experiment_design` | 1 | `CalibrationRun`, `OperatingPriorityInterval`, `PolynomialDesignRequest` |
| `experiment_design` | 2 | `NextObservationPlan`, `CompleteDesignPlan`, `RunBudgetProfile` |
| `experiment_design` | 3 | `NextObservationEvidence`, `CompleteDesignEvidence`, `CompleteDesignSpace`, `CandidateComparison`, `DesignAssessment`, `RunBudgetRow` |
| `experiment_design` | 3 | `PolynomialDesignScore`, `ProspectivePolynomialCovariance`, `ResistanceSensitivityPiece`, `SensitivityWeightedMomentMatrix`, `SensitivityWeightedTraceObjective`, `SelectedPolynomialDesignDiagnostics`, `MaximumPredictedTemperatureUncertainty`, `MaximumUncertaintyLocation` |
| `fitting` | 1 | `CalibrationObservation`, `CalibrationProvenance` |
| `fitting` | 2 | `IEC60751R0FitResult`, `CallendarVanDusenFitResult`, `PolynomialFitResult` |
| `fitting` | 3 | `IEC60751R0FitEvidence`, `CallendarVanDusenFitEvidence`, `PolynomialFitEvidence`, `FitParameterCovariance` |
| `models` | 1 | `IEC60751RTDModel`, `CallendarVanDusenRTDModel`, `PolynomialRTDModel`, `PiecewisePolynomialSegment`, `PiecewisePolynomialRTDModel`, `TabulatedRTDPoint`, `TabulatedRTDModel` |
| `portable` | 1, 2 | `PortableModelDefinition` |
| `self_heating` | 1 | `SelfHeatingObservation`, `SelfHeatingExperimentContext`, `TwoCurrentInputStandardUncertainties`, `TwoCurrentInputCorrelationMatrix`, `ResistanceObservationCovariance` |
| `self_heating` | 2 | `TwoCurrentZeroPowerResult`, `TwoCurrentZeroPowerUncertaintyResult`, `TwoCurrentSelfHeatingTemperatureResult`, `TwoCurrentSelfHeatingTemperatureUncertaintyResult` |
| `self_heating` | 2 | `ZeroPowerResistanceFitResult`, `ZeroPowerResistanceFitUncertaintyResult`, `ZeroPowerResistanceFitTemperatureResult`, `ZeroPowerResistanceFitTemperatureUncertaintyResult` |
| `self_heating` | 2 | `SelfHeatingCoefficientResult`, `SelfHeatingCoefficientUncertaintyResult`, `ZeroPowerExtrapolationAssessment` |
| `self_heating` | 3 | `TwoCurrentZeroPowerEvidence`, `ZeroPowerResistanceFitEvidence`, `ZeroPowerExtrapolationWarning` |
| `simulation` | 1 | `FixedResistanceReader`, `ResistanceSequenceReader`, `TemperatureSequenceReader`, `NoisyTemperatureReader` |
| `uncertainty` | 1 | `TemperatureUncertaintyComponent` |
| `uncertainty` | 2 | `ResistanceUncertaintyPropagation`, `FitCovarianceResistancePropagation`, `FitCovarianceTemperaturePropagation`, `TemperatureUncertaintyBudget` |

## Scientific and diagnostic compatibility

The [API reference](../learn/api/index.md) and [scientific design](DESIGN.md)
define the meaning of public fields and methods. Preserve documented access
through nested evidence as well as convenience properties. These guarantees
apply across the following workflows.

- **Fitting.** Residuals are observed minus fitted resistance in ohms.
  Preserve their order, weighting convention, degrees of freedom, covariance
  basis, parameter names and matrix order. An unavailable covariance differs
  from a covariance of zero.
- **Uncertainty and self-heating.** Preserve the distinction between standard
  uncertainty, variance and expanded uncertainty, the input order of
  sensitivity vectors, correlation assumptions and the scope of each budget.
  The finite-range coefficient remains tied to its experimental context.
- **Planning.** Preserve the objective in °C², its weighted RMS in °C, the
  coverage and repeat rules, exact tie handling and canonical display order.
  A maximum with status `not_established` provides no numerical bound.
  An unsearched budget differs from a completed search with no admissible
  design. Preserve these distinctions even if the solver improves.
- **Models and readers.** Preserve range and endpoint behavior, sensitivity
  directions, the units of each measurement and documented state transitions.
  For example, changing `repeat` preserves the next position in a sequence.

### Planner numerical evidence

Five fields are **Level 3** evidence for auditing a selected design. Read
`covariance` at `plan.evidence.selected.score.covariance` and `moment` at
`plan.evidence.moment`. This applies to both plan types and each solved
budget's `row.plan`. With `solver="householder_qr_least_squares"` and
`integration_method="adaptive_gauss_kronrod_15_31"`, all five are populated
even when the expanded trace is sufficient or the maximum cannot be established.

| Record | Field | Supported interpretation |
| --- | --- | --- |
| `ProspectivePolynomialCovariance` | `scaled_qr_upper` | Upper triangular R from the normalized weighted design in ascending powers of scaled run temperature |
| `ProspectivePolynomialCovariance` | `minimum_standard_uncertainty_ohms` | Smallest resistance standard uncertainty in Ω over the selected runs, including any completed runs |
| `SensitivityWeightedMomentMatrix` | `factor_reference_temperature_c` | Origin in °C for both quadrature factors, the midpoint of the span of positive-priority intervals |
| `SensitivityWeightedMomentMatrix` | `kronrod_factor` | Upper triangular factor of the normalized 31-point Kronrod estimate in powers about that origin |
| `SensitivityWeightedMomentMatrix` | `gauss_factor` | Corresponding factor of the embedded 15-point Gauss estimate over the same accepted subintervals |

The matrices are immutable tuples of rows of order `degree + 1`. Preserve
the basis, normalization, rule identity and mathematical meaning. Equivalent
row signs, individual rounding decisions and the choice of rotations can
vary. Changing solver or integration method requires a compatibility review.
Omitting evidence or changing its meaning under an existing method is a
breaking change. See the [Learn audit example](../learn/api/experiment-design.md#auditing-the-numerical-factors)
and [factorized objective](DESIGN.md#cancellation-and-factorized-prediction-variance).

The cancellation bounds previously exposed as `coefficient_scale_bounds` on
the development branch are **Level 4**. They can greatly exceed the
coefficient standard uncertainties. Use
`covariance_matrix` for coefficient variances and covariances and the five
fields above to audit the factorized score. The fitter's own retained QR
state remains private. Its supported prediction operations are in `uncertainty`.

### Values used for program logic

| Kind | Compatibility rule | Examples |
| --- | --- | --- |
| Closed values | Preserve members and meanings. Widening an output can break exhaustive typed callers. Review changes to either input or output types. | `RunBudgetRow.status`, `RunBudgetRow.limit_reason`, `MaximumPredictedTemperatureUncertainty.status`, `MaximumUncertaintyLocation.side`, `ZeroPowerExtrapolationWarning.code` |
| Extensible identifiers | Preserve existing identifiers and meanings. Document new identifiers and allow callers to encounter unfamiliar ones. | Built-in model IDs, algorithm identifiers such as `trace_method` and `solver` where typed as `str` |
| Explanatory text | Preserve the information conveyed. Wording, punctuation and formatting may change. | Warning `message`, exception text, the full-range maximum's explanatory `reason` |

An exposed `Literal` is closed even when declared through a private alias.
A plain `str` annotation alone does not establish a machine-readable code.
Use documented structured values for control flow. Catch exception types and
use attributes such as `RTDExperimentDesignLimitError.resource`, `count`,
`limit` and `space`. Preserve existing catch behavior, including the documented
`ValueError` or `KeyError` base. Diagnostic messages do not define error codes.

### Numerical changes and separate formats

A correction may change computed values, last-bit rounding or a recommendation
near a tie. Preserve the documented objective, selection rules, validity
conditions and applicable accuracy requirements. Record the affected inputs,
old and corrected behavior, validation evidence and any need to recompute
results. Fix incorrect math promptly. A change of units, sign convention,
uncertainty definition, contractual algorithm or selection rule is a change
of meaning even when every Python signature is identical.

The [portable model format](../portable/README.md) and
[language-neutral conformance contract](CONFORMANCE.md#release-bundle-and-stability)
have their own versions and compatibility rules. A Python release cannot
override either. Use the portable format for supported models. It does not
serialize an entire calibration report or uncertainty calculation.

## Release and deprecation rules

From 1.0 onward, apply the highest impact of a change across scientific
behavior, runtime calls and static typing. Evaluate the public contract at
the time of the previous release.

| Release | Appropriate changes |
| --- | --- |
| Patch | Corrections that restore documented behavior, including numerical fixes with regression evidence, and clarifications |
| Minor | Compatible additions, optional arguments preserving existing calls, new evidence, explicitly extensible identifiers and documented accuracy improvements within the existing contract |
| Major | Removal or incompatible rename, changed scientific meaning or defaults, new required arguments or protocol methods, and incompatible typing changes including newly possible values of a closed output |

An additional result field is compatible only if supported construction,
reading and downstream use still work. Review narrowing an accepted input,
widening a returned type and changing a type alias against real consumer code.
A documented correction to an implementation defect can ship without keeping
the erroneous calculation as an option. If a fix also requires an incompatible
interface change, separate the correction from the interface migration and
apply the major-version rule to the latter.

Use the following process for a planned removal or incompatible replacement.

1. Publish the affected path, reason, replacement or migration steps, first
   deprecated version and earliest eligible major release in the changelog
   and API reference. Give a migration example where practical.
2. Emit `DeprecationWarning` at the caller's location where practical. For
   changes with no reliable runtime signal, such as type-only changes,
   document the limitation. Test the old path and its replacement during
   the transition.
3. Retain the old behavior through **at least two subsequent minor releases**
   and for **at least six calendar months** after the first stable release
   carrying the notice. Both conditions must be met. Patch releases and
   prereleases do not count toward the two minors.
4. Remove the deprecated interface only in an eligible major release. If the
   next major arrives too soon, retain support until a later major. Record
   the removal and migration instructions in the release notes.

For example, a notice first published in 1.2.0 requires support through at
least 1.3 and 1.4. Removal in 2.0 also requires the six-month interval to have
elapsed. A date alone never authorizes removal.

## Decisions still open before 1.0

These interfaces remain available as implemented. Their long-term guarantees
need review before the Python API freeze.

- **Planner diagnostics.** `DesignAssessment.rejection_reason` currently
  returns `None`, `insufficient_distinct_temperatures`, `repeat_disallowed`,
  `rank_deficient` or `ill_conditioned`. Decide whether the codes should form
  a closed or extensible set. Also decide whether to support
  `SensitivityWeightedTraceObjective.reductions_to` as a public method for
  computing the signed changes already reported by the planners.
- **Direct construction.** Tests instantiate additional records, including
  `FitParameterCovariance`, planner matrices and self-heating results. For
  example, direct construction of `ZeroPowerResistanceFitEvidence` exercises
  consistency checks. Decide whether any of these uses warrant a documented
  construction guarantee. The tests alone establish behavior for the tested
  inputs, without promising a permanent constructor signature.
