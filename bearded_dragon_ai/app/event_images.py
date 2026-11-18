"""Permanent presence-event pictures, independent of the Teach retention queue."""
import io
import os
import tempfile
from pathlib import Path


def archive_event_image(snapshot_dir, name, jpeg):
    """Validate and atomically preserve the exact event frame before linking it."""
    if not name or Path(name).name != name or not name.endswith(".jpg"):
        raise ValueError("invalid event image name")
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as image:
        image.verify()
    directory = Path(snapshot_dir) / "events"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / name
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".event-", delete=False) as stream:
            temporary = stream.name
            stream.write(jpeg)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return "events/" + name


def event_image_bytes(snapshot_dir, reference):
    """Read only a flat JPEG inside the dedicated event archive."""
    if not reference.startswith("events/"):
        return None
    name = reference[len("events/"):]
    if not name or Path(name).name != name or not name.endswith(".jpg"):
        return None
    root = (Path(snapshot_dir) / "events").resolve()
    path = root / name
    if path.resolve().parent != root:
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None
