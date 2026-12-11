import ctypes
import logging
import math
import re
import struct
from ctypes import wintypes


_LOGGER = logging.getLogger(__name__)
_MAP_NAME = r"Global\HWiNFO_SENS_SM2"
_MUTEX_NAME = r"Global\HWiNFO_SM2_MUTEX"
_FILE_MAP_READ = 0x0004
_MUTEX_MODIFY_STATE = 0x0001
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x00000080
_WAIT_TIMEOUT_MS = 100
_MAX_MAPPING_SIZE = 64 * 1024 * 1024
_HEADER_SIZE = 44
_SENSOR_V1_SIZE = 264
_READING_V1_SIZE = 316
_READING_VALUE_OFFSET = 284
_TEMP_READING_TYPE = 1
_CPU_MARKER = re.compile(r"\b(cpu|processor|ryzen|tctl|tdie)\b", re.IGNORECASE)
_GPU_MARKER = re.compile(r"\bgpu\b", re.IGNORECASE)
_PREFERRED_MARKER = re.compile(r"\b(package|die|tctl|tdie)\b", re.IGNORECASE)


class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


def _decode_string(value: bytes, encoding: str) -> str:
    return value.split(b"\0", 1)[0].decode(encoding, errors="replace")


def _section_is_valid(
    offset: int, element_size: int, count: int, minimum_size: int, total_size: int
) -> bool:
    if count == 0:
        return True
    return (
        offset >= _HEADER_SIZE
        and element_size >= minimum_size
        and offset <= total_size
        and count <= (total_size - offset) // element_size
    )


def _parse_cpu_temperature(snapshot: bytes) -> float | None:
    if len(snapshot) < _HEADER_SIZE or snapshot[:4] != b"HWiS":
        return None

    try:
        (
            version,
            _revision,
            _poll_time,
            sensor_offset,
            sensor_size,
            sensor_count,
            reading_offset,
            reading_size,
            reading_count,
        ) = struct.unpack_from("<IIqIIIIII", snapshot, 4)
    except struct.error:
        return None

    sensor_minimum_size = 392 if version >= 2 else _SENSOR_V1_SIZE
    reading_minimum_size = 460 if version >= 2 else _READING_V1_SIZE
    if version < 1 or not _section_is_valid(
        sensor_offset, sensor_size, sensor_count, sensor_minimum_size, len(snapshot)
    ):
        return None
    if not _section_is_valid(
        reading_offset, reading_size, reading_count, reading_minimum_size, len(snapshot)
    ):
        return None

    sensor_names: list[str] = []
    for index in range(sensor_count):
        start = sensor_offset + index * sensor_size
        sensor = snapshot[start : start + sensor_size]
        original_name = _decode_string(sensor[8:136], "mbcs")
        user_name = (
            _decode_string(sensor[264:392], "utf-8")
            if version >= 2
            else _decode_string(sensor[136:264], "mbcs")
        )
        sensor_names.append(f"{original_name} {user_name}".strip())

    cpu_values: list[tuple[float, bool]] = []
    for index in range(reading_count):
        start = reading_offset + index * reading_size
        reading = snapshot[start : start + reading_size]
        try:
            reading_type, sensor_index = struct.unpack_from("<II", reading)
            value = struct.unpack_from("<d", reading, _READING_VALUE_OFFSET)[0]
        except struct.error:
            continue
        if (
            reading_type != _TEMP_READING_TYPE
            or sensor_index >= len(sensor_names)
            or not math.isfinite(value)
            or not 5 <= value <= 125
        ):
            continue

        original_label = _decode_string(reading[12:140], "mbcs")
        user_label = (
            _decode_string(reading[316:444], "utf-8")
            if version >= 2
            else _decode_string(reading[140:268], "mbcs")
        )
        identity = f"{sensor_names[sensor_index]} {original_label} {user_label}"
        if _GPU_MARKER.search(identity) or not _CPU_MARKER.search(identity):
            continue
        cpu_values.append((value, bool(_PREFERRED_MARKER.search(identity))))

    preferred_values = [value for value, preferred in cpu_values if preferred]
    candidates = preferred_values or [value for value, _ in cpu_values]
    return max(candidates) if candidates else None


def read_cpu_temperature() -> float | None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenFileMappingW.restype = wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.MapViewOfFile.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.VirtualQuery.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_MemoryBasicInformation),
        ctypes.c_size_t,
    ]
    kernel32.VirtualQuery.restype = ctypes.c_size_t
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel32.UnmapViewOfFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    mapping = kernel32.OpenFileMappingW(_FILE_MAP_READ, False, _MAP_NAME)
    if not mapping:
        return None

    mutex = None
    view = None
    acquired = False
    try:
        mutex = kernel32.OpenMutexW(
            _MUTEX_MODIFY_STATE | _SYNCHRONIZE, False, _MUTEX_NAME
        )
        if not mutex:
            return None
        wait_result = kernel32.WaitForSingleObject(mutex, _WAIT_TIMEOUT_MS)
        if wait_result not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            return None
        acquired = True

        view = kernel32.MapViewOfFile(mapping, _FILE_MAP_READ, 0, 0, 0)
        if not view:
            return None
        memory_info = _MemoryBasicInformation()
        if not kernel32.VirtualQuery(
            view, ctypes.byref(memory_info), ctypes.sizeof(memory_info)
        ):
            return None
        mapping_size = int(memory_info.RegionSize)
        if not _HEADER_SIZE <= mapping_size <= _MAX_MAPPING_SIZE:
            _LOGGER.warning("El tamaño del bloque compartido de HWiNFO no es válido.")
            return None
        snapshot = ctypes.string_at(view, mapping_size)
    finally:
        if acquired and mutex:
            kernel32.ReleaseMutex(mutex)
        if view:
            kernel32.UnmapViewOfFile(view)
        if mutex:
            kernel32.CloseHandle(mutex)
        kernel32.CloseHandle(mapping)

    return _parse_cpu_temperature(snapshot)
