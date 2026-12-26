# Changelog

All notable changes to this project will be documented in this file.

## Unreleased

### Added

* Documented the Python API compatibility and deprecation policy for 1.0, including an inventory of public operations, constructors, results and diagnostics. This review introduces no deprecations.
* Published the existing inline Python annotations with a PEP 561 `py.typed` marker. CI and release checks now verify static typing against clean installations of both the wheel and source distribution.
* Added a downloadable Learn Playground experiment comparing Pt1000 and two Ni1000 curves. It shows how a second measurement can separate nominal models and how a small reference-resistance change can mislead.
* Extended portable format version 1 with `tabulated` models. Ordered source points and linear interpolation reproduce the table's conversion range and one-sided sensitivities.
* Added binary64 conformance fixtures and vectors for tabulated models. The independent C11 consumer checks table validity, exact rows, interpolation, inverse conversion, range errors and both local sensitivities.
* Added `rtd_sensor.experiment_design` for polynomial calibration planning. Reuse a frozen `PolynomialDesignRequest` to select a complete design, recommend one next observation or compare exact run budgets. Results retain the sensitivity-weighted I-optimal criterion, uncertainty diagnostics, search evidence and scientific assumptions.
* Added `candidate_grid` for endpoint-inclusive candidate sets and specific `RTDExperimentDesignError` subclasses for exhaustive search limits and numerical infeasibility.

### Changed

* Documented five public [planner audit fields](learn/api/experiment-design.md#auditing-the-numerical-factors). The unreleased `ProspectivePolynomialCovariance.coefficient_scale_bounds` attribute and constructor argument are now private. Obtain the covariance from `plan.evidence.selected.score.covariance` and use the square roots of its `covariance_matrix` diagonal for coefficient standard uncertainties. Planner scores and recommendations are unchanged.

### Fixed

* Simulation readers now retain read-only sequence tuples and seeds so the public settings describe the generated readings. Create a new reader to change a sequence or seed. Updating fixed resistance, mean temperature or noise standard deviation now validates the value immediately and preserves the random stream.
* Self-heating temperature results now store the local sensitivities used for temperature, coefficient and dissipation-constant uncertainty. Later changes to a supplied model cannot change propagation from an existing result. Invalid sensitivities now fail during temperature evaluation, even if uncertainty is never requested.
* `IEC60751RTDModel` now returns exact declared temperatures for endpoint resistances and keeps valid inverse results within the declared range. This prevents spurious uncertainty propagation failures. Construction rejects limits whose resistances are indistinguishable after rounding.
* `model_to_portable_definition()` now raises `TypeError` for model subclasses. Earlier exports could silently lose custom conversions and sensitivities. The version-1 schema and loader are unchanged.
* `read_temperature_celsius()` now reads a reader's optional `rtd_type` once per call across Python 3.11–3.14. Dynamic declarations select the correct model, and a failing identity property stops acquisition before a reading is consumed.
* `fit_callendar_van_dusen()` now requires a supplied or fitted `c` when any observation or part of the declared model range falls below 0 °C. Previously, narrowing the range could silently treat a missing `c` as zero and bias the fit. An explicit `c=0.0` remains valid.
* Calibration planners now use the selected design's original QR factor to locate and evaluate full-range uncertainty peaks. This prevents rounding in the coefficient covariance from hiding a worst-case endpoint or shifting an interior peak.
* Polynomial calibration fits now reuse their weighted QR factor to propagate resistance and temperature uncertainty. This prevents strongly correlated coefficients from producing a false zero or a distorted uncertainty. The public covariance matrix remains in the fitted model's reference basis.
* Release checks now exercise tabulated model reconstruction and all three calibration planners after installing each distribution. The test suite runs Learn Python examples in page order, including the corrected self-heating and resistance-reader examples.
* Calibration planners now recover representable priority totals when individual interval products round away or their rounded sum overflows. Unrepresentable totals and moment accumulation failures raise `RTDExperimentDesignError` consistently across equivalent partitions.
* Conformance generation and release verification now check the required v1 files independently of the checkout contents. A missing schema or example blocks release even when its manifest entry is also missing.
* Exhaustive calibration planning now checks observation rows before integration or search. Each budget allows up to 400,000 rows across eligible designs. Profiles allow up to 1,000,000 rows across searchable budgets. Limit errors identify the resource, count and ceiling.
* Calibration planners now treat model subclasses as third-party models. They use the supplied sensitivity for scoring and report `not_established` for the maximum. All planners reject an established maximum materially below the weighted RMS uncertainty.
* Calibration planners now use QR-based prediction variances when cancellation can distort design rankings. This corrects recommendations for concentrated operating priorities and prevents a common priority scale from changing scores when the normalized weights are identical.
* Calibration planners now check both the exact upper endpoint and its left-hand limit when a fitted range ends at an interior knot of a tabulated or piecewise polynomial model. This prevents understated maximum uncertainty and incorrect maximum locations.
* The independent C11 binary64 consumer now rounds products before adding them in resistance-ratio calculations. This prevents fused multiply-add instructions from shifting published endpoints and causing false out-of-range results.
* Conformance release verification and bundling now reject symlinked payloads, symlinked directories, and a symlinked manifest, and require every payload to be a regular file inside the release tree. The bundle is written from exactly the bytes that were verified.
* Conformance release verification now validates the manifest structure (required/unexpected fields, artifact type, format version, entry digests and sizes), rejects self-reference, and requires the listed files to match the canonical release payload set and the JSON files actually present, so an empty or incomplete manifest no longer passes `--check`.
* Configurable RTD models now reject reference resistances that produce nonpositive or nonfinite resistance or sensitivity in either direction. Checks include interior slope extrema and both sides of piecewise polynomial joins. IEC models validate only over their declared range.
* Tabulated models, portable loading and the C11 conformance consumer now reject any interval whose positive slope has an infinite reciprocal.
* Portable model loading now raises `InvalidPortableModelDefinitionError` instead of leaking `OverflowError` for JSON integers outside the binary64 range in `format_version`, scalar fields, and coefficient arrays.
* Simulated readers now prevent deleting `rtd_type`, closing a path that let a reader's declared identity diverge from its cached generation model.
* `NoisyTemperatureReader` now stores its temperature as a float, so float-convertible inputs such as `Decimal` work at read time.
* `TemperatureSequenceReader.repeat` is now live configuration, matching `ResistanceSequenceReader`.

## 0.8.0 — 2026-08-28

### Added

* Added the public `rtd_sensor.self_heating` analysis layer with immutable current/resistance observations, two-current zero-power resistance extrapolation, model-based temperature interpretation, and retained experimental evidence.
* Added three-or-more-observation zero-power fitting with ordinary least squares, repeated-current support, residual diagnostics, extrapolation geometry, and residual-variance-scaled parameter covariance when current coordinates are treated as exact.
* Added inverse-variance weighted least squares when independent absolute resistance standard uncertainties are supplied, with normalized weights, chi-square/reduced-chi-square diagnostics, and covariance determined directly from the supplied uncertainties.
* Added York errors-in-variables fitting when every observation has both measurement-current and resistance standard uncertainty, including first-order current-to-`I²` uncertainty propagation and optional within-observation current/resistance error correlation.
* Added generalized least squares for exact-current fits with an explicit positive-definite cross-observation resistance covariance matrix, including full-covariance chi-square diagnostics and fitted-parameter covariance.
* Added first-order uncertainty propagation for the two-current extrapolation and for fitted zero-power/temperature results, retaining the full supported input or fitted-parameter covariance rather than discarding correlation terms.
* Added context-bound self-heating coefficient and reciprocal dissipation-constant calculations from fitted temperature rise versus fitted `I²R` power, together with first-order uncertainty propagation and descriptive coefficient-fit diagnostics.
* Added threshold-free zero-power extrapolation assessment with structured warnings for objective evidence limitations such as exact two-point lines, only two distinct current levels, missing repeated-current evidence, and nonpositive fitted slopes.

### Changed

* Clarified the hardware boundary throughout the public documentation: `rtd-acquire` is the companion layer when raw hardware still needs acquisition work, while a trustworthy RTD-element resistance already available from a DMM, bridge, DAQ, RTD interface, or recorded data can feed `rtd-sensor` directly.
* Extended release smoke testing to exercise the installed `rtd_sensor.self_heating` API in addition to the existing conversion, catalog, fitting, batch, and portable-model checks.

## 0.7.0 — 2026-08-21

### Added

* Added the Learn rtd-sensor GitHub Pages site, built with Zensical, with beginner-oriented lessons, detailed topical documentation, and a public API reference that is now part of the release documentation gate.
* Added explicit calibration/reference-temperature uncertainty semantics: calibration observations may retain a temperature-coordinate standard uncertainty, current least-squares fitters reject it by default, and an explicit `retain_not_used` mode preserves it as evidence without converting it into resistance weighting or pretending to perform errors-in-variables regression.
* Added immutable application-neutral `CalibrationProvenance` fit evidence for certificate identifiers, calibration dates/laboratories, reference standards, source documents, and notes without copying that provenance into the numerical or portable model.
* Added custom Callendar–Van Dusen parameter fitting with explicit fitted-parameter selection, fixed-parameter support, scaled identifiability/conditioning diagnostics, covariance transformed to the public `R0`/`A`/`B`/`C` basis, and fitted-model uncertainty propagation for CVD fit results.
* Added covariance-derived parameter standard uncertainties/correlations and chi-square/reduced-chi-square fit diagnostics when absolute resistance standard uncertainties are supplied.
* Added first-order propagation of fitted-parameter covariance into inferred temperature uncertainty for IEC 60751 `R0` and polynomial fits, using implicit inverse-model sensitivities while keeping measured-resistance uncertainty separate.
* Added first-order propagation of fitted-parameter covariance into predicted resistance standard uncertainty for IEC 60751 `R0` and polynomial fits, retaining the full covariance terms and parameter sensitivity vector.
* Added fitted-parameter covariance evidence for IEC 60751 `R0` and polynomial calibration fits, distinguishing covariance derived from supplied resistance standard uncertainties from covariance whose common residual scale must be estimated from positive residual degrees of freedom.
* Added IEC 60751 PT-385 reference-resistance fitting from calibration observations, reusing the existing calibration weighting conventions and returning a characterized `IEC60751RTDModel` with immutable fit evidence.

## 0.6.1 — 2026-08-19

### Changed

* Expanded supported Python versions from Python 3.14 only to Python 3.11 through 3.14 while retaining Python 3.14 as the primary development version.
* Updated project metadata, compatibility-targeted tooling, CI, release smoke tests, and user/learning documentation for the Python 3.11 compatibility floor.

## 0.6.0 — 2026-08-17

### Added

* Added dependency-free polynomial calibration fitting with immutable calibration observations, auditable fit evidence, optional weighting from relative weights or resistance standard uncertainties, conditioning diagnostics, and validated `PolynomialRTDModel` results.
* Added dependency-free batch temperature/resistance conversion helpers with eager ordered list results, one-pass iterable support, and fail-fast scalar-equivalent exception behavior.
* Added versioned language-neutral portable model definitions for characterized IEC 60751 PT-385, custom CVD, polynomial, and piecewise-polynomial models, with dependency-free Python serialization/reconstruction and a Draft 2020-12 schema.
* Extended `binary32_compatible` conformance to explicit characterized IEC 60751 PT-385 reference-resistance fixtures using the independent C11 float consumer, a reproducible 1,320,843-case stress study, measured error margins, fixture-scoped claims, and consolidated cross-language implementation guidance.

## 0.5.1 — 2026-08-16

### Changed

* Corrected documentation that had become inconsistent with capabilities already released in 0.5.0, including model discovery, hardware-neutral measurement composition, public exceptions, tabulated models, and conformance support.
* Improved the README with a clearer project overview and a concise summary of supported RTD characteristics and temperature ranges.
* Clarified package and citation metadata to distinguish IEC 60751 platinum RTDs from the documented nickel RTD characteristics supported by the package.
* Added clearer links to the stable language-neutral conformance contract and published conformance artifacts.

### Maintenance

* Strengthened CI and release validation to check package metadata, documentation, conformance artifacts, and built distributions more consistently before publication.

## 0.5.0 — 2026-08-16

### Added

* Added `TabulatedRTDModel` and immutable `TabulatedRTDPoint` source rows for authoritative monotonic resistance/temperature tables, with piecewise-linear interpolation, exact interval inversion, local sensitivity, provenance/precision metadata, and strict no-extrapolation range enforcement.
* Added a small public `rtd_sensor.exceptions` taxonomy for unknown built-in identities, model-selection conflicts, out-of-range conversion, and invalid custom-model configuration while preserving existing `KeyError`/`ValueError` compatibility.
* Added hardware-neutral resistance-to-temperature composition through `rtd_sensor.measurement.read_temperature_celsius()`, accepting arbitrary structural `RTDModel` objects while preserving the built-in `rtd_type` convenience and `simulation.read_temperature_celsius` compatibility import.
* Added a public hardware-neutral `rtd_sensor.measurement.ResistanceReader` structural protocol for acquisition layers that provide compensated sensor-element resistance in ohms, with the existing `simulation.ResistanceReader` import preserved as a compatibility re-export.
* Added a public read-only `rtd_sensor.catalog` API for built-in model discovery, immutable model/characteristic metadata, authoritative provenance views, and canonical-ID lookup through protocol-only adapters that keep concrete runtime models and internal registries private.
* Added conformance-v1 release integration with a generated SHA-256 manifest, machine-readable implementation-claim schema and example, deterministic versioned ZIP packaging, checksum sidecars, integrity verification, and release-checklist integration.
* Extended the independent C11 conformance consumer to construct and validate every published custom/calibrated fixture definition, reproduce all custom binary64 conversion and status vectors, and independently exercise `invalid_model` semantics for malformed CVD, polynomial, piecewise, and calibrated-reference definitions.
* Added generated custom/calibrated model conformance fixtures and paired binary64 conversion vectors covering characterized R0, custom CVD one- and two-sided intervals, an off-zero resistance-ratio crossing, polynomial and piecewise models, derived continuity adjustments, and representative `invalid_model` definitions.
* Added an empirically derived `binary32_compatible` conformance profile with independent C11 single-precision verification, including documented endpoint-rounding handling and measured error margins.
* Added an independent C11 conformance consumer and pytest driver that compile from the published characteristic/model catalogs and verify every committed built-in conversion and status vector without importing `rtd_sensor`.
* Added deterministic built-in range/error status vectors for both conversion directions, covering finite inputs just outside model boundaries, non-finite inputs, and zero/negative resistance semantics; successful vectors now also include explicit inside-boundary neighbors.
* Added deterministic binary64 reference vector sets for built-in temperature-to-resistance and resistance-to-temperature conversion, covering model boundaries, reference/branch anchors, representative operating points, and every Ni120 piecewise segment and join.
* Added deterministic generation of the conformance-v1 characteristic and model catalogs directly from the authoritative built-in RTD definitions, with committed generated JSON, schema validation, drift detection, and source-versus-derived piecewise metadata regression coverage.
* Added initial JSON Schema Draft 2020-12 definitions for conformance characteristic catalogs, model catalogs, and conversion vector sets, with schema self-validation and representative valid/invalid document coverage.
* Added a public structural `rtd_sensor.models.RTDModel` protocol covering forward and inverse resistance/temperature conversion plus local `dR/dT` and `dT/dR` sensitivity. Built-in sensor modules, public configurable models, and compatible third-party model objects can satisfy the protocol without package-specific inheritance.

### Changed

* Declared language-neutral RTD conformance contract v1 stable after the final acceptance/schema-freeze review, with the first stable artifacts produced by development version 0.5.0.dev0.
* Hardened the final conformance-v1 freeze criteria with custom-fixture characteristic cross-reference coverage, identifier-grammar consistency checks, explicit contract-status and schema-identity rules, reserved `calculation_failure` semantics, clarified C11 continuity verification scope, and a dedicated stability-declaration release checklist.
* Corrected the conformance schema for piecewise polynomial segments so a runtime-supported degree-12 segment may carry 13 coefficients including its constant term, while single-polynomial model coefficients retain their 12-item maximum.
* Hardened the authoritative built-in definition layer by normalizing nested sequence inputs to immutable tuples, deferring alias metadata until discovery semantics are defined, and replacing unchecked built-in curve casts with import-time concrete-type validation.
* Documented the implemented `RTDModel` boundary: the public structural protocol covers numerical conversion and sensitivity behavior, while valid ranges and descriptive identity/provenance remain separate discovery metadata concerns.
* Centralized immutable built-in RTD characteristic and model definitions so runtime curves and models are constructed from the same scientific metadata that future conformance artifacts and discovery APIs can consume. Source coefficients and piecewise continuity authorization remain explicit, while runtime-derived continuity adjustments are kept separate.
* Centralized the full RTD model protocol and the existing narrower `uncertainty.RTDUncertaintyModel` contract so every `RTDModel` is uncertainty-compatible without requiring existing uncertainty-only third-party implementations to add unused methods.
* Updated internal simulation model annotations to depend on the shared structural model protocol rather than the private concrete built-in model class.

## 0.4.0 — 2026-08-10

### Added

* Added IEC 60751 Pt500 resistance-to-temperature and temperature-to-resistance conversion using the shared PT-385 curve with `R0 = 500 Ω`.
* Added independently sourced Pt500 reference-value tests using the UST Umweltsensortechnik Pt500 resistance table, plus round-trip, boundary, scaling, simulation, and uncertainty-propagation coverage.
* Added built-in Ni1000 6178/6180 ppm/K conversion for the former DIN 43760 nickel characteristic, including analytical sensitivity, -60 °C through 250 °C range validation, simulation support, and independently sourced resistance-table tests.
* Added built-in Ni1000 TK5000 / 5000 ppm/K conversion as a characteristic distinct from the former-DIN 6180 Ni1000 model, with analytical sensitivity, simulation support, and independent E+E resistance-table tests.
* Added built-in North American Ni120 / 6720 ppm/K conversion using Minco's twelve-segment nickel characteristic, with auditable continuity stitching, simulation and uncertainty support, and independent Pyromation R/T tests.
* Added a public `PolynomialRTDModel` for traceable single-polynomial RTD characteristics with an explicit reference resistance, reference temperature, declared range, coefficient provenance, analytical sensitivity, and dependency-free inverse conversion.
* Added public `PiecewisePolynomialRTDModel` and `PiecewisePolynomialSegment` infrastructure for traceable multi-interval RTD characteristics, including analytical segment validation, bounded inversion, deterministic boundary sensitivity, and explicit auditable continuity stitching for rounded source equations.
* Added polynomial curve validation that checks finite positive resistance and locates analytical-slope extrema so non-monotonic regions cannot hide between arbitrary sampling points.
* Added `docs/ROADMAP.md` to preserve planned additional nickel, Cu10/Cu100, tabulated-characteristic, calibration-fitting, and other future RTD work.

### Changed

* Renamed the PyPI distribution and repository from `pt100-core` to `rtd-sensor` and the Python import package from `rtd` to `rtd_sensor`. Version 0.4.0 intentionally does not ship an `rtd` compatibility package; applications migrating from 0.3.x must update their imports.
* Generalized simulation model identity around one immutable built-in RTD registry, with discoverable supported identities and registry-driven mismatch/immutability regression coverage that expands automatically as new built-in characteristics are added. `simulation.RTDType` is now a string alias backed by strict runtime registry validation instead of a separately maintained closed `Literal[...]` union.
* Generalized the internal RTD scaling model from a hard-coded 0 °C resistance assumption to an explicit curve reference resistance/temperature while preserving the established Pt100/Pt500/Pt1000 and CVD model behavior.

### Fixed

* Fixed custom Callendar-Van Dusen models so coefficient-shape validation and inversion honor exactly the caller-declared validity interval rather than silently widening one-sided calibration ranges to include the 0 °C `R0` reference point.
* Hardened the built-in RTD identity registry with regression coverage for immutability, duplicate registration, invalid/whitespace identities, and clean type errors for non-string identities.

## 0.3.0 — 2026-08-09

### Added

* Public `IEC60751RTDModel` for individually characterized `R0` values and declared temperature ranges on the standard IEC 60751 PT-385 curve.
* Public `CallendarVanDusenRTDModel` for traceable user-supplied `R0`, `A`, `B`, and optional `C` coefficient sets with explicit validity ranges and curve-shape validation.
* IEC 60751:2022 tolerance calculations for standard thermometer classes AA/A/B/C and bare platinum-resistor W/F classes, with construction-specific validity ranges.
* GUM-style measurement-uncertainty primitives for bounded Type B conversions, independent root-sum-square combination, expanded uncertainty, and exact analytical RTD sensitivity.
* Structured RTD resistance-to-temperature uncertainty propagation and named independent-component temperature uncertainty budgets with optional coverage-factor reporting and provenance metadata.

### Changed

* Public physical/numerical inputs now reject Boolean values instead of silently coercing `True`/`False` to `1.0`/`0.0`.
* Public modules no longer expose imported internal RTD model/curve singletons as accidental module attributes; supported public exports remain unchanged.

### Fixed

* Model-aware simulation readers now reject conflicting explicit RTD-type overrides, preventing a Pt1000 resistance stream from being silently interpreted with the Pt100 model (or vice versa).
* Built-in simulation readers keep their RTD identity read-only after construction so their declared `rtd_type` cannot diverge from the model cached during initialization.
* Exact model-boundary resistance round trips no longer fail when floating-point `R0 × ratio` followed by `R / R0` lands one representable value outside the normalized curve boundary.
* Positive-temperature CVD inversion now uses a numerically stable quadratic form to reduce cancellation near resistance-ratio boundaries.

## 0.2.0 — 2026-08-09

### Added

* IEC 60751 Pt1000 resistance-to-Celsius and Celsius-to-resistance conversion.
* Independently sourced Pt1000 reference-value tests covering the standardized range.
* Shared internal RTD curve and model infrastructure for verified RTD variants.
* Model-aware simulation for Pt100 and Pt1000 while preserving Pt100 as the default.

### Changed

* Development workflow migrated to uv with a locked Python 3.14 environment.
* Project metadata and documentation now describe both supported RTD models.

## 0.1.0 — 2026-08-04

Initial release.

### Added

* IEC 60751 PT-385 Pt100 resistance-to-Celsius conversion.
* Celsius-to-resistance conversion for simulation and testing.
* Support for the standard -200 °C through 850 °C range.
* Input validation for non-finite, invalid, and out-of-range values.
* Analytic positive-temperature conversion and bounded numerical inversion below 0 °C.
* Independent reference-value tests based on the Fluke PT100 table generator.
* Exact boundary, round-trip, monotonicity, and invalid-input tests.
* Fixed resistance simulation.
* Finite and repeating resistance sequences.
* Temperature-defined simulation sequences.
* Reproducible Gaussian-noise simulation.
* Public `rtd.pt100` and `rtd.simulation` APIs.
* Python 3.14 support.
* GitHub Actions continuous integration.
* Mozilla Public License 2.0.
