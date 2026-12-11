using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading;
using LibreHardwareMonitor.Hardware;

namespace AeroGlass.TemperatureReader
{
    internal static class Program
    {
        private sealed class Temperature
        {
            public string Name { get; set; }
            public float Value { get; set; }
        }

        private sealed class TemperatureSnapshot
        {
            public float? Cpu { get; set; }
            public float? Gpu { get; set; }
        }

        private static int Main(string[] args)
        {
            if (args.Length == 4 && args[0] == "--monitor")
            {
                int parentProcessId;
                if (!int.TryParse(args[3], out parentProcessId))
                {
                    return 2;
                }
                if (!IsSafeMonitorPath(args[1], args[2]))
                {
                    return 2;
                }
                return RunMonitor(args[1], args[2], parentProcessId);
            }

            var computer = CreateComputer();

            try
            {
                computer.Open();
                WriteSnapshot(Console.Out, ReadTemperatures(computer), null);
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                return 1;
            }
            finally
            {
                computer.Close();
            }
        }

        private static int RunMonitor(
            string outputPath,
            string stopPath,
            int parentProcessId)
        {
            Process parent = null;
            Computer computer = null;
            var acknowledgmentPath = stopPath + ".ack";

            try
            {
                parent = Process.GetProcessById(parentProcessId);
                computer = CreateComputer();
                computer.Open();

                while (!parent.HasExited && !File.Exists(stopPath))
                {
                    try
                    {
                        WriteSnapshot(outputPath, ReadTemperatures(computer), null);
                    }
                    catch (Exception error)
                    {
                        WriteSnapshot(outputPath, new TemperatureSnapshot(), error.ToString());
                    }

                    for (var index = 0; index < 20; index++)
                    {
                        if (parent.HasExited || File.Exists(stopPath))
                        {
                            break;
                        }
                        Thread.Sleep(500);
                    }
                }
                return 0;
            }
            catch (Exception error)
            {
                try
                {
                    WriteSnapshot(outputPath, new TemperatureSnapshot(), error.ToString());
                }
                catch (Exception writeError)
                {
                    Console.Error.WriteLine(writeError);
                }
                Console.Error.WriteLine(error);
                return 1;
            }
            finally
            {
                if (computer != null)
                {
                    try
                    {
                        computer.Close();
                    }
                    catch (Exception error)
                    {
                        Console.Error.WriteLine(error);
                    }
                }
                if (parent != null)
                {
                    parent.Dispose();
                }
                try
                {
                    File.WriteAllText(acknowledgmentPath, string.Empty);
                }
                catch (IOException error)
                {
                    Console.Error.WriteLine(error);
                }
                catch (UnauthorizedAccessException error)
                {
                    Console.Error.WriteLine(error);
                }
            }
        }

        private static bool IsSafeMonitorPath(string outputPath, string stopPath)
        {
            try
            {
                var fullOutputPath = Path.GetFullPath(outputPath);
                var fullStopPath = Path.GetFullPath(stopPath);
                var directory = Path.GetDirectoryName(fullOutputPath);
                var stopDirectory = Path.GetDirectoryName(fullStopPath);
                var temporaryRoot = Path.GetFullPath(Path.GetTempPath())
                    .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                var parentDirectory = Path.GetDirectoryName(directory)
                    .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);

                if (!string.Equals(directory, stopDirectory, StringComparison.OrdinalIgnoreCase) ||
                    !string.Equals(Path.GetFileName(fullOutputPath), "readings.json", StringComparison.OrdinalIgnoreCase) ||
                    !string.Equals(Path.GetFileName(fullStopPath), "stop", StringComparison.OrdinalIgnoreCase) ||
                    !string.Equals(parentDirectory, temporaryRoot, StringComparison.OrdinalIgnoreCase) ||
                    !Path.GetFileName(directory).StartsWith("AeroGlass_sensors_", StringComparison.Ordinal))
                {
                    return false;
                }

                var directoryInfo = new DirectoryInfo(directory);
                if (!directoryInfo.Exists ||
                    (directoryInfo.Attributes & FileAttributes.ReparsePoint) != 0)
                {
                    return false;
                }
                return !IsReparsePoint(fullOutputPath) && !IsReparsePoint(fullStopPath);
            }
            catch (Exception error) when (
                error is ArgumentException ||
                error is IOException ||
                error is UnauthorizedAccessException ||
                error is NotSupportedException)
            {
                return false;
            }
        }

        private static bool IsReparsePoint(string path)
        {
            if (!File.Exists(path))
            {
                return false;
            }
            return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
        }

        private static Computer CreateComputer()
        {
            return new Computer
            {
                IsCpuEnabled = true,
                IsGpuEnabled = true,
                IsMotherboardEnabled = true
            };
        }

        private static TemperatureSnapshot ReadTemperatures(Computer computer)
        {
            var cpuTemperatures = new List<Temperature>();
            var gpuTemperatures = new List<Temperature>();

            foreach (var hardware in computer.Hardware)
            {
                ReadHardware(hardware, cpuTemperatures, gpuTemperatures);
            }

            return new TemperatureSnapshot
            {
                Cpu = SelectTemperature(cpuTemperatures, false),
                Gpu = SelectTemperature(gpuTemperatures, true)
            };
        }

        private static void WriteSnapshot(
            string outputPath,
            TemperatureSnapshot snapshot,
            string error)
        {
            var json = "{\"cpu\":" + FormatTemperature(snapshot.Cpu) +
                ",\"gpu\":" + FormatTemperature(snapshot.Gpu) +
                ",\"timestamp\":" + DateTimeOffset.UtcNow.ToUnixTimeSeconds() +
                ",\"error\":" + FormatJsonString(error) + "}";
            var temporaryPath = outputPath + ".tmp";
            File.WriteAllText(temporaryPath, json);
            if (File.Exists(outputPath))
            {
                File.Replace(temporaryPath, outputPath, null);
            }
            else
            {
                File.Move(temporaryPath, outputPath);
            }
        }

        private static void WriteSnapshot(
            TextWriter writer,
            TemperatureSnapshot snapshot,
            string error)
        {
            writer.Write(
                "{\"cpu\":" + FormatTemperature(snapshot.Cpu) +
                ",\"gpu\":" + FormatTemperature(snapshot.Gpu) +
                ",\"timestamp\":" + DateTimeOffset.UtcNow.ToUnixTimeSeconds() +
                ",\"error\":" + FormatJsonString(error) + "}"
            );
        }

        private static string FormatJsonString(string value)
        {
            if (value == null)
            {
                return "null";
            }

            return "\"" + value
                .Replace("\\", "\\\\")
                .Replace("\"", "\\\"")
                .Replace("\r", "\\r")
                .Replace("\n", "\\n")
                .Replace("\t", "\\t")
                .Replace("\b", "\\b")
                .Replace("\f", "\\f") + "\"";
        }

        private static void ReadHardware(
            IHardware hardware,
            List<Temperature> cpuTemperatures,
            List<Temperature> gpuTemperatures)
        {
            hardware.Update();
            var hardwareType = hardware.HardwareType.ToString();
            var debugSensors = Environment.GetEnvironmentVariable("AEROGLASS_TEMPERATURE_READER_DEBUG") == "1";
            if (debugSensors)
            {
                Console.Error.WriteLine("Hardware: {0} ({1})", hardwareType, hardware.Name);
            }

            foreach (var sensor in hardware.Sensors)
            {
                if (debugSensors)
                {
                    Console.Error.WriteLine(
                        "Sensor: {0} / {1} = {2}",
                        sensor.SensorType,
                        sensor.Name,
                        sensor.Value.HasValue
                            ? sensor.Value.Value.ToString(CultureInfo.InvariantCulture)
                            : "<null>"
                    );
                }
                if (sensor.SensorType != SensorType.Temperature ||
                    !sensor.Value.HasValue ||
                    !IsValidTemperature(sensor.Value.Value))
                {
                    continue;
                }

                var temperature = new Temperature
                {
                    Name = sensor.Name ?? string.Empty,
                    Value = sensor.Value.Value
                };
                var sensorName = temperature.Name.ToLowerInvariant();

                if (hardwareType == "Cpu" ||
                    (hardwareType == "Motherboard" && sensorName.Contains("cpu")))
                {
                    cpuTemperatures.Add(temperature);
                }
                else if (hardwareType.StartsWith("Gpu", StringComparison.OrdinalIgnoreCase))
                {
                    gpuTemperatures.Add(temperature);
                }
            }

            foreach (var subHardware in hardware.SubHardware)
            {
                ReadHardware(subHardware, cpuTemperatures, gpuTemperatures);
            }
        }

        private static float? SelectTemperature(
            List<Temperature> temperatures,
            bool isGpu)
        {
            if (temperatures.Count == 0)
            {
                return null;
            }

            var preferred = isGpu
                ? temperatures.Where(item => item.Name.IndexOf("core", StringComparison.OrdinalIgnoreCase) >= 0)
                : temperatures.Where(item =>
                    item.Name.IndexOf("package", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    item.Name.IndexOf("tdie", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    item.Name.IndexOf("tctl", StringComparison.OrdinalIgnoreCase) >= 0);
            var candidates = preferred.Any() ? preferred : temperatures;
            return candidates.Max(item => item.Value);
        }

        private static bool IsValidTemperature(float value)
        {
            return !float.IsNaN(value) && !float.IsInfinity(value) && value >= 5 && value <= 125;
        }

        private static string FormatTemperature(float? value)
        {
            return value.HasValue
                ? value.Value.ToString("0.0", CultureInfo.InvariantCulture)
                : "null";
        }
    }
}
