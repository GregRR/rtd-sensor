---
title: portable API
description: Quick API reference for rtd_sensor.portable model definition serialization and reconstruction.
---

# `rtd_sensor.portable`

The portable-model API was **introduced in rtd-sensor 0.6.0**.

## `PortableRTDModel`

**Introduced in:** rtd-sensor 0.6.0

A public type alias covering the model families supported by portable format
version 1: `IEC60751RTDModel`, `CallendarVanDusenRTDModel`,
`PolynomialRTDModel`, `PiecewisePolynomialRTDModel`, and `TabulatedRTDModel`.

**Target release 0.9.0 · Unreleased** adds `TabulatedRTDModel`. The
[table round trip](../documentation/custom-models/tabulated.md#save-and-reload-a-table)
shows how to include source notes explicitly.

## `model_to_portable_definition`

**Introduced in:** rtd-sensor 0.6.0

```text
model_to_portable_definition(
    model: PortableRTDModel,
    *,
    metadata: Mapping[str, object] | None = None,
) -> dict[str, object]
```

Pass an instance of one of the five concrete classes listed above.
The serializer raises `TypeError` for subclasses and other unsupported
types. Format version 1 cannot reconstruct Python method overrides.

For a table, `definition` contains `points` in source order and
`interpolation_method="linear"`. Pass any `table_source` or `source_precision`
notes you want to share in `metadata`.

## `model_from_portable_definition`

**Introduced in:** rtd-sensor 0.6.0

```text
model_from_portable_definition(
    artifact: Mapping[str, object],
) -> PortableModelDefinition
```

Validates and reconstructs a supported model. Invalid or unsupported artifacts
raise `InvalidPortableModelDefinitionError`.

## `PortableModelDefinition`

**Introduced in:** rtd-sensor 0.6.0

```text
PortableModelDefinition(
    model: PortableRTDModel,
    metadata: dict[str, object],
)
```

See [Portable model definitions](../documentation/custom-models/portable-definitions.md).
