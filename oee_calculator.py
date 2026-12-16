"""Single source of truth for crusher OEE calculations."""


def estimate_production_tonnes(
    *,
    run_secs: float,
    ideal_tph: float,
    average_running_hz: float,
    reference_hz: float,
) -> float | None:
    """Estimate output from actual run time and the average operating rate."""
    if run_secs <= 0 or ideal_tph <= 0 or reference_hz <= 0:
        return None

    rate_tph = ideal_tph * min(max(average_running_hz / reference_hz, 0.0), 1.0)
    return rate_tph * run_secs / 3600.0


def oee_metrics_payload(summary: dict) -> dict:
    """Build the shared, unit-explicit OEE response used by API consumers."""
    production_available = summary.get(
        "production_data_available",
        int(summary.get("production_event_count", summary.get("event_count", 0)) or 0) > 0,
    )
    runtime_available = summary.get(
        "runtime_data_available", summary.get("state_data_complete", False)
    )
    quality_data_complete = summary.get("quality_data_complete", False)
    total_tonnes = summary.get("tonnage_actual", summary.get("total_tonnes"))
    good_tonnes = summary.get("tonnage_good", summary.get("good_tonnes"))
    quality_data_complete = (
        quality_data_complete
        and total_tonnes is not None
        and good_tonnes is not None
        and good_tonnes <= total_tonnes
    )
    planned_secs = float(summary.get("planned_production_secs", 0) or 0)
    run_secs = float(summary.get("run_secs", 0) or 0)
    performance = summary.get("performance_pct")
    availability_basis = summary.get("availability_basis", "unavailable")
    availability_observed_secs = float(
        summary.get("availability_observed_secs", 0) or 0
    )
    availability_complete = summary.get(
        "runtime_data_complete",
        summary.get(
            "state_data_complete",
            availability_basis == "planned_production_time",
        ),
    )

    return {
        "availability": {
            "value": summary.get("availability_pct"),
            "operating_time_minutes": round(run_secs / 60, 2) if runtime_available else None,
            "planned_production_time_minutes": (
                round(planned_secs / 60, 2) if availability_complete else None
            ),
            "observed_state_time_minutes": (
                round(availability_observed_secs / 60, 2)
                if not availability_complete and availability_observed_secs > 0 else None
            ),
            "status": summary.get("availability_status"),
            "basis": availability_basis,
        },
        "performance": {
            "value": performance,
            "actual_production_tonnes": total_tonnes if production_available else None,
            "ideal_production_tonnes": (
                summary.get("theoretical_tonnage") if runtime_available else None
            ),
            "status": summary.get("performance_status"),
            "validation_issue": (
                "capacity_configuration"
                if performance is not None and performance > 100
                else None
            ),
        },
        "quality": {
            "value": summary.get("quality_pct"),
            "good_production_tonnes": good_tonnes if quality_data_complete else None,
            "total_production_tonnes": total_tonnes if production_available else None,
            "status": summary.get("quality_status"),
        },
        "overall_oee": summary.get("oee_pct"),
        "status": (
            "validation_required"
            if performance is not None and performance > 100
            else "complete" if summary.get("oee_pct") is not None
            else "incomplete"
        ),
        "validation_issue": (
            "capacity_configuration"
            if performance is not None and performance > 100
            else None
        ),
    }


def calculate_oee(
    *,
    run_secs: float,
    planned_production_secs: float,
    total_tonnes: float,
    good_tonnes: float,
    ideal_tph: float,
    quality_data_complete: bool,
    production_data_available: bool = True,
    availability_data_complete: bool = True,
    availability_observed_secs: float = 0.0,
) -> dict:
    """Return measured OEE percentages and diagnostic raw values.

    Availability = run time / planned production time.
    Performance = total output / (ideal TPH * run hours).
    Quality = good output / total output.
    Overall OEE = A * P * Q, with component inputs expressed as percentages.

    Performance above 100% is preserved and flagged for validation rather
    than hidden by capping. Metrics requiring incomplete inputs are None.
    Quality is None unless all production increments in the period have
    measured quality.
    """
    run_secs = max(0.0, float(run_secs or 0.0))
    planned_production_secs = max(0.0, float(planned_production_secs or 0.0))
    total_tonnes = max(0.0, float(total_tonnes or 0.0))
    good_tonnes = max(0.0, float(good_tonnes or 0.0))
    ideal_tph = max(0.0, float(ideal_tph or 0.0))

    availability_observed_secs = max(
        0.0, float(availability_observed_secs or 0.0)
    )
    availability_denominator = (
        planned_production_secs if availability_data_complete
        else availability_observed_secs
    )
    availability_raw = (
        run_secs / availability_denominator * 100.0
        if availability_denominator > 0 else None
    )
    availability = (
        availability_raw
        if availability_raw is not None and availability_raw <= 100.0
        else None
    )

    theoretical_tonnes = (
        ideal_tph * run_secs / 3600.0
        if ideal_tph > 0 else None
    )

    performance_raw = None

    if (
        production_data_available
        and theoretical_tonnes is not None
        and run_secs > 0
        and availability_data_complete
    ):
        performance_raw = (
            total_tonnes / theoretical_tonnes
        ) * 100.0

    performance = performance_raw
    quality_data_valid = (
        quality_data_complete and good_tonnes <= total_tonnes
    )
    quality = (
        good_tonnes / total_tonnes * 100.0
        if total_tonnes > 0 and quality_data_valid else None
    )

    overall = (
        availability * performance * quality / 10000.0
        if availability is not None and performance is not None and quality is not None
        else None
    )

    warnings = []
    if not availability_data_complete:
        if availability_observed_secs > 0:
            warnings.append(
                "Availability and state durations cover observed telemetry only "
                f"({availability_observed_secs / 60:.1f} minutes); the selected period is incomplete."
            )
        else:
            warnings.append("Machine-state telemetry is incomplete for this period.")
    if planned_production_secs <= 0:
        warnings.append("Planned production time is unavailable for this period.")
    if availability_raw is not None and availability_raw > 100.0:
        warnings.append("Operating time exceeds planned production time; review state data.")
    if not production_data_available:
        warnings.append("No production measurement is recorded for this period.")
    if ideal_tph <= 0:
        warnings.append("Ideal crusher rate is not configured.")
    if production_data_available and not quality_data_valid:
        if quality_data_complete and good_tonnes > total_tonnes:
            warnings.append("Good production exceeds total production; review quality data.")
        else:
            warnings.append("One or more production measurements have unknown quality.")
    elif production_data_available and total_tonnes == 0:
        warnings.append("Quality cannot be calculated from zero total tonnes.")
    if performance_raw is not None and performance_raw > 100.0:
        warnings.append(
            "Performance exceeds 100%; validate the ideal crusher rate and measured output."
        )
    if availability_raw is None and availability_data_complete and planned_production_secs > 0:
        warnings.append("Availability could not be calculated from the supplied runtime.")
    if performance_raw is None and production_data_available and ideal_tph > 0 and run_secs <= 0:
        warnings.append("Performance cannot be calculated without operating time.")

    availability_status = (
        f"Observed telemetry only ({availability_observed_secs / 60:.0f} min)"
        if not availability_data_complete and availability_observed_secs > 0
        else "Data Required"
        if not availability_data_complete
        else "Planned production time unavailable"
        if planned_production_secs <= 0
        else "Operating time exceeds planned production time"
        if availability_raw is not None and availability_raw > 100.0
        else None
    )
    performance_status = (
        "Production data unavailable"
        if not production_data_available
        else "Ideal crusher rate unavailable"
        if ideal_tph <= 0
        else "Runtime data incomplete"
        if not availability_data_complete
        else "No operating time"
        if run_secs <= 0
        else "Above ideal; validate rate"
        if performance_raw is not None and performance_raw > 100
        else None
    )
    quality_status = (
        "Production data unavailable" if not production_data_available
        else "Quality inspection data unavailable" if not quality_data_valid
        else "No positive output" if total_tonnes <= 0
        else None
    )

    return {
        "availability_pct": round(availability, 2) if availability is not None else None,
        "availability_raw_pct": round(availability_raw, 2) if availability_raw is not None else None,
        "performance_pct": round(performance, 2) if performance is not None else None,
        "performance_raw_pct": round(performance_raw, 2) if performance_raw is not None else None,
        "quality_pct": round(quality, 2) if quality is not None else None,
        "oee_pct": round(overall, 2) if overall is not None else None,
        "theoretical_tonnage": (
            round(theoretical_tonnes, 3) if theoretical_tonnes is not None else None
        ),
        "availability_basis": (
            "observed_telemetry"
            if availability is not None and not availability_data_complete
            else "planned_production_time" if availability is not None
            else "unavailable"
        ),
        "availability_status": availability_status,
        "performance_status": performance_status,
        "quality_status": quality_status,
        "overall_status": (
            "Performance above ideal; validate rate"
            if overall is not None and performance is not None and performance > 100.0
            else None if overall is not None else "Insufficient data"
        ),
        "data_quality": {
            "is_complete": (
                availability is not None and performance is not None
                and quality is not None and overall is not None
            ),
            "warnings": warnings,
        },
    }
