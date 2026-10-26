"""Host health sampler (app/sysstats.py): fixture /proc + /sys trees.

Everything runs on fixture files in temp dirs — no host sensors
are touched. The pins: CPU percent is a delta between two reads
(None on the first), CPU temperature prefers CPU-labelled sensors
and ignores implausible readings, memory/load/GPU parse their
kernel files, and every reading degrades to None — never an
exception, never an invented number — when its source is absent.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from sysstats import SysStats  # noqa: E402


class SysStatsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.proc = os.path.join(self._tmp.name, "proc")
        self.sys_root = os.path.join(self._tmp.name, "sys")
        os.makedirs(self.proc)
        os.makedirs(self.sys_root)
        self.stats = SysStats(proc_root=self.proc, sys_root=self.sys_root)

    def write(self, root, rel, content):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path


class TestCpuPercent(SysStatsCase):
    def test_first_sample_none_then_delta(self):
        self.write(self.proc, "stat",
                   "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
        self.assertIsNone(self.stats.cpu_percent())
        self.write(self.proc, "stat",
                   "cpu  150 0 150 900 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
        # total 1000 -> 1200 (delta 200), idle 800 -> 900 (delta
        # 100): busy = 50%.
        self.assertEqual(self.stats.cpu_percent(), 50.0)

    def test_missing_stat_is_none(self):
        self.assertIsNone(self.stats.cpu_percent())
        self.assertIsNone(self.stats.cpu_percent())


class TestCpuTemp(SysStatsCase):
    def zone(self, idx, ztype, millideg):
        self.write(self.sys_root, f"class/thermal/thermal_zone{idx}/type",
                   ztype + "\n")
        self.write(self.sys_root, f"class/thermal/thermal_zone{idx}/temp",
                   f"{millideg}\n")

    def test_thermal_zone_millidegree(self):
        self.zone(0, "x86_pkg_temp", 45000)
        self.assertEqual(self.stats.cpu_temp_c(), 45.0)

    def test_cpu_labelled_sensor_wins_over_hotter_ambient(self):
        self.zone(0, "acpitz", 99000)       # board sensor, very hot
        self.zone(1, "x86_pkg_temp", 45000)  # the CPU package sensor
        self.assertEqual(self.stats.cpu_temp_c(), 45.0)

    def test_hwmon_coretemp_and_package_label(self):
        self.write(self.sys_root, "class/hwmon/hwmon0/name", "coretemp\n")
        self.write(self.sys_root, "class/hwmon/hwmon0/temp1_label",
                   "Package id 0\n")
        self.write(self.sys_root, "class/hwmon/hwmon0/temp1_input", "61000\n")
        self.write(self.sys_root, "class/hwmon/hwmon0/temp2_label", "Core 0\n")
        self.write(self.sys_root, "class/hwmon/hwmon0/temp2_input", "55000\n")
        # One hwmon device: its highest CPU-labelled reading wins.
        self.assertEqual(self.stats.cpu_temp_c(), 61.0)

    def test_implausible_readings_ignored(self):
        self.zone(0, "x86_pkg_temp", 5000)    # 5 C: below sanity range
        self.zone(1, "x86_pkg_temp", 200000)  # 200 C: above it
        self.assertIsNone(self.stats.cpu_temp_c())

    def test_no_sensors_is_none(self):
        self.assertIsNone(self.stats.cpu_temp_c())


class TestMemoryLoadGpu(SysStatsCase):
    def test_mem_percent_from_meminfo(self):
        self.write(self.proc, "meminfo",
                   "MemTotal:        1000000 kB\n"
                   "MemFree:          100000 kB\n"
                   "MemAvailable:     250000 kB\n")
        self.assertEqual(self.stats.mem_percent(), 75.0)

    def test_mem_missing_is_none(self):
        self.assertIsNone(self.stats.mem_percent())

    def test_load1_from_loadavg(self):
        self.write(self.proc, "loadavg", "0.42 0.30 0.20 1/100 1234\n")
        self.assertEqual(self.stats.load1(), 0.42)

    def test_gpu_busy_percent(self):
        self.write(self.sys_root,
                   "class/drm/card0/device/gpu_busy_percent", "37\n")
        self.assertEqual(self.stats.gpu_percent(), 37.0)

    def test_gpu_absent_is_none(self):
        self.assertIsNone(self.stats.gpu_percent())


class TestCollect(SysStatsCase):
    def test_collect_shape_and_values(self):
        self.write(self.proc, "stat", "cpu  100 0 100 800 0 0 0 0 0 0\n")
        self.write(self.proc, "meminfo",
                   "MemTotal: 1000000 kB\nMemAvailable: 500000 kB\n")
        self.write(self.proc, "loadavg", "1.50 0.00 0.00 1/1 1\n")
        self.write(self.sys_root, "class/thermal/thermal_zone0/type",
                   "x86_pkg_temp\n")
        self.write(self.sys_root, "class/thermal/thermal_zone0/temp",
                   "50000\n")
        out = self.stats.collect()
        self.assertEqual(
            set(out), {"cpu_percent", "cpu_temp_c", "mem_percent",
                       "load1", "gpu_percent"})
        self.assertIsNone(out["cpu_percent"])  # first sample
        self.assertEqual(out["cpu_temp_c"], 50.0)
        self.assertEqual(out["mem_percent"], 50.0)
        self.assertEqual(out["load1"], 1.5)
        self.assertIsNone(out["gpu_percent"])

    def test_missing_roots_never_raise(self):
        stats = SysStats(proc_root="/nonexistent-proc",
                         sys_root="/nonexistent-sys")
        self.assertIsNone(stats.cpu_percent())
        self.assertIsNone(stats.cpu_temp_c())
        self.assertIsNone(stats.mem_percent())
        self.assertIsNone(stats.gpu_percent())
        out = stats.collect()
        self.assertEqual(
            set(out), {"cpu_percent", "cpu_temp_c", "mem_percent",
                       "load1", "gpu_percent"})
        self.assertIsNone(out["cpu_percent"])
        self.assertIsNone(out["cpu_temp_c"])
        self.assertIsNone(out["mem_percent"])
        self.assertIsNone(out["gpu_percent"])
        # load1 may still come from os.getloadavg(); it must be a
        # number or None, never an exception.


if __name__ == "__main__":
    unittest.main()
