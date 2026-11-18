"""Share expensive read-only lesson views across concurrent panel requests."""
import copy
from functools import wraps
import inspect
import os
import threading
import time


def _stamp(path):
    try:
        value = os.stat(path)
        return value.st_mtime_ns, value.st_ctime_ns, value.st_size
    except OSError:
        return None


def cached_feedback_view(function):
    signature = inspect.signature(function)
    lock = threading.Lock()
    cached = {}

    @wraps(function)
    def read(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        key = tuple((name, str(value)) for name, value in values.items())
        root = str(values["feedback_root"])
        paths = [root, *(os.path.join(root, name) for name in (
            "verdicts.jsonl", "yes", "no", "boxed",
            "evaluation_reserved.json", "evaluation_review_required.json"))]
        for name in ("uncertain_dir", "receipt_path", "active_receipt_path"):
            if name in values:
                paths.append(str(values[name]))
        with lock:
            before = tuple(_stamp(path) for path in paths)
            previous = cached.get(key)
            if previous and previous[0] == before and time.monotonic() - previous[1] < 30:
                return copy.deepcopy(previous[2])
            result = function(*args, **kwargs)
            # If a submit happened during the scan, the next request must
            # recompute instead of caching a partly changed lesson store.
            after = tuple(_stamp(path) for path in paths)
            if after == before:
                if len(cached) >= 16:
                    cached.clear()
                cached[key] = before, time.monotonic(), copy.deepcopy(result)
            return result
    return read
