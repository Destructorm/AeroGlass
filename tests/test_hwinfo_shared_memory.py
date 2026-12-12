import struct
import unittest

from hwinfo_shared_memory import _parse_cpu_temperature


def _encoded(value: str, size: int, encoding: str) -> bytes:
    return value.encode(encoding)[: size - 1].ljust(size - 1, b"\0") + b"\0"


def _snapshot(
    version: int, sensors: list[str], readings: list[tuple[int, str, float]]
) -> bytes:
    sensor_size = 392 if version >= 2 else 264
    reading_size = 460 if version >= 2 else 316
    sensor_offset = 48
    reading_offset = sensor_offset + sensor_size * len(sensors)

    sensor_records = []
    for name in sensors:
        record = struct.pack("<II", 0, 0)
        record += _encoded(name, 128, "mbcs") * 2
        if version >= 2:
            record += _encoded(name, 128, "utf-8")
        sensor_records.append(record)

    reading_records = []
    for sensor_index, label, value in readings:
        record = struct.pack("<III", 1, sensor_index, 0)
        record += _encoded(label, 128, "mbcs") * 2
        record += _encoded("C", 16, "mbcs")
        record += struct.pack("<dddd", value, value, value, value)
        if version >= 2:
            record += _encoded(label, 128, "utf-8")
            record += _encoded("C", 16, "utf-8")
        reading_records.append(record)

    header = struct.pack(
        "<IIIqIIIIIII",
        int.from_bytes(b"HWiS", "little"),
        version,
        1,
        0,
        sensor_offset,
        sensor_size,
        len(sensors),
        reading_offset,
        reading_size,
        len(readings),
        1000,
    )
    return header + b"".join(sensor_records) + b"".join(reading_records)


class HWiNFOSharedMemoryTests(unittest.TestCase):
    def test_selects_cpu_temperature_and_ignores_gpu_temperature(self) -> None:
        snapshot = _snapshot(
            2,
            ["CPU [#0]: AMD Ryzen 5 5600G", "GPU [#0]: AMD Radeon"],
            [
                (0, "CPU Core", 91.0),
                (0, "CPU (Tctl/Tdie)", 53.0),
                (1, "GPU Temperature", 82.0),
            ],
        )

        self.assertEqual(_parse_cpu_temperature(snapshot), 53.0)

    def test_reads_version_one_layout(self) -> None:
        snapshot = _snapshot(1, ["AMD Ryzen CPU"], [(0, "CPU Package", 48.5)])

        self.assertEqual(_parse_cpu_temperature(snapshot), 48.5)

    def test_rejects_malformed_or_gpu_only_snapshots(self) -> None:
        gpu_snapshot = _snapshot(
            2, ["GPU [#0]: AMD Radeon"], [(0, "GPU Temperature", 70.0)]
        )
        invalid_offsets = bytearray(gpu_snapshot)
        struct.pack_into("<I", invalid_offsets, 20, len(gpu_snapshot) + 1)

        self.assertIsNone(_parse_cpu_temperature(b"invalid"))
        self.assertIsNone(_parse_cpu_temperature(gpu_snapshot))
        self.assertIsNone(_parse_cpu_temperature(bytes(invalid_offsets)))


if __name__ == "__main__":
    unittest.main()
