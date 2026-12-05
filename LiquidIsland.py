import base64
import ctypes
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
import win32api
import win32con
import win32gui


# Constantes Win32 / DWM
DWMWA_TRANSITIONS_FORCEDISABLED = 3
DWMWA_EXCLUDED_FROM_PEEK = 12
DWMWA_CLOAKED = 14

QUNS_RUNNING_D3D_FULL_SCREEN = 3

SHELL_CLASSES = frozenset({
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "Windows.UI.Core.CoreWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "XamlExplorerHostIslandWindow",
})

DESKTOP_CLASSES = frozenset({"Progman", "WorkerW"})
TASKBAR_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd"})

_PS_MEDIA_WORKER_SCRIPT = r'''
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IInputStream,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
$asStreamMethod = [System.IO.WindowsRuntimeStreamExtensions].GetMethod(
    'AsStreamForRead',
    [type[]]@([Windows.Storage.Streams.IInputStream])
)
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])

Function Get-TargetSession {
    $s = $mgr.GetCurrentSession()
    if ($s) { return $s }
    $all = $mgr.GetSessions()
    if ($all -and $all.Count -gt 0) { return $all[0] }
    return $null
}

$script:lastTrackKey = ''
$script:hasThumb = $false
$script:thumbAttempts = 0

Write-Output 'READY'
[Console]::Out.Flush()

while (($line = [Console]::In.ReadLine()) -ne $null) {
    $cmd = $line.Trim()
    if ($cmd -eq 'QUIT') { break }

    $actionOk = $false
    $session = Get-TargetSession

    try {
        if ($cmd -eq 'PLAYPAUSE' -and $session) {
            $actionOk = [bool](Await ($session.TryTogglePlayPauseAsync()) ([bool]))
            Start-Sleep -Milliseconds 60
        } elseif ($cmd -eq 'PLAY' -and $session) {
            $actionOk = [bool](Await ($session.TryPlayAsync()) ([bool]))
            Start-Sleep -Milliseconds 60
        } elseif ($cmd -eq 'NEXT' -and $session) {
            $actionOk = [bool](Await ($session.TrySkipNextAsync()) ([bool]))
            Start-Sleep -Milliseconds 100
        } elseif ($cmd -eq 'PREV' -and $session) {
            $actionOk = [bool](Await ($session.TrySkipPreviousAsync()) ([bool]))
            Start-Sleep -Milliseconds 100
        }
    } catch {
        $actionOk = $false
    }

    $session = Get-TargetSession
    if ($session) {
        try {
            $props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
            $info = $session.GetPlaybackInfo()
            $tl = $session.GetTimelineProperties()

            $title = [string]$props.Title
            $artist = [string]$props.Artist
            $isPlaying = ($info.PlaybackStatus.ToString() -eq 'Playing')

            $startSec = $tl.StartTime.TotalSeconds
            $endSec = $tl.EndTime.TotalSeconds
            $duration = [Math]::Max(0.0, $endSec - $startSec)
            $pos = [Math]::Max(0.0, $tl.Position.TotalSeconds - $startSec)
            if ($isPlaying -and $duration -gt 0.0 -and $tl.LastUpdatedTime.Year -gt 1970) {
                $elapsed = ([DateTimeOffset]::UtcNow - $tl.LastUpdatedTime).TotalSeconds
                if ($elapsed -gt 0.0 -and $elapsed -lt ($duration + 10.0)) {
                    $pos = [Math]::Min($duration, $pos + $elapsed)
                }
            }

            $trackKey = "$title|$artist"
            if ($trackKey -ne $script:lastTrackKey) {
                $script:lastTrackKey = $trackKey
                $script:hasThumb = $false
                $script:thumbAttempts = 0
            }

            $thumbState = 'unchanged'
            $thumbB64 = ''
            if ((-not $script:hasThumb) -and ($script:thumbAttempts -lt 8)) {
                $script:thumbAttempts++
                if ($props.Thumbnail) {
                    $stream = $null
                    $netStream = $null
                    $ms = $null
                    try {
                        $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
                        if ($stream -and $asStreamMethod) {
                            $netStream = $asStreamMethod.Invoke($null, @($stream))
                            $ms = New-Object System.IO.MemoryStream
                            $netStream.CopyTo($ms)
                            if ($ms.Length -gt 0 -and $ms.Length -le 5242880) {
                                $thumbB64 = [Convert]::ToBase64String($ms.ToArray())
                                if ($thumbB64.Length -gt 0) {
                                    $script:hasThumb = $true
                                    $thumbState = 'image'
                                } else {
                                    $thumbState = 'none'
                                }
                            } else {
                                $thumbState = 'none'
                            }
                        } else {
                            $thumbState = 'none'
                        }
                    } catch {
                        $thumbState = 'none'
                    } finally {
                        if ($ms) { $ms.Dispose() }
                        if ($netStream) { $netStream.Dispose() }
                        elseif ($stream) {
                            try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($stream) | Out-Null } catch {}
                        }
                    }
                } else {
                    $thumbState = 'none'
                }
            }

            $obj = @{
                has_session = $true
                action_ok   = $actionOk
                app_id      = [string]$session.SourceAppUserModelId
                title       = $title
                artist      = $artist
                playing     = $isPlaying
                duration    = [double]$duration
                position    = [double]$pos
                thumb_state = $thumbState
                thumb_b64   = $thumbB64
            } | ConvertTo-Json -Compress
            Write-Output $obj
        } catch {
            Write-Output '{"has_session":false,"action_ok":false,"app_id":"","thumb_state":"none","thumb_b64":""}'
        }
    } else {
        $script:lastTrackKey = ''
        $script:hasThumb = $false
        $script:thumbAttempts = 0
        Write-Output '{"has_session":false,"action_ok":false,"app_id":"","thumb_state":"none","thumb_b64":""}'
    }
    [Console]::Out.Flush()
}
'''


def apply_glass_effect(hwnd: int, width: int, height: int, dpr: float, radius: int = 22) -> None:
    """Configura atributos DWM nativos de ventana HUD sin foco ni bordes rectangulares."""
    # Desactivar transiciones nativas de DWM para evitar parpadeos al mostrar/ocultar
    dwm = ctypes.windll.dwmapi
    one = ctypes.c_int(1)
    dwm.DwmSetWindowAttribute(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, ctypes.byref(one), ctypes.sizeof(one))
    dwm.DwmSetWindowAttribute(hwnd, DWMWA_EXCLUDED_FROM_PEEK, ctypes.byref(one), ctypes.sizeof(one))

    # Evitar robar el foco al hacer clic en controles multimedia y ocultar de Alt+Tab
    ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    win32gui.SetWindowLong(
        hwnd,
        win32con.GWL_EXSTYLE,
        ex_style | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_TOPMOST,
    )


def send_hardware_media_key(vk_code: int) -> None:
    """Envía tecla multimedia extendida como respaldo cuando no hay sesión GSMTC activa."""
    scan = win32api.MapVirtualKey(vk_code, 0)
    win32api.keybd_event(vk_code, scan, win32con.KEYEVENTF_EXTENDEDKEY, 0)
    win32api.keybd_event(vk_code, scan, win32con.KEYEVENTF_EXTENDEDKEY | win32con.KEYEVENTF_KEYUP, 0)


def make_vector_pixmap(kind: str, size: int, color: QColor, dpr: float = 2.0) -> QPixmap:
    """Dibuja un icono vectorial minimalista en vista 24x24 sin usar emojis."""
    scale_factor = max(1.0, dpr)
    px = max(1, int(round(size * scale_factor)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(px / 24.0, px / 24.0)

    stroke_pen = QPen(color, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

    if kind == "music":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(4.2, 14.8, 5.2, 4.0))
        painter.drawEllipse(QRectF(14.0, 12.8, 5.2, 4.0))
        beam_pen = QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(beam_pen)
        painter.drawLine(QPointF(8.8, 16.5), QPointF(8.8, 6.2))
        painter.drawLine(QPointF(18.6, 14.5), QPointF(18.6, 4.4))
        painter.setPen(QPen(color, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(8.8, 6.2), QPointF(18.6, 4.4))
    elif kind == "web":
        painter.setPen(stroke_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(4.0, 4.0, 16.0, 16.0))
        painter.drawEllipse(QRectF(8.3, 4.0, 7.4, 16.0))
        painter.drawLine(QPointF(4.3, 12.0), QPointF(19.7, 12.0))
    elif kind == "folder":
        painter.setPen(stroke_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(3.8, 6.5)
        path.lineTo(9.4, 6.5)
        path.lineTo(11.3, 8.6)
        path.lineTo(20.2, 8.6)
        path.lineTo(20.2, 18.2)
        path.lineTo(3.8, 18.2)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == "settings":
        painter.setPen(QPen(color, 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for idx in range(8):
            ang = idx * (math.pi / 4.0)
            x1 = 12.0 + 5.7 * math.cos(ang)
            y1 = 12.0 + 5.7 * math.sin(ang)
            x2 = 12.0 + 8.1 * math.cos(ang)
            y2 = 12.0 + 8.1 * math.sin(ang)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        painter.setPen(stroke_pen)
        painter.drawEllipse(QPointF(12.0, 12.0), 4.8, 4.8)
        painter.drawEllipse(QPointF(12.0, 12.0), 1.8, 1.8)
    elif kind == "sound":
        painter.setPen(stroke_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(5.0, 5.2, 14.0, 13.6), 0, 180 * 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(4.0, 11.8, 3.6, 6.8), 1.8, 1.8)
        painter.drawRoundedRect(QRectF(16.4, 11.8, 3.6, 6.8), 1.8, 1.8)
    elif kind == "close":
        painter.setPen(QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(7.2, 7.2), QPointF(16.8, 16.8))
        painter.drawLine(QPointF(16.8, 7.2), QPointF(7.2, 16.8))
    elif kind == "prev":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(5.2, 6.2, 2.4, 11.6), 1.2, 1.2)
        painter.drawPolygon(QPolygonF([QPointF(18.6, 6.2), QPointF(18.6, 17.8), QPointF(9.2, 12.0)]))
    elif kind == "next":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([QPointF(5.4, 6.2), QPointF(5.4, 17.8), QPointF(14.8, 12.0)]))
        painter.drawRoundedRect(QRectF(16.4, 6.2, 2.4, 11.6), 1.2, 1.2)
    elif kind == "play":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([QPointF(7.8, 5.2), QPointF(7.8, 18.8), QPointF(19.2, 12.0)]))
    elif kind == "pause":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(6.4, 5.6, 3.8, 12.8), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(13.8, 5.6, 3.8, 12.8), 1.5, 1.5)

    painter.end()
    pm.setDevicePixelRatio(scale_factor)
    return pm


def make_vector_icon(kind: str, size: int, color: QColor, dpr: float = 2.0) -> QIcon:
    return QIcon(make_vector_pixmap(kind, size, color, dpr=dpr))


AD_TITLES = frozenset({
    "advertisement",
    "anuncio",
    "publicidad",
    "sponsored",
    "patrocinado",
})

_BROWSER_HINTS = ("chrome", "msedge", "edge", "firefox", "brave", "opera", "vivaldi", "arc")


class MediaSignals(QObject):
    # has_session, app_id, title, artist, playing, duration, position, thumb_state, thumb_b64
    updated = pyqtSignal(
        bool,
        str,
        str,
        str,
        bool,
        float,
        float,
        str,
        str,
        arguments=[
            "has_session",
            "app_id",
            "title",
            "artist",
            "playing",
            "duration",
            "position",
            "thumb_state",
            "thumb_b64",
        ],
    )
    restart_done = pyqtSignal(arguments=[])


class PersistentMediaWorker:
    """Cliente persistente WinRT GSMTC sin spawns repetidos de PowerShell."""

    def __init__(self, signals: MediaSignals):
        self.signals = signals
        self._cmd_queue: queue.Queue[tuple[str, int | None]] = queue.Queue()
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._ready = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def request_poll(self) -> None:
        # Evitar acumular múltiples POLL en cola
        if self._cmd_queue.qsize() < 2:
            self._cmd_queue.put(("POLL", None))

    def send_action(self, cmd: str, fallback_vk: int | None = None) -> None:
        self._cmd_queue.put((cmd, fallback_vk))

    def stop(self) -> None:
        self._stop_event.set()
        self._cmd_queue.put(("QUIT", None))
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass

    def _start_process(self) -> bool:
        encoded = base64.b64encode(_PS_MEDIA_WORKER_SCRIPT.encode("utf-16le")).decode("ascii")
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-EncodedCommand", encoded],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            ready_line = self._proc.stdout.readline().strip() if self._proc.stdout else ""
            self._ready = (ready_line == "READY")
            return self._ready
        except Exception:
            self._proc = None
            self._ready = False
            return False

    def _kill_process(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
            except Exception:
                pass
            self._proc = None
        self._ready = False

    def _run(self) -> None:
        self._start_process()

        while not self._stop_event.is_set():
            try:
                cmd, fallback_vk = self._cmd_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if cmd == "QUIT":
                break

            # Si el worker aún no está listo o murió, intentar reiniciar o usar tecla multimedia directa
            if not self._ready or self._proc is None or self._proc.poll() is not None:
                if fallback_vk is not None:
                    send_hardware_media_key(fallback_vk)
                self._kill_process()
                if not self._start_process():
                    time.sleep(0.5)
                    continue

            try:
                assert self._proc is not None and self._proc.stdin and self._proc.stdout
                self._proc.stdin.write(f"{cmd}\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline().strip()
                if not raw:
                    raise RuntimeError("Empty response from media worker")

                data = json.loads(raw)
                has_session = bool(data.get("has_session", False))
                action_ok = bool(data.get("action_ok", False))

                if fallback_vk is not None and not action_ok:
                    send_hardware_media_key(fallback_vk)

                app_id = (data.get("app_id") or "").strip()
                title = (data.get("title") or "").strip()
                artist = (data.get("artist") or "").strip()
                playing = bool(data.get("playing", False))
                duration = float(data.get("duration") or 0.0)
                position = float(data.get("position") or 0.0)
                thumb_state = str(data.get("thumb_state") or "unchanged")
                thumb_b64 = str(data.get("thumb_b64") or "")

                self.signals.updated.emit(
                    has_session,
                    app_id,
                    title,
                    artist,
                    playing,
                    duration,
                    position,
                    thumb_state,
                    thumb_b64,
                )
            except Exception:
                if fallback_vk is not None:
                    send_hardware_media_key(fallback_vk)
                self._kill_process()

        self._kill_process()


class WavyProgressBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(22)
        self.progress = 0.0
        self.duration = 0.0
        self.base_position = 0.0
        self.base_timestamp = time.monotonic()
        self.phase = 0.0
        self.is_playing = False

        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self.update_wave)

    def showEvent(self, event):
        super().showEvent(event)
        self._recompute_progress()
        if not self.anim_timer.isActive():
            self.anim_timer.start(100)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.anim_timer.isActive():
            self.anim_timer.stop()

    def current_position(self) -> float:
        pos = self.base_position
        if self.is_playing:
            pos += max(0.0, time.monotonic() - self.base_timestamp)
        if self.duration > 0.0:
            return max(0.0, min(self.duration, pos))
        return 0.0

    def _recompute_progress(self) -> None:
        if self.duration > 0.0:
            self.progress = max(0.0, min(1.0, self.current_position() / self.duration))
        else:
            self.progress = 0.0

    def set_playing(self, playing: bool) -> None:
        if playing != self.is_playing:
            self.base_position = self.current_position()
            self.base_timestamp = time.monotonic()
            self.is_playing = playing
            self._recompute_progress()
            self.update()

    def sync_timeline(self, track_changed: bool, playing: bool, duration: float, position: float) -> None:
        now = time.monotonic()
        self.duration = max(0.0, duration)

        if self.duration <= 0.0:
            self.base_position = 0.0
            self.base_timestamp = now
            self.is_playing = playing
            self.progress = 0.0
            self.update()
            return

        clamped_pos = max(0.0, min(self.duration, position))
        current_pos = self.current_position()
        state_changed = (playing != self.is_playing)
        large_drift = abs(clamped_pos - current_pos) > 1.25

        # Evitar saltos hacia atrás por granularidad de GSMTC cuando la misma canción sigue sonando
        if track_changed or state_changed or not playing or large_drift:
            self.base_position = clamped_pos
            self.base_timestamp = now

        self.is_playing = playing
        self._recompute_progress()
        self.update()

    def reset(self) -> None:
        self.is_playing = False
        self.duration = 0.0
        self.base_position = 0.0
        self.base_timestamp = time.monotonic()
        self.progress = 0.0
        self.update()

    def update_wave(self):
        if not self.isVisible():
            return
        if self.is_playing:
            self._recompute_progress()
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        left_pad = 6.0
        right_pad = 6.0
        usable_w = max(1.0, float(self.width()) - left_pad - right_pad)
        h = self.height() / 2.0
        clamped = max(0.0, min(1.0, self.progress))
        progress_x = left_pad + usable_w * clamped

        # Línea base fija
        pen_bg = QPen(QColor(255, 255, 255, 50), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen_bg)
        painter.drawLine(QPointF(left_pad, h), QPointF(left_pad + usable_w, h))

        # Línea de progreso fija
        if progress_x - left_pad > 1.0:
            pen_fill = QPen(QColor(145, 210, 255, 240), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen_fill)
            painter.drawLine(QPointF(left_pad, h), QPointF(progress_x, h))

        # Indicador limpio
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 255))
        painter.drawEllipse(QPointF(progress_x, h), 4.5, 4.5)


class LiquidGlassIsland(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self.panel_width = 460
        self.panel_height = 165
        self.setFixedSize(self.panel_width, self.panel_height)

        self.is_expanded = False
        self.is_playing = False
        self.hide_counter = 0
        self._triggered_by_hover = False
        self._glass_applied = False
        self._current_track_key = ""
        self._restarting_app = False
        self._last_ad_restart_ts = 0.0

        self.init_ui()
        self.update_screen_metrics()
        self.move(self.target_x, self.hidden_y)

        # Aplicar cristal nativo, región redondeada y flags sin foco una sola vez
        self._ensure_glass_setup()

        primary = QApplication.primaryScreen()
        if primary is not None:
            primary.geometryChanged.connect(self.on_screen_geometry_changed)

        # Animación única de deslizamiento (sin reconectar señales en cada ciclo)
        self.slide_anim = QPropertyAnimation(self, b"pos", self)
        self.slide_anim.finished.connect(self._on_anim_finished)

        # Temporizador de control de visibilidad (cada 50ms para respuesta inmediata)
        self.visibility_timer = QTimer(self)
        self.visibility_timer.timeout.connect(self.check_state)
        self.visibility_timer.start(50)

        # Worker multimedia persistente (sin spawns lentos ni retrasos)
        self.media_signals = MediaSignals()
        self.media_signals.updated.connect(self.on_media_updated)
        self.media_signals.restart_done.connect(self._on_restart_done)
        self.media_worker = PersistentMediaWorker(self.media_signals)

        self.media_timer = QTimer(self)
        self.media_timer.timeout.connect(self.media_worker.request_poll)
        self.media_timer.start(750)
        self.media_worker.request_poll()

    def _ensure_glass_setup(self) -> None:
        if self._glass_applied:
            return
        try:
            apply_glass_effect(
                int(self.winId()),
                self.panel_width,
                self.panel_height,
                self.devicePixelRatioF(),
                radius=22,
            )
            self._glass_applied = True
        except Exception:
            pass

    def _get_target_screen_geometry(self) -> QRect:
        screen = QApplication.primaryScreen()
        if screen is None:
            return QRect(0, 0, 1920, 1080)
        return screen.geometry()

    def update_screen_metrics(self) -> None:
        screen = self._get_target_screen_geometry()
        self.target_x = screen.x() + (screen.width() - self.panel_width) // 2
        self.shown_y = screen.y() + 12
        self.hidden_y = screen.y() - self.panel_height - 20

    def on_screen_geometry_changed(self, _geom: QRect) -> None:
        self.update_screen_metrics()
        if self.is_expanded:
            self.move(self.target_x, self.shown_y)
        elif not self.isVisible():
            self.move(self.target_x, self.hidden_y)

    def _get_hud_monitor(self):
        try:
            return win32api.MonitorFromWindow(int(self.winId()), win32con.MONITOR_DEFAULTTOPRIMARY)
        except Exception:
            return win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)

    @staticmethod
    def _is_window_cloaked(hwnd: int) -> bool:
        cloaked = ctypes.c_int(0)
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return res == 0 and cloaked.value != 0

    def _has_visible_normal_window(self) -> bool:
        """Comprueba si existe alguna ventana normal visible (no minimizada ni cloaked) en el monitor del HUD."""
        self_hwnd = int(self.winId())
        hud_mon = self._get_hud_monitor()
        found = False

        def enum_cb(hwnd, _):
            nonlocal found
            if found or hwnd == self_hwnd:
                return True
            try:
                if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                    return True
                cls = win32gui.GetClassName(hwnd)
                if cls in SHELL_CLASSES:
                    return True
                ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                if (ex_style & win32con.WS_EX_TOOLWINDOW) and not (ex_style & win32con.WS_EX_APPWINDOW):
                    return True
                if self._is_window_cloaked(hwnd):
                    return True
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if (right - left) < 40 or (bottom - top) < 40:
                    return True
                mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONULL)
                if mon == hud_mon:
                    found = True
                    return False
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(enum_cb, None)
        except Exception:
            pass
        return found

    def is_fullscreen_game_active(self) -> bool:
        # 1. Estado global Direct3D pantalla completa exclusiva
        try:
            quns = ctypes.c_int(0)
            if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(quns)) == 0:
                if quns.value == QUNS_RUNNING_D3D_FULL_SCREEN:
                    return True
        except Exception:
            pass

        # 2. Ventana en primer plano cubriendo todo el monitor (fullscreen o borderless)
        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd or hwnd == int(self.winId()):
                return False
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return False
            cls = win32gui.GetClassName(hwnd)
            if cls in SHELL_CLASSES:
                return False

            hmon_fg = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            hmon_hud = self._get_hud_monitor()
            if hmon_fg != hmon_hud:
                return False

            mon_info = win32api.GetMonitorInfo(hmon_fg)
            m_left, m_top, m_right, m_bottom = mon_info["Monitor"]
            w_left, w_top, w_right, w_bottom = mon_info["Work"]

            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            covers_monitor = (
                left <= m_left and top <= m_top and right >= m_right and bottom >= m_bottom
            )
            if not covers_monitor:
                return False

            # Si la barra de tareas está visible (Work != Monitor), cualquier ventana que cubra Monitor entero es fullscreen/borderless
            taskbar_visible = (w_left, w_top, w_right, w_bottom) != (m_left, m_top, m_right, m_bottom)
            if taskbar_visible:
                return True

            # Si la barra de tareas está auto-ocultada, distinguir maximizada normal vs juego sin bordes/fullscreen
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
            has_caption = bool(style & win32con.WS_CAPTION)
            is_maximized = bool(style & win32con.WS_MAXIMIZE)
            return (not is_maximized) or (not has_caption)
        except Exception:
            return False

    def is_desktop_focused(self) -> bool:
        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd or hwnd == int(self.winId()):
                return not self._has_visible_normal_window()

            try:
                cls = win32gui.GetClassName(hwnd)
            except Exception:
                return not self._has_visible_normal_window()

            if cls in DESKTOP_CLASSES:
                return True
            if cls in TASKBAR_CLASSES:
                # Evitar mostrar sobre una ventana maximizada si solo se hizo clic en la barra de tareas
                return not self._has_visible_normal_window()
            return False
        except Exception:
            return False

    def is_mouse_at_top_trigger(self) -> bool:
        pos = QCursor.pos()
        screen = self._get_target_screen_geometry()
        center_x = screen.x() + screen.width() // 2
        return (
            (center_x - 180 <= pos.x() <= center_x + 180)
            and (screen.y() <= pos.y() <= screen.y() + 10)
        )

    def is_mouse_over_panel(self) -> bool:
        if not self.is_expanded:
            return False
        pos = QCursor.pos()
        target_rect = QRect(self.target_x, self.shown_y, self.panel_width, self.panel_height)
        current_rect = self.geometry()
        return (
            current_rect.adjusted(-16, -16, 16, 16).contains(pos)
            or target_rect.adjusted(-16, -16, 16, 16).contains(pos)
        )

    def check_state(self) -> None:
        # 1. Juego a pantalla completa o sin bordes activo: ocultar completamente al instante
        if self.is_fullscreen_game_active():
            self.hide_counter = 0
            self._triggered_by_hover = False
            if self.is_expanded or self.isVisible():
                self.animate_hide(fast=True)
            return

        desktop_active = self.is_desktop_focused()
        hover_active = self.is_mouse_at_top_trigger() or self.is_mouse_over_panel()
        want_visible = desktop_active or hover_active

        if want_visible:
            self.hide_counter = 0
            if not desktop_active:
                self._triggered_by_hover = True
            else:
                self._triggered_by_hover = False
            if not self.is_expanded:
                self.animate_show()
        else:
            self.hide_counter += 1
            # Pequeño margen antirebote (200ms) solo al salir del hover; inmediato (50ms) al cambiar a ventana normal
            threshold = 4 if self._triggered_by_hover else 1
            if self.hide_counter >= threshold and self.is_expanded:
                self.animate_hide(fast=False)

    def animate_show(self) -> None:
        self.is_expanded = True
        self.slide_anim.stop()
        if not self.isVisible():
            self.move(self.target_x, self.hidden_y)
            self.show()
            self._ensure_glass_setup()

        self.slide_anim.setDuration(220)
        self.slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide_anim.setStartValue(self.pos())
        self.slide_anim.setEndValue(QPoint(self.target_x, self.shown_y))
        self.slide_anim.start()

    def animate_hide(self, fast: bool = False) -> None:
        self.is_expanded = False
        self.slide_anim.stop()
        if fast:
            self.move(self.target_x, self.hidden_y)
            self.hide()
            return

        if not self.isVisible():
            self.move(self.target_x, self.hidden_y)
            return

        self.slide_anim.setDuration(180)
        self.slide_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.slide_anim.setStartValue(self.pos())
        self.slide_anim.setEndValue(QPoint(self.target_x, self.hidden_y))
        self.slide_anim.start()

    def _on_anim_finished(self) -> None:
        if not self.is_expanded:
            self.hide()

    def init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(18, 12, 18, 14)
        main_layout.setSpacing(8)

        dpr = max(1.0, self.devicePixelRatioF())
        icon_color = QColor(240, 244, 250, 230)

        # Fila superior de iconos vectoriales
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        shortcuts = [
            ("music", "spotify:"),
        ]

        for icon_kind, cmd in shortcuts:
            btn = QPushButton()
            btn.setFixedSize(28, 28)
            btn.setIcon(make_vector_icon(icon_kind, 15, icon_color, dpr=dpr))
            btn.setIconSize(QSize(15, 15))
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("""
                QPushButton {
                    background: rgba(255, 255, 255, 20);
                    border: none;
                    border-radius: 14px;
                }
                QPushButton:hover {
                    background: rgba(255, 255, 255, 48);
                }
            """)
            btn.clicked.connect(lambda checked, c=cmd: self._launch_shortcut(c))
            top_bar.addWidget(btn)

        top_bar.addStretch()

        close_btn = QPushButton()
        close_btn.setFixedSize(24, 24)
        close_btn.setIcon(make_vector_icon("close", 13, QColor(255, 255, 255, 160), dpr=dpr))
        close_btn.setIconSize(QSize(13, 13))
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                border-radius: 12px;
            }
            QPushButton:hover { background: rgba(255, 80, 80, 140); }
        """)
        close_btn.clicked.connect(QApplication.quit)
        top_bar.addWidget(close_btn)

        main_layout.addLayout(top_bar)

        # Fila central multimedia
        media_row = QHBoxLayout()
        media_row.setSpacing(14)

        self._placeholder_pixmap = make_vector_pixmap(
            "music", 26, QColor(255, 255, 255, 190), dpr=dpr
        )
        self.album_art = QLabel()
        self.album_art.setFixedSize(60, 60)
        self.album_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._reset_album_art()
        media_row.addWidget(self.album_art)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)
        info_layout.addStretch()

        self.title_label = QLabel("Nada reproduciéndose")
        self.title_label.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.title_label.setStyleSheet("color: white; background: transparent;")

        self.artist_label = QLabel("Listo para controlar medios")
        self.artist_label.setFont(QFont("Segoe UI", 9))
        self.artist_label.setStyleSheet("color: rgba(255, 255, 255, 175); background: transparent;")

        info_layout.addWidget(self.title_label)
        info_layout.addWidget(self.artist_label)
        info_layout.addStretch()
        media_row.addLayout(info_layout, stretch=1)

        btn_style = """
            QPushButton {
                background: transparent;
                border: none;
                border-radius: 17px;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 34); }
        """
        self._play_icon = make_vector_icon("play", 18, QColor(255, 255, 255, 245), dpr=dpr)
        self._pause_icon = make_vector_icon("pause", 18, QColor(255, 255, 255, 245), dpr=dpr)

        self.prev_btn = QPushButton()
        self.prev_btn.setFixedSize(34, 34)
        self.prev_btn.setIcon(make_vector_icon("prev", 16, QColor(255, 255, 255, 230), dpr=dpr))
        self.prev_btn.setIconSize(QSize(16, 16))
        self.prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_btn.setStyleSheet(btn_style)
        self.prev_btn.clicked.connect(self.prev_track)

        self.play_btn = QPushButton()
        self.play_btn.setFixedSize(38, 38)
        self.play_btn.setIcon(self._play_icon)
        self.play_btn.setIconSize(QSize(18, 18))
        self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setStyleSheet("""
            QPushButton {
                background: rgba(255, 255, 255, 24);
                border: none;
                border-radius: 19px;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 48); }
        """)
        self.play_btn.clicked.connect(self.toggle_play_pause)

        self.next_btn = QPushButton()
        self.next_btn.setFixedSize(34, 34)
        self.next_btn.setIcon(make_vector_icon("next", 16, QColor(255, 255, 255, 230), dpr=dpr))
        self.next_btn.setIconSize(QSize(16, 16))
        self.next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.setStyleSheet(btn_style)
        self.next_btn.clicked.connect(self.next_track)

        media_row.addWidget(self.prev_btn)
        media_row.addWidget(self.play_btn)
        media_row.addWidget(self.next_btn)

        main_layout.addLayout(media_row)

        # Onda de progreso
        self.wave_bar = WavyProgressBar()
        main_layout.addWidget(self.wave_bar)

    @staticmethod
    def _launch_shortcut(target: str) -> None:
        try:
            os.startfile(target)
        except Exception:
            pass

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 22, 32, 228))
        painter.drawRoundedRect(self.rect(), 22, 22)

    def _reset_album_art(self) -> None:
        self._has_album_art = False
        self.album_art.setStyleSheet("""
            background-color: rgba(255, 255, 255, 22);
            border-radius: 12px;
        """)
        self.album_art.setText("")
        self.album_art.setPixmap(self._placeholder_pixmap)

    def _set_album_art_b64(self, thumb_b64: str) -> None:
        try:
            raw = base64.b64decode(thumb_b64)
            src = QPixmap()
            if not src.loadFromData(raw) or src.isNull():
                self._reset_album_art()
                return

            size = 60
            dpr = max(1.0, self.devicePixelRatioF())
            px_size = int(round(size * dpr))

            scaled = src.scaled(
                px_size,
                px_size,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            crop_x = max(0, (scaled.width() - px_size) // 2)
            crop_y = max(0, (scaled.height() - px_size) // 2)
            cropped = scaled.copy(crop_x, crop_y, px_size, px_size)

            rounded = QPixmap(px_size, px_size)
            rounded.fill(Qt.GlobalColor.transparent)
            painter = QPainter(rounded)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            clip = QPainterPath()
            r_px = 12.0 * dpr
            clip.addRoundedRect(0.0, 0.0, float(px_size), float(px_size), r_px, r_px)
            painter.setClipPath(clip)
            painter.drawPixmap(0, 0, cropped)
            painter.end()

            rounded.setDevicePixelRatio(dpr)
            self._has_album_art = True
            self.album_art.setStyleSheet("background: transparent; border-radius: 12px;")
            self.album_art.setText("")
            self.album_art.setPixmap(rounded)
        except Exception:
            self._reset_album_art()

    def toggle_play_pause(self) -> None:
        self.is_playing = not self.is_playing
        self.wave_bar.set_playing(self.is_playing)
        self.play_btn.setIcon(self._pause_icon if self.is_playing else self._play_icon)
        self.media_worker.send_action("PLAYPAUSE", win32con.VK_MEDIA_PLAY_PAUSE)
        QTimer.singleShot(250, self.media_worker.request_poll)

    def prev_track(self) -> None:
        self.media_worker.send_action("PREV", win32con.VK_MEDIA_PREV_TRACK)
        QTimer.singleShot(250, self.media_worker.request_poll)

    def next_track(self) -> None:
        self.media_worker.send_action("NEXT", win32con.VK_MEDIA_NEXT_TRACK)
        QTimer.singleShot(250, self.media_worker.request_poll)

    @staticmethod
    def _is_advertisement(app_id: str, title: str, artist: str, duration: float, playing: bool) -> bool:
        if not playing:
            return False
        app = app_id.strip().lower()
        if any(b in app for b in _BROWSER_HINTS):
            return False

        t = title.strip().lower()
        a = artist.strip().lower()
        if not t:
            return False

        if t in AD_TITLES and (not a or "spotify" in a or (0.0 < duration <= 65.0)):
            return True
        if ("spotify" in app or not app) and t == "spotify" and not a and duration <= 65.0:
            return True
        return False

    def _trigger_ad_restart(self, app_id: str) -> None:
        now = time.monotonic()
        if self._restarting_app or (now - self._last_ad_restart_ts) < 15.0:
            return

        self._restarting_app = True
        self._last_ad_restart_ts = now
        self._current_track_key = ""
        self.is_playing = False
        self.wave_bar.reset()
        self._reset_album_art()
        self.play_btn.setIcon(self._play_icon)
        self.title_label.setText("Anuncio detectado")
        self.artist_label.setText("Reiniciando aplicación...")

        def worker() -> None:
            app_low = app_id.strip().lower()
            is_spotify = ("spotify" in app_low) or (not app_low)
            proc_name = "Spotify.exe" if is_spotify else (os.path.basename(app_id) if app_low.endswith(".exe") else None)

            try:
                if proc_name:
                    subprocess.run(
                        ["taskkill", "/IM", proc_name, "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=5,
                    )
                time.sleep(0.9)

                if is_spotify:
                    os.startfile("spotify:")
                elif "!" in app_id:
                    subprocess.Popen(
                        ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )

                time.sleep(2.8)
                self.media_worker.send_action("PLAY", None)
                time.sleep(1.2)
                self.media_worker.send_action("PLAY", None)
            except Exception:
                pass
            finally:
                self.media_signals.restart_done.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _on_restart_done(self) -> None:
        self._restarting_app = False
        self.media_worker.request_poll()

    def on_media_updated(
        self,
        has_session: bool,
        app_id: str,
        title: str,
        artist: str,
        playing: bool,
        duration: float,
        position: float,
        thumb_state: str,
        thumb_b64: str,
    ) -> None:
        if self._restarting_app:
            return

        if has_session and self._is_advertisement(app_id, title, artist, duration, playing):
            self._trigger_ad_restart(app_id)
            return

        if not has_session or (not title and not artist):
            self._current_track_key = ""
            self.title_label.setText("Nada reproduciéndose")
            self.artist_label.setText("Listo para controlar medios")
            self.is_playing = False
            self.wave_bar.reset()
            self._reset_album_art()
            self.play_btn.setIcon(self._play_icon)
            return

        track_key = f"{title}|{artist}"
        track_changed = track_key != self._current_track_key
        self._current_track_key = track_key

        display_title = title if title else "Sin título"
        display_artist = artist if artist else "Desconocido"
        if len(display_title) > 30:
            display_title = display_title[:30] + "..."
        if len(display_artist) > 35:
            display_artist = display_artist[:35] + "..."

        self.title_label.setText(display_title)
        self.artist_label.setText(display_artist)
        self.is_playing = playing
        self.wave_bar.sync_timeline(track_changed, playing, duration, position)
        self.play_btn.setIcon(self._pause_icon if playing else self._play_icon)

        if thumb_state == "image" and thumb_b64:
            self._set_album_art_b64(thumb_b64)
        elif thumb_state == "none":
            self._reset_album_art()

    def cleanup(self) -> None:
        self.visibility_timer.stop()
        self.media_timer.stop()
        self.media_worker.stop()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = LiquidGlassIsland()
    app.aboutToQuit.connect(window.cleanup)
    sys.exit(app.exec())
