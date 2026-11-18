"""Persistent global pause for automatic Teach collection, independent of detection."""
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

CONTROL_PATH = Path('/share/animal_detector/teach_collection.json')
_lock = threading.RLock()

def collection_enabled():
    try:
        value = json.loads(CONTROL_PATH.read_text())
        return value.get('enabled') is True
    except FileNotFoundError:
        return True  # Preserve collection on installations without an explicit choice.
    except (OSError, ValueError, AttributeError):
        return False  # A broken preference must not silently resume collection.

@contextmanager
def collection_guard():
    with _lock:
        yield collection_enabled()

def set_collection_enabled(enabled):
    if not isinstance(enabled, bool):
        raise ValueError('enabled must be a boolean')
    with _lock:
        CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CONTROL_PATH.with_suffix('.tmp')
        with temporary.open('w') as stream:
            json.dump({'enabled': enabled}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, CONTROL_PATH)
        directory = os.open(str(CONTROL_PATH.parent), os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    return enabled
