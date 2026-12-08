import ctypes
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from ctypes import wintypes

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QCursor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QWidget


_LOGGER = logging.getLogger(__name__)
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = ctypes.c_int(2)
_WCA_ACCENT_POLICY = 19
_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
_SHELL_WINDOW_CLASSES = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)


class _AccentPolicy(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(_AccentPolicy)),
        ("SizeOfData", ctypes.c_size_t),
    ]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.SetWindowCompositionAttribute.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(_WindowCompositionAttributeData),
]
_user32.SetWindowCompositionAttribute.restype = wintypes.BOOL

_dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
_dwmapi.DwmSetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
_shell32.SHQueryUserNotificationState.restype = ctypes.c_long


def apply_acrylic_blur(hwnd: int, tint_color: int = 0x99121824) -> None:
    accent = _AccentPolicy()
    accent.AccentState = _ACCENT_ENABLE_ACRYLICBLURBEHIND
    accent.AccentFlags = 2
    accent.GradientColor = tint_color

    data = _WindowCompositionAttributeData()
    data.Attribute = _WCA_ACCENT_POLICY
    data.Data = ctypes.pointer(accent)
    data.SizeOfData = ctypes.sizeof(accent)

    if not _user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data)):
        _LOGGER.warning(
            "No se pudo aplicar el desenfoque acrílico: %s",
            ctypes.WinError(ctypes.get_last_error()),
        )

    result = _dwmapi.DwmSetWindowAttribute(
        hwnd,
        _DWMWA_WINDOW_CORNER_PREFERENCE,
        ctypes.byref(_DWMWCP_ROUND),
        ctypes.sizeof(_DWMWCP_ROUND),
    )
    if result != 0:
        _LOGGER.warning("DwmSetWindowAttribute devolvió HRESULT 0x%08X", result)


def is_fullscreen_active() -> bool:
    notification_state = ctypes.c_int()
    if (
        _shell32.SHQueryUserNotificationState(ctypes.byref(notification_state)) == 0
        and notification_state.value == 3
    ):
        return True

    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False

    class_name = ctypes.create_unicode_buffer(256)
    if not _user32.GetClassNameW(hwnd, class_name, len(class_name)):
        return False
    if class_name.value in _SHELL_WINDOW_CLASSES:
        return False

    window_rect = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(window_rect)):
        return False

    monitor = _user32.MonitorFromWindow(hwnd, 2)
    if not monitor:
        return False
    monitor_info = _MonitorInfo()
    monitor_info.cbSize = ctypes.sizeof(monitor_info)
    if not _user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
        return False

    bounds = monitor_info.rcMonitor
    covers_monitor = (
        window_rect.left <= bounds.left
        and window_rect.top <= bounds.top
        and window_rect.right >= bounds.right
        and window_rect.bottom >= bounds.bottom
    )
    if not covers_monitor:
        return False

    work_area = monitor_info.rcWork
    taskbar_visible = (
        work_area.left,
        work_area.top,
        work_area.right,
        work_area.bottom,
    ) != (bounds.left, bounds.top, bounds.right, bounds.bottom)
    if taskbar_visible:
        return True

    style = _user32.GetWindowLongW(hwnd, -16)
    has_caption = bool(style & 0x00C00000)
    is_maximized = bool(style & 0x01000000)
    return not is_maximized or not has_caption


class DockButton(QPushButton):
    def __init__(
        self,
        icon_text: str,
        tooltip: str,
        action: Callable[[], object],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(icon_text, parent)
        self.setToolTip(tooltip)
        self.setFixedSize(42, 42)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(QFont("Segoe UI Emoji", 15))
        self.clicked.connect(action)
        self.setStyleSheet("""
            QPushButton {
                background-color: rgba(255, 255, 255, 14);
                color: #F0F6FC;
                border: 1px solid rgba(130, 210, 255, 45);
                border-radius: 12px;
            }
            QPushButton:hover {
                background-color: rgba(120, 210, 255, 55);
                border: 1px solid rgba(160, 230, 255, 140);
            }
            QPushButton:pressed {
                background-color: rgba(120, 210, 255, 90);
            }
        """)


class BottomDockHUD(QWidget):
    def __init__(
        self,
        shortcuts: Sequence[tuple[str, str, Callable[[], object]]] | None = None,
        auto_hide: bool = True,
        fullscreen_checker: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self.auto_hide = auto_hide
        self._fullscreen_checker = fullscreen_checker or is_fullscreen_active
        self._visible_state = False
        self.dock_height = 58
        self.bottom_margin = 14
        self.trigger_zone_px = 18

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self.shortcuts = shortcuts if shortcuts is not None else (
            ("📁", "Explorador", lambda: subprocess.Popen(["explorer.exe"])),
            ("🌐", "Navegador", lambda: os.startfile("https://www.google.com")),
            ("💻", "Terminal", lambda: subprocess.Popen(["wt.exe"])),
            ("🎮", "Steam", lambda: os.startfile("steam://open/main")),
            ("🔊", "Sonido", lambda: os.startfile("ms-settings:sound")),
            ("⚙️", "Ajustes", lambda: os.startfile("ms-settings:")),
        )

        self._build_ui()
        self._setup_animations()

        screen = self._primary_screen_geometry()
        self.move(self._hidden_position(screen))
        primary_screen = QApplication.primaryScreen()
        if primary_screen is not None:
            primary_screen.geometryChanged.connect(self._on_screen_geometry_changed)

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._check_visibility)
        self.poll_timer.start(80)

    def _primary_screen_geometry(self) -> QRect:
        screen = QApplication.primaryScreen()
        if screen is None:
            raise RuntimeError("No hay una pantalla disponible para el HUD inferior.")
        return screen.geometry()

    def _hidden_position(self, screen: QRect) -> QPoint:
        target_x = screen.x() + (screen.width() - self.width()) // 2
        return QPoint(target_x, screen.y() + screen.height() + 10)

    def _shown_position(self, screen: QRect) -> QPoint:
        target_x = screen.x() + (screen.width() - self.width()) // 2
        target_y = screen.y() + screen.height() - self.height() - self.bottom_margin
        return QPoint(target_x, target_y)

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(10)

        for icon_text, tooltip, callback in self.shortcuts:
            layout.addWidget(DockButton(icon_text, tooltip, callback, self))

        separator = QLabel("|")
        separator.setStyleSheet("color: rgba(255, 255, 255, 45); font-size: 18px;")
        layout.addWidget(separator)

        self.clock_label = QLabel()
        self.clock_label.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        self.clock_label.setStyleSheet("color: #E6F4FF; padding: 0 6px;")
        layout.addWidget(self.clock_label)

        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._update_clock)
        self.clock_timer.start(1000)
        self._update_clock()

        self.adjustSize()
        self.setFixedHeight(self.dock_height)

    def _update_clock(self) -> None:
        from datetime import datetime

        self.clock_label.setText(datetime.now().strftime("%H:%M"))

    def _setup_animations(self) -> None:
        self.pos_anim = QPropertyAnimation(self, b"pos", self)
        self.pos_anim.setDuration(240)
        self.pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.pos_anim.finished.connect(self._on_animation_finished)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_acrylic_blur(int(self.winId()))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)
        painter.fillPath(path, QColor(16, 24, 36, 175))
        painter.setPen(QPen(QColor(140, 220, 255, 95), 1.2))
        painter.drawPath(path)

    def _check_visibility(self) -> None:
        if self._fullscreen_checker():
            self._hide_immediately()
            return

        screen = self._primary_screen_geometry()
        cursor = QCursor.pos()
        dock_x_start = screen.x() + (screen.width() - self.width()) // 2 - 40
        dock_x_end = dock_x_start + self.width() + 80
        near_bottom = (
            cursor.y() >= screen.y() + screen.height() - self.trigger_zone_px
            and dock_x_start <= cursor.x() <= dock_x_end
        )
        over_dock = self.geometry().adjusted(-12, -12, 12, 20).contains(cursor)

        if not self.auto_hide or near_bottom or over_dock:
            if not self._visible_state:
                self._slide_in()
        elif self._visible_state:
            self._slide_out()

    def _slide_in(self) -> None:
        self._visible_state = True
        screen = self._primary_screen_geometry()
        self.pos_anim.stop()
        if not self.isVisible():
            self.move(self._hidden_position(screen))
            self.show()
        self.pos_anim.setStartValue(self.pos())
        self.pos_anim.setEndValue(self._shown_position(screen))
        self.pos_anim.start()

    def _slide_out(self) -> None:
        self._visible_state = False
        screen = self._primary_screen_geometry()
        self.pos_anim.stop()
        self.pos_anim.setStartValue(self.pos())
        self.pos_anim.setEndValue(self._hidden_position(screen))
        self.pos_anim.start()

    def _hide_immediately(self) -> None:
        self._visible_state = False
        self.pos_anim.stop()
        self.move(self._hidden_position(self._primary_screen_geometry()))
        self.hide()

    def _on_animation_finished(self) -> None:
        if not self._visible_state:
            self.hide()

    def _on_screen_geometry_changed(self, _geometry: QRect) -> None:
        screen = self._primary_screen_geometry()
        self.pos_anim.stop()
        self.move(
            self._shown_position(screen) if self._visible_state else self._hidden_position(screen)
        )

    def cleanup(self) -> None:
        self.poll_timer.stop()
        self.clock_timer.stop()
        self.pos_anim.stop()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    dock = BottomDockHUD()
    app.aboutToQuit.connect(dock.cleanup)
    dock.show()
    sys.exit(app.exec())
