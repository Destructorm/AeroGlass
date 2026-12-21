import base64
import binascii
import ctypes
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import winreg
from collections import Counter
from functools import partial
from typing import Literal, Protocol, cast

from _ctypes import COMError
import comtypes
from pycaw.pycaw import AudioUtilities
from pycaw.constants import DEVICE_STATE, EDataFlow, ERole
from PyQt6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QLinearGradient,
    QMouseEvent,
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
    QMessageBox,
    QMenu,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
import win32api
import win32con
import win32gui

from i18n import tr
from system_monitor import SystemMonitorPanel


VERSION = "1.3.1"
_EXECUTABLE_NAME = "AeroGlass.exe"
_STARTUP_TASK_NAME = "AeroGlass"
_INSTANCE_MUTEX_NAME = r"Local\AeroGlass-SingleInstance"
GITHUB_REPO = "Destructorm/AeroGlass"
MAX_UPDATE_SIZE = 200 * 1024 * 1024
_LOGGER = logging.getLogger(__name__)


def _acquire_single_instance_mutex(
    kernel32=None,
):
    if kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateMutexW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    handle = kernel32.CreateMutexW(None, True, _INSTANCE_MUTEX_NAME)
    if not handle:
        return False, None, kernel32
    if ctypes.get_last_error() == 183:
        kernel32.CloseHandle(handle)
        return False, None, kernel32
    return True, handle, kernel32


def _close_instance_mutex(handle, kernel32) -> None:
    if handle:
        kernel32.CloseHandle(handle)


def _dominant_art_color(image: QImage) -> QColor | None:
    if image.isNull():
        return None
    sample = image.convertToFormat(QImage.Format.Format_RGB32).scaled(
        24,
        24,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    buckets: Counter[tuple[int, int, int]] = Counter()
    for y in range(sample.height()):
        for x in range(sample.width()):
            color = sample.pixelColor(x, y)
            if color.hsvSaturation() < 45 or color.lightness() < 24:
                continue
            bucket = (color.red() // 32, color.green() // 32, color.blue() // 32)
            buckets[bucket] += 1
    if not buckets:
        return None
    red, green, blue = max(buckets, key=lambda bucket: buckets[bucket])
    return QColor(
        min(255, red * 32 + 16),
        min(255, green * 32 + 16),
        min(255, blue * 32 + 16),
    )

# Constantes Win32 / DWM
DWMWA_TRANSITIONS_FORCEDISABLED = 3
DWMWA_EXCLUDED_FROM_PEEK = 12
DWMWA_CLOAKED = 14
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1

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
    if (-not $netTask.Wait(5000)) {
        throw [System.TimeoutException]::new('WinRT operation timed out')
    }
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
    $all = $mgr.GetSessions()
    if ($s) {
        try {
            if ($s.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Playing') { return $s }
        } catch {}
    }
    foreach ($candidate in $all) {
        try {
            if ($candidate.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Playing') {
                return $candidate
            }
        } catch {}
    }
    if ($s) { return $s }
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

    $session = Get-TargetSession

    try {
        if ($cmd -eq 'PLAYPAUSE' -and $session) {
            [void](Await ($session.TryTogglePlayPauseAsync()) ([bool]))
            Start-Sleep -Milliseconds 60
        } elseif ($cmd -eq 'NEXT' -and $session) {
            [void](Await ($session.TrySkipNextAsync()) ([bool]))
            Start-Sleep -Milliseconds 100
        } elseif ($cmd -eq 'PREV' -and $session) {
            [void](Await ($session.TrySkipPreviousAsync()) ([bool]))
            Start-Sleep -Milliseconds 100
        } elseif ($cmd -match '^SEEK:(\d+)$' -and $session) {
            $seekTicks = 0L
            if ([long]::TryParse($Matches[1], [ref]$seekTicks)) {
                [void](Await ($session.TryChangePlaybackPositionAsync($seekTicks)) ([bool]))
                Start-Sleep -Milliseconds 60
            }
        }
    } catch {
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
            Write-Output '{"has_session":false,"thumb_state":"none","thumb_b64":""}'
        }
    } else {
        $script:lastTrackKey = ''
        $script:hasThumb = $false
        $script:thumbAttempts = 0
        Write-Output '{"has_session":false,"thumb_state":"none","thumb_b64":""}'
    }
    [Console]::Out.Flush()
}
'''


def apply_glass_effect(hwnd: int) -> None:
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

    square = ctypes.c_int(DWMWCP_DONOTROUND)
    dwm.DwmSetWindowAttribute(
        hwnd,
        DWMWA_WINDOW_CORNER_PREFERENCE,
        ctypes.byref(square),
        ctypes.sizeof(square),
    )

def send_hardware_media_key(vk_code: int) -> None:
    """Envía una tecla multimedia si no se puede iniciar el worker GSMTC."""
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
    elif kind == "minimize":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(5.0, 10.5, 14.0, 3.0), 1.5, 1.5)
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


def _parse_version(version: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version.strip(), re.IGNORECASE)
    if match is None:
        raise ValueError(f"Versión no válida: {version}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _download_verified_update(download_url: str, expected_digest: str) -> str:
    parsed_url = urllib.parse.urlparse(download_url)
    expected_path = f"/{GITHUB_REPO}/releases/download/".casefold()
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "github.com"
        or not parsed_url.path.casefold().startswith(expected_path)
    ):
        raise ValueError("La descarga no pertenece a una release HTTPS del repositorio configurado.")

    digest_prefix = "sha256:"
    if not expected_digest.startswith(digest_prefix):
        raise ValueError("La release no publica un SHA-256 verificable para el ejecutable.")
    expected_sha256 = expected_digest[len(digest_prefix):].lower()
    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None:
        raise ValueError("El SHA-256 de la release no tiene un formato válido.")

    request = urllib.request.Request(
        download_url,
        headers={
            "User-Agent": "LiquidIsland-Updater",
            "Accept": "application/octet-stream",
        },
    )
    temp_path = ""
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            final_url = urllib.parse.urlparse(response.geturl())
            allowed_hosts = {
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }
            if final_url.scheme != "https" or final_url.hostname not in allowed_hosts:
                raise ValueError("La redirección de descarga no es de un host de GitHub permitido.")

            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_UPDATE_SIZE:
                raise ValueError("El ejecutable supera el tamaño máximo permitido.")

            digest = hashlib.sha256()
            total_size = 0
            with tempfile.NamedTemporaryFile(
                prefix="LiquidIsland_update_",
                suffix=".exe",
                delete=False,
            ) as update_file:
                temp_path = update_file.name
                while chunk := response.read(1024 * 1024):
                    total_size += len(chunk)
                    if total_size > MAX_UPDATE_SIZE:
                        raise ValueError("El ejecutable supera el tamaño máximo permitido.")
                    digest.update(chunk)
                    update_file.write(chunk)

        if total_size == 0 or digest.hexdigest() != expected_sha256:
            raise ValueError("La descarga no coincide con el SHA-256 publicado por GitHub.")
        with open(temp_path, "rb") as update_file:
            if update_file.read(2) != b"MZ":
                raise ValueError("El archivo descargado no es un ejecutable de Windows válido.")
        return temp_path
    except Exception:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


def _start_update_helper(new_exe: str, current_exe: str) -> None:
    def encode_path(path: str) -> str:
        return base64.b64encode(path.encode("utf-16le")).decode("ascii")

    source_b64 = encode_path(new_exe)
    target_b64 = encode_path(current_exe)
    log_b64 = encode_path(os.path.join(tempfile.gettempdir(), "LiquidIsland_update.log"))
    helper_script = f"""
$ErrorActionPreference = 'Stop'
$source = [System.Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{source_b64}'))
$target = [System.Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{target_b64}'))
$log = [System.Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{log_b64}'))
$replacePath = $target + '.update'
try {{
    $oldProcess = Get-Process -Id {os.getpid()} -ErrorAction SilentlyContinue
    if ($null -ne $oldProcess -and -not $oldProcess.WaitForExit(30000)) {{
        throw 'La aplicación no se cerró a tiempo.'
    }}
    Copy-Item -LiteralPath $source -Destination $replacePath -Force
    Move-Item -LiteralPath $replacePath -Destination $target -Force
    Start-Process -FilePath $target
}}
catch {{
    $_.ToString() | Out-File -LiteralPath $log -Encoding utf8 -Append
    if (Test-Path -LiteralPath $replacePath) {{
        Remove-Item -LiteralPath $replacePath -Force -ErrorAction SilentlyContinue
    }}
    exit 1
}}
Remove-Item -LiteralPath $source -Force -ErrorAction SilentlyContinue
"""
    encoded_script = base64.b64encode(helper_script.encode("utf-16le")).decode("ascii")
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded_script,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        if os.path.exists(new_exe):
            os.unlink(new_exe)
        raise
    QApplication.quit()


def descargar_e_instalar(download_url: str, expected_digest: str) -> None:
    if not getattr(sys, "frozen", False):
        return
    current_exe = os.path.abspath(sys.executable)
    if os.path.basename(current_exe).casefold() != _EXECUTABLE_NAME.casefold():
        raise RuntimeError(
            f"La autoactualización solo está habilitada para {_EXECUTABLE_NAME}."
        )

    new_exe = _download_verified_update(download_url, expected_digest)
    _start_update_helper(new_exe, current_exe)


def comprobar_actualizaciones() -> None:
    if not getattr(sys, "frozen", False):
        return

    try:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={
                "User-Agent": "AeroGlass-Updater",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            release = json.loads(response.read().decode("utf-8"))

        latest_version = str(release.get("tag_name", "")).strip()
        if _parse_version(latest_version) <= _parse_version(VERSION):
            return

        asset = next(
            (
                item for item in release.get("assets", [])
                if item.get("name", "").casefold() == _EXECUTABLE_NAME.casefold()
            ),
            None,
        )
        if asset is None:
            raise ValueError(f"La release nueva no contiene {_EXECUTABLE_NAME}.")

        download_url = str(asset.get("browser_download_url", ""))
        digest = str(asset.get("digest", ""))
        descargar_e_instalar(download_url, digest)
    except Exception as exc:
        print(f"No se pudo comprobar o instalar actualizaciones: {exc}")


class MediaSignals(QObject):
    # has_session, title, artist, playing, duration, position, thumb_state, thumb_b64
    updated = pyqtSignal(
        bool,
        str,
        str,
        bool,
        float,
        float,
        str,
        str,
        arguments=[
            "has_session",
            "title",
            "artist",
            "playing",
            "duration",
            "position",
            "thumb_state",
            "thumb_b64",
        ],
    )
    failed = pyqtSignal(str, arguments=["message"])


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

    def seek_to(self, position: float) -> None:
        position_ticks = int(max(0.0, position) * 10_000_000)
        self._cmd_queue.put(("SEEK", position_ticks))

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
            if not self._ready:
                self.signals.failed.emit(
                    tr("Windows did not respond to media controls; retrying.")
                )
                self._kill_process()
            return self._ready
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self._kill_process()
            self.signals.failed.emit(tr("Could not start media controls: {error}", error=exc))
            return False

    def _kill_process(self) -> None:
        proc = self._proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            except OSError:
                pass
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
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

            is_seek = cmd == "SEEK"
            # Si el worker aún no está listo o murió, intentar reiniciar o usar tecla multimedia directa
            if not self._ready or self._proc is None or self._proc.poll() is not None:
                self._kill_process()
                if not self._start_process():
                    if fallback_vk is not None and not is_seek:
                        send_hardware_media_key(fallback_vk)
                    time.sleep(0.5)
                    continue

            try:
                assert self._proc is not None and self._proc.stdin and self._proc.stdout
                command_line = f"SEEK:{fallback_vk}" if is_seek and fallback_vk is not None else cmd
                self._proc.stdin.write(f"{command_line}\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline().strip()
                if not raw:
                    raise RuntimeError("Empty response from media worker")

                data = json.loads(raw)
                has_session = bool(data.get("has_session", False))

                if fallback_vk is not None and not is_seek and not has_session:
                    send_hardware_media_key(fallback_vk)

                title = (data.get("title") or "").strip()
                artist = (data.get("artist") or "").strip()
                playing = bool(data.get("playing", False))
                duration = float(data.get("duration") or 0.0)
                position = float(data.get("position") or 0.0)
                thumb_state = str(data.get("thumb_state") or "unchanged")
                thumb_b64 = str(data.get("thumb_b64") or "")

                self.signals.updated.emit(
                    has_session,
                    title,
                    artist,
                    playing,
                    duration,
                    position,
                    thumb_state,
                    thumb_b64,
                )
            except (OSError, ValueError, TypeError, AssertionError, subprocess.SubprocessError) as exc:
                self.signals.failed.emit(tr("Media connection lost: {error}", error=exc))
                self._kill_process()

        self._kill_process()


class WavyProgressBar(QWidget):
    position_changed = pyqtSignal(float, arguments=["position"])
    seek_requested = pyqtSignal(float, arguments=["position"])

    def __init__(self):
        super().__init__()
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.progress = 0.0
        self.duration = 0.0
        self.base_position = 0.0
        self.base_timestamp = time.monotonic()
        self.phase = 0.0
        self.is_playing = False
        self._is_seeking = False
        self._seek_target = 0.0
        self.accent_color = QColor(145, 210, 255, 240)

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
        if self.is_playing and not self._is_seeking:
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
            self.position_changed.emit(self.current_position())
            self.update()

    def sync_timeline(self, track_changed: bool, playing: bool, duration: float, position: float) -> None:
        if self._is_seeking:
            return
        now = time.monotonic()
        self.duration = max(0.0, duration)

        if self.duration <= 0.0:
            self.base_position = 0.0
            self.base_timestamp = now
            self.is_playing = playing
            self.progress = 0.0
            self.position_changed.emit(0.0)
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
        self.position_changed.emit(self.current_position())
        self.update()

    def reset(self) -> None:
        self.is_playing = False
        self._is_seeking = False
        self.duration = 0.0
        self.base_position = 0.0
        self.base_timestamp = time.monotonic()
        self.progress = 0.0
        self.position_changed.emit(0.0)
        self.update()

    def _preview_seek(self, x: float) -> None:
        if self.duration <= 0.0:
            return
        left_pad = 6.0
        usable_width = max(1.0, float(self.width()) - left_pad * 2)
        fraction = max(0.0, min(1.0, (x - left_pad) / usable_width))
        self._seek_target = self.duration * fraction
        self.base_position = self._seek_target
        self.base_timestamp = time.monotonic()
        self.progress = fraction
        self.position_changed.emit(self._seek_target)
        self.update()

    def mousePressEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton and self.duration > 0.0:
            self._is_seeking = True
            self._preview_seek(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and self._is_seeking:
            self._preview_seek(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton and self._is_seeking:
            self._preview_seek(event.position().x())
            target = self._seek_target
            self._is_seeking = False
            self.base_position = target
            self.base_timestamp = time.monotonic()
            self._recompute_progress()
            self.position_changed.emit(target)
            self.seek_requested.emit(target)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def update_wave(self):
        if not self.isVisible():
            return
        self.position_changed.emit(self.current_position())
        if self.is_playing:
            self._recompute_progress()
            self.update()

    def paintEvent(self, event):
        del event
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
            pen_fill = QPen(self.accent_color, 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen_fill)
            painter.drawLine(QPointF(left_pad, h), QPointF(progress_x, h))

        # Indicador limpio
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 255))
        painter.drawEllipse(QPointF(progress_x, h), 4.5, 4.5)


@dataclass(frozen=True)
class AudioEndpoint:
    device_id: str
    name: str
    is_default: bool


@dataclass(frozen=True)
class AudioSourceVolume:
    source_id: str
    name: str
    volume: int


class _AudioProcessLike(Protocol):
    def name(self) -> str: ...


class _AudioEndpointLike(Protocol):
    def GetId(self) -> str: ...


class _AudioDeviceEnumeratorLike(Protocol):
    def GetDefaultAudioEndpoint(
        self, data_flow: int, role: int
    ) -> _AudioEndpointLike: ...


class _SimpleAudioVolumeLike(Protocol):
    def GetMasterVolume(self) -> float: ...

    def SetMasterVolume(self, level: float, event_context: object | None) -> None: ...


class _AudioSessionLike(Protocol):
    State: int
    Process: _AudioProcessLike | None
    DisplayName: str
    SimpleAudioVolume: _SimpleAudioVolumeLike


class AudioSignals(QObject):
    updated = pyqtSignal(int, object, arguments=["system_volume", "sources"])
    devices_updated = pyqtSignal(object, object, arguments=["outputs", "inputs"])
    failed = pyqtSignal(str, arguments=["message"])
    devices_failed = pyqtSignal(str, arguments=["message"])


class AudioVolumeWorker:
    """Controla el volumen maestro y las sesiones activas de aplicaciones."""

    MUSIC_APP_PROCESS_NAMES = {
        "spotify.exe": "Spotify",
        "tidal.exe": "TIDAL",
        "applemusic.exe": "Apple Music",
        "apple music.exe": "Apple Music",
        "itunes.exe": "Apple Music",
        "ytmusic.exe": "YouTube Music",
        "youtube music.exe": "YouTube Music",
        "youtube-music.exe": "YouTube Music",
        "deezer.exe": "Deezer",
        "amazon music.exe": "Amazon Music",
        "amazonmusic.exe": "Amazon Music",
        "musicbee.exe": "MusicBee",
        "foobar2000.exe": "foobar2000",
        "aimp.exe": "AIMP",
        "qobuz.exe": "Qobuz",
        "pandora.exe": "Pandora",
    }
    MUSIC_APP_DISPLAY_NAMES = {
        "spotify": "Spotify",
        "tidal": "TIDAL",
        "applemusic": "Apple Music",
        "itunes": "Apple Music",
        "youtubemusic": "YouTube Music",
        "ytmusic": "YouTube Music",
        "deezer": "Deezer",
        "amazonmusic": "Amazon Music",
        "soundcloud": "SoundCloud",
        "pandora": "Pandora",
    }
    BROWSER_PROCESS_NAMES = frozenset({
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
    })

    def __init__(self, signals: AudioSignals):
        self.signals = signals
        self._commands: queue.Queue[tuple[str, int | str | None]] = queue.Queue()
        self._stop_event = threading.Event()
        self._last_error = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def request_audio_devices(self) -> None:
        self._commands.put(("devices", None))

    def set_output_device(self, device_id: str) -> None:
        self._commands.put(("output", device_id))

    def set_input_device(self, device_id: str) -> None:
        self._commands.put(("input", device_id))

    def set_system_volume(self, value: int) -> None:
        self._commands.put(("system", value))

    def set_source_volume(self, source_id: str, value: int) -> None:
        self._commands.put((f"source:{source_id}", value))

    def stop(self) -> None:
        self._stop_event.set()
        self._commands.put(("quit", None))

    @classmethod
    def _music_app_name(cls, process_name: str, display_name: str = "") -> str | None:
        process_key = os.path.basename(process_name.strip()).casefold()
        app_name = cls.MUSIC_APP_PROCESS_NAMES.get(process_key)
        if app_name is not None:
            return app_name
        if process_key not in cls.BROWSER_PROCESS_NAMES:
            return None

        display_key = re.sub(r"[^a-z0-9]+", "", display_name.casefold())
        if not display_key:
            return None
        for alias, app_name in cls.MUSIC_APP_DISPLAY_NAMES.items():
            if alias in display_key:
                return app_name
        return None

    @classmethod
    def _get_active_source_sessions(
        cls,
    ) -> dict[str, tuple[str, list[tuple[_AudioSessionLike, int]]]]:
        sources: dict[str, tuple[str, list[tuple[_AudioSessionLike, int]]]] = {}
        for raw_session in AudioUtilities.GetAllSessions():
            session = cast(_AudioSessionLike, raw_session)
            try:
                if int(session.State) != 1:
                    continue
                process = session.Process
                if process is None:
                    continue
                process_name = process.name().strip()
                process_key = os.path.basename(process_name).casefold()
                if not process_key or process_key == "liquidisland.exe":
                    continue
                display_name = str(session.DisplayName or "")
                name = cls._music_app_name(process_name, display_name)
                if name is None:
                    continue
                source_id = process_key
                if process_key in cls.BROWSER_PROCESS_NAMES:
                    source_id = f"{process_key}:{name.casefold()}"
                volume = round(session.SimpleAudioVolume.GetMasterVolume() * 100)
                if source_id not in sources:
                    sources[source_id] = (name, [])
                sources[source_id][1].append((session, volume))
            except Exception:
                continue
        return sources

    @classmethod
    def _get_active_sources(cls) -> list[AudioSourceVolume]:
        sources = cls._get_active_source_sessions()
        result = [
            AudioSourceVolume(
                source_id=source_id,
                name=name,
                volume=round(sum(volume for _, volume in sessions) / len(sessions)),
            )
            for source_id, (name, sessions) in sources.items()
            if sessions
        ]
        return sorted(result, key=lambda source: (source.name.casefold(), source.source_id))

    @classmethod
    def _set_source_volume(cls, source_id: str, value: int) -> None:
        sources = cls._get_active_source_sessions()
        sessions = sources.get(source_id, ("", []))[1]
        if not sessions:
            raise RuntimeError(tr("No active audio session for {source}.", source=source_id))
        for session, _ in sessions:
            session.SimpleAudioVolume.SetMasterVolume(value / 100.0, None)

    @staticmethod
    def _get_endpoint_volume():
        speaker = AudioUtilities.GetSpeakers()
        if speaker is None:
            raise RuntimeError(tr("Windows did not detect an audio output device."))
        return speaker.EndpointVolume

    @staticmethod
    def _get_audio_devices() -> tuple[list[AudioEndpoint], list[AudioEndpoint]]:
        enumerator = cast(
            _AudioDeviceEnumeratorLike,
            AudioUtilities.GetDeviceEnumerator(),
        )

        def get_devices(data_flow: int) -> list[AudioEndpoint]:
            try:
                default_id = str(
                    enumerator.GetDefaultAudioEndpoint(
                        data_flow, ERole.eMultimedia.value
                    ).GetId()
                )
            except COMError:
                default_id = ""

            devices = AudioUtilities.GetAllDevices(
                data_flow=data_flow,
                device_state=DEVICE_STATE.ACTIVE.value,
            )
            return sorted(
                (
                    AudioEndpoint(
                        device_id=str(device.id),
                        name=str(device.FriendlyName or device.id),
                        is_default=str(device.id) == default_id,
                    )
                    for device in devices
                ),
                key=lambda device: (device.name.casefold(), device.device_id),
            )

        return (
            get_devices(EDataFlow.eRender.value),
            get_devices(EDataFlow.eCapture.value),
        )

    @staticmethod
    def _set_default_audio_device(device_id: str) -> None:
        AudioUtilities.SetDefaultDevice(
            device_id,
            roles=[ERole.eConsole, ERole.eMultimedia, ERole.eCommunications],
        )

    def _run(self) -> None:
        try:
            comtypes.CoInitialize()
        except Exception as exc:
            self.signals.failed.emit(tr("Could not start Core Audio: {error}", error=exc))
            return

        try:
            while not self._stop_event.is_set():
                try:
                    command, value = self._commands.get(timeout=0.5)
                except queue.Empty:
                    command, value = "poll", None

                if command == "quit":
                    break

                try:
                    if command == "system" and isinstance(value, int):
                        endpoint = self._get_endpoint_volume()
                        endpoint.SetMasterVolumeLevelScalar(value / 100.0, None)
                    elif command == "devices":
                        self.signals.devices_updated.emit(*self._get_audio_devices())
                        self._last_error = ""
                        continue
                    elif command in {"output", "input"} and isinstance(value, str):
                        self._set_default_audio_device(value)
                        self.signals.devices_updated.emit(*self._get_audio_devices())
                    elif command.startswith("source:") and isinstance(value, int):
                        self._set_source_volume(command.removeprefix("source:"), value)

                    endpoint = self._get_endpoint_volume()
                    system_volume = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    self.signals.updated.emit(system_volume, self._get_active_sources())
                    self._last_error = ""
                except Exception as exc:
                    if command == "devices":
                        self.signals.devices_failed.emit(
                            tr("Could not load audio devices: {error}", error=exc)
                        )
                    else:
                        message = tr("Error querying volume: {error}", error=exc)
                        if message != self._last_error:
                            self.signals.failed.emit(message)
                            self._last_error = message
        finally:
            comtypes.CoUninitialize()


class LiquidGlassIsland(QWidget):
    THEMES = (
        {
            "name": "ARCTIC",
            "accent": "#87D9FF",
            "accent_rgba": (135, 217, 255, 240),
            "panel": (7, 12, 20, 232),
            "border": (150, 190, 220, 42),
            "top_line": (220, 240, 255, 32),
            "button_text": "#F0F8FF",
            "button_background": "rgba(255, 255, 255, 20)",
            "button_border": "rgba(255, 255, 255, 50)",
        },
        {
            "name": "VIOLET",
            "accent": "#CC8BFF",
            "accent_rgba": (204, 139, 255, 245),
            "panel": (14, 8, 24, 232),
            "border": (190, 150, 230, 52),
            "top_line": (225, 186, 255, 48),
            "button_text": "#F3E4FF",
            "button_background": "rgba(177, 115, 255, 48)",
            "button_border": "rgba(208, 170, 255, 120)",
        },
        {
            "name": "EMERALD",
            "accent": "#69E8B4",
            "accent_rgba": (105, 232, 180, 245),
            "panel": (5, 19, 16, 232),
            "border": (130, 210, 175, 48),
            "top_line": (164, 255, 220, 48),
            "button_text": "#DDFEEF",
            "button_background": "rgba(65, 205, 145, 42)",
            "button_border": "rgba(145, 255, 205, 110)",
        },
        {
            "name": "AMBER",
            "accent": "#FFC468",
            "accent_rgba": (255, 196, 104, 245),
            "panel": (22, 15, 7, 232),
            "border": (235, 186, 110, 48),
            "top_line": (255, 215, 145, 48),
            "button_text": "#FFF0D5",
            "button_background": "rgba(235, 166, 64, 42)",
            "button_border": "rgba(255, 210, 135, 112)",
        },
        {
            "name": "PINK",
            "accent": "#FF81AE",
            "accent_rgba": (255, 129, 174, 245),
            "panel": (24, 8, 16, 232),
            "border": (230, 145, 175, 50),
            "top_line": (255, 177, 200, 48),
            "button_text": "#FFE5EF",
            "button_background": "rgba(245, 100, 155, 44)",
            "button_border": "rgba(255, 165, 195, 115)",
        },
        {
            "name": "NEON",
            "accent": "#C78BFF",
            "accent_rgba": (204, 139, 255, 245),
            "panel": (12, 7, 22, 238),
            "border": (170, 125, 225, 70),
            "top_line": (102, 222, 255, 70),
            "button_text": "#E8D8FF",
            "button_background": "rgba(177, 115, 255, 48)",
            "button_border": "rgba(208, 170, 255, 120)",
        },
    )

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

        self.panel_width = 500
        self.panel_height = 250
        self._expanded_panel_width = self.panel_width
        self._compact_panel_width = 372
        self._compact_panel_height = 48
        self._base_panel_height = 222
        self._source_row_height = 28
        self._system_info_extra_height = 94
        self.setFixedSize(self.panel_width, self.panel_height)

        self.is_expanded = False
        self.is_playing = False
        self._compact_mode = True
        self._compact_content_active = False
        self._compact_expansion_locked = False
        self.theme_index = 0
        self._updating_volume_sliders = False
        self._source_rows: dict[str, tuple[QWidget, QLabel, QSlider, QLabel]] = {}
        self._audio_source_order: tuple[str, ...] = ()
        self._output_devices: list[AudioEndpoint] = []
        self._input_devices: list[AudioEndpoint] = []
        self._volume_slider_style = ""
        self._system_info_enabled = False
        self.hide_counter = 0
        self._triggered_by_hover = False
        self._glass_applied = False
        self._current_track_key = ""
        self._album_art_color: QColor | None = None
        self._active_accent_color = QColor(*self.THEMES[0]["accent_rgba"])
        self.settings = QSettings("AeroGlass", "AeroGlass")
        self._hide_compact_hud = self.settings.value(
            "hideCompactHud", False, type=bool
        )
        metric_setting = self.settings.value(
            "visibleMetrics", list(SystemMonitorPanel.METRIC_KEYS)
        )
        if isinstance(metric_setting, str):
            metric_setting = metric_setting.split(",")
        if isinstance(metric_setting, (list, tuple, set)):
            self._visible_metric_keys: set[str] = {
                str(key)
                for key in metric_setting
                if str(key) in SystemMonitorPanel.METRIC_KEYS
            }
        else:
            _LOGGER.warning("La preferencia de métricas no es válida; se usarán todas.")
            self._visible_metric_keys = {
                str(key) for key in SystemMonitorPanel.METRIC_KEYS
            }
        try:
            opacity = int(self.settings.value("glassOpacity", 82))
        except (TypeError, ValueError):
            _LOGGER.warning("La preferencia de opacidad no es válida; se usará 82 %.")
            opacity = 82
        self._glass_opacity_percent = min(100, max(35, opacity))
        self._glass_opacity = self._glass_opacity_percent / 100
        self._settings_menu: QMenu | None = None
        self._settings_menu_reopen_pending = False
        self._startup_action: QAction | None = None
        self.init_ui()
        self._accent_animation = QVariantAnimation(self)
        self._accent_animation.setDuration(600)
        self._accent_animation.valueChanged.connect(self._on_accent_animation_value)
        self._compact_geometry_animation = QPropertyAnimation(self, b"geometry", self)
        self._compact_geometry_animation.finished.connect(
            self._on_compact_geometry_animation_finished
        )
        self._compact_clock_timer = QTimer(self)
        self._compact_clock_timer.setInterval(1000)
        self._compact_clock_timer.timeout.connect(self._update_compact_clock)
        self._install_settings_context_menu()
        self._set_compact_content(True)
        self.update_screen_metrics()
        self.move(self.target_x, self.hidden_y)

        # Aplicar atributos nativos de ventana sin foco una sola vez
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
        self.media_signals.failed.connect(self.on_media_worker_failed)
        self.media_worker = PersistentMediaWorker(self.media_signals)

        self.media_timer = QTimer(self)
        self.media_timer.timeout.connect(self.media_worker.request_poll)
        self.media_timer.start(750)
        self.media_worker.request_poll()

        self.audio_signals = AudioSignals()
        self.audio_signals.updated.connect(self.on_audio_updated)
        self.audio_signals.failed.connect(self.on_audio_failed)
        self.audio_signals.devices_updated.connect(self.on_audio_devices_updated)
        self.audio_signals.devices_failed.connect(self.on_audio_devices_failed)
        self.audio_worker = AudioVolumeWorker(self.audio_signals)

    def _ensure_glass_setup(self) -> None:
        if self._glass_applied:
            return
        try:
            hwnd = int(self.winId())
            apply_glass_effect(hwnd)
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
        del _geom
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
            or self._menu_tree_contains(self.audio_menu, pos)
            or self._menu_tree_contains(self._settings_menu, pos)
        )

    def _menu_tree_contains(self, menu: QMenu | None, position: QPoint) -> bool:
        if menu is None:
            return False
        if menu.isVisible() and menu.geometry().contains(position):
            return True
        return any(
            self._menu_tree_contains(action.menu(), position)
            for action in menu.actions()
            if action.menu() is not None
        )

    def _menu_tree_is_visible(self, menu: QMenu | None) -> bool:
        if menu is None:
            return False
        return menu.isVisible() or any(
            self._menu_tree_is_visible(action.menu())
            for action in menu.actions()
            if action.menu() is not None
        )

    def _settings_menu_is_active(self) -> bool:
        return self._settings_menu_reopen_pending or self._menu_tree_is_visible(
            self._settings_menu
        )

    def check_state(self) -> None:
        if self._settings_menu_is_active():
            self.hide_counter = 0
            self._triggered_by_hover = False
            if not self.is_expanded or not self.isVisible():
                self.animate_show()
            return

        # 1. Juego a pantalla completa o sin bordes activo: ocultar completamente al instante
        if self.is_fullscreen_game_active():
            self.hide_counter = 0
            self._triggered_by_hover = False
            if self.is_expanded or self.isVisible():
                self.animate_hide(fast=True)
            return

        mouse_over_panel = self.is_mouse_over_panel()
        top_trigger_active = self.is_mouse_at_top_trigger()
        hover_active = top_trigger_active or mouse_over_panel

        if self._compact_mode:
            want_visible = (
                hover_active if self._hide_compact_hud else True
            )
            if want_visible:
                self.hide_counter = 0
                self._triggered_by_hover = self._hide_compact_hud
                if not self.is_expanded:
                    self.animate_show()
                pointer_inside_panel = self.geometry().contains(QCursor.pos())
                if (
                    mouse_over_panel
                    and pointer_inside_panel
                    and not top_trigger_active
                    and self._compact_content_active
                    and not self._compact_expansion_locked
                ):
                    self._set_compact_content(False)
                elif not mouse_over_panel and not self._compact_content_active:
                    self._set_compact_content(True)
            else:
                self.hide_counter += 1
                threshold = 4 if self._triggered_by_hover else 1
                if self.hide_counter >= threshold and self.is_expanded:
                    self.animate_hide(fast=False)
            return

        desktop_active = self.is_desktop_focused()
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
        self._stop_compact_geometry_animation()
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
        self._stop_compact_geometry_animation()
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
        self.main_layout = main_layout
        main_layout.setContentsMargins(20, 13, 20, 15)
        main_layout.setSpacing(6)

        dpr = max(1.0, self.devicePixelRatioF())
        icon_color = QColor(240, 244, 250, 230)

        # Fila superior de iconos vectoriales
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        media_controls = QHBoxLayout()
        media_controls.setContentsMargins(0, 0, 0, 0)
        media_controls.setSpacing(6)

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
            btn.clicked.connect(partial(self._launch_shortcut, cmd))
            media_controls.addWidget(btn)

        self.audio_btn = QPushButton()
        self.audio_btn.setFixedSize(28, 28)
        self.audio_btn.setIcon(make_vector_icon("sound", 15, icon_color, dpr=dpr))
        self.audio_btn.setIconSize(QSize(15, 15))
        self.audio_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.audio_btn.setToolTip(tr("Audio devices"))
        self.audio_btn.setAccessibleName(tr("Audio devices"))
        self.audio_btn.setStyleSheet("""
            QPushButton {
                background: rgba(255, 255, 255, 20);
                border: none;
                border-radius: 14px;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 48);
            }
        """)
        self.audio_btn.clicked.connect(self.show_audio_menu)
        media_controls.addWidget(self.audio_btn)

        self.audio_menu = QMenu(self)
        top_bar.addLayout(media_controls)

        top_bar.addStretch()

        window_actions = QHBoxLayout()
        window_actions.setContentsMargins(0, 0, 0, 0)
        window_actions.setSpacing(4)
        self.window_actions_layout = window_actions

        self.compact_lock_button = QPushButton(self)
        self.compact_lock_button.setFixedSize(32, 20)
        self.compact_lock_button.setIcon(
            make_vector_icon("minimize", 15, QColor(255, 255, 255, 235), dpr=dpr)
        )
        self.compact_lock_button.setIconSize(QSize(15, 15))
        self.compact_lock_button.setCheckable(True)
        self.compact_lock_button.setChecked(False)
        self.compact_lock_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.compact_lock_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.compact_lock_button.setToolTip(tr("Keep HUD compact"))
        self.compact_lock_button.setAccessibleName(tr("Keep HUD compact"))
        self.compact_lock_button.toggled.connect(
            self._set_compact_expansion_locked
        )
        window_actions.addWidget(self.compact_lock_button)

        self.settings_btn = QPushButton()
        self.settings_btn.setFixedSize(24, 24)
        self.settings_btn.setIcon(
            make_vector_icon("settings", 14, QColor(255, 255, 255, 175), dpr=dpr)
        )
        self.settings_btn.setIconSize(QSize(14, 14))
        self.settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.setToolTip(tr("Settings"))
        self.settings_btn.setAccessibleName(tr("Settings"))
        self.settings_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                border-radius: 12px;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 42); }
        """)
        self.settings_btn.clicked.connect(self._show_settings_menu_from_button)
        window_actions.addWidget(self.settings_btn)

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
        window_actions.addWidget(close_btn)
        top_bar.addLayout(window_actions)

        self.top_bar_widget = QWidget(self)
        self.top_bar_widget.setLayout(top_bar)
        main_layout.addWidget(self.top_bar_widget)

        # Fila central multimedia
        self.media_row_widget = QWidget(self)
        media_row = QHBoxLayout(self.media_row_widget)
        media_row.setSpacing(14)

        self._placeholder_pixmap = make_vector_pixmap(
            "music", 26, QColor(255, 255, 255, 190), dpr=dpr
        )
        self.album_art = QLabel(parent=self.media_row_widget)
        self.album_art.setFixedSize(60, 60)
        self.album_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._reset_album_art()
        media_row.addWidget(self.album_art)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)
        info_layout.addStretch()

        self.title_label = QLabel(tr("Nothing playing"))
        self.title_label.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.title_label.setStyleSheet("color: white; background: transparent;")

        self.artist_label = QLabel(tr("Ready to control media"))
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

        main_layout.addWidget(self.media_row_widget)

        # Tiempo y onda de progreso
        self.timeline_widget = QWidget(self)
        timeline_row = QHBoxLayout(self.timeline_widget)
        timeline_row.setSpacing(8)
        self.position_label = QLabel("0:00")
        self.position_label.setFixedWidth(36)
        self.position_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.position_label.setStyleSheet("color: rgba(255, 255, 255, 170); background: transparent;")
        self.position_label.setFont(QFont("Segoe UI", 8))
        timeline_row.addWidget(self.position_label)

        self.wave_bar = WavyProgressBar()
        self.wave_bar.position_changed.connect(self._update_position_display)
        self.wave_bar.seek_requested.connect(self.seek_to_position)
        timeline_row.addWidget(self.wave_bar, stretch=1)

        self.duration_label = QLabel("0:00")
        self.duration_label.setFixedWidth(36)
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.duration_label.setStyleSheet("color: rgba(255, 255, 255, 170); background: transparent;")
        self.duration_label.setFont(QFont("Segoe UI", 8))
        timeline_row.addWidget(self.duration_label)
        main_layout.addWidget(self.timeline_widget)

        self.system_volume_slider, self.system_volume_value = self._create_volume_row(
            main_layout, tr("Windows")
        )
        self.system_volume_slider.valueChanged.connect(self._queue_system_volume)
        self.source_rows_container = QWidget(self)
        self.source_rows_layout = QVBoxLayout(self.source_rows_container)
        self.source_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.source_rows_layout.setSpacing(2)
        main_layout.addWidget(self.source_rows_container)

        self.compact_widget = QWidget(self)
        self.compact_layout = QHBoxLayout(self.compact_widget)
        self.compact_layout.setContentsMargins(0, 0, 0, 0)
        self.compact_layout.setSpacing(8)
        self.compact_clock_label = QLabel(self.compact_widget)
        self.compact_clock_label.setFixedWidth(48)
        self.compact_clock_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.compact_clock_label.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.compact_clock_label.setStyleSheet(
            "color: rgba(245, 248, 255, 235); background: transparent;"
        )
        self.compact_layout.addWidget(self.compact_clock_label)
        main_layout.addWidget(self.compact_widget)
        self.compact_widget.hide()

        self.system_info_panel = SystemMonitorPanel(self)
        self.system_info_panel.set_visible_metrics(self._visible_metric_keys)
        self.system_info_panel.setVisible(False)
        main_layout.addWidget(self.system_info_panel)
        self._volume_update_timer = QTimer(self)
        self._volume_update_timer.setSingleShot(True)
        self._volume_update_timer.setInterval(50)
        self._volume_update_timer.timeout.connect(self._apply_pending_volume)
        self._pending_volumes: dict[str, int] = {}
        self._apply_theme()

    def toggle_system_info(self, enabled: bool) -> None:
        self._system_info_enabled = enabled
        self.system_info_panel.setVisible(
            True if self._compact_content_active else enabled
        )
        self._update_panel_height()

    def _set_compact_content(self, compact: bool) -> None:
        if not compact and self._compact_expansion_locked:
            return
        if compact == self._compact_content_active:
            return
        start_geometry = self.geometry()
        animation = self._compact_geometry_animation
        if animation.state() != QPropertyAnimation.State.Stopped:
            animation.stop()
        slide_animation = getattr(self, "slide_anim", None)
        animate_geometry = self.isVisible() and self.is_expanded
        if compact:
            for widget in (
                self.top_bar_widget,
                self.media_row_widget,
                self.timeline_widget,
                self.system_volume_container,
                self.source_rows_container,
            ):
                widget.hide()
            self.main_layout.removeWidget(self.system_info_panel)
            self.compact_layout.addWidget(self.system_info_panel, stretch=1)
            self.window_actions_layout.removeWidget(self.compact_lock_button)
            self.compact_layout.addWidget(self.compact_lock_button)
            self.system_info_panel.set_compact(True)
            self.system_info_panel.show()
            self.compact_widget.show()
            self.main_layout.setContentsMargins(12, 5, 12, 5)
            self.main_layout.setSpacing(0)
            self._compact_content_active = True
            self.panel_width = self._compact_panel_width
            self.panel_height = self._compact_panel_height
            self._compact_clock_timer.start()
            self._update_compact_clock()
        else:
            self.compact_layout.removeWidget(self.system_info_panel)
            self.compact_layout.removeWidget(self.compact_lock_button)
            self.window_actions_layout.insertWidget(0, self.compact_lock_button)
            self.main_layout.insertWidget(
                self.main_layout.indexOf(self.compact_widget),
                self.system_info_panel,
            )
            self.system_info_panel.set_compact(False)
            self.compact_widget.hide()
            for widget in (
                self.top_bar_widget,
                self.media_row_widget,
                self.timeline_widget,
                self.system_volume_container,
                self.source_rows_container,
            ):
                widget.show()
            self.system_info_panel.setVisible(self._system_info_enabled)
            self.main_layout.setContentsMargins(20, 13, 20, 15)
            self.main_layout.setSpacing(6)
            self._compact_content_active = False
            self._compact_clock_timer.stop()
            self.panel_width = self._expanded_panel_width
            self._update_panel_height(resize=False)
        self.update_screen_metrics()
        target_geometry = QRect(
            self.target_x,
            self.shown_y if self.is_expanded else self.hidden_y,
            self.panel_width,
            self.panel_height,
        )
        if animate_geometry and start_geometry.size() != target_geometry.size():
            if slide_animation is not None:
                slide_animation.stop()
            self.setMinimumSize(1, 1)
            self.setMaximumSize(16777215, 16777215)
            self.setGeometry(start_geometry)
            animation.setDuration(280)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.setStartValue(start_geometry)
            animation.setEndValue(target_geometry)
            animation.start()
        else:
            self.setFixedSize(self.panel_width, self.panel_height)
            self.setGeometry(target_geometry)

    def _on_compact_geometry_animation_finished(self) -> None:
        self.setFixedSize(self.panel_width, self.panel_height)

    def _stop_compact_geometry_animation(self) -> None:
        if self._compact_geometry_animation.state() == QPropertyAnimation.State.Stopped:
            return
        self._compact_geometry_animation.stop()
        self.setFixedSize(self.panel_width, self.panel_height)
        self.update_screen_metrics()

    def _update_compact_clock(self) -> None:
        self.compact_clock_label.setText(time.strftime("%H:%M"))

    def _set_compact_expansion_locked(self, locked: bool) -> None:
        self._compact_expansion_locked = locked
        label = tr("Allow HUD expansion") if locked else tr("Keep HUD compact")
        self.compact_lock_button.setToolTip(label)
        self.compact_lock_button.setAccessibleName(label)
        self._apply_compact_lock_button_style()
        if locked:
            self._set_compact_content(True)
        else:
            self._set_compact_content(False)

    def _install_settings_context_menu(self) -> None:
        for widget in (self, *self.findChildren(QWidget)):
            if isinstance(widget, QMenu):
                continue
            widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(
                lambda position, target=widget: self.show_settings_menu(
                    target.mapToGlobal(position)
                )
            )

    def _show_settings_menu_from_button(self) -> None:
        position = self.settings_btn.mapToGlobal(
            QPoint(0, self.settings_btn.height())
        )
        self.show_settings_menu(position)

    def show_settings_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(self.audio_menu.styleSheet())
        menu.addSection(tr("Settings"))

        startup_action = QAction(tr("Start with Windows"), menu)
        menu.addAction(startup_action)
        startup_action.setCheckable(True)
        try:
            startup_action.setChecked(self._is_startup_enabled())
        except OSError as error:
            startup_action.setEnabled(False)
            startup_action.setToolTip(
                tr("Could not read startup setting: {error}", error=error)
            )
            QMessageBox.warning(
                self,
                tr("Settings"),
                tr("Could not read startup setting: {error}", error=error),
            )
        startup_action.triggered.connect(self._keep_settings_menu_open)
        startup_action.triggered.connect(self._set_startup_enabled)
        self._startup_action = startup_action

        hide_compact_action = QAction(
            tr("Hide compact HUD (show on top-center hover)"), menu
        )
        menu.addAction(hide_compact_action)
        hide_compact_action.setCheckable(True)
        hide_compact_action.setChecked(self._hide_compact_hud)
        hide_compact_action.triggered.connect(self._keep_settings_menu_open)
        hide_compact_action.toggled.connect(self._set_hide_compact_hud)

        theme_menu = QMenu(tr("Color theme"), menu)
        menu.addMenu(theme_menu)
        theme_group = QActionGroup(theme_menu)
        theme_group.setExclusive(True)
        for index, theme in enumerate(self.THEMES):
            theme_action = QAction(tr(theme["name"]), theme_menu)
            theme_action.setCheckable(True)
            theme_action.setChecked(index == self.theme_index)
            theme_group.addAction(theme_action)
            theme_menu.addAction(theme_action)
            theme_action.triggered.connect(self._keep_settings_menu_open)
            theme_action.triggered.connect(
                lambda _checked=False, selected_index=index: self._set_theme(
                    selected_index
                )
            )

        performance_action = QAction(tr("Show hardware performance"), menu)
        performance_action.setCheckable(True)
        performance_action.setChecked(self._system_info_enabled)
        performance_action.triggered.connect(self._keep_settings_menu_open)
        performance_action.toggled.connect(self.toggle_system_info)
        menu.addAction(performance_action)

        metrics_menu = QMenu(tr("Visible metrics"), menu)
        menu.addMenu(metrics_menu)
        metric_titles = {
            "CPU": tr("CPU"),
            "GPU": tr("GPU"),
            "MEMORY": tr("MEMORY"),
            "DISK": tr(
                "DISK {drive}",
                drive=os.environ.get("SystemDrive", "C:").rstrip("\\/"),
            ),
            "NETWORK": tr("NETWORK"),
            "UPTIME": tr("UPTIME"),
        }
        for metric_key in SystemMonitorPanel.METRIC_KEYS:
            key = str(metric_key)
            action = QAction(metric_titles[key], metrics_menu)
            metrics_menu.addAction(action)
            action.setCheckable(True)
            action.setChecked(key in self._visible_metric_keys)
            action.triggered.connect(self._keep_settings_menu_open)
            action.toggled.connect(
                lambda checked, metric=key: self._set_metric_enabled(metric, checked)
            )

        menu.addSeparator()
        opacity_widget = QWidget(menu)
        opacity_layout = QHBoxLayout(opacity_widget)
        opacity_layout.setContentsMargins(8, 4, 8, 4)
        opacity_label = QLabel(tr("Glass opacity"), opacity_widget)
        opacity_slider = QSlider(Qt.Orientation.Horizontal, opacity_widget)
        opacity_slider.setRange(35, 100)
        opacity_slider.setValue(self._glass_opacity_percent)
        opacity_slider.setFixedWidth(110)
        self._opacity_value_label = QLabel(
            f"{self._glass_opacity_percent}%", opacity_widget
        )
        self._opacity_value_label.setFixedWidth(34)
        opacity_layout.addWidget(opacity_label)
        opacity_layout.addWidget(opacity_slider)
        opacity_layout.addWidget(self._opacity_value_label)
        opacity_action = QWidgetAction(menu)
        opacity_action.setDefaultWidget(opacity_widget)
        menu.addAction(opacity_action)
        opacity_slider.valueChanged.connect(self._set_glass_opacity)

        menu.addSeparator()
        exit_action = QAction(tr("Exit AeroGlass"), menu)
        exit_action.triggered.connect(QApplication.quit)
        menu.addAction(exit_action)

        self._settings_menu = menu
        menu.aboutToHide.connect(lambda: self._clear_settings_menu(menu))
        menu.popup(position)

    def _clear_settings_menu(self, menu: QMenu) -> None:
        if self._settings_menu is menu:
            QTimer.singleShot(
                0,
                lambda settings_menu=menu: self._finish_settings_menu_hide(
                    settings_menu
                ),
            )

    def _keep_settings_menu_open(self, *_args: object) -> None:
        if self._settings_menu is not None:
            self._settings_menu_reopen_pending = True

    def _finish_settings_menu_hide(self, menu: QMenu) -> None:
        if self._settings_menu is menu:
            if self._settings_menu_reopen_pending:
                self._settings_menu_reopen_pending = False
                menu.popup(menu.pos())
                return
            self._settings_menu = None
            menu.deleteLater()

    def _set_metric_enabled(self, metric_key: str, enabled: bool) -> None:
        if enabled:
            self._visible_metric_keys.add(metric_key)
        else:
            self._visible_metric_keys.discard(metric_key)
        self.system_info_panel.set_visible_metrics(self._visible_metric_keys)
        self.settings.setValue(
            "visibleMetrics",
            sorted(self._visible_metric_keys),
        )
        self.settings.sync()

    def _set_hide_compact_hud(self, enabled: bool) -> None:
        self._hide_compact_hud = enabled
        self.settings.setValue("hideCompactHud", enabled)
        self.settings.sync()

    def _set_glass_opacity(self, value: int) -> None:
        self._glass_opacity_percent = value
        self._glass_opacity = value / 100
        self._opacity_value_label.setText(f"{value}%")
        self.settings.setValue("glassOpacity", value)
        self.settings.sync()
        self.update()

    @staticmethod
    def _startup_command() -> str:
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(os.path.abspath(__file__))
        return subprocess.list2cmdline(command)

    @staticmethod
    def _run_schtasks(*arguments: str) -> subprocess.CompletedProcess[str]:
        executable = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "schtasks.exe",
        )
        return subprocess.run(
            [executable, *arguments],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    @staticmethod
    def _startup_task_missing(result: subprocess.CompletedProcess[str]) -> bool:
        output = f"{result.stdout}\n{result.stderr}".casefold()
        return any(
            message in output
            for message in (
                "the system cannot find the file specified",
                "el sistema no puede encontrar el archivo especificado",
                "no se encuentra el archivo especificado",
            )
        )

    @staticmethod
    def _startup_task_error(result: subprocess.CompletedProcess[str]) -> OSError:
        detail = (result.stderr or result.stdout).strip()
        if not detail:
            detail = f"Task Scheduler returned exit code {result.returncode}."
        return OSError(detail)

    @staticmethod
    def _legacy_startup_enabled() -> bool:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_QUERY_VALUE,
            ) as key:
                winreg.QueryValueEx(key, _STARTUP_TASK_NAME)
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _remove_legacy_startup() -> None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                try:
                    winreg.DeleteValue(key, _STARTUP_TASK_NAME)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass

    def _create_startup_task(self) -> None:
        result = self._run_schtasks(
            "/Create",
            "/SC",
            "ONLOGON",
            "/TN",
            _STARTUP_TASK_NAME,
            "/TR",
            self._startup_command(),
            "/IT",
            "/RL",
            "LIMITED",
            "/F",
        )
        if result.returncode != 0:
            raise self._startup_task_error(result)
        try:
            self._remove_legacy_startup()
        except OSError as error:
            rollback = self._run_schtasks(
                "/Delete",
                "/TN",
                _STARTUP_TASK_NAME,
                "/F",
            )
            if rollback.returncode != 0 and not self._startup_task_missing(rollback):
                raise OSError(
                    f"{error}; could not roll back the scheduled task: "
                    f"{self._startup_task_error(rollback)}"
                ) from error
            raise OSError(
                f"Could not remove the previous startup entry: {error}"
            ) from error

    def _is_startup_enabled(self) -> bool:
        result = self._run_schtasks("/Query", "/TN", _STARTUP_TASK_NAME)
        if result.returncode == 0:
            self._remove_legacy_startup()
            return True
        if not self._startup_task_missing(result):
            raise self._startup_task_error(result)
        if self._legacy_startup_enabled():
            self._create_startup_task()
            return True
        return False

    def _set_startup_enabled(self, enabled: bool) -> None:
        try:
            if enabled:
                self._create_startup_task()
            else:
                result = self._run_schtasks(
                    "/Delete",
                    "/TN",
                    _STARTUP_TASK_NAME,
                    "/F",
                )
                if (
                    result.returncode != 0
                    and not self._startup_task_missing(result)
                ):
                    raise self._startup_task_error(result)
                self._remove_legacy_startup()
        except OSError as error:
            if self._startup_action is not None:
                self._startup_action.setChecked(not enabled)
            QMessageBox.warning(
                self,
                tr("Settings"),
                tr("Could not update startup setting: {error}", error=error),
            )

    def show_audio_menu(self) -> None:
        self._populate_audio_menu(tr("Searching for audio devices…"))
        self.audio_menu.popup(
            self.audio_btn.mapToGlobal(QPoint(0, self.audio_btn.height()))
        )
        self.audio_worker.request_audio_devices()

    def _populate_audio_menu(self, error: str | None = None) -> None:
        self.audio_menu.clear()
        if error is not None:
            self._add_disabled_audio_action(error)
            return

        self._add_audio_menu_heading("Output")
        self._add_audio_device_actions(self._output_devices, "output")
        self.audio_menu.addSeparator()
        self._add_audio_menu_heading("Input")
        self._add_audio_device_actions(self._input_devices, "input")

    def _add_audio_menu_heading(self, text: str) -> None:
        action = QAction(tr(text), self.audio_menu)
        action.setEnabled(False)
        font = action.font()
        font.setBold(True)
        action.setFont(font)
        self.audio_menu.addAction(action)

    def _add_disabled_audio_action(self, text: str) -> None:
        action = QAction(text, self.audio_menu)
        action.setEnabled(False)
        self.audio_menu.addAction(action)

    def _add_audio_device_actions(
        self,
        devices: list[AudioEndpoint],
        direction: Literal["output", "input"],
    ) -> None:
        if not devices:
            self._add_disabled_audio_action(tr("No active devices found"))
            return

        for device in devices:
            action = QAction(device.name, self.audio_menu)
            action.setCheckable(True)
            action.setChecked(device.is_default)
            action.setToolTip(device.device_id)
            set_device = (
                self.audio_worker.set_output_device
                if direction == "output"
                else self.audio_worker.set_input_device
            )
            action.triggered.connect(
                lambda _, endpoint_id=device.device_id:
                set_device(endpoint_id)
            )
            self.audio_menu.addAction(action)

    def on_audio_devices_updated(
        self,
        outputs: list[AudioEndpoint],
        inputs: list[AudioEndpoint],
    ) -> None:
        self._output_devices = outputs
        self._input_devices = inputs
        self.audio_btn.setToolTip(tr("Audio devices"))
        if self.audio_menu.isVisible():
            self._populate_audio_menu()

    def on_audio_devices_failed(self, message: str) -> None:
        self.audio_btn.setToolTip(message)
        if self.audio_menu.isVisible():
            self._populate_audio_menu(message)

    @staticmethod
    def _format_media_time(seconds: float) -> str:
        total_seconds = max(0, int(seconds)) if math.isfinite(seconds) else 0
        minutes, seconds = divmod(total_seconds, 60)
        if minutes < 60:
            return f"{minutes}:{seconds:02d}"
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}"

    def _update_position_display(self, position: float) -> None:
        self.position_label.setText(self._format_media_time(position))

    @staticmethod
    def _style_volume_container(container: QWidget) -> None:
        container.setObjectName("volumeRow")
        container.setStyleSheet("""
            QWidget#volumeRow {
                background: rgba(255, 255, 255, 9);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 9px;
            }
            QWidget#volumeRow:hover {
                background: rgba(255, 255, 255, 14);
                border-color: rgba(255, 255, 255, 34);
            }
        """)

    def _create_volume_row(self, parent_layout: QVBoxLayout, name: str) -> tuple[QSlider, QLabel]:
        container = QWidget(self)
        row = QHBoxLayout(container)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(10)

        label = QLabel(name)
        label.setFixedWidth(88)
        label.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        label.setStyleSheet("color: rgba(255, 255, 255, 225); background: transparent;")
        row.addWidget(label)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(50)
        slider.setFixedHeight(20)
        slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(slider, stretch=1)

        value_label = QLabel("—")
        value_label.setFixedWidth(38)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        value_label.setFont(QFont("Segoe UI", 8))
        value_label.setStyleSheet("color: rgba(255, 255, 255, 185); background: transparent;")
        row.addWidget(value_label)
        self._style_volume_container(container)
        self.system_volume_container = container
        parent_layout.addWidget(container)
        return slider, value_label

    def _create_source_volume_row(
        self, source: AudioSourceVolume
    ) -> tuple[QWidget, QLabel, QSlider, QLabel]:
        container = QWidget(self.source_rows_container)
        row = QHBoxLayout(container)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(10)

        name_label = QLabel(source.name)
        name_label.setFixedWidth(88)
        name_label.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        name_label.setStyleSheet("color: rgba(255, 255, 255, 225); background: transparent;")
        row.addWidget(name_label)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(source.volume)
        slider.setFixedHeight(20)
        slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        slider.setStyleSheet(self._volume_slider_style)
        slider.valueChanged.connect(
            lambda value, source_id=source.source_id: self._queue_source_volume(source_id, value)
        )
        row.addWidget(slider, stretch=1)

        value_label = QLabel(f"{source.volume}%")
        value_label.setFixedWidth(38)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        value_label.setFont(QFont("Segoe UI", 8))
        value_label.setStyleSheet("color: rgba(255, 255, 255, 185); background: transparent;")
        row.addWidget(value_label)
        self._style_volume_container(container)
        return container, name_label, slider, value_label

    def _queue_system_volume(self, value: int) -> None:
        if self._updating_volume_sliders:
            return
        self.system_volume_value.setText(f"{value}%")
        self._pending_volumes["system"] = value
        if not self._volume_update_timer.isActive():
            self._volume_update_timer.start()

    def _queue_source_volume(self, source_id: str, value: int) -> None:
        if self._updating_volume_sliders:
            return
        row = self._source_rows.get(source_id)
        if row is not None:
            row[3].setText(f"{value}%")
        self._pending_volumes[f"source:{source_id}"] = value
        if not self._volume_update_timer.isActive():
            self._volume_update_timer.start()

    def _apply_pending_volume(self) -> None:
        pending_volumes = self._pending_volumes
        self._pending_volumes = {}
        for target, value in pending_volumes.items():
            if target == "system":
                self.audio_worker.set_system_volume(value)
            else:
                self.audio_worker.set_source_volume(target.removeprefix("source:"), value)

    def on_audio_updated(self, system_volume: int, sources: list[AudioSourceVolume]) -> None:
        self._updating_volume_sliders = True
        try:
            self.system_volume_slider.setToolTip(tr("General Windows volume"))
            if self.system_volume_slider.isSliderDown():
                self.system_volume_value.setText(f"{self.system_volume_slider.value()}%")
            else:
                self.system_volume_value.setText(f"{system_volume}%")
                self.system_volume_slider.setValue(system_volume)
            self._update_audio_source_rows(sources)
        finally:
            self._updating_volume_sliders = False

    def on_audio_failed(self, message: str) -> None:
        self.system_volume_slider.setToolTip(message)
        self.audio_btn.setToolTip(message)
        for _, _, slider, _ in self._source_rows.values():
            slider.setToolTip(message)

    def _update_audio_source_rows(self, sources: list[AudioSourceVolume]) -> None:
        ordered_sources = sorted(sources, key=lambda source: (source.name.casefold(), source.source_id))
        source_order = tuple(source.source_id for source in ordered_sources)
        if source_order != self._audio_source_order:
            for container, _, _, _ in self._source_rows.values():
                self.source_rows_layout.removeWidget(container)
                container.deleteLater()
            self._source_rows.clear()
            self._audio_source_order = source_order

            for source in ordered_sources:
                row = self._create_source_volume_row(source)
                self._source_rows[source.source_id] = row
                self.source_rows_layout.addWidget(row[0])

        for source in ordered_sources:
            _, name_label, slider, value_label = self._source_rows[source.source_id]
            name_label.setText(source.name)
            slider.setToolTip(tr("Volume of {name}", name=source.name))
            if slider.isSliderDown():
                value_label.setText(f"{slider.value()}%")
            else:
                slider.setValue(source.volume)
                value_label.setText(f"{source.volume}%")

        self._update_panel_height()

    def _update_panel_height(self, resize: bool = True) -> None:
        if self._compact_content_active:
            return
        panel_height = (
            self._base_panel_height
            + len(self._source_rows) * self._source_row_height
            + (self._system_info_extra_height if self._system_info_enabled else 0)
        )
        if panel_height != self.panel_height:
            self.panel_height = panel_height
            if resize:
                self.setFixedSize(self.panel_width, self.panel_height)
                self.update_screen_metrics()
                self.move(
                    self.target_x,
                    self.shown_y if self.is_expanded else self.hidden_y,
                )

    def toggle_theme(self) -> None:
        self._set_theme((self.theme_index + 1) % len(self.THEMES))

    def _set_theme(self, theme_index: int) -> None:
        if not 0 <= theme_index < len(self.THEMES):
            raise ValueError(f"Índice de tema no válido: {theme_index}")
        if theme_index == self.theme_index:
            return
        self.theme_index = theme_index
        self._apply_theme()

    def _apply_theme(self) -> None:
        theme = self.THEMES[self.theme_index]
        self.current_theme = theme
        self.audio_menu.setStyleSheet(f"""
            QMenu {{
                color: {theme["button_text"]};
                background: rgba(8, 13, 22, 248);
                border: 1px solid {theme["button_border"]};
                border-radius: 10px;
                padding: 5px;
            }}
            QMenu::item {{
                padding: 7px 24px 7px 10px;
                border-radius: 6px;
            }}
            QMenu::item:selected {{
                background: {theme["button_background"]};
            }}
            QMenu::item:checked {{
                color: {theme["button_text"]};
            }}
            QMenu::item:disabled {{
                color: rgba(240, 244, 250, 205);
            }}
            QMenu::separator {{
                height: 1px;
                background: rgba(255, 255, 255, 35);
                margin: 4px 8px;
            }}
        """)
        if self._settings_menu is not None:
            self._settings_menu.setStyleSheet(self.audio_menu.styleSheet())
        self._apply_compact_lock_button_style()
        self._animate_to_accent_target()
        self._apply_volume_slider_accent()
        self.update()
        self.wave_bar.update()

    def _apply_compact_lock_button_style(self) -> None:
        accent = QColor(self._active_accent_color)
        red, green, blue, _ = accent.getRgb()
        accent_soft = f"rgba({red}, {green}, {blue}, 78)"
        accent_active = f"rgba({red}, {green}, {blue}, 118)"
        accent_border = f"rgba({red}, {green}, {blue}, 205)"
        self.compact_lock_button.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(
                    x1: 0, y1: 0, x2: 0, y2: 1,
                    stop: 0 rgba(255, 255, 255, 30),
                    stop: 1 rgba(255, 255, 255, 12)
                );
                border: 1px solid rgba(255, 255, 255, 65);
                border-radius: 9px;
                padding: 0;
            }}
            QPushButton:hover {{
                background: {accent_soft};
                border-color: rgba(255, 255, 255, 130);
            }}
            QPushButton:checked {{
                background: {accent_active};
                border-color: {accent_border};
            }}
            QPushButton:checked:hover {{
                background: {accent_soft};
                border-color: {accent_border};
            }}
        """)

    def _apply_volume_slider_accent(self) -> None:
        theme = self.THEMES[self.theme_index]
        accent = self._active_accent_color.name()
        panel_style = f"""
            QSlider::groove:horizontal {{
                height: 5px; background: rgba(255,255,255,42); border-radius: 3px;
            }}
            QSlider::sub-page:horizontal {{
                background: {accent}; border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                width: 13px; margin: -5px 0; border-radius: 7px;
                background: {theme["button_text"]}; border: 1px solid {accent};
            }}
            QSlider::handle:horizontal:hover {{
                background: {accent};
            }}
        """
        self._volume_slider_style = panel_style
        if hasattr(self, "system_volume_slider"):
            self.system_volume_slider.setStyleSheet(panel_style)
        for _, _, slider, _ in self._source_rows.values():
            slider.setStyleSheet(panel_style)

    def _accent_target_color(self) -> QColor:
        theme_color = QColor(*self.THEMES[self.theme_index]["accent_rgba"])
        if self._album_art_color is None:
            return theme_color
        art_weight = 0.52
        theme_weight = 1 - art_weight
        return QColor(
            round(self._album_art_color.red() * art_weight + theme_color.red() * theme_weight),
            round(self._album_art_color.green() * art_weight + theme_color.green() * theme_weight),
            round(self._album_art_color.blue() * art_weight + theme_color.blue() * theme_weight),
            245,
        )

    def _animate_to_accent_target(self) -> None:
        target = self._accent_target_color()
        animation = getattr(self, "_accent_animation", None)
        if animation is None:
            self._active_accent_color = target
            self._apply_accent_color()
            return
        animation.stop()
        animation.setStartValue(self._active_accent_color)
        animation.setEndValue(target)
        animation.start()

    def _on_accent_animation_value(self, value: object) -> None:
        if not isinstance(value, QColor):
            raise TypeError("La animación de acento debe producir un QColor.")
        self._active_accent_color = value
        self._apply_accent_color()

    def _apply_accent_color(self) -> None:
        accent = self._active_accent_color
        theme = self.THEMES[self.theme_index]
        self.play_btn.setStyleSheet(f"""
            QPushButton {{
                background: {accent.name()};
                border: 1px solid {theme["button_border"]};
                border-radius: 19px;
            }}
            QPushButton:hover {{ background: {accent.lighter(112).name()}; }}
        """)
        self.wave_bar.accent_color = QColor(accent)
        self.play_btn.update()
        self.wave_bar.update()
        self._apply_volume_slider_accent()

    @staticmethod
    def _launch_shortcut(target: str) -> None:
        try:
            os.startfile(target)
        except Exception:
            pass

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setOpacity(self._glass_opacity)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        theme = self.current_theme
        panel_color = QColor(*theme["panel"])
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0.0, panel_color.lighter(108))
        gradient.setColorAt(0.55, panel_color)
        gradient.setColorAt(1.0, panel_color.darker(118))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, 22, 22)

        glow = QLinearGradient(0, 0, self.width(), 0)
        accent = QColor(*theme["accent_rgba"])
        accent.setAlpha(22)
        glow.setColorAt(0.0, accent)
        glow.setColorAt(0.58, QColor(0, 0, 0, 0))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect, 22, 22)
        painter.setClipPath(clip)
        painter.fillRect(QRectF(0, 0, self.width(), 88), glow)
        painter.restore()

        painter.setPen(QPen(QColor(*theme["border"]), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 22, 22)
        top_line = QLinearGradient(24, 2, self.width() - 24, 2)
        top_line.setColorAt(0.0, QColor(255, 255, 255, 0))
        top_line.setColorAt(0.5, QColor(*theme["top_line"]))
        top_line.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(QPen(top_line, 1.0))
        painter.drawLine(QPointF(24, 2), QPointF(self.width() - 24, 2))
        painter.end()

    def _reset_album_art(self) -> None:
        self._has_album_art = False
        had_album_color = self._album_art_color is not None
        self._album_art_color = None
        self.album_art.setStyleSheet("""
            background-color: rgba(255, 255, 255, 22);
            border-radius: 12px;
        """)
        self.album_art.setText("")
        self.album_art.setPixmap(self._placeholder_pixmap)
        if had_album_color:
            self._animate_to_accent_target()

    def _set_album_art_b64(self, thumb_b64: str) -> None:
        try:
            raw = base64.b64decode(thumb_b64, validate=True)
            src = QPixmap()
            if not src.loadFromData(raw) or src.isNull():
                _LOGGER.warning("No se pudo decodificar la carátula multimedia.")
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
            self._album_art_color = _dominant_art_color(cropped.toImage())
            self._animate_to_accent_target()
        except (binascii.Error, ValueError) as error:
            _LOGGER.warning("No se pudo cargar la carátula multimedia: %s", error)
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

    def seek_to_position(self, position: float) -> None:
        self.media_worker.seek_to(position)

    def on_media_worker_failed(self, message: str) -> None:
        if not self._current_track_key:
            self.artist_label.setText(message)

    def on_media_updated(
        self,
        has_session: bool,
        title: str,
        artist: str,
        playing: bool,
        duration: float,
        position: float,
        thumb_state: str,
        thumb_b64: str,
    ) -> None:
        if not has_session or (not title and not artist):
            should_compact = bool(self._current_track_key) or not self._compact_mode
            self._current_track_key = ""
            self.title_label.setText(tr("Nothing playing"))
            self.artist_label.setText(tr("Ready to control media"))
            self.is_playing = False
            self._compact_mode = True
            if should_compact:
                self._set_compact_content(True)
            self.wave_bar.reset()
            self.duration_label.setText("0:00")
            self._reset_album_art()
            self.play_btn.setIcon(self._play_icon)
            return

        track_key = f"{title}|{artist}"
        track_changed = track_key != self._current_track_key
        playback_state_changed = playing != self.is_playing
        self._current_track_key = track_key

        display_title = title if title else tr("No title")
        display_artist = artist if artist else tr("Unknown")
        if len(display_title) > 30:
            display_title = display_title[:30] + "..."
        if len(display_artist) > 35:
            display_artist = display_artist[:35] + "..."

        self.title_label.setText(display_title)
        self.artist_label.setText(display_artist)
        self.is_playing = playing
        self._compact_mode = not playing
        if track_changed or playback_state_changed:
            self._set_compact_content(self._compact_mode)
        self.duration_label.setText(self._format_media_time(duration))
        self.wave_bar.sync_timeline(track_changed, playing, duration, position)
        self.play_btn.setIcon(self._pause_icon if playing else self._play_icon)

        if thumb_state == "image" and thumb_b64:
            self._set_album_art_b64(thumb_b64)
        elif thumb_state == "none":
            self._reset_album_art()

    def cleanup(self) -> None:
        self.visibility_timer.stop()
        self.media_timer.stop()
        self._volume_update_timer.stop()
        self._compact_clock_timer.stop()
        self._accent_animation.stop()
        self._compact_geometry_animation.stop()
        self.system_info_panel.cleanup()
        self.media_worker.stop()
        self.audio_worker.stop()


if __name__ == "__main__":
    is_primary_instance, instance_mutex_handle, kernel32 = (
        _acquire_single_instance_mutex()
    )
    if not is_primary_instance:
        sys.exit(0)

    app = QApplication(sys.argv)
    window = LiquidGlassIsland()
    app.aboutToQuit.connect(window.cleanup)
    if getattr(sys, "frozen", False):
        QTimer.singleShot(
            0,
            lambda: threading.Thread(target=comprobar_actualizaciones, daemon=True).start(),
        )
    exit_code = app.exec()
    _close_instance_mutex(instance_mutex_handle, kernel32)
    sys.exit(exit_code)
