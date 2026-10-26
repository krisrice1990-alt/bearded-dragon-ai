"""Add-on process CPU logger (app/cpu_logger.py).

Runs on fixture /proc stat files and fake clocks — never on
the live process. The pins: /proc/self/stat parsing skips a
comm field containing spaces/parens, the first sample is
None (a percent is a delta), the percent is normalised to
host capacity (cores in the denominator, so one busy core on
a 2-core box logs ~50%, like HA's Info page), logging is
throttled to at most one line per 60 s plus one line at
startup plus one line per spike crossing, and nothing ever
raises or invents a number when /proc is unreadable.
"""
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from cpu_logger import CpuLogger, ProcessCpuSampler  # noqa: E402


def stat_text(utime, stime, comm="python3"):
    # Fields after comm: state, ppid, pgrp, session, tty_nr,
    # tpgid, flags, minflt, cminflt, majflt, cmajflt, utime,
    # stime. So utime/stime sit at tokens 11/12 after ')'.
    after = ["R", "1", "1", "1", "0", "-1", "0", "0", "0", "0", "0",
             str(utime), str(stime), "0"]
    return "12345 (%s) %s\n" % (comm, " ".join(after))


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = float(start)

    def __call__(self):
        return self.now


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def make_logger(sampler, clock, interval=60.0, spike=80.0):
    handler = ListHandler()
    logger = logging.getLogger("test-cpu-logger-%d" % id(handler))
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return CpuLogger(sampler=sampler, interval_s=interval,
                     spike_pct=spike, clock=clock, logger=logger), handler


class SamplerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.stat = os.path.join(self._tmp.name, "stat")

    def write(self, utime, stime, comm="python3"):
        with open(self.stat, "w", encoding="utf-8") as fh:
            fh.write(stat_text(utime, stime, comm))

    def test_first_sample_none_then_delta_host_normalised(self):
        clock = FakeClock()
        sampler = ProcessCpuSampler(stat_path=self.stat, cpu_count=2,
                                    clock=clock)
        self.write(100, 100)
        self.assertIsNone(sampler.sample())
        clock.now += 10.0
        # +100 ticks = 1.0 CPU-second (100 ticks/s) over 10 s
        # wall on 2 cores: 1.0 / (10 * 2) = 5%.
        self.write(200, 100)
        self.assertEqual(sampler.sample(), 5.0)

    def test_comm_with_spaces_and_parens(self):
        clock = FakeClock()
        sampler = ProcessCpuSampler(stat_path=self.stat, cpu_count=1,
                                    clock=clock)
        self.write(0, 0, comm="my app (test)")
        self.assertIsNone(sampler.sample())
        clock.now += 10.0
        self.write(500, 0, comm="my app (test)")
        self.assertEqual(sampler.sample(), 50.0)

    def test_missing_stat_is_none_not_raise(self):
        sampler = ProcessCpuSampler(
            stat_path=os.path.join(self._tmp.name, "nope"),
            cpu_count=2, clock=FakeClock())
        self.assertIsNone(sampler.sample())
        self.assertIsNone(sampler.sample())

    def test_short_wall_interval_is_none(self):
        clock = FakeClock()
        sampler = ProcessCpuSampler(stat_path=self.stat, cpu_count=1,
                                    clock=clock)
        self.write(0, 0)
        self.assertIsNone(sampler.sample())
        clock.now += 0.5
        self.write(100, 0)
        self.assertIsNone(sampler.sample())


class LoggerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.stat = os.path.join(self._tmp.name, "stat")

    def write(self, utime, stime=0):
        with open(self.stat, "w", encoding="utf-8") as fh:
            fh.write(stat_text(utime, stime))

    def test_startup_periodic_and_spike_cadence(self):
        clock = FakeClock()
        sampler = ProcessCpuSampler(stat_path=self.stat, cpu_count=1,
                                    clock=clock)
        logger, handler = make_logger(sampler, clock)
        logger.startup()
        logger.startup()  # second startup call logs nothing
        self.assertEqual(len(handler.lines), 1)
        self.assertIn("CPU logger started", handler.lines[0])
        self.write(0)
        self.assertIsNone(logger.tick())
        clock.now += 10.0
        self.write(100)  # 1 CPU-s / 10 s = 10%: first value logs
        self.assertEqual(logger.tick(), 10.0)
        self.assertEqual(len(handler.lines), 2)
        self.assertEqual(handler.lines[1], "CPU: 10.0% (add-on process, 1 cores)")
        clock.now += 10.0
        self.write(200)  # still 10%, only 10 s since last log: silent
        self.assertEqual(logger.tick(), 10.0)
        self.assertEqual(len(handler.lines), 2)
        clock.now += 10.0
        self.write(200 + 900)  # 9 CPU-s / 10 s = 90%: spike crossing logs
        self.assertEqual(logger.tick(), 90.0)
        self.assertEqual(len(handler.lines), 3)
        self.assertTrue(handler.lines[2].startswith("CPU spike: 90.0%"))
        clock.now += 10.0
        self.write(200 + 900 + 900)  # still 90%, no new crossing: silent
        self.assertEqual(logger.tick(), 90.0)
        self.assertEqual(len(handler.lines), 3)
        clock.now += 60.0
        self.write(200 + 900 + 900 + 600)  # 6 CPU-s / 60 s = 10%: periodic
        self.assertEqual(logger.tick(), 10.0)
        self.assertEqual(len(handler.lines), 4)
        self.assertEqual(handler.lines[3], "CPU: 10.0% (add-on process, 1 cores)")

    def test_last_pct_updates_even_when_silent(self):
        clock = FakeClock()
        sampler = ProcessCpuSampler(stat_path=self.stat, cpu_count=1,
                                    clock=clock)
        logger, handler = make_logger(sampler, clock)
        self.write(0)
        logger.tick()
        clock.now += 10.0
        self.write(100)
        logger.tick()
        clock.now += 10.0
        self.write(200)
        logger.tick()
        self.assertEqual(logger.last_pct, 10.0)
        self.assertEqual(logger.snapshot()["process_cpu_percent"], 10.0)
        self.assertEqual(logger.snapshot()["cores"], 1)

    def test_unreadable_stat_never_logs_or_raises(self):
        sampler = ProcessCpuSampler(
            stat_path=os.path.join(self._tmp.name, "nope"),
            cpu_count=1, clock=FakeClock())
        logger, handler = make_logger(sampler, FakeClock())
        self.assertIsNone(logger.tick())
        self.assertEqual(handler.lines, [])
        self.assertIsNone(logger.last_pct)


if __name__ == "__main__":
    unittest.main()


class TestPanelStatus(unittest.TestCase):
    """status() carries the process number beside the host number.

    No new panel section, no new JS: the value rides in the
    existing ``system`` dict, which Diagnostics already reads.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)

    def _state(self):
        sys.path.insert(
            0, os.path.abspath(os.path.join(
                os.path.dirname(__file__), "..", "app")))
        from webui import PanelState  # noqa: E402
        return PanelState("camera.terrarium", "model",
                          self.snaps, self.uncertain)

    def test_process_cpu_in_system_default_none(self):
        state = self._state()
        status = state.status()
        self.assertIn("process_cpu_percent", status["system"])
        self.assertIsNone(status["system"]["process_cpu_percent"])
        # Host number is untouched by this change.
        self.assertIn("cpu_percent", status["system"])

    def test_process_cpu_update_flows_to_status(self):
        state = self._state()
        state.update(process_cpu_percent=68.9)
        self.assertEqual(state.status()["system"]["process_cpu_percent"],
                         68.9)
        state.update()  # an update without the field keeps the last value
        self.assertEqual(state.status()["system"]["process_cpu_percent"],
                         68.9)
