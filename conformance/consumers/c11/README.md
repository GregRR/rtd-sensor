# Independent C11 conformance consumer

This directory contains a deliberately small C11 implementation used to verify
that the published `rtd-sensor` conformance artifacts are sufficient for an
implementation that does not depend on Python internals.

The consumer is **not** the embedded RTD library promised by any downstream
project, and it is not part of the Python package's runtime API. Its purpose is
to exercise the public conformance contract from another language.

The implementation:

- accepts characteristic, model, and custom-fixture data supplied from the
  committed conformance artifacts;
- supports three normalized curve kinds and direct tables in ohms;
- validates the published custom fixture definitions independently, including
  their `invalid_model` expectations;
- uses Horner polynomial evaluation;
- uses bounded global bisection for normalized curves and direct linear
  inversion for tables; and
- returns the language-neutral conformance status vocabulary defined by
  `docs/CONFORMANCE.md`.

The table runner calls `rtd_validate_table` once before evaluating immutable
rows. `rtd_table_evaluate` uses binary search on the requested coordinate.
At an interior knot the right interval determines both slopes. At the upper
endpoint, conversion returns the stored value directly. For the two-point
fixture, evaluating `0.1 + ((31.7 - 0.1) / 25) * 25` in binary64 with a
rounded product misses 31.7 by one representable step. The exact-row
checks catch that error even though it falls within the interpolation tolerance.

The pytest driver in `tests/test_c_conformance_consumer.py` reads only the
committed JSON artifacts when constructing the C test data. It compiles this
consumer with an available C compiler and runs the complete published built-in
conversion/status vector sets plus the custom binary64 fixture vectors. The
custom runner also validates every fixture definition before attempting the
conversion cases. A separate float runner executes only the characterized-R0
fixture subset using `binary32_compatible` acceptance, and
`characterized_r0_study.c` independently stress-tests the published tolerance.

Run the consumer verification directly with:

```bash
uv run --locked pytest tests/test_c_conformance_consumer.py -v
```

The float consumer covers the empirically studied built-in profile and the
explicit characterized PT-385 reference-resistance fixture subset. Arbitrary
custom CVD, polynomial, and piecewise coefficients are not implicitly granted
`binary32_compatible` acceptance. See `BINARY32.md` and
`BINARY32_CHARACTERIZED_R0.md` for the measured error envelopes and scope.

If no C compiler is available, the test is skipped. Project CI environments
intended to verify cross-language conformance should provide a C compiler so
this test is executed rather than skipped.

## Binary64 endpoint rounding

The inverse checks the input resistance against the forward values at the
model's own temperature limits before starting bisection. A one-ULP shift
in either limit can change the returned status. The v1 output tolerance
applies only after the operation succeeds.

For example, at −200 °C the published Pt100 input is
`18.520079999999997` Ω. On Apple Clang 21 for arm64, fused multiply-add
instructions produced a minimum of `18.52008` Ω, one representable double
higher. The inverse rejected the published input as `out_of_range_low`.
The opposite shift at 500 °C for the 502.5 Ω fixture caused
`out_of_range_high`. Adding an epsilon to the range checks would also
admit resistances outside the model's declared range.

Fused multiply-add rounds once and can improve local accuracy. This
verification consumer needs reproducible rounding where products enter the
resistance ratio. `rounded_product` stores the product in a local
`volatile double` before the addition, preserving a separate rounding step
even when the compiler can fuse operations across statements. This adds a
store and load at those points. It applies to the Callendar–Van Dusen terms,
Horner steps for both polynomial families, and the final product before
adding the global polynomial's constant term. Validation, forward conversion
and inverse limits share the same ratio evaluators.

The tests assume binary64 `double` and round-to-nearest arithmetic. They run
the default C11 build and probe compiler support for `-ffp-contract=off`,
`on` and `fast`. [Clang's contraction modes](https://clang.llvm.org/docs/UsersManual.html#cmdoption-ffp-contract)
include cross-statement fusion under `fast`. [GCC documents limits on
pragma support](https://gcc.gnu.org/onlinedocs/gcc/Floating-point-implementation.html).
The consumer requires no compiler-specific pragma or flag. These checks do
not enable `-ffast-math`, which can also change handling of non-finite inputs.

For each published minimum and maximum, the test driver checks exact forward
and inverse endpoint values. It uses `nextafter` on the published resistance
to check that the nearest interior value succeeds and the nearest exterior
value returns the correct range status. Using the published resistance keeps
the test independent of the consumer's computed limits. These stricter local
regressions leave the [v1 interoperability rules](../../../docs/CONFORMANCE.md#numerical-acceptance)
and the separate binary32 profiles unchanged.
