---
title: Tabulated RTD models
description: Preserve an authoritative resistance-temperature table with TabulatedRTDModel and monotonic piecewise-linear interpolation.
---

# Tabulated RTD models

Use `TabulatedRTDModel` when the authoritative RTD source is a
**resistance-temperature table** and you want to preserve those source points
rather than fit a new equation through them.

**Available since:** rtd-sensor 0.5.0.

## Example

```python
from rtd_sensor.models import TabulatedRTDModel, TabulatedRTDPoint

example = TabulatedRTDModel(
    points=(
        TabulatedRTDPoint(temperature_c=0.0, resistance_ohms=100.0),
        TabulatedRTDPoint(temperature_c=50.0, resistance_ohms=119.4),
        TabulatedRTDPoint(temperature_c=100.0, resistance_ohms=138.5),
    ),
    name="Illustrative table-backed RTD",
    table_source="Example only — not a real sensor table",
    source_precision="temperature 0.1 °C; resistance 0.1 Ω",
)

assert example.celsius_to_resistance(75.0) == 128.95
```

## Interpolation behavior

The model uses **piecewise-linear interpolation** between adjacent source rows.
That choice is deliberate:

- every supplied source point is retained exactly;
- a strictly monotonic table cannot overshoot between rows;
- no fitted curvature is invented; and
- each interval has an exact linear inverse.

## Source requirements

Points must be ordered with strictly increasing temperature and strictly
increasing resistance. A non-monotonic table cannot provide one unambiguous
resistance-to-temperature inverse and is rejected.
Every interval must also have a finite positive slope and a finite positive
reciprocal. An extremely small positive slope can make `dT/dR` overflow.

## No extrapolation

The first and last source rows define the complete model range. Temperatures or
resistances outside that table raise `RTDOutOfRangeError`.

## Sensitivity at a source point

Inside an interval, sensitivity is simply that interval's slope. At an interior
source point, the model uses the interval on the point's right; at the final
point it uses the last interval. This deterministic one-sided rule matters when
adjacent intervals have different slopes.

## Source precision

`source_precision` is optional provenance text. If a table was printed to
0.1 Ω, interpolation may numerically produce more digits, but those extra digits
do not create extra scientific precision.

## Save and reload a table

**Target release 0.9.0 · Unreleased**

Use [portable model definitions](portable-definitions.md) to save the ordered
rows and linear interpolation rule. Continuing with the illustrative table above,
choose which source notes to share and check the result after a JSON round trip.

```python
import json

from rtd_sensor import portable

artifact = portable.model_to_portable_definition(
    example,
    metadata={
        "table_source": example.table_source,
        "source_precision": example.source_precision,
    },
)
encoded = json.dumps(artifact, allow_nan=False)
loaded = portable.model_from_portable_definition(json.loads(encoded))

assert isinstance(loaded.model, TabulatedRTDModel)
assert loaded.model.points == example.points
assert loaded.model.resistance_to_celsius(119.4) == 50.0
assert loaded.metadata["source_precision"] == example.source_precision
```

The notes stay in `loaded.metadata`. The reconstructed model derives its
range and sensitivities from the rows alone. Keep the original source document
for its stated precision and the conditions under which the table applies.

## Related features

- [Tabulated model checks for independent implementations](../../advanced/conformance-artifacts.md#tabulated-model-checks)
- [Polynomial models](polynomial.md)
- [Piecewise polynomial models](piecewise-polynomial.md)
- [Choosing a model](../using/choosing-model.md)
