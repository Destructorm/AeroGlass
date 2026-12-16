import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from PyQt6.QtCore import QAbstractAnimation, QPoint, QRect, QTimer
from PyQt6.QtGui import QColor, QFontMetrics
from PyQt6.QtWidgets import QApplication, QMenu

from AeroGlass import LiquidGlassIsland, PersistentMediaWorker
from i18n import tr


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
        self.window.visibility_timer.stop()
        self.window.show()
        self.window.is_expanded = True
        self.window.slide_anim.stop()
        self.app.processEvents()
        start_geometry = self.window.geometry()

        with patch.object(
            self.window,
            "setFixedSize",
            wraps=self.window.setFixedSize,
        ) as set_fixed_size:
            self.window._set_compact_content(False)

        animation = self.window._compact_geometry_animation
        set_fixed_size.assert_not_called()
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

    def test_minimize_button_locks_compact_mode_until_clicked_again(self) -> None:
        self.window.visibility_timer.stop()
        self.window._set_compact_content(False)

        self.window.compact_lock_button.click()

        self.assertTrue(self.window._compact_expansion_locked)
        self.assertTrue(self.window._compact_content_active)
        self.assertTrue(self.window.compact_lock_button.isChecked())
        self.window._set_compact_content(False)
        self.assertTrue(self.window._compact_content_active)

        self.window.compact_lock_button.click()
        self.assertFalse(self.window._compact_expansion_locked)
        self.assertFalse(self.window._compact_content_active)

    def test_minimize_button_uses_the_hud_glass_and_accent_style(self) -> None:
        self.window._apply_compact_lock_button_style()
        style = self.window.compact_lock_button.styleSheet().casefold()

        self.assertIn("qlineargradient", style)
        self.assertIn("qpushbutton:checked", style)
        self.assertIn("qpushbutton:hover", style)
        self.assertGreater(
            self.window.compact_lock_button.width(),
            self.window.compact_lock_button.height(),
        )
        self.assertFalse(self.window.compact_lock_button.text())
        self.assertFalse(self.window.compact_lock_button.icon().isNull())

    def test_compact_hud_stays_visible_over_normal_apps_by_default(self) -> None:
        self.window._hide_compact_hud = False
        with (
            patch.object(self.window, "is_fullscreen_game_active", return_value=False),
            patch.object(self.window, "is_mouse_at_top_trigger", return_value=False),
            patch.object(self.window, "is_mouse_over_panel", return_value=False),
            patch.object(self.window, "is_desktop_focused", return_value=False) as desktop,
            patch.object(self.window, "animate_show") as show,
        ):
            self.window.check_state()

        show.assert_called_once()
        desktop.assert_not_called()

    def test_hidden_compact_hud_waits_for_top_center_hover(self) -> None:
        self.window._hide_compact_hud = True
        with (
            patch.object(self.window, "is_fullscreen_game_active", return_value=False),
            patch.object(self.window, "is_mouse_at_top_trigger", return_value=False),
            patch.object(self.window, "is_mouse_over_panel", return_value=False),
            patch.object(self.window, "is_desktop_focused", return_value=False) as desktop,
            patch.object(self.window, "animate_show") as show,
        ):
            self.window.check_state()

        show.assert_not_called()
        desktop.assert_not_called()

    def test_hidden_compact_hud_shows_on_top_center_hover(self) -> None:
        self.window._hide_compact_hud = True
        with (
            patch.object(self.window, "is_fullscreen_game_active", return_value=False),
            patch.object(self.window, "is_mouse_at_top_trigger", return_value=True),
            patch.object(self.window, "is_mouse_over_panel", return_value=False),
            patch.object(self.window, "animate_show") as show,
        ):
            self.window.check_state()

        show.assert_called_once()

    def test_hide_compact_hud_setting_is_persisted(self) -> None:
        with (
            patch.object(self.window.settings, "setValue") as set_value,
            patch.object(self.window.settings, "sync") as sync,
        ):
            self.window._set_hide_compact_hud(True)

        self.assertTrue(self.window._hide_compact_hud)
        set_value.assert_called_once_with("hideCompactHud", True)
        sync.assert_called_once()

    def test_settings_gear_opens_the_existing_settings_menu(self) -> None:
        expected_position = self.window.settings_btn.mapToGlobal(
            QPoint(0, self.window.settings_btn.height())
        )
        with patch.object(self.window, "show_settings_menu") as show_settings_menu:
            self.window.settings_btn.click()

        show_settings_menu.assert_called_once_with(expected_position)

    def test_top_bar_groups_left_controls_and_right_window_actions(self) -> None:
        top_bar = self.window.top_bar_widget.layout()
        media_controls = top_bar.itemAt(0).layout()
        window_actions = top_bar.itemAt(2).layout()

        self.assertEqual(media_controls.count(), 2)
        self.assertEqual(window_actions.count(), 2)
        self.assertEqual(
            media_controls.itemAt(1).widget(),
            self.window.audio_btn,
        )
        self.assertEqual(
            window_actions.itemAt(0).widget(),
            self.window.settings_btn,
        )

    def test_settings_menu_contains_theme_and_hardware_options(self) -> None:
        with (
            patch.object(self.window, "_is_startup_enabled", return_value=False),
            patch.object(QMenu, "popup"),
            patch.object(self.window, "_keep_settings_menu_open"),
        ):
            self.window.show_settings_menu(QPoint(10, 10))

        menu = self.window._settings_menu
        self.assertIsNotNone(menu)
        theme_entry = next(
            action for action in menu.actions()
            if action.text() == tr("Color theme")
        )
        theme_menu = theme_entry.menu()
        self.assertIsNotNone(theme_menu)
        theme_actions = theme_menu.actions()
        self.assertEqual(len(theme_actions), len(self.window.THEMES))
        self.assertEqual(
            sum(action.isChecked() for action in theme_actions),
            1,
        )

        selected_theme = (self.window.theme_index + 1) % len(self.window.THEMES)
        theme_actions[selected_theme].trigger()
        self.assertEqual(self.window.theme_index, selected_theme)

        performance_action = next(
            action for action in menu.actions()
            if action.text() == tr("Show hardware performance")
        )
        self.assertTrue(performance_action.isCheckable())
        performance_action.trigger()
        self.assertTrue(self.window._system_info_enabled)

    def test_selecting_a_setting_reopens_the_menu_in_place(self) -> None:
        with (
            patch.object(self.window, "_is_startup_enabled", return_value=False),
            patch.object(QMenu, "popup"),
        ):
            self.window.show_settings_menu(QPoint(10, 10))

        menu = self.window._settings_menu
        theme_entry = next(
            action for action in menu.actions()
            if action.text() == tr("Color theme")
        )
        with (
            patch.object(QTimer, "singleShot") as single_shot,
            patch.object(menu, "popup") as popup,
        ):
            self.window._clear_settings_menu(menu)
            theme_entry.menu().actions()[1].trigger()

            self.assertIs(self.window._settings_menu, menu)
            single_shot.assert_called_once()
            self.window._settings_menu_reopen_pending = True
            single_shot.call_args.args[1]()

        self.assertFalse(self.window._settings_menu_reopen_pending)
        popup.assert_called_once_with(menu.pos())

    def test_hovering_metrics_submenu_keeps_the_hud_visible(self) -> None:
        with (
            patch.object(self.window, "_is_startup_enabled", return_value=False),
            patch.object(QMenu, "popup"),
        ):
            self.window.show_settings_menu(QPoint(10, 10))

        menu = self.window._settings_menu
        metrics_entry = next(
            action for action in menu.actions()
            if action.text() == tr("Visible metrics")
        )
        metrics_menu = metrics_entry.menu()
        cursor_position = QPoint(10000, 10000)
        metrics_menu.setGeometry(
            QRect(cursor_position.x() - 10, cursor_position.y() - 10, 50, 50)
        )
        self.window.setGeometry(QRect(0, 0, 80, 48))
        self.window.is_expanded = True

        with (
            patch.object(metrics_menu, "isVisible", return_value=True),
            patch("AeroGlass.QCursor.pos", return_value=cursor_position),
        ):
            self.assertTrue(self.window.is_mouse_over_panel())

    def test_open_settings_menu_prevents_fullscreen_hide(self) -> None:
        with (
            patch.object(self.window, "_is_startup_enabled", return_value=False),
            patch.object(QMenu, "popup"),
        ):
            self.window.show_settings_menu(QPoint(10, 10))

        menu = self.window._settings_menu
        self.window.is_expanded = True
        with (
            patch.object(menu, "isVisible", return_value=True),
            patch.object(self.window, "is_fullscreen_game_active") as fullscreen_check,
            patch.object(self.window, "animate_hide") as hide,
        ):
            self.window.check_state()

        fullscreen_check.assert_not_called()
        hide.assert_not_called()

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
