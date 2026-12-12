import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from collections.abc import Iterable
from typing import Literal, Protocol, cast

import psutil
import pythoncom
import pywintypes
import win32api
import win32con
import win32pdh
import win32security
import win32com.client
from PyQt6.QtCore import (
    QObject,
    QThread,
    QTimer,
    Qt,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from hwinfo_shared_memory import read_cpu_temperature as read_hwinfo_cpu_temperature
from i18n import tr


_LOGGER = logging.getLogger(__name__)
_CPU_REGISTRY_PATH = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
_PERFLIB_ENGLISH_COUNTERS_PATH = (
    r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\009"
)
_DISPLAY_ADAPTERS_REGISTRY_PATH = (
    r"SYSTEM\CurrentControlSet\Control\Class"
    r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
)


class _WmiService(Protocol):
    def ExecQuery(self, query: str) -> Iterable[object]: ...


class _WmiLocator(Protocol):
    def ConnectServer(self, server: str, namespace: str) -> _WmiService: ...


class _WmiTemperatureSensor(Protocol):
    Name: object
    Parent: object
    Value: float | int | str


class _AcpiThermalZone(Protocol):
    CurrentTemperature: float | int | str


def _localized_counter_name(english_name: str) -> str | None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, _PERFLIB_ENGLISH_COUNTERS_PATH
        ) as key:
            counter_names = winreg.QueryValueEx(key, "Counter")[0]
        counter_ids = {
            counter_names[index + 1].casefold(): int(counter_names[index])
            for index in range(0, len(counter_names) - 1, 2)
            if counter_names[index].isdigit()
        }
        counter_id = counter_ids.get(english_name.casefold())
        if counter_id is None:
            _LOGGER.warning("PDH no tiene un índice para el contador %s.", english_name)
            return None
        return win32pdh.LookupPerfNameByIndex(None, counter_id)
    except (OSError, pywintypes.error) as error:
        _LOGGER.warning("No se pudo resolver el nombre PDH %s: %s", english_name, error)
        return None


class _GpuUsageReader:
    _COUNTER_REFRESH_SECONDS = 15
    _FAILURE_LOG_INTERVAL = 60

    def __init__(self) -> None:
        self._query = None
        self._counters: list[tuple[str, object]] = []
        self._refresh_at = 0.0
        self._last_failure_log = 0.0
        self._has_baseline = False

    def read(self) -> float | None:
        now = time.monotonic()
        if now >= self._refresh_at:
            self._refresh_counters(now)
        if self._query is None:
            return None

        try:
            win32pdh.CollectQueryData(self._query)
        except pywintypes.error as error:
            _LOGGER.warning("Falló la lectura de los contadores de GPU: %s", error)
            self._close_query()
            self._refresh_at = now + self._COUNTER_REFRESH_SECONDS
            return None

        if not self._has_baseline:
            self._has_baseline = True
            return None

        engine_usage: dict[str, float] = {}
        failed_counters = 0
        for engine, counter in self._counters:
            try:
                _, usage = win32pdh.GetFormattedCounterValue(
                    counter, win32pdh.PDH_FMT_DOUBLE
                )
            except pywintypes.error:
                failed_counters += 1
                continue
            if isinstance(usage, (int, float)) and math.isfinite(usage):
                engine_usage[engine] = engine_usage.get(engine, 0.0) + max(0.0, usage)

        if failed_counters and now - self._last_failure_log >= self._FAILURE_LOG_INTERVAL:
            _LOGGER.warning(
                "No se pudieron leer %s contadores de motores GPU.",
                failed_counters,
            )
            self._last_failure_log = now

        if not engine_usage:
            return None
        return min(100.0, max(engine_usage.values()))

    def _refresh_counters(self, now: float) -> None:
        self._refresh_at = now + self._COUNTER_REFRESH_SECONDS
        object_name = _localized_counter_name("GPU Engine")
        counter_name = _localized_counter_name("Utilization Percentage")
        if object_name is None or counter_name is None:
            return

        try:
            available_counters, instances = win32pdh.EnumObjectItems(
                None,
                None,
                object_name,
                win32pdh.PERF_DETAIL_WIZARD,
                0,
            )
            if counter_name.casefold() not in {
                name.casefold() for name in available_counters
            }:
                _LOGGER.warning("Windows no ofrece utilización para los motores GPU.")
                return
            query = win32pdh.OpenQuery()
        except pywintypes.error as error:
            _LOGGER.warning("No se pudieron enumerar los motores GPU: %s", error)
            return

        counters: list[tuple[str, object]] = []
        failed_counters = 0
        for instance in instances:
            try:
                path = win32pdh.MakeCounterPath(
                    (None, object_name, instance, None, 0, counter_name)
                )
                counter = win32pdh.AddCounter(query, path)
            except pywintypes.error:
                failed_counters += 1
                continue
            engine = re.sub(r"^pid_\d+_", "", instance, count=1)
            counters.append((engine, counter))

        if not counters:
            win32pdh.CloseQuery(query)
            _LOGGER.warning("No hay contadores activos para los motores GPU.")
            return

        previous_query = self._query
        self._query = query
        self._counters = counters
        self._has_baseline = False
        if previous_query is not None:
            win32pdh.CloseQuery(previous_query)
        if failed_counters:
            _LOGGER.warning(
                "No se pudieron registrar %s contadores de motores GPU.",
                failed_counters,
            )

    def close(self) -> None:
        self._close_query()

    def _close_query(self) -> None:
        if self._query is not None:
            win32pdh.CloseQuery(self._query)
            self._query = None
            self._counters.clear()
            self._has_baseline = False


class _TemperatureReader:
    _POLL_INTERVAL_SECONDS = 10
    _MAX_TEMPERATURE_C = 125.0
    _HARDWARE_MONITOR_NAMESPACES = (
        "root\\LibreHardwareMonitor",
        "root\\OpenHardwareMonitor",
    )
    _NVIDIA_SMI_PATHS = (
        os.path.join(
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            "NVIDIA Corporation",
            "NVSMI",
            "nvidia-smi.exe",
        ),
        os.path.join(
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            "NVIDIA Corporation",
            "NVSMI",
            "nvidia-smi.exe",
        ),
    )

    def __init__(self) -> None:
        self._next_poll = 0.0
        self._cpu_temperature: float | None = None
        self._gpu_temperature: float | None = None
        self._elevation_attempted = False
        self._elevated_reader_started = False
        self._elevated_reader_dir: str | None = None
        self._last_helper_error = ""

    def read(self) -> tuple[float | None, float | None]:
        now = time.monotonic()
        if now >= self._next_poll:
            self._next_poll = now + self._POLL_INTERVAL_SECONDS
            self._cpu_temperature, self._gpu_temperature = self._read_temperatures()
        return self._cpu_temperature, self._gpu_temperature

    def _read_temperatures(self) -> tuple[float | None, float | None]:
        cpu_values: list[float] = []
        gpu_values: list[float] = []
        if self._elevated_reader_started:
            elevated_readings = self._read_elevated_temperatures()
            bundled_cpu, bundled_gpu = (
                elevated_readings if elevated_readings is not None else (None, None)
            )
        else:
            bundled_cpu, bundled_gpu = self._read_bundled_temperatures()

        if bundled_cpu is not None and not cpu_values:
            cpu_values.append(bundled_cpu)
        if bundled_gpu is not None:
            gpu_values.append(bundled_gpu)

        com_initialized = False
        if not cpu_values or not gpu_values:
            try:
                pythoncom.CoInitialize()
                com_initialized = True
                wmi_cpu, wmi_gpu = self._read_wmi_temperatures()
                if not cpu_values:
                    cpu_values.extend(wmi_cpu)
                if not gpu_values:
                    gpu_values.extend(wmi_gpu)
            except pythoncom.com_error as error:
                _LOGGER.debug("No se pudieron consultar sensores térmicos WMI: %s", error)
            finally:
                if com_initialized:
                    pythoncom.CoUninitialize()

        if not cpu_values:
            hwinfo_cpu = read_hwinfo_cpu_temperature()
            if hwinfo_cpu is not None:
                cpu_values.append(hwinfo_cpu)

        if not cpu_values and not self._elevated_reader_started and not self._elevation_attempted:
            if self._start_elevated_reader():
                elevated_readings = self._wait_for_elevated_temperatures()
                if elevated_readings is not None:
                    elevated_cpu, elevated_gpu = elevated_readings
                    if elevated_cpu is not None:
                        cpu_values.append(elevated_cpu)
                    if elevated_gpu is not None:
                        gpu_values.append(elevated_gpu)

        if not gpu_values:
            gpu_temperature = self._read_nvidia_temperature()
            if gpu_temperature is not None:
                gpu_values.append(gpu_temperature)

        return (
            max(cpu_values) if cpu_values else None,
            max(gpu_values) if gpu_values else None,
        )

    @staticmethod
    def _reader_executable() -> str:
        if getattr(sys, "frozen", False):
            base_path = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        else:
            base_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build")
        return os.path.join(
            base_path, "temperature_reader", "AeroGlass.TemperatureReader.exe"
        )

    def _read_bundled_temperatures(self) -> tuple[float | None, float | None]:
        executable = self._reader_executable()
        if not os.path.isfile(executable):
            return None, None

        try:
            result = subprocess.run(
                [executable],
                capture_output=True,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                text=True,
                timeout=8,
            )
        except (OSError, subprocess.SubprocessError) as error:
            _LOGGER.debug("No se pudo consultar el lector de temperaturas integrado: %s", error)
            return None, None
        if result.returncode != 0:
            _LOGGER.debug(
                "El lector de temperaturas integrado devolvió el código %s: %s",
                result.returncode,
                result.stderr.strip(),
            )
            return None, None

        try:
            readings = json.loads(result.stdout)
        except (json.JSONDecodeError, TypeError) as error:
            _LOGGER.debug("Respuesta no válida del lector de temperaturas: %s", error)
            return None, None
        if not isinstance(readings, dict):
            _LOGGER.debug("El lector de temperaturas devolvió un formato inesperado.")
            return None, None

        return (
            self._validated_temperature(readings.get("cpu")),
            self._validated_temperature(readings.get("gpu")),
        )

    def _start_elevated_reader(self) -> bool:
        self._elevation_attempted = True
        executable = self._reader_executable()
        if not os.path.isfile(executable):
            _LOGGER.warning("No está disponible el lector integrado de temperaturas.")
            return False

        try:
            self._elevated_reader_dir = tempfile.mkdtemp(prefix="AeroGlass_sensors_")
        except OSError as error:
            _LOGGER.warning("No se pudo preparar el lector elevado de sensores: %s", error)
            return False
        try:
            self._grant_elevated_reader_access(self._elevated_reader_dir)
        except (OSError, pywintypes.error) as error:
            _LOGGER.warning(
                "No se pudo habilitar la lectura del resultado del sensor: %s", error
            )
            self._cleanup_elevated_reader_files()
            return False
        output_path = os.path.join(self._elevated_reader_dir, "readings.json")
        stop_path = os.path.join(self._elevated_reader_dir, "stop")
        arguments = subprocess.list2cmdline(
            ["--monitor", output_path, stop_path, str(os.getpid())]
        )
        try:
            result = win32api.ShellExecute(
                0,
                "runas",
                executable,
                arguments,
                os.path.dirname(executable),
                win32con.SW_HIDE,
            )
        except pywintypes.error as error:
            if getattr(error, "winerror", None) == 1223:
                _LOGGER.info("Se canceló el permiso para leer sensores de CPU.")
            else:
                _LOGGER.warning("No se pudo iniciar el lector elevado de sensores: %s", error)
            self._cleanup_elevated_reader_files()
            return False

        if result <= 32:
            _LOGGER.warning(
                "Windows no pudo iniciar el lector elevado de sensores (código %s).",
                result,
            )
            self._cleanup_elevated_reader_files()
            return False

        self._elevated_reader_started = True
        return True

    @staticmethod
    def _grant_elevated_reader_access(directory: str) -> None:
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
        )
        try:
            user_sid = win32security.GetTokenInformation(
                token, win32security.TokenUser
            )[0]
        finally:
            win32api.CloseHandle(token)

        security = win32security.GetFileSecurity(
            directory, win32security.DACL_SECURITY_INFORMATION
        )
        dacl = security.GetSecurityDescriptorDacl()
        if dacl is None:
            raise OSError("El directorio temporal no tiene una ACL de acceso.")

        inheritance = (
            win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
        )
        dacl.AddAccessAllowedAceEx(
            win32security.ACL_REVISION,
            inheritance,
            win32con.GENERIC_READ,
            user_sid,
        )
        security.SetSecurityDescriptorDacl(1, dacl, 0)
        win32security.SetFileSecurity(
            directory, win32security.DACL_SECURITY_INFORMATION, security
        )

    def _wait_for_elevated_temperatures(
        self, timeout: float = 20.0
    ) -> tuple[float | None, float | None] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            readings = self._read_elevated_temperatures()
            if readings is not None:
                return readings
            time.sleep(0.2)
        _LOGGER.warning("El lector elevado de sensores no respondió a tiempo.")
        return None

    def _read_elevated_temperatures(
        self,
    ) -> tuple[float | None, float | None] | None:
        if self._elevated_reader_dir is None:
            return None
        output_path = os.path.join(self._elevated_reader_dir, "readings.json")
        try:
            with open(output_path, encoding="utf-8") as readings_file:
                readings = json.load(readings_file)
        except (OSError, json.JSONDecodeError) as error:
            _LOGGER.debug("Aún no hay datos del lector elevado: %s", error)
            return None

        if not isinstance(readings, dict):
            _LOGGER.warning("El lector elevado devolvió un formato inesperado.")
            return None

        timestamp = readings.get("timestamp")
        if not isinstance(timestamp, (int, float)) or not math.isfinite(float(timestamp)):
            _LOGGER.warning("El lector elevado no incluyó una marca temporal válida.")
            return None
        age_seconds = time.time() - float(timestamp)
        if age_seconds > 30 or age_seconds < -5:
            _LOGGER.debug("Se descartaron datos térmicos elevados caducados.")
            return None

        helper_error = readings.get("error")
        if isinstance(helper_error, str) and helper_error != self._last_helper_error:
            _LOGGER.warning("Error del lector elevado de sensores: %s", helper_error)
            self._last_helper_error = helper_error
        elif not helper_error:
            self._last_helper_error = ""

        return (
            self._validated_temperature(readings.get("cpu")),
            self._validated_temperature(readings.get("gpu")),
        )

    def close(self) -> None:
        if self._elevated_reader_dir is None:
            return

        if self._elevated_reader_started:
            stop_path = os.path.join(self._elevated_reader_dir, "stop")
            try:
                with open(stop_path, "w", encoding="utf-8"):
                    pass
            except OSError as error:
                _LOGGER.warning("No se pudo solicitar el cierre del lector elevado: %s", error)

            acknowledgment = stop_path + ".ack"
            deadline = time.monotonic() + 3
            while not os.path.isfile(acknowledgment) and time.monotonic() < deadline:
                time.sleep(0.1)
            if not os.path.isfile(acknowledgment):
                _LOGGER.warning(
                    "El lector elevado no confirmó su cierre; dejará que termine al cerrar AeroGlass."
                )
            return

        self._cleanup_elevated_reader_files()

    def _cleanup_elevated_reader_files(self) -> None:
        directory = self._elevated_reader_dir
        if directory is None:
            return
        for filename in ("readings.json", "readings.json.tmp", "stop", "stop.ack"):
            try:
                os.remove(os.path.join(directory, filename))
            except FileNotFoundError:
                pass
            except OSError as error:
                _LOGGER.debug("No se pudo eliminar el archivo temporal de sensores: %s", error)
        try:
            os.rmdir(directory)
        except OSError as error:
            _LOGGER.debug("No se pudo quitar el directorio temporal de sensores: %s", error)
        self._elevated_reader_dir = None

    @classmethod
    def _validated_temperature(cls, value: object) -> float | None:
        if not isinstance(value, (int, float)):
            return None
        temperature = float(value)
        if not math.isfinite(temperature) or not (
            5 <= temperature <= cls._MAX_TEMPERATURE_C
        ):
            return None
        return temperature

    def _read_wmi_temperatures(self) -> tuple[list[float], list[float]]:
        cpu_values: list[float] = []
        gpu_values: list[float] = []
        locator = cast(
            _WmiLocator,
            win32com.client.Dispatch("WbemScripting.SWbemLocator"),
        )
        for namespace in self._HARDWARE_MONITOR_NAMESPACES:
            try:
                service = locator.ConnectServer(".", namespace)
                sensors = service.ExecQuery(
                    "SELECT Name, Parent, Value FROM Sensor "
                    "WHERE SensorType='Temperature'"
                )
                for sensor in sensors:
                    try:
                        sensor = cast(_WmiTemperatureSensor, sensor)
                        name = str(sensor.Name)
                        parent = str(sensor.Parent)
                        temperature = float(sensor.Value)
                    except (AttributeError, TypeError, ValueError):
                        continue
                    if not math.isfinite(temperature) or not (
                        5 <= temperature <= self._MAX_TEMPERATURE_C
                    ):
                        continue

                    sensor_identity = f"{parent} {name}".casefold()
                    if "gpu" in sensor_identity:
                        gpu_values.append(temperature)
                    elif "cpu" in sensor_identity:
                        cpu_values.append(temperature)
            except pythoncom.com_error as error:
                _LOGGER.debug(
                    "No se pudo consultar el proveedor térmico %s: %s",
                    namespace,
                    error,
                )

        if not cpu_values:
            cpu_values.extend(self._read_acpi_cpu_temperatures(locator))
        return cpu_values, gpu_values

    def _read_acpi_cpu_temperatures(self, locator: _WmiLocator) -> list[float]:
        try:
            service = locator.ConnectServer(".", "root\\wmi")
            zones = service.ExecQuery(
                "SELECT CurrentTemperature FROM MSAcpi_ThermalZoneTemperature"
            )
        except pythoncom.com_error as error:
            _LOGGER.debug("No se pudieron consultar las zonas térmicas ACPI: %s", error)
            return []

        temperatures = []
        try:
            for zone in zones:
                try:
                    zone = cast(_AcpiThermalZone, zone)
                    temperature = float(zone.CurrentTemperature) / 10 - 273.15
                except (AttributeError, TypeError, ValueError):
                    continue
                if math.isfinite(temperature) and 5 <= temperature <= self._MAX_TEMPERATURE_C:
                    temperatures.append(temperature)
        except pythoncom.com_error as error:
            _LOGGER.debug("Falló la lectura de las zonas térmicas ACPI: %s", error)
        return temperatures

    def _read_nvidia_temperature(self) -> float | None:
        executable = shutil.which("nvidia-smi")
        if executable is None:
            executable = next(
                (path for path in self._NVIDIA_SMI_PATHS if os.path.isfile(path)),
                None,
            )
        if executable is None:
            return None

        try:
            result = subprocess.run(
                [
                    executable,
                    "--query-gpu=temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.SubprocessError) as error:
            _LOGGER.debug("No se pudo consultar nvidia-smi: %s", error)
            return None
        if result.returncode != 0:
            _LOGGER.debug("nvidia-smi devolvió el código %s.", result.returncode)
            return None

        temperatures = []
        for line in result.stdout.splitlines():
            try:
                temperature = float(line.strip())
            except ValueError:
                continue
            if math.isfinite(temperature) and 5 <= temperature <= self._MAX_TEMPERATURE_C:
                temperatures.append(temperature)
        return max(temperatures) if temperatures else None


class _GpuUsageWorker(QObject):
    usage_updated = pyqtSignal(object, arguments=["usage"])
    finished = pyqtSignal(arguments=[])

    def __init__(self) -> None:
        super().__init__()
        self._reader = _GpuUsageReader()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)

    @pyqtSlot(bool)
    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            if not self._timer.isActive():
                self._poll()
                self._timer.start()
        else:
            self._timer.stop()

    @pyqtSlot()
    def _poll(self) -> None:
        self.usage_updated.emit(self._reader.read())

    @pyqtSlot()
    def shutdown(self) -> None:
        self._timer.stop()
        self._reader.close()
        self.finished.emit()


class _TemperatureWorker(QObject):
    temperatures_updated = pyqtSignal(object, object, arguments=["cpu", "gpu"])
    finished = pyqtSignal(arguments=[])

    def __init__(self) -> None:
        super().__init__()
        self._reader = _TemperatureReader()
        self._timer = QTimer(self)
        self._timer.setInterval(int(self._reader._POLL_INTERVAL_SECONDS * 1000))
        self._timer.timeout.connect(self._poll)

    @pyqtSlot(bool)
    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            if not self._timer.isActive():
                self._poll()
                self._timer.start()
        else:
            self._timer.stop()

    @pyqtSlot()
    def _poll(self) -> None:
        self.temperatures_updated.emit(*self._reader.read())

    @pyqtSlot()
    def shutdown(self) -> None:
        self._timer.stop()
        self._reader.close()
        self.finished.emit()


def _read_cpu_name() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _CPU_REGISTRY_PATH) as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        _LOGGER.warning("No se pudo leer el nombre del procesador del registro.")
        return "CPU"


def _read_gpu_names() -> list[str]:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, _DISPLAY_ADAPTERS_REGISTRY_PATH
        ) as key:
            subkey_count = winreg.QueryInfoKey(key)[0]
            names = []
            for index in range(subkey_count):
                try:
                    subkey_name = winreg.EnumKey(key, index)
                    with winreg.OpenKey(key, subkey_name) as adapter_key:
                        name = str(winreg.QueryValueEx(adapter_key, "DriverDesc")[0]).strip()
                except OSError:
                    continue
                if name and name not in names and "microsoft basic" not in name.casefold():
                    names.append(name)
            return names
    except OSError:
        _LOGGER.warning("No se pudieron leer los adaptadores gráficos del registro.")
        return []


def _format_bytes(value: float) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _format_uptime(boot_time: float) -> str:
    total_minutes = max(0, int((time.time() - boot_time) // 60))
    days, remaining_minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(remaining_minutes, 60)
    if days:
        return tr("{days} d {hours} h", days=days, hours=hours)
    if hours:
        return tr("{hours} h {minutes} min", hours=hours, minutes=minutes)
    return tr("{minutes} min", minutes=minutes)


class SystemMonitorPanel(QFrame):
    METRIC_KEYS = ("CPU", "GPU", "MEMORY", "DISK", "NETWORK", "UPTIME")
    _METRIC_COLORS = {
        "normal": QColor("#F0F6FC"),
        "warning": QColor("#FFB547"),
        "critical": QColor("#FF5B5B"),
    }
    _USAGE_AMBER_THRESHOLD = 70.0
    _USAGE_RED_THRESHOLD = 90.0
    _TEMPERATURE_THRESHOLDS = {
        "CPU": (70.0, 80.0),
        "GPU": (75.0, 85.0),
    }
    _COLOR_TRANSITION_MS = 350
    _gpu_monitoring_changed = pyqtSignal(bool, arguments=["enabled"])
    _gpu_shutdown_requested = pyqtSignal(arguments=[])
    _temperature_monitoring_changed = pyqtSignal(bool, arguments=["enabled"])
    _temperature_shutdown_requested = pyqtSignal(arguments=[])

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._system_drive = os.environ.get("SystemDrive", "C:").rstrip("\\/")
        self._metric_keys = self.METRIC_KEYS
        self._selected_metrics = set(self._metric_keys)
        self._compact = False
        metric_titles = {
            "CPU": tr("CPU"),
            "GPU": tr("GPU"),
            "MEMORY": tr("MEMORY"),
            "DISK": tr("DISK {drive}", drive=self._system_drive),
            "NETWORK": tr("NETWORK"),
            "UPTIME": tr("UPTIME"),
        }
        self.setObjectName("systemMonitorPanel")
        self.setFixedHeight(88)
        self.setStyleSheet("""
            QFrame#systemMonitorPanel {
                background: rgba(255, 255, 255, 9);
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: 12px;
            }
        """)

        layout = QGridLayout(self)
        self._metrics_layout = layout
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(4)
        self.values: dict[str, QLabel] = {}
        self._metric_cells: dict[str, QWidget] = {}
        self._compact_summary = QLabel(self)
        self._compact_summary.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
        self._compact_summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._compact_summary.setWordWrap(False)
        self._compact_summary.setMinimumWidth(0)
        self._compact_summary.setStyleSheet(
            "color: rgba(245, 248, 255, 235); background: transparent;"
        )
        self._compact_summary.hide()
        self._metric_color_states: dict[str, Literal["normal", "warning", "critical"]] = {
            "CPU": "normal",
            "GPU": "normal",
        }
        self._metric_color_animations: dict[str, QVariantAnimation] = {}

        for metric_key in self._metric_keys:
            cell = QWidget(self)
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(1)

            title = QLabel(metric_titles[metric_key], cell)
            title.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            title.setStyleSheet("color: rgba(220, 235, 250, 150); background: transparent;")
            value = QLabel("—", cell)
            value.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            value.setStyleSheet("background: transparent;")
            value_palette = value.palette()
            value_palette.setColor(
                QPalette.ColorRole.WindowText,
                self._METRIC_COLORS["normal"],
            )
            value.setPalette(value_palette)
            value.setMaximumWidth(145)
            value.setMinimumWidth(0)
            cell_layout.addWidget(title)
            cell_layout.addWidget(value)
            self.values[metric_key] = value
            self._metric_cells[metric_key] = cell
        self._apply_metric_visibility()

        self._cpu_name = _read_cpu_name()
        self.values["CPU"].setToolTip(self._cpu_name)
        gpu_names = _read_gpu_names()
        self._gpu_names = "\n".join(gpu_names) or tr("No GPU detected.")
        self._set_value("GPU", tr("Measuring…"))
        self.values["GPU"].setToolTip(self._gpu_names)

        self._gpu_thread = QThread(self)
        self._gpu_worker = _GpuUsageWorker()
        self._gpu_worker.moveToThread(self._gpu_thread)
        self._gpu_monitoring_changed.connect(self._gpu_worker.set_enabled)
        self._gpu_shutdown_requested.connect(self._gpu_worker.shutdown)
        self._gpu_worker.usage_updated.connect(self._on_gpu_usage_updated)
        self._gpu_worker.finished.connect(
            self._gpu_thread.quit, Qt.ConnectionType.DirectConnection
        )
        self._gpu_thread.finished.connect(self._gpu_worker.deleteLater)
        self._gpu_thread.start()

        self._temperature_thread = QThread(self)
        self._temperature_worker = _TemperatureWorker()
        self._temperature_worker.moveToThread(self._temperature_thread)
        self._temperature_monitoring_changed.connect(self._temperature_worker.set_enabled)
        self._temperature_shutdown_requested.connect(self._temperature_worker.shutdown)
        self._temperature_worker.temperatures_updated.connect(self._on_temperatures_updated)
        self._temperature_worker.finished.connect(
            self._temperature_thread.quit, Qt.ConnectionType.DirectConnection
        )
        self._temperature_thread.finished.connect(self._temperature_worker.deleteLater)
        self._temperature_thread.start()

        self._last_network = None
        self._last_network_time = time.monotonic()
        self._cpu_usage: float | None = None
        self._gpu_usage: float | None = None
        self._cpu_temperature: float | None = None
        self._gpu_temperature: float | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.refresh)

    def set_visible_metrics(self, metric_keys: set[str]) -> None:
        self._selected_metrics = set(self._metric_keys).intersection(metric_keys)
        self._apply_metric_visibility()

    def set_compact(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        if compact:
            self.setFixedHeight(34)
            self._metrics_layout.setContentsMargins(0, 0, 0, 0)
            self.setStyleSheet("""
                QFrame#systemMonitorPanel {
                    background: transparent;
                    border: none;
                    border-radius: 0;
                }
            """)
        else:
            self.setFixedHeight(88)
            self._metrics_layout.setContentsMargins(10, 7, 10, 7)
            self.setStyleSheet("""
                QFrame#systemMonitorPanel {
                    background: rgba(255, 255, 255, 9);
                    border: 1px solid rgba(255, 255, 255, 22);
                    border-radius: 12px;
                }
            """)
        self._apply_metric_visibility()

    def _apply_metric_visibility(self) -> None:
        while self._metrics_layout.count():
            self._metrics_layout.takeAt(0)

        if self._compact:
            self._compact_summary.show()
            self._metrics_layout.addWidget(self._compact_summary, 0, 0, 1, 3)
            for cell in self._metric_cells.values():
                cell.hide()
            self._update_compact_summary()
            return

        self._compact_summary.hide()
        visible_metrics = tuple(
            key for key in self._metric_keys if key in self._selected_metrics
        )
        for index, metric_key in enumerate(visible_metrics):
            cell = self._metric_cells[metric_key]
            cell.show()
            self._metrics_layout.addWidget(
                cell,
                index // 3,
                index % 3,
            )
        for metric_key, cell in self._metric_cells.items():
            if metric_key not in visible_metrics:
                cell.hide()

    def _update_compact_summary(self) -> None:
        cpu_usage = (
            f"{self._cpu_usage:.0f}%"
            if self._cpu_usage is not None
            else tr("N/A")
        )
        gpu_usage = (
            f"{self._gpu_usage:.0f}%"
            if self._gpu_usage is not None
            else tr("N/A")
        )
        cpu_temperature = (
            f"{self._cpu_temperature:.0f}°C"
            if self._cpu_temperature is not None
            else tr("N/A")
        )
        self._compact_summary.setText(
            f"{tr('CPU')} {cpu_usage} · {tr('GPU')} {gpu_usage} · "
            f"{tr('TEMP')} {cpu_temperature}"
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._timer.start()
        self._gpu_monitoring_changed.emit(True)
        self._temperature_monitoring_changed.emit(True)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        self._gpu_monitoring_changed.emit(False)
        self._temperature_monitoring_changed.emit(False)
        super().hideEvent(event)

    @pyqtSlot(object)
    def _on_gpu_usage_updated(self, usage: float | None) -> None:
        self._gpu_usage = usage
        self._update_usage_display("GPU", usage, self._gpu_temperature)
        self._update_metric_tooltips()

    @pyqtSlot(object, object)
    def _on_temperatures_updated(
        self, cpu_temperature: float | None, gpu_temperature: float | None
    ) -> None:
        self._cpu_temperature = cpu_temperature
        self._gpu_temperature = gpu_temperature
        self._update_usage_display("CPU", self._cpu_usage, cpu_temperature)
        self._update_usage_display("GPU", self._gpu_usage, gpu_temperature)
        self._update_metric_tooltips()

    def _update_metric_tooltips(self) -> None:
        cpu_details = [self._cpu_name]
        if self._cpu_usage is not None:
            cpu_details.append(f"{self._cpu_usage:.0f}%")
        cpu_details.append(self._temperature_tooltip(self._cpu_temperature, "CPU"))
        self.values["CPU"].setToolTip("\n".join(cpu_details))

        gpu_details = [self._gpu_names]
        if self._gpu_usage is None:
            gpu_details.append(tr("GPU usage is unavailable."))
        else:
            gpu_details.append(tr("Usage of the busiest graphics engine."))
        gpu_details.append(self._temperature_tooltip(self._gpu_temperature, "GPU"))
        self.values["GPU"].setToolTip("\n".join(gpu_details))

    @staticmethod
    def _temperature_tooltip(temperature: float | None, metric: str) -> str:
        if temperature is None:
            if metric == "CPU":
                return tr(
                    "CPU temperature sensor unavailable; a compatible sensor may be absent, require administrator privileges, or HWiNFO Shared Memory Support may be disabled."
                )
            return tr("Temperature sensor unavailable")
        return tr("Temperature: {temperature:.0f}°C", temperature=temperature)

    def _update_usage_display(
        self,
        metric: Literal["CPU", "GPU"],
        usage: float | None,
        temperature: float | None,
    ) -> None:
        if usage is None and temperature is None:
            self._set_value(metric, tr("N/A"))
        else:
            parts = []
            if usage is not None:
                parts.append(f"{usage:.0f}%")
            else:
                parts.append(tr("N/A"))
            if temperature is not None:
                parts.append(f"{temperature:.0f}°C")
            else:
                parts.append(f"{tr('N/A')}°C")
            self._set_value(metric, " · ".join(parts))
        self._set_metric_color(
            metric, self._metric_severity(metric, usage, temperature)
        )
        self._update_compact_summary()

    @classmethod
    def _metric_severity(
        cls,
        metric: Literal["CPU", "GPU"],
        usage: float | None,
        temperature: float | None,
    ) -> Literal["normal", "warning", "critical"]:
        amber_temperature, red_temperature = cls._TEMPERATURE_THRESHOLDS[metric]
        if (
            usage is not None and usage >= cls._USAGE_RED_THRESHOLD
        ) or (
            temperature is not None and temperature >= red_temperature
        ):
            return "critical"
        if (
            usage is not None and usage >= cls._USAGE_AMBER_THRESHOLD
        ) or (
            temperature is not None and temperature >= amber_temperature
        ):
            return "warning"
        return "normal"

    def _set_metric_color(
        self,
        metric: Literal["CPU", "GPU"],
        severity: Literal["normal", "warning", "critical"],
    ) -> None:
        if self._metric_color_states[metric] == severity:
            return

        label = self.values[metric]
        animation = self._metric_color_animations.get(metric)
        if animation is None:
            animation = QVariantAnimation(self)
            animation.setDuration(self._COLOR_TRANSITION_MS)

            def apply_color(value: object, metric_key: str = metric) -> None:
                if not isinstance(value, QColor):
                    raise TypeError("La animación de color debe producir un QColor.")
                self._apply_metric_color(metric_key, value)

            animation.valueChanged.connect(apply_color)
            self._metric_color_animations[metric] = animation
        else:
            animation.stop()

        animation.setStartValue(
            label.palette().color(QPalette.ColorRole.WindowText)
        )
        animation.setEndValue(self._METRIC_COLORS[severity])
        self._metric_color_states[metric] = severity
        animation.start()

    def _apply_metric_color(self, metric: str, color: QColor) -> None:
        palette = self.values[metric].palette()
        palette.setColor(QPalette.ColorRole.WindowText, color)
        self.values[metric].setPalette(palette)

    def _set_value(self, metric: str, text: str) -> None:
        label = self.values[metric]
        label.setText(
            QFontMetrics(label.font()).elidedText(text, Qt.TextElideMode.ElideRight, 145)
        )
        label.setToolTip(text)

    def refresh(self) -> None:
        try:
            cpu_usage = psutil.cpu_percent(interval=None)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage(f"{self._system_drive}\\")
            network = psutil.net_io_counters()
            boot_time = psutil.boot_time()
        except (OSError, psutil.Error) as error:
            _LOGGER.warning("No se pudieron actualizar las métricas del sistema: %s", error)
            return

        self._cpu_usage = cpu_usage
        self._update_usage_display("CPU", cpu_usage, self._cpu_temperature)
        self._update_metric_tooltips()
        self._set_value(
            "MEMORY",
            f"{_format_bytes(memory.used)} / {_format_bytes(memory.total)} ({memory.percent:.0f}%)",
        )
        self._set_value(
            "DISK",
            tr(
                "{free} free ({percent:.0f}% used)",
                free=_format_bytes(disk.free),
                percent=disk.percent,
            ),
        )
        self.values["DISK"].setToolTip(
            tr(
                "Used: {used} of {total}",
                used=_format_bytes(disk.used),
                total=_format_bytes(disk.total),
            )
        )
        self._set_value("UPTIME", _format_uptime(boot_time))

        now = time.monotonic()
        elapsed = now - self._last_network_time
        if network is not None and self._last_network is not None and elapsed > 0:
            download_rate = max(0, network.bytes_recv - self._last_network.bytes_recv) / elapsed
            upload_rate = max(0, network.bytes_sent - self._last_network.bytes_sent) / elapsed
            self._set_value(
                "NETWORK",
                f"↓ {_format_bytes(download_rate)}/s  ↑ {_format_bytes(upload_rate)}/s",
            )
        else:
            self._set_value("NETWORK", tr("Measuring…"))
        self._last_network = network
        self._last_network_time = now

    def cleanup(self) -> None:
        self._timer.stop()
        for animation in self._metric_color_animations.values():
            animation.stop()
        if self._gpu_thread.isRunning():
            self._gpu_shutdown_requested.emit()
            self._gpu_thread.wait()
        if self._temperature_thread.isRunning():
            self._temperature_shutdown_requested.emit()
            self._temperature_thread.wait()
