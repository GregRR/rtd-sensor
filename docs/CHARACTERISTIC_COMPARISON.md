# Can observations distinguish RTD characteristics?

**0.9.0 decision · Public characteristic-comparison API deferred until after 1.0**

The [Playground experiment](../learn/experiments/compare-curves.md) and
[validation corpus](../tests/test_playground_comparison.py) remain available.
The comparison function stays in the downloadable example, outside the
supported `rtd_sensor` API.

## What the experiment answers

Given independent reference temperatures, observed element resistances,
a finite list of built-in model IDs and a common absolute limit in ohms,
which **fixed nominal models** stay inside the limit on every observation?

A model combines a characteristic with a resistance scale. The distinction
matters in both directions. Pt100, Pt500 and Pt1000 share `iec60751_pt385`
but have different scales. Pt1000, Ni1000 and Ni1000 TK5000 share 1000 Ω at
0 °C but have different characteristics. The [catalog](../learn/api/catalog.md)
provides both IDs. A reference temperature inferred from the very resistance
and candidate under test would make the check circular.

[Schneider Electric FA282624](https://www.se.com/be/fr/faqs/FA282624/)
documents a practical case where a controller supports one of the two nickel
curves. Candidate IDs must be explicit. A label such as “Ni1000” on a
device does not establish which curve its maker intended.

## Prototype rules

The [downloadable Python script](../learn/experiments/compare_curves.py)
uses the existing catalog and forward conversions. It has no model-selection
side effects.

- Supply at least one finite `(temperature_c, resistance_ohms)` pair with
  positive resistance, at least two distinct catalog IDs and a finite
  nonnegative `limit_ohms`. Invalid inputs fail the entire call. Repeated
  observations remain visible.
- For each model `m` and pair `i`, keep the prediction and signed residual
  `e_i = R_i − R_m(T_i)`. Score a fully evaluated candidate by
  `max_i |e_i|` in ohms. This is the smallest uniform absolute limit under
  which every row passes. One outlier can dominate. Repetition cannot
  dilute a discrepancy.
- Check `score <= limit_ohms` on unrounded values. Order rows by score then
  catalog ID for reproducible display. Preserve all qualifying IDs, even
  when scores differ. No qualifying candidate, one qualifying candidate
  and multiple qualifying candidates are distinct outcomes. Even a single
  qualifying model says nothing about unlisted alternatives.
- A temperature outside a model's range leaves that row's prediction and
  residual unavailable. Preserve the other rows, withhold the candidate's
  score, and mark the overall comparison incomplete. A range failure is
  evidence that the model cannot cover this experiment. It does not establish
  that its physical sensor is absent.
- No offset, scale, uncertainty, lead resistance, self-heating or sample
  independence is inferred. The illustrative limits are project choices.
  A caller would need a defensible purpose for a real acceptance limit.

## Validation corpus

Run `uv run --locked pytest tests/test_playground_comparison.py`. The
expectations below are independent of candidate ordering. Unless stated
otherwise the candidates are `pt1000`, `ni1000` and `ni1000_tk5000`, with a
0.10 Ω limit. Temperature is in °C and resistance in Ω.

| Evidence | Expected result |
|---|---|
| (0, 1000), even with zero limit | All three tie exactly. |
| (0.1, 1000.44) | TK5000 is closest. Pt1000 also passes. At limits 0.01 and 0.11, one and three pass respectively. |
| (0, 1000) plus (50, 1194.0), (50, 1291.1) or (50, 1234.98) in separate trials | Only Pt1000, former-DIN Ni1000 or TK5000 respectively. |
| (0, 999.98), (20, 1090.69), (20, 1090.62), (50, 1235.01) | Deterministic positive and negative perturbations leave TK5000 within 0.03652 Ω. Both 20 °C rows count. |
| Replace 1090.69 by 1091.0 | All fail. The smallest maximum error is about 0.34652 Ω. |
| Assert former-DIN Ni1000 at (50, 1234.98), omit TK5000 | Residual −56.07 Ω for the assertion. Even the closer Pt1000 fails. |
| (0, 1000) plus (300, 2120.5) | Both nickel models lack coverage. Pt1000 passes its rows. Overall incomplete. |
| (851, 4000) | No model covers the point. Incomplete even with a very large limit. |
| (0, 500), candidates Pt100/500/1000 | Only Pt500 passes, although all have the same characteristic. |
| Empty, nonfinite, nonpositive resistance, Boolean, duplicate ID or unknown ID inputs | Explicit error. No partial ranking. |

The three independent 50 °C reference values come from the
[Italcoppie Pt1000 chart, p. 2](https://www.italcoppie.com/wp-content/uploads/2022/08/Pt1000-Resistance-Chart-A4.pdf),
[TE Ni1000SOT table, p. 4](https://www.farnell.com/datasheets/2301873.pdf)
and [E+E TK5000 table, p. 1](https://www.epluse.com/fileadmin/data/product/r-t_characteristics/R_T_Characteristics_Ni1000_TK5000.pdf).
The published decimal precision limits these cross-checks. The perturbations
are synthetic stress cases. They provide no estimate of field error rates.

## Two reasons to keep the scope narrow

### Unknown reference resistance

For a normalized shape `f_m(T)`, write `R = R0 f_m(T)`. With a single positive
observation and an unrestricted positive scale, every in-range candidate
with `f_m(T) > 0` can reproduce the reading by setting `R0 = R / f_m(T)`.
At (50, 1234.98), the implied scales are about 1034.35 Ω for Pt1000,
956.57 Ω for former-DIN nickel and 1000.002 Ω for TK5000. The data at that
temperature alone cannot reject a shape when the scale is unconstrained.

A second example needs only a small shift. Generate one observation at 0.1 °C
with `IEC60751RTDModel(r0_ohms=1000.05)`. Its resistance is approximately
1000.440844 Ω. Only the nominal **nickel TK5000** model passes a 0.01 Ω
limit. Adding the platinum model's actual 0 °C value makes all three fail.
This is a reproducible counterexample to treating a unique match as identity.

If the intended question permits a bounded unknown scale, a separate
experiment could intersect the allowed `R0` interval with
`[(R_i − L) / f_m(T_i), (R_i + L) / f_m(T_i)]` for each observation and
absolute limit `L`. That changes the scientific question. It would require
an explicit scale constraint, a decision on additive offsets, and validation
against independent data before any promotion.

### Measurement uncertainty

For a fixed differentiable curve and `e = R − R_m(T)`, the sensitivity
coefficients of the difference are `1` and `−s`, with `s = dR_m/dT`.
Applying [NIST TN 1297 Appendix A](https://www.nist.gov/pml/nist-technical-note-1297/nist-tn-1297-appendix-law-propagation-uncertainty)
gives the first-order expression

```text
u²(e) ≈ u²(R) + s² u²(T) − 2 s cov(R,T)
```

For the close case (0.1, 1000.44), take illustrative standard uncertainties
`u(R) = 0.01 Ω`, `u(T) = 0.02 °C` and zero covariance. The regression test
uses `hypot(u(R), s u(T))` for this independent-input example.

| Candidate | Residual Ω | Residual / u(R) | Residual / u(e) |
|---|---:|---:|---:|
| Pt1000 | +0.04918 | +4.918 | +0.624 |
| Former-DIN Ni1000 | −0.10857 | −10.857 | −0.985 |
| TK5000 | −0.00275 | −0.275 | −0.031 |

Temperature uncertainty changes the interpretation materially. These ratios
are illustrative diagnostics. They provide neither probabilities nor a
multi-observation acceptance rule. Shared reference errors can correlate
rows. Predictions for a common observation also share measurement errors.
A calibrated model can have parameter uncertainty and covariance with the
observations used to fit it. A nominal curve alone supplies none of that
evidence. [VIM 2.47](https://jcgm.bipm.org/vim/en/2.47.html) concerns
compatibility of measurement results and the uncertainty of their difference.
The fixed-limit exercise makes a narrower numerical comparison.

## Promotion decision

| ROADMAP criterion | Assessment |
|---|---|
| Scientific validity | Demonstrated for comparisons against fixed nominal models under a stated bound. Free-scale characteristic inference remains unresolved. |
| Stable result meanings | Open. The evidence distinguishes fixed model IDs, while the proposed capability refers to characteristics. The counterexamples show the distinction changes the answer. |
| Small useful interface | Plausible for `compare(observations, candidate_ids, *, limit_ohms)`. The experiment needs no automatic fitting or model switching. |
| Value outside the Playground | Three workflows are credible. Check a controller's configured curve against supplier rows, audit a recorded calibration against its asserted model, or compare an independent implementation's exported observations with catalog predictions. Existing conformance vectors remain authoritative for conformance claims. |
| Bounded pre-1.0 commitment | Bounded for fixed catalog models. A broader commitment would leave the treatment of reference scale unresolved. |

The [roadmap](ROADMAP.md#characteristic-compatibility-and-identifiability-promotion-gate)
required all five criteria for promotion. The experiment gives a clear answer
for fixed nominal models. In the [reference-resistance example](#unknown-reference-resistance),
only a nickel model passes the limit for a simulated platinum sensor. That
result shows why a public API would need to specify what a match means and
how it treats reference resistance. Criteria 2 and 5 remain unresolved.
An uncertainty-aware API was optional.

After 1.0, a future review can consider whether checking fixed nominal models
alone warrants a supported API. Comparing curve shapes with an unknown
reference resistance would require separate assumptions and validation.
