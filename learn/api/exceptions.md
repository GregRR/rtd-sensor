---
title: exceptions API
description: Quick API reference for rtd-sensor public exceptions, inheritance, and introduction versions.
---

# `rtd_sensor.exceptions`

The public exception taxonomy began in **rtd-sensor 0.5.0**, was extended in
0.6.0 for fitting and portable-model failures, and adds experiment-design
failures in 0.9.0.

```text
RTDError(Exception)
├── RTDOutOfRangeError(ValueError)
├── InvalidPortableModelDefinitionError(ValueError)
├── InvalidRTDModelError(ValueError)
├── RTDExperimentDesignError(ValueError)
│   ├── RTDExperimentDesignLimitError
│   └── RTDNoAdmissibleDesignError
├── RTDFitError(ValueError)
├── RTDModelSelectionError(ValueError)
└── UnknownRTDModelError(KeyError)
```

| Exception | Introduced in |
| --- | --- |
| `RTDError` | rtd-sensor 0.5.0 |
| `RTDOutOfRangeError` | rtd-sensor 0.5.0 |
| `UnknownRTDModelError` | rtd-sensor 0.5.0 |
| `InvalidRTDModelError` | rtd-sensor 0.5.0 |
| `RTDModelSelectionError` | rtd-sensor 0.5.0 |
| `InvalidPortableModelDefinitionError` | rtd-sensor 0.6.0 |
| `RTDFitError` | rtd-sensor 0.6.0 |
| `RTDExperimentDesignError` | rtd-sensor 0.9.0 |
| `RTDExperimentDesignLimitError` | rtd-sensor 0.9.0 |
| `RTDNoAdmissibleDesignError` | rtd-sensor 0.9.0 |

[Complete-design planning](experiment-design.md#errors) distinguishes a search
that exceeds the implementation limit from a completed search in which every
design failed the numerical checks. Catch `RTDExperimentDesignError` for both.

Use `RTDError` to catch package-owned RTD domain failures broadly while leaving
unrelated acquisition/hardware exceptions untouched.

See [Error handling](../documentation/integration/error-handling.md).
