import unittest

from oee_calculator import (
    calculate_oee,
    estimate_production_tonnes,
    oee_metrics_payload,
)


class OEECalculatorTests(unittest.TestCase):
    def test_estimated_production_uses_runtime_and_operating_rate(self):
        output = estimate_production_tonnes(
            run_secs=4 * 3600,
            ideal_tph=100,
            average_running_hz=25,
            reference_hz=50,
        )
        self.assertEqual(output, 200.0)

    def test_estimated_production_is_unavailable_without_runtime_or_rate(self):
        common = {
            "ideal_tph": 100,
            "average_running_hz": 50,
            "reference_hz": 50,
        }
        self.assertIsNone(estimate_production_tonnes(run_secs=0, **common))
        self.assertIsNone(estimate_production_tonnes(run_secs=3600, **{
            **common, "reference_hz": 0,
        }))

    def test_complete_oee_uses_standard_percent_formulas(self):
        result = calculate_oee(
            run_secs=240 * 60,
            planned_production_secs=480 * 60,
            total_tonnes=200,
            good_tonnes=190,
            ideal_tph=100,
            quality_data_complete=True,
        )
        self.assertEqual(result["availability_pct"], 50.0)
        self.assertEqual(result["performance_pct"], 50.0)
        self.assertEqual(result["quality_pct"], 95.0)
        self.assertEqual(result["oee_pct"], 23.75)

    def test_above_ideal_performance_is_reported_as_a_validation_issue(self):
        result = calculate_oee(
            run_secs=4 * 3600,
            planned_production_secs=8 * 3600,
            total_tonnes=400,
            good_tonnes=380,
            ideal_tph=2,
            quality_data_complete=True,
        )
        self.assertEqual(result["availability_pct"], 50.0)
        self.assertEqual(result["performance_pct"], 5000.0)
        self.assertEqual(result["performance_status"], "Above ideal; validate rate")
        self.assertEqual(result["overall_status"], "Performance above ideal; validate rate")
        self.assertTrue(any("validate the ideal crusher rate" in item for item in result["data_quality"]["warnings"]))
        payload = oee_metrics_payload({
            **result,
            "run_secs": 4 * 3600,
            "planned_production_secs": 8 * 3600,
            "tonnage_actual": 400,
            "tonnage_good": 380,
            "production_data_available": True,
            "quality_data_complete": True,
            "runtime_data_available": True,
        })
        self.assertEqual(payload["availability"]["value"], 50.0)
        self.assertEqual(payload["availability"]["operating_time_minutes"], 240.0)
        self.assertEqual(payload["availability"]["planned_production_time_minutes"], 480.0)
        self.assertEqual(payload["performance"]["actual_production_tonnes"], 400)
        self.assertEqual(payload["performance"]["ideal_production_tonnes"], 8.0)
        self.assertEqual(payload["performance"]["validation_issue"], "capacity_configuration")
        self.assertEqual(payload["quality"]["value"], 95.0)
        self.assertEqual(payload["overall_oee"], 2375.0)
        self.assertEqual(payload["status"], "validation_required")
        self.assertEqual(payload["validation_issue"], "capacity_configuration")

    def test_missing_quality_measurements_disable_quality_and_overall(self):
        result = calculate_oee(
            run_secs=3600,
            planned_production_secs=7200,
            total_tonnes=80,
            good_tonnes=0,
            ideal_tph=100,
            quality_data_complete=False,
        )
        self.assertEqual(result["availability_pct"], 50.0)
        self.assertEqual(result["performance_pct"], 80.0)
        self.assertIsNone(result["quality_pct"])
        self.assertIsNone(result["oee_pct"])
        self.assertEqual(result["quality_status"], "Quality inspection data unavailable")

    def test_missing_ideal_rate_disables_performance_and_oee(self):
        result = calculate_oee(
            run_secs=3600,
            planned_production_secs=7200,
            total_tonnes=80,
            good_tonnes=76,
            ideal_tph=0,
            quality_data_complete=True,
        )
        self.assertIsNone(result["performance_pct"])
        self.assertIsNone(result["oee_pct"])
        self.assertEqual(result["performance_status"], "Ideal crusher rate unavailable")

    def test_unavailable_production_is_not_measured_zero(self):
        result = calculate_oee(
            run_secs=3600,
            planned_production_secs=3600,
            total_tonnes=0,
            good_tonnes=0,
            ideal_tph=100,
            quality_data_complete=False,
            production_data_available=False,
        )
        self.assertIsNone(result["performance_pct"])
        self.assertIsNone(result["quality_pct"])
        self.assertEqual(result["performance_status"], "Production data unavailable")
        self.assertEqual(result["quality_status"], "Production data unavailable")
        self.assertEqual(result["overall_status"], "Insufficient data")

    def test_measured_zero_production_has_zero_performance_and_unavailable_quality(self):
        result = calculate_oee(
            run_secs=3600,
            planned_production_secs=3600,
            total_tonnes=0,
            good_tonnes=0,
            ideal_tph=100,
            quality_data_complete=True,
            production_data_available=True,
        )
        self.assertEqual(result["performance_pct"], 0.0)
        self.assertIsNone(result["quality_pct"])
        self.assertIsNone(result["oee_pct"])

    def test_zero_operating_time_avoids_division_by_zero(self):
        result = calculate_oee(
            run_secs=0,
            planned_production_secs=3600,
            total_tonnes=0,
            good_tonnes=0,
            ideal_tph=100,
            quality_data_complete=True,
            production_data_available=True,
        )
        self.assertEqual(result["availability_pct"], 0.0)
        self.assertIsNone(result["performance_pct"])
        self.assertEqual(result["performance_status"], "No operating time")

    def test_incomplete_state_telemetry_shows_only_observed_availability(self):
        result = calculate_oee(
            run_secs=40,
            planned_production_secs=200,
            total_tonnes=10,
            good_tonnes=10,
            ideal_tph=100,
            quality_data_complete=True,
            availability_data_complete=False,
            availability_observed_secs=100,
        )
        self.assertEqual(result["availability_pct"], 40.0)
        self.assertIsNone(result["performance_pct"])
        self.assertEqual(result["performance_status"], "Runtime data incomplete")
        self.assertEqual(result["availability_basis"], "observed_telemetry")
        self.assertIn("Observed telemetry only (2 min)", result["availability_status"])
        self.assertIsNone(result["oee_pct"])
        payload = oee_metrics_payload({
            **result,
            "run_secs": 40,
            "planned_production_secs": 200,
            "availability_observed_secs": 100,
            "runtime_data_available": True,
            "runtime_data_complete": False,
        })
        self.assertEqual(payload["availability"]["value"], 40.0)
        self.assertEqual(payload["availability"]["operating_time_minutes"], 0.67)
        self.assertIsNone(payload["availability"]["planned_production_time_minutes"])
        self.assertEqual(payload["availability"]["observed_state_time_minutes"], 1.67)
        self.assertIsNone(result["oee_pct"])

    def test_runtime_above_planned_time_is_rejected(self):
        result = calculate_oee(
            run_secs=7200,
            planned_production_secs=3600,
            total_tonnes=300,
            good_tonnes=300,
            ideal_tph=100,
            quality_data_complete=True,
        )
        self.assertIsNone(result["availability_pct"])
        self.assertEqual(result["availability_status"], "Operating time exceeds planned production time")
        self.assertEqual(result["performance_pct"], 150.0)

    def test_good_production_cannot_exceed_total_production(self):
        result = calculate_oee(
            run_secs=3600,
            planned_production_secs=3600,
            total_tonnes=10,
            good_tonnes=11,
            ideal_tph=100,
            quality_data_complete=True,
        )
        self.assertIsNone(result["quality_pct"])
        self.assertEqual(result["quality_status"], "Quality inspection data unavailable")


if __name__ == "__main__":
    unittest.main()
