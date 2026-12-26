# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Static consumer checked by strict mypy against each installed distribution."""

from typing import assert_type

from rtd_sensor import catalog, fitting, measurement, models, pt100, uncertainty
from rtd_sensor import experiment_design as ed


class ProbeReader:
    def __init__(self, resistance_ohms: float) -> None:
        self.resistance_ohms = resistance_ohms

    def read_resistance_ohms(self) -> float:
        return self.resistance_ohms


class ProbeModel:
    """A third-party adapter with no package base class or metadata."""

    celsius_to_resistance = staticmethod(pt100.celsius_to_resistance)
    resistance_to_celsius = staticmethod(pt100.resistance_to_celsius)
    resistance_sensitivity_ohms_per_celsius = staticmethod(
        pt100.resistance_sensitivity_ohms_per_celsius
    )
    temperature_sensitivity_celsius_per_ohm = staticmethod(
        pt100.temperature_sensitivity_celsius_per_ohm
    )


def check_measurement() -> None:
    reader: measurement.ResistanceReader = ProbeReader(100.0)
    builtin: models.RTDModel = pt100
    adapter: models.RTDModel = ProbeModel()
    assert_type(catalog.get_model("pt100"), models.RTDModel)
    assert_type(pt100.resistance_to_celsius(100.0), float)
    assert_type(measurement.read_temperature_celsius(reader, model=builtin), float)
    assert_type(measurement.read_temperature_celsius(reader, model=adapter), float)

    # Strict mypy reports unused ignores if these invalid uses become accepted.
    _text: str = pt100.resistance_to_celsius(100.0)  # type: ignore[assignment]
    measurement.read_temperature_celsius(reader, model=reader)  # type: ignore[arg-type]


def check_calibration(
    observations: list[fitting.CalibrationObservation],
    request: ed.PolynomialDesignRequest,
    model: uncertainty.RTDUncertaintyModel,
) -> None:
    fit = fitting.fit_polynomial(observations, degree=1)
    assert_type(fit, fitting.PolynomialFitResult)
    assert_type(fit.model, models.PolynomialRTDModel)
    assert_type(fit.evidence, fitting.PolynomialFitEvidence)

    plan = ed.plan_complete_design(model, request, run_count=4)
    assert_type(plan, ed.CompleteDesignPlan)
    assert_type(plan.runs, tuple[ed.CalibrationRun, ...])
    assert_type(plan.objective_variance_c2, float)
    covariance = plan.evidence.selected.score.covariance
    moment = plan.evidence.moment
    assert_type(covariance.scaled_qr_upper, tuple[tuple[float, ...], ...])
    assert_type(covariance.minimum_standard_uncertainty_ohms, float | None)
    assert_type(moment.factor_reference_temperature_c, float | None)
    assert_type(moment.kronrod_factor, tuple[tuple[float, ...], ...])
    assert_type(moment.gauss_factor, tuple[tuple[float, ...], ...])
    _bounds: tuple[float, ...] = covariance.coefficient_scale_bounds  # type: ignore[attr-defined]
    assert_type(
        ed.plan_next_observation(model, request, existing_runs=plan.runs),
        ed.NextObservationPlan,
    )
    assert_type(
        ed.plan_run_budget_profile(
            model, request, minimum_run_count=3, maximum_run_count=6
        ),
        ed.RunBudgetProfile,
    )
