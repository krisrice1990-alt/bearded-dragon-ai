"""Create compact, derived copies of reviewed lessons for Kris PC training.

The original lesson JPEG is deliberately never replaced: Learn needs the
full-resolution picture and it remains available for a future larger model.
The trainer receives only this export, whose YOLO coordinates remain valid
because they are normalized fractions rather than source pixels.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image


EXPORT_DIRECTORY = "training_640"
EXPORT_WIDTH = 640


def _atomic_jpeg(source: Path, destination: Path) -> None:
    """Write a 640px-wide JPEG without ever replacing the original lesson."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=".training-", suffix=".jpg", dir=destination.parent)
    os.close(fd)
    try:
        with Image.open(source) as image:
            image = image.convert("RGB")
            if image.width > EXPORT_WIDTH:
                height = max(1, round(image.height * EXPORT_WIDTH / image.width))
                image = image.resize((EXPORT_WIDTH, height), Image.Resampling.LANCZOS)
            image.save(temporary, "JPEG", quality=90, optimize=True)
        os.replace(temporary, destination)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def create_training_export(*, lesson_image: str, lesson_label: str | None,
                           feedback_root: str, verdict: str) -> tuple[str, str | None]:
    """Create the compact trainer copy and, if present, its matching label.

    A fully written image is atomically installed before its label is copied.
    If either operation fails, no incomplete derived pair is retained.
    """
    source = Path(lesson_image)
    export_root = Path(feedback_root) / EXPORT_DIRECTORY / str(verdict)
    image_target = export_root / source.name
    label_target = image_target.with_suffix(".txt")
    created = [image_target]
    try:
        _atomic_jpeg(source, image_target)
        if lesson_label:
            shutil.copyfile(lesson_label, label_target)
            created.append(label_target)
    except Exception:
        for path in created:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return str(image_target), str(label_target) if lesson_label else None
