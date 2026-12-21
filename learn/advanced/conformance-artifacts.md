---
title: Conformance artifacts
description: Learn how rtd-sensor's versioned conformance catalogs, schemas, vectors, manifests, and release bundles are intended to be consumed.
---

# Conformance artifacts

The repository's `conformance/v1/` tree contains language-neutral artifacts that
independent implementations can consume during development, testing, code
generation, or CI.

Examples include model and characteristic catalogs, fixtures, schemas, and the
manifest that records released artifact integrity.

## Do not import Python internals as the contract

A non-Python implementation should consume released conformance artifacts and
the published specification rather than reverse-engineering private Python
classes or constants.

That protects the implementation from internal refactoring and keeps the
scientific contract explicit.

## Tabulated model checks

**Target release 0.9.0 · Unreleased**

To check a [table-backed implementation](../documentation/custom-models/tabulated.md),
start with `tabulated-fixtures.json` and the `tabulated-*.json` files in
`vectors/`. The tables are synthetic. Their `fixture_id` values identify test
cases only.

1. Validate each ordered table against its `expected_status`. Skip conversions
   for tables marked `invalid_model`.
2. For the conversion direction you support, run both successful cases and
   status cases. Reproduce source rows exactly. Between rows use the published
   tolerance. Even one binary64 step outside the endpoints is out of range.
3. If your implementation reports local sensitivity, check both slopes at the
   listed temperatures. At 0 °C in `tabulated_uneven`, use the interval from
   0 °C to 30 °C. Its slope is `(111.9 − 100) / 30`, about 0.397 Ω/°C.
   The reciprocal is about 2.52 °C/Ω.

The table's stated resolution of 0.1 Ω does not require rounding interpolated
results to 0.1 Ω. The [independent C11 implementation](c11.md) checks the
`binary64_reference` profile. Table sensitivities are supplemental checks.
Only the conversion directions are separately claimable.

## Runtime JSON is not required

The artifacts are JSON-friendly because that is useful for interchange and
testing. An MCU does not need a JSON parser at runtime. Build tooling can read
artifacts and generate static C/C++ data, or tests can use them entirely off
target.

## Released artifacts matter

Each release checks the manifest and the files against the expected
inventory for that release. A bundle can have matching checksums for every
listed file and still lack a required schema. When vendoring a bundle,
check its contents against the layout at the corresponding release tag
and verify the listed sizes and checksums.

## Exact files

Browse the canonical tree in
[`conformance/`](https://github.com/GregRR/rtd-sensor/tree/main/conformance) and
read the exact contract in
[`docs/CONFORMANCE.md`](https://github.com/GregRR/rtd-sensor/blob/main/docs/CONFORMANCE.md).
