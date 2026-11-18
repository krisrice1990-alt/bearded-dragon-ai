"""Independent camera clocks with coalesced requests and bounded result queues."""
import threading
import time
from collections import deque


class StaggeredCapture:
    def __init__(self, primary, secondary, period=15., clock=time.monotonic):
        if period <= 0:
            raise ValueError("period must be positive")
        self.callbacks = {"primary": primary, "secondary": secondary}
        self.period = float(period)
        self.periods = dict.fromkeys(self.callbacks, self.period)
        self.clock = clock
        self.stop_event = threading.Event()
        self.condition = threading.Condition()
        self.ready = deque()
        self.threads = []
        self.counts = {}
        self.last_started = {}
        self.inflight = set()
        self.requested = set()
        self.deadlines = {}

    @staticmethod
    def advance(deadline, now, period):
        deadline += period
        while deadline < now:
            deadline += period
        return deadline

    def start(self):
        self.origin = self.clock()
        for camera, offset in (("primary", 0.), ("secondary", self.period / 2)):
            self.deadlines[camera] = self.origin + offset
            thread = threading.Thread(target=self._capture, args=(camera,),
                                      name="capture-" + camera, daemon=True)
            self.threads.append(thread)
            thread.start()

    def request(self, camera):
        """Request fresh work, or join a capture already running for that camera."""
        with self.condition:
            if camera in self.inflight:
                return False
            new = camera not in self.requested
            self.requested.add(camera)
            self.condition.notify_all()
            return new

    def set_period(self, camera, seconds):
        if seconds <= 0:
            raise ValueError("period must be positive")
        with self.condition:
            previous = self.periods[camera]
            self.periods[camera] = float(seconds)
            if seconds < previous and camera in self.last_started:
                last = self.origin + self.last_started[camera]
                self.deadlines[camera] = min(self.deadlines[camera], last + seconds)
            self.condition.notify_all()

    def _capture(self, camera):
        while not self.stop_event.is_set():
            with self.condition:
                while not self.stop_event.is_set():
                    now = self.clock()
                    deadline = self.deadlines[camera]
                    if camera in self.requested:
                        last = self.last_started.get(camera)
                        earliest = now if last is None else self.origin + last + min(5., self.periods[camera])
                        deadline = min(deadline, max(now, earliest))
                    if now >= deadline:
                        break
                    self.condition.wait(deadline - now)
                if self.stop_event.is_set():
                    return
                self.requested.discard(camera)
                self.inflight.add(camera)
                started = self.clock()
                self.counts[camera] = self.counts.get(camera, 0) + 1
                self.last_started[camera] = round(started - self.origin, 6)
            event = {"camera": camera, "started": started}
            try:
                event["value"] = self.callbacks[camera]()
            except Exception as error:
                event["error"] = error
            event.update(finished=self.clock(), wall_finished=time.time())
            with self.condition:
                self.inflight.discard(camera)
                self.deadlines[camera] = self.advance(started, self.clock(), self.periods[camera])
                self.ready = deque(item for item in self.ready if item["camera"] != camera)
                self.ready.append(event)
                self.condition.notify_all()

    def next(self, timeout=2.):
        with self.condition:
            if not self.ready and not self.stop_event.is_set():
                self.condition.wait(timeout)
            return self.ready.popleft() if self.ready else None

    def status(self):
        with self.condition:
            return {"period_seconds": self.period, "phase_offset_seconds": self.period / 2,
                    "camera_period_seconds": dict(self.periods), "requests": dict(self.counts),
                    "last_request_seconds_after_start": dict(self.last_started)}

    def stop(self):
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()
