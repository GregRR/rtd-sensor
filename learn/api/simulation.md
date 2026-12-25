---
title: simulation API
description: Quick API reference for rtd_sensor.simulation readers, built-in RTD identity selection, compatibility imports, and version history.
---

# `rtd_sensor.simulation`

The simulation API began in project release 0.1.0 under `pt100-core` / `rtd`.
The current `rtd_sensor.simulation` import path began with rtd-sensor 0.4.0.

## `RTDType`

**Introduced in:** project release 0.2.0 (`pt100-core`); current
`rtd_sensor.simulation` path since 0.4.0.

**Changed in:** rtd-sensor 0.4.0 — generalized from a closed `Literal[...]`
union to a string alias backed by runtime built-in-model validation.

RTD model identity is spelled as a string alias:

```text
RTDType = str
```

## `SUPPORTED_RTD_TYPES`

**Introduced in:** rtd-sensor 0.4.0

Public built-in identities are available from:

```text
SUPPORTED_RTD_TYPES: tuple[RTDType, ...]
```

Pt100 is the default `rtd_type` for simulation readers.

## Reader settings

**Changed in 0.9.0** — Sequence data and the random seed are read-only after
construction. Numeric settings that can change use the same validation as the
constructor. The constructor signatures are unchanged.

| Reader | Read-only settings | Adjustable settings |
| --- | --- | --- |
| `FixedResistanceReader` | `rtd_type` | `resistance_ohms` |
| `ResistanceSequenceReader` | `rtd_type`, `readings_ohms` | `repeat` |
| `TemperatureSequenceReader` | `rtd_type`, `temperatures_c` | `repeat` |
| `NoisyTemperatureReader` | `rtd_type`, `seed` | `temperature_c`, `noise_standard_deviation_c` |

Assigning a read-only setting or deleting a public setting raises
`AttributeError`. Use a new reader to change a read-only setting. Rejected
updates leave the previous value and the stream position intact.

## `FixedResistanceReader`

**Introduced in:** project release 0.1.0 (`pt100-core`); current
`rtd_sensor.simulation` path since 0.4.0.

```text
FixedResistanceReader(
    resistance_ohms: float,
    rtd_type: str = "pt100",
)
```

Assign a new `resistance_ohms` to change subsequent readings. The selected
RTD model must accept the resistance.

## `ResistanceSequenceReader`

**Introduced in:** project release 0.1.0 (`pt100-core`); current
`rtd_sensor.simulation` path since 0.4.0.

```text
ResistanceSequenceReader(
    readings_ohms: Sequence[float],
    repeat: bool = False,
    rtd_type: str = "pt100",
)
```

Both sequence readers store their inputs as immutable tuples of floats.
Changing `repeat` preserves the current position. When exhausted,
`read_resistance_ohms()` restarts at the first entry if `repeat` is true
and raises `StopIteration` otherwise.

## `TemperatureSequenceReader`

**Introduced in:** project release 0.1.0 (`pt100-core`); current
`rtd_sensor.simulation` path since 0.4.0.

```text
TemperatureSequenceReader(
    temperatures_c: Sequence[float],
    repeat: bool = False,
    rtd_type: str = "pt100",
)
```

## `NoisyTemperatureReader`

**Introduced in:** project release 0.1.0 (`pt100-core`); current
`rtd_sensor.simulation` path since 0.4.0.

```text
NoisyTemperatureReader(
    temperature_c: float,
    noise_standard_deviation_c: float = 0.05,
    seed: int | None = None,
    rtd_type: str = "pt100",
)
```

Gaussian noise is applied in the temperature domain before conversion to ideal
RTD resistance. The mean `temperature_c` must lie within the selected model's
range. The standard deviation must be finite and nonnegative. Changing either
setting preserves the random stream. A sample outside the model range raises
`RTDOutOfRangeError` and consumes that draw.

## Compatibility re-exports

`ResistanceReader` and `read_temperature_celsius` originated in the simulation
API in project release 0.1.0. Since rtd-sensor 0.5.0, the canonical
hardware-neutral definitions live in `rtd_sensor.measurement`, and
`rtd_sensor.simulation` preserves them as compatibility re-exports.

See [Simulation readers](../documentation/simulation-testing/simulation.md).
