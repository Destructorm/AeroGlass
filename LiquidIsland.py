import base64
import ctypes
import hashlib
import json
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

import comtypes
from pycaw.pycaw import AudioUtilities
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
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRegion,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)
import win32api
import win32con
import win32gui


VERSION = "1.0.0"
GITHUB_REPO = "Destructorm/App-HUD-Win"
MAX_UPDATE_SIZE = 200 * 1024 * 1024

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
        } elseif ($cmd -match '^SEEK:(\d+)$' -and $session) {
            $seekTicks = 0L
            if ([long]::TryParse($Matches[1], [ref]$seekTicks)) {
                $actionOk = [bool](Await ($session.TryChangePlaybackPositionAsync($seekTicks)) ([bool]))
                Start-Sleep -Milliseconds 60
            }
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

    scale = max(1.0, dpr)
    window_width = int(round(width * scale))
    window_height = int(round(height * scale))
    corner_size = int(round(radius * 2 * scale))
    gdi32 = ctypes.windll.gdi32
    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
    region = gdi32.CreateRoundRectRgn(
        0,
        0,
        window_width + 1,
        window_height + 1,
        corner_size,
        corner_size,
    )
    if not region:
        raise ctypes.WinError()

    user32 = ctypes.windll.user32
    user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
    user32.SetWindowRgn.restype = ctypes.c_int
    if not user32.SetWindowRgn(hwnd, region, True):
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = ctypes.c_int
        gdi32.DeleteObject(region)
        raise ctypes.WinError()

    dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), ctypes.sizeof(ctypes.c_int))


def set_acrylic_backdrop(hwnd: int, enabled: bool, color: int = 0xC8101827) -> None:
    class AccentPolicy(ctypes.Structure):
        _fields_ = [
            ("state", ctypes.c_int),
            ("flags", ctypes.c_int),
            ("gradient_color", ctypes.c_int),
            ("animation_id", ctypes.c_int),
        ]

    class WindowCompositionAttributeData(ctypes.Structure):
        _fields_ = [
            ("attribute", ctypes.c_int),
            ("data", ctypes.POINTER(AccentPolicy)),
            ("size_of_data", ctypes.c_size_t),
        ]

    policy = AccentPolicy(4 if enabled else 0, 2, color, 0)
    data = WindowCompositionAttributeData(19, ctypes.pointer(policy), ctypes.sizeof(policy))
    ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))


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
    if os.path.basename(current_exe).casefold() != "liquidisland.exe":
        raise RuntimeError("La autoactualización solo está habilitada para LiquidIsland.exe.")

    new_exe = _download_verified_update(download_url, expected_digest)
    _start_update_helper(new_exe, current_exe)


def comprobar_actualizaciones() -> None:
    if not getattr(sys, "frozen", False):
        return

    try:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={
                "User-Agent": "LiquidIsland-Updater",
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
                if item.get("name", "").casefold() == "liquidisland.exe"
            ),
            None,
        )
        if asset is None:
            raise ValueError("La release nueva no contiene LiquidIsland.exe.")

        download_url = str(asset.get("browser_download_url", ""))
        digest = str(asset.get("digest", ""))
        descargar_e_instalar(download_url, digest)
    except Exception as exc:
        print(f"No se pudo comprobar o instalar actualizaciones: {exc}")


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
    restart_done = pyqtSignal(str, arguments=["error"])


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

            is_seek = cmd == "SEEK"
            # Si el worker aún no está listo o murió, intentar reiniciar o usar tecla multimedia directa
            if not self._ready or self._proc is None or self._proc.poll() is not None:
                if fallback_vk is not None and not is_seek:
                    send_hardware_media_key(fallback_vk)
                self._kill_process()
                if not self._start_process():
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
                action_ok = bool(data.get("action_ok", False))

                if fallback_vk is not None and not is_seek and not action_ok:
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


class AudioSignals(QObject):
    updated = pyqtSignal(
        int,
        bool,
        int,
        arguments=["system_volume", "has_spotify", "spotify_volume"],
    )
    failed = pyqtSignal(str, arguments=["message"])


class AudioVolumeWorker:
    """Controla el volumen del dispositivo y la sesión de Spotify fuera del hilo UI."""

    def __init__(self, signals: AudioSignals):
        self.signals = signals
        self._commands: queue.Queue[tuple[str, int | None]] = queue.Queue()
        self._stop_event = threading.Event()
        self._last_error = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_system_volume(self, value: int) -> None:
        self._commands.put(("system", value))

    def set_spotify_volume(self, value: int) -> None:
        self._commands.put(("spotify", value))

    def stop(self) -> None:
        self._stop_event.set()
        self._commands.put(("quit", None))

    @staticmethod
    def _find_spotify_session():
        for session in AudioUtilities.GetAllSessions():
            process = session.Process
            if process is not None and process.name().casefold() == "spotify.exe":
                return session
        return None

    @staticmethod
    def _get_endpoint_volume():
        speaker = AudioUtilities.GetSpeakers()
        if speaker is None:
            raise RuntimeError("Windows no detecta un dispositivo de salida de audio.")
        return speaker.EndpointVolume

    def _run(self) -> None:
        try:
            comtypes.CoInitialize()
        except Exception as exc:
            self.signals.failed.emit(f"No se pudo iniciar Core Audio: {exc}")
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
                    if command == "system" and value is not None:
                        endpoint = self._get_endpoint_volume()
                        endpoint.SetMasterVolumeLevelScalar(value / 100.0, None)
                    elif command == "spotify" and value is not None:
                        session = self._find_spotify_session()
                        if session is None:
                            raise RuntimeError("No hay una sesión de audio activa de Spotify.")
                        session.SimpleAudioVolume.SetMasterVolume(value / 100.0, None)

                    endpoint = self._get_endpoint_volume()
                    system_volume = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    session = self._find_spotify_session()
                    spotify_volume = 0
                    if session is not None:
                        spotify_volume = round(session.SimpleAudioVolume.GetMasterVolume() * 100)
                    self.signals.updated.emit(system_volume, session is not None, spotify_volume)
                    self._last_error = ""
                except Exception as exc:
                    message = f"Error al consultar el volumen: {exc}"
                    if message != self._last_error:
                        self.signals.failed.emit(message)
                        self._last_error = message
        finally:
            comtypes.CoUninitialize()


class LiquidGlassIsland(QWidget):
    THEMES = (
        {
            "name": "ÁRTICO",
            "accent": "#87D9FF",
            "accent_rgba": (135, 217, 255, 240),
            "panel": (13, 21, 33, 100),
            "border": (255, 255, 255, 75),
            "top_line": (255, 255, 255, 32),
            "button_text": "#F0F8FF",
            "button_background": "rgba(255, 255, 255, 20)",
            "button_border": "rgba(255, 255, 255, 50)",
            "backdrop": 0xC8101827,
            "acrylic": True,
        },
        {
            "name": "VIOLETA",
            "accent": "#CC8BFF",
            "accent_rgba": (204, 139, 255, 245),
            "panel": (26, 14, 43, 118),
            "border": (222, 186, 255, 112),
            "top_line": (225, 186, 255, 145),
            "button_text": "#F3E4FF",
            "button_background": "rgba(177, 115, 255, 48)",
            "button_border": "rgba(208, 170, 255, 120)",
            "backdrop": 0xC81A1029,
            "acrylic": True,
        },
        {
            "name": "ESMERALDA",
            "accent": "#69E8B4",
            "accent_rgba": (105, 232, 180, 245),
            "panel": (9, 35, 29, 116),
            "border": (164, 255, 220, 112),
            "top_line": (164, 255, 220, 145),
            "button_text": "#DDFEEF",
            "button_background": "rgba(65, 205, 145, 42)",
            "button_border": "rgba(145, 255, 205, 110)",
            "backdrop": 0xC8192B23,
            "acrylic": True,
        },
        {
            "name": "ÁMBAR",
            "accent": "#FFC468",
            "accent_rgba": (255, 196, 104, 245),
            "panel": (38, 27, 11, 118),
            "border": (255, 215, 145, 112),
            "top_line": (255, 215, 145, 145),
            "button_text": "#FFF0D5",
            "button_background": "rgba(235, 166, 64, 42)",
            "button_border": "rgba(255, 210, 135, 112)",
            "backdrop": 0xC8291C0D,
            "acrylic": True,
        },
        {
            "name": "ROSA",
            "accent": "#FF81AE",
            "accent_rgba": (255, 129, 174, 245),
            "panel": (40, 14, 28, 118),
            "border": (255, 177, 200, 118),
            "top_line": (255, 177, 200, 150),
            "button_text": "#FFE5EF",
            "button_background": "rgba(245, 100, 155, 44)",
            "button_border": "rgba(255, 165, 195, 115)",
            "backdrop": 0xC829121D,
            "acrylic": True,
        },
        {
            "name": "NEÓN",
            "accent": "#C78BFF",
            "accent_rgba": (204, 139, 255, 245),
            "panel": (20, 13, 34, 246),
            "border": (198, 139, 255, 145),
            "top_line": (102, 222, 255, 180),
            "button_text": "#E8D8FF",
            "button_background": "rgba(177, 115, 255, 48)",
            "button_border": "rgba(208, 170, 255, 120)",
            "backdrop": 0xC81A1029,
            "acrylic": False,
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
        self.setFixedSize(self.panel_width, self.panel_height)
        self._apply_rounded_mask()

        self.is_expanded = False
        self.is_playing = False
        self.theme_index = 0
        self._updating_volume_sliders = False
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

        self.audio_signals = AudioSignals()
        self.audio_signals.updated.connect(self.on_audio_updated)
        self.audio_signals.failed.connect(self.on_audio_failed)
        self.audio_worker = AudioVolumeWorker(self.audio_signals)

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
            set_acrylic_backdrop(
                int(self.winId()),
                self.current_theme["acrylic"],
                self.current_theme["backdrop"],
            )
            self._apply_rounded_mask()
            self._glass_applied = True
        except Exception:
            pass

    def _apply_rounded_mask(self) -> None:
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 24, 24)
        self.setMask(QRegion(shape.toFillPolygon().toPolygon()))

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
        main_layout.setContentsMargins(20, 12, 20, 14)
        main_layout.setSpacing(6)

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

        self.theme_btn = QPushButton()
        self.theme_btn.setFixedSize(88, 24)
        self.theme_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.setToolTip("Cambiar diseño de color")
        self.theme_btn.clicked.connect(self.toggle_theme)
        top_bar.addWidget(self.theme_btn)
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
        self.album_art = QLabel(parent=self)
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

        # Tiempo y onda de progreso
        timeline_row = QHBoxLayout()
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
        main_layout.addLayout(timeline_row)

        self.system_volume_slider, self.system_volume_value = self._create_volume_row(
            main_layout, "Windows"
        )
        self.spotify_volume_slider, self.spotify_volume_value = self._create_volume_row(
            main_layout, "Spotify"
        )
        self.system_volume_slider.valueChanged.connect(self._queue_system_volume)
        self.spotify_volume_slider.valueChanged.connect(self._queue_spotify_volume)
        self._volume_update_timer = QTimer(self)
        self._volume_update_timer.setSingleShot(True)
        self._volume_update_timer.setInterval(50)
        self._volume_update_timer.timeout.connect(self._apply_pending_volume)
        self._pending_volumes: dict[str, int] = {}
        self._apply_theme()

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

    def _create_volume_row(self, parent_layout: QVBoxLayout, name: str) -> tuple[QSlider, QLabel]:
        row = QHBoxLayout()
        row.setSpacing(10)

        label = QLabel(name)
        label.setFixedWidth(66)
        label.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        label.setStyleSheet("color: rgba(255, 255, 255, 205); background: transparent;")
        row.addWidget(label)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(50)
        slider.setFixedHeight(20)
        slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(slider, stretch=1)

        value_label = QLabel("—")
        value_label.setFixedWidth(34)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        value_label.setFont(QFont("Segoe UI", 8))
        value_label.setStyleSheet("color: rgba(255, 255, 255, 160); background: transparent;")
        row.addWidget(value_label)
        parent_layout.addLayout(row)
        return slider, value_label

    def _queue_system_volume(self, value: int) -> None:
        if self._updating_volume_sliders:
            return
        self.system_volume_value.setText(f"{value}%")
        self._pending_volumes["system"] = value
        if not self._volume_update_timer.isActive():
            self._volume_update_timer.start()

    def _queue_spotify_volume(self, value: int) -> None:
        if self._updating_volume_sliders:
            return
        self.spotify_volume_value.setText(f"{value}%")
        self._pending_volumes["spotify"] = value
        if not self._volume_update_timer.isActive():
            self._volume_update_timer.start()

    def _apply_pending_volume(self) -> None:
        pending_volumes = self._pending_volumes
        self._pending_volumes = {}
        for target, value in pending_volumes.items():
            if target == "system":
                self.audio_worker.set_system_volume(value)
            else:
                self.audio_worker.set_spotify_volume(value)

    def on_audio_updated(self, system_volume: int, has_spotify: bool, spotify_volume: int) -> None:
        self._updating_volume_sliders = True
        try:
            self.system_volume_slider.setToolTip("Volumen general de Windows")
            self.spotify_volume_slider.setToolTip("Volumen de la sesión de audio de Spotify")
            if self.system_volume_slider.isSliderDown():
                self.system_volume_value.setText(f"{self.system_volume_slider.value()}%")
            else:
                self.system_volume_value.setText(f"{system_volume}%")
                self.system_volume_slider.setValue(system_volume)
            self.spotify_volume_slider.setEnabled(has_spotify)
            if has_spotify:
                self.spotify_volume_slider.setToolTip("Volumen de la sesión de audio de Spotify")
                if self.spotify_volume_slider.isSliderDown():
                    self.spotify_volume_value.setText(f"{self.spotify_volume_slider.value()}%")
                else:
                    self.spotify_volume_value.setText(f"{spotify_volume}%")
                    self.spotify_volume_slider.setValue(spotify_volume)
            else:
                self.spotify_volume_value.setText("—")
                self.spotify_volume_slider.setToolTip("Abre Spotify e inicia una reproducción para activar este control")
        finally:
            self._updating_volume_sliders = False

    def on_audio_failed(self, message: str) -> None:
        self.system_volume_slider.setToolTip(message)
        self.spotify_volume_slider.setToolTip(message)

    def toggle_theme(self) -> None:
        self.theme_index = (self.theme_index + 1) % len(self.THEMES)
        self._apply_theme()

    def _apply_theme(self) -> None:
        theme = self.THEMES[self.theme_index]
        self.current_theme = theme
        self.theme_btn.setText(theme["name"])
        self.theme_btn.setStyleSheet(f"""
            QPushButton {{
                color: {theme["button_text"]};
                background: {theme["button_background"]};
                border: 1px solid {theme["button_border"]};
                border-radius: 12px;
                font: 700 8pt "Segoe UI";
            }}
            QPushButton:hover {{ background: {theme["button_background"]}; }}
        """)
        self.wave_bar.accent_color = QColor(*theme["accent_rgba"])
        panel_style = f"""
            QSlider::groove:horizontal {{
                height: 4px; background: rgba(255,255,255,38); border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background: {theme["accent"]}; border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                width: 12px; margin: -5px 0; border-radius: 6px;
                background: {theme["button_text"]}; border: 1px solid {theme["accent"]};
            }}
        """
        self.system_volume_slider.setStyleSheet(panel_style)
        self.spotify_volume_slider.setStyleSheet(panel_style)
        self.update()
        self.wave_bar.update()
        if self._glass_applied:
            set_acrylic_backdrop(
                int(self.winId()),
                theme["acrylic"],
                theme["backdrop"],
            )
            self._apply_rounded_mask()

    @staticmethod
    def _launch_shortcut(target: str) -> None:
        try:
            os.startfile(target)
        except Exception:
            pass

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 24, 24)
        theme = self.current_theme
        painter.fillPath(path, QColor(*theme["panel"]))
        painter.setPen(QPen(QColor(*theme["border"]), 1.2))
        painter.drawPath(path)
        painter.setPen(QPen(QColor(*theme["top_line"]), 2.0))
        painter.drawLine(QPointF(30, 2), QPointF(self.width() - 30, 2))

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

    def seek_to_position(self, position: float) -> None:
        self.media_worker.seek_to(position)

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
        self.duration_label.setText("0:00")
        self._reset_album_art()
        self.play_btn.setIcon(self._play_icon)
        self.title_label.setText("Anuncio detectado")
        self.artist_label.setText("Reiniciando aplicación...")

        def worker() -> None:
            app_low = app_id.strip().lower()
            is_spotify = ("spotify" in app_low) or (not app_low)
            proc_name = "Spotify.exe" if is_spotify else (os.path.basename(app_id) if app_low.endswith(".exe") else None)
            error_message = ""

            try:
                if proc_name:
                    subprocess.run(
                        ["taskkill", "/IM", proc_name, "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=5,
                        check=True,
                    )
                time.sleep(0.9)

                if is_spotify:
                    os.startfile("spotify:")
                elif "!" in app_id:
                    subprocess.Popen(
                        ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                else:
                    raise RuntimeError("No se pudo identificar cómo volver a abrir la aplicación.")

                time.sleep(2.8)
                self.media_worker.send_action("PLAY", None)
                time.sleep(1.2)
                self.media_worker.send_action("PLAY", None)
            except subprocess.CalledProcessError:
                error_message = f"No se pudo cerrar {proc_name or 'la aplicación'}."
            except subprocess.TimeoutExpired:
                error_message = "Se agotó el tiempo de espera al cerrar la aplicación."
            except Exception as exc:
                error_message = f"No se pudo reiniciar la aplicación: {exc}"
            finally:
                self.media_signals.restart_done.emit(error_message)

        threading.Thread(target=worker, daemon=True).start()

    def _on_restart_done(self, error: str) -> None:
        self._restarting_app = False
        if error:
            self.title_label.setText("Error al reiniciar")
            self.artist_label.setText(error)
            self.artist_label.setToolTip(error)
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
            self.duration_label.setText("0:00")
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
        self.media_worker.stop()
        self.audio_worker.stop()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = LiquidGlassIsland()
    app.aboutToQuit.connect(window.cleanup)
    if getattr(sys, "frozen", False):
        QTimer.singleShot(
            0,
            lambda: threading.Thread(target=comprobar_actualizaciones, daemon=True).start(),
        )
    sys.exit(app.exec())
