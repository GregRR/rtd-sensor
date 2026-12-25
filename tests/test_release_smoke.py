# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Public API checks shared by pytest and the isolated release installations.

Keep this file runnable with just the standard library and the installed
distribution. The release workflow invokes it directly with python -I.
"""

import importlib.metadata
import importlib.util
import json
import math
import os
import sys
from pathlib import Path

import rtd_sensor
from rtd_sensor import batch, catalog, fitting, models, portable, pt100, self_heating
from rtd_sensor import experiment_design as ed


def _verify_installation() -> None:
    expected_python = tuple(
        int(part) for part in os.environ["SMOKE_PYTHON_VERSION"].split(".")
    )
    if sys.version_info[:2] != expected_python:
        raise SystemExit(f"Python {sys.version_info[:2]}, expected {expected_python}")
    expected_version = os.environ["RELEASE_TAG"].removeprefix("v")
    distribution = importlib.metadata.distribution("rtd-sensor")
    if distribution.version != expected_version:
        raise SystemExit(
            f"Installed version {distribution.version} differs from {expected_version}"
        )
    if "Typing :: Typed" not in distribution.metadata.get_all("Classifier", []):
        raise SystemExit("Installed distribution lacks the Typing :: Typed classifier")
    installed = Path(str(distribution.locate_file("rtd_sensor/__init__.py"))).resolve()
    if installed != Path(rtd_sensor.__file__).resolve() or not installed.is_relative_to(
        Path(sys.prefix).resolve()
    ):
        raise SystemExit(f"Unexpected package path: {rtd_sensor.__file__}")
    if importlib.util.find_spec("rtd") is not None:
        raise SystemExit("Legacy rtd import package is unexpectedly present")


def test_inline_typing_marker() -> None:
    marker = Path(rtd_sensor.__file__).with_name("py.typed")
    assert marker.is_file() and marker.read_bytes() == b""


def test_public_api_smoke() -> None:
    assert rtd_sensor.catalog is catalog
    assert "pt100" in catalog.supported_models()
    assert math.isclose(pt100.resistance_to_celsius(100.0), 0.0, abs_tol=1e-12)
    assert batch.celsius_to_resistance(pt100, [0.0]) == [100.0]

    observations = (
        fitting.CalibrationObservation(0.0, 100.0),
        fitting.CalibrationObservation(50.0, 120.0),
        fitting.CalibrationObservation(100.0, 140.0),
    )
    fit = fitting.fit_polynomial(observations, degree=1)
    artifact = portable.model_to_portable_definition(fit.model)
    loaded = portable.model_from_portable_definition(artifact)
    assert math.isclose(
        loaded.model.celsius_to_resistance(50.0), 120.0, rel_tol=0, abs_tol=1e-9
    )

    low = self_heating.SelfHeatingObservation(0.001, 100.001)
    high = self_heating.SelfHeatingObservation(0.002, 100.004)
    zero_power = self_heating.extrapolate_zero_power_resistance(low, high)
    assert math.isclose(
        zero_power.zero_power_resistance_ohms, 100.0, rel_tol=0, abs_tol=1e-12
    )


def test_portable_table_and_calibration_planning() -> None:
    # Synthetic unit sensitivity makes the linear-design scores analytical.
    points = tuple(
        models.TabulatedRTDPoint(temperature_c=t, resistance_ohms=100 + t)
        for t in (-1, 0, 1)
    )
    table = models.TabulatedRTDModel(points=points)
    artifact = portable.model_to_portable_definition(table, metadata={"source": "demo"})
    assert artifact["model_kind"] == "tabulated"
    loaded = portable.model_from_portable_definition(
        json.loads(json.dumps(artifact, allow_nan=False))
    )
    model = loaded.model
    assert isinstance(model, models.TabulatedRTDModel)
    assert model.points == points
    assert loaded.metadata == {"source": "demo"}
    assert model.celsius_to_resistance(0.5) == 100.5
    assert model.resistance_to_celsius(99.5) == -0.5

    request = ed.PolynomialDesignRequest(
        candidates=ed.candidate_grid(-1, 1, spacing_c=1, standard_uncertainty_ohms=1),
        degree=1,
        repeat_policy="repeats_allowed",
        fitted_minimum_temperature_c=-1,
        fitted_maximum_temperature_c=1,
        nominal_minimum_temperature_c=-1,
        nominal_maximum_temperature_c=1,
        priority_intervals=[ed.OperatingPriorityInterval(-1, 1, 1)],
    )
    low, _, high = request.candidates
    next_run = ed.plan_next_observation(model, request, existing_runs=[low])
    assert next_run.best_candidate == high
    # Endpoint interpolation has variance (1 + t²)/2 with unit u(R).
    # Its mean on [-1, 1] is 2/3. Replicating both endpoints halves it.
    assert math.isclose(next_run.objective_variance_c2, 2 / 3, rel_tol=1e-12)
    complete = ed.plan_complete_design(model, request, run_count=4)
    assert complete.runs == (low, low, high, high)
    assert math.isclose(complete.objective_variance_c2, 1 / 3, rel_tol=1e-12)
    assert complete.full_range_maximum.status == "established"
    profile = ed.plan_run_budget_profile(
        model, request, minimum_run_count=2, maximum_run_count=4
    )
    assert [row.run_count for row in profile.rows] == [2, 3, 4]
    assert all(row.status == "globally_solved" for row in profile.rows)
    assert profile.rows[-1].plan == complete


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Release smoke checks require enabled assertions")
    _verify_installation()
    test_inline_typing_marker()
    test_public_api_smoke()
    test_portable_table_and_calibration_planning()
