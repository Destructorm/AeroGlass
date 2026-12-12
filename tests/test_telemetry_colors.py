import unittest

from system_monitor import SystemMonitorPanel


class TelemetryColorTests(unittest.TestCase):
    def test_normal_below_warning_thresholds(self) -> None:
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 69.9, 69.9), "normal"
        )

    def test_cpu_amber_at_70_degrees_or_70_percent_usage(self) -> None:
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 60.0, 70.0), "warning"
        )
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 70.0, 60.0), "warning"
        )

    def test_cpu_red_at_80_degrees_or_90_percent_usage(self) -> None:
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 60.0, 80.0), "critical"
        )
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 90.0, 60.0), "critical"
        )

    def test_gpu_uses_higher_temperature_thresholds(self) -> None:
        self.assertEqual(
            SystemMonitorPanel._metric_severity("GPU", 60.0, 75.0), "warning"
        )
        self.assertEqual(
            SystemMonitorPanel._metric_severity("GPU", 60.0, 85.0), "critical"
        )

    def test_red_takes_precedence_over_amber(self) -> None:
        self.assertEqual(
            SystemMonitorPanel._metric_severity("CPU", 90.0, 70.0), "critical"
        )


if __name__ == "__main__":
    unittest.main()
