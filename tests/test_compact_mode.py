import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from PyQt6.QtCore import QAbstractAnimation, QRect
from PyQt6.QtGui import QColor, QFontMetrics
from PyQt6.QtWidgets import QApplication

from AeroGlass import LiquidGlassIsland, PersistentMediaWorker


class CompactModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.media_poll_patcher = patch.object(PersistentMediaWorker, "request_poll")
        self.media_poll_patcher.start()
        self.window = LiquidGlassIsland()

    def tearDown(self) -> None:
        self.window.cleanup()
        self.window.close()
        self.app.processEvents()
        self.media_poll_patcher.stop()

    def test_repeated_paused_updates_keep_hover_expansion(self) -> None:
        update = (True, "Track", "Artist", False, 180.0, 0.0, "none", "")
        self.window.on_media_updated(*update)
        self.window._set_compact_content(False)

        self.window.on_media_updated(*update)

        self.assertFalse(self.window._compact_content_active)

    def test_repeated_empty_updates_keep_hover_expansion(self) -> None:
        update = (False, "", "", False, 0.0, 0.0, "none", "")
        self.window.on_media_updated(*update)
        self.window._set_compact_content(False)

        self.window.on_media_updated(*update)

        self.assertFalse(self.window._compact_content_active)

    def test_compact_summary_is_a_single_cpu_gpu_temperature_line(self) -> None:
        panel = self.window.system_info_panel
        panel._cpu_usage = 64.0
        panel._gpu_usage = 99.0

        panel._on_temperatures_updated(55.0, None)

        self.assertEqual(
            panel._compact_summary.text(),
            "CPU 64% · GPU 99% · TEMP 55°C",
        )
        maximum_summary = "CPU 100% · GPU 100% · TEMP 100°C"
        available_width = self.window._compact_panel_width - 80
        self.assertLessEqual(
            QFontMetrics(panel._compact_summary.font()).horizontalAdvance(
                maximum_summary
            ),
            available_width,
        )

    def test_hover_expansion_animates_from_compact_line_to_panel(self) -> None:
        self.window.show()
        self.window.animate_show()
        self.app.processEvents()
        start_geometry = self.window.geometry()

        self.window._set_compact_content(False)

        animation = self.window._compact_geometry_animation
        self.assertEqual(animation.state(), QAbstractAnimation.State.Running)
        self.assertEqual(
            self.window.slide_anim.state(),
            QAbstractAnimation.State.Stopped,
        )
        self.assertEqual(animation.startValue(), start_geometry)
        self.assertEqual(
            animation.endValue(),
            QRect(
                self.window.target_x,
                self.window.shown_y,
                self.window.panel_width,
                self.window.panel_height,
            ),
        )

    def test_album_accent_is_applied_to_the_volume_slider(self) -> None:
        self.window._active_accent_color = QColor("#e02020")

        self.window._apply_accent_color()

        accent = self.window._active_accent_color.name()
        self.assertIn(accent, self.window.play_btn.styleSheet().casefold())
        self.assertIn(accent, self.window.system_volume_slider.styleSheet().casefold())

    def test_startup_toggle_creates_a_logon_task(self) -> None:
        with (
            patch.object(self.window, "_run_schtasks") as run_schtasks,
            patch.object(self.window, "_remove_legacy_startup"),
        ):
            run_schtasks.return_value = CompletedProcess([], 0, "", "")

            self.window._set_startup_enabled(True)

        arguments = run_schtasks.call_args.args
        self.assertEqual(arguments[:4], ("/Create", "/SC", "ONLOGON", "/TN"))
        self.assertIn("/IT", arguments)
        self.assertIn("LIMITED", arguments)

    def test_missing_startup_task_is_disabled(self) -> None:
        missing_task = CompletedProcess(
            [], 1, "", "ERROR: The system cannot find the file specified."
        )
        with (
            patch.object(
                self.window,
                "_run_schtasks",
                return_value=missing_task,
            ),
            patch.object(self.window, "_legacy_startup_enabled", return_value=False),
        ):
            self.assertFalse(self.window._is_startup_enabled())

    def test_legacy_startup_setting_migrates_to_a_logon_task(self) -> None:
        results = [
            CompletedProcess(
                [], 1, "", "ERROR: The system cannot find the file specified."
            ),
            CompletedProcess([], 0, "", ""),
        ]
        with (
            patch.object(self.window, "_run_schtasks", side_effect=results) as run,
            patch.object(self.window, "_legacy_startup_enabled", return_value=True),
            patch.object(self.window, "_remove_legacy_startup"),
        ):
            self.assertTrue(self.window._is_startup_enabled())

        self.assertEqual(run.call_args_list[1].args[0], "/Create")


if __name__ == "__main__":
    unittest.main()
