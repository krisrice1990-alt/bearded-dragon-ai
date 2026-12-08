"""Client for the fixed Windows trainer LAN endpoints."""
import hashlib
import json
import zipfile
from collections import defaultdict

from PIL import Image
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class StandaloneTrainer:
    def __init__(self, config):
        self.url = config["url"].rstrip("/")
        url = urlsplit(self.url)
        if (url.scheme not in ("http", "https") or not url.hostname or
                url.username or url.password or url.path or url.query or url.fragment):
            raise ValueError("Use a trainer URL with just a hostname and port.")
        self.name = str(config.get("name") or "").strip()[:60]
        self.token = config["token"]
        if len(self.token) < 32:
            raise ValueError("Use the generated trainer pairing token.")
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect())

    @classmethod
    def from_file(cls, path):
        file = Path(path)
        return cls(json.loads(file.read_text(encoding="utf-8"))) if file.exists() else None

    @staticmethod
    def save(config, path):
        path = Path(path)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=path.parent, delete=False) as handle:
            try:
                json.dump(config, handle)
                handle.close()
                os.replace(handle.name, path)
            finally:
                Path(handle.name).unlink(missing_ok=True)

    def request(self, verb, bundle=None):
        if verb not in ("status", "start", "preflight", "cancel"):
            raise ValueError("Unknown trainer command")
        try:
            headers = {"Authorization": "Bearer " + self.token}
            if bundle is not None:
                headers["Content-Type"] = "application/zip"
                headers["Content-Length"] = str(os.fstat(bundle.fileno()).st_size)
            req = urllib.request.Request(
                self.url + "/" + verb, data=bundle if bundle is not None else (None if verb == "status" else b""),
                headers=headers)
            with self.client.open(req, timeout=60 if bundle is not None else (28 if verb == "cancel" else 4)) as response:
                return json.loads(response.read(65536))
        except (OSError, ValueError):
            return {"ok": False, "state": "unavailable",
                    "message": "Windows trainer is unreachable or pairing failed."}

    def download_model(self, job, directory, camera="primary", *, secondary_entity=""):
        """Verify the paired trainer's latest result for the selected camera before making it available."""
        if camera not in {"primary", "secondary"} or not re.fullmatch(r"[0-9a-f]{20}", job):
            raise ValueError("Select a completed Windows Learn run.")

        def read(artifact, limit):
            request = urllib.request.Request(f"{self.url}/result/{job}/{camera}/{artifact}",
                headers={"Authorization": "Bearer " + self.token})
            with self.client.open(request, timeout=30) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Windows trainer result exceeds the expected size.")
            return data

        report = json.loads(read("evaluation", 16384))
        if not isinstance(report, dict):
            raise ValueError("Invalid Windows trainer evaluation.")
        if camera == "secondary" and secondary_entity and report.get("source_key") != secondary_source_key(secondary_entity):
            raise ValueError("The result was trained for a different secondary camera.")
        size = report.get("input_size")
        sha = report.get("sha256")
        if (report.get("camera") != camera or size not in (640, 960)
                or not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha)
                or any(type(report.get(metric)) not in (float, int)
                       or not 0 <= report[metric] <= 1
                       for metric in ("test_map50", "test_map50_95"))):
            raise ValueError("Windows trainer evaluation is missing or invalid.")
        model = read("model", 32 * 1024**2)
        if hashlib.sha256(model).hexdigest() != sha:
            raise ValueError("Windows model checksum does not match the evaluation.")

        import numpy as np
        import onnxruntime as ort
        try:
            session = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
            inp, = session.get_inputs()
            if inp.shape != [1, 3, size, size] or inp.type != "tensor(float)":
                raise ValueError("Incorrect ONNX input shape or type.")
            output, = session.run(None, {inp.name: np.zeros(inp.shape, np.float32)})
            if output.ndim != 3 or output.shape[:2] != (1, 5) or not np.isfinite(output).all():
                raise ValueError("Incorrect ONNX detection output.")
        except Exception as exc:
            raise ValueError(f"Windows model could not run in the detector: {exc}") from exc

        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=".onnx", dir=directory, delete=False) as handle:
            try:
                handle.write(model)
                handle.close()
                from learn import install_candidate
                return install_candidate(handle.name, sha, str(directory),
                                         f"windows-{camera}-{job}-{Path(handle.name).stem}", classes=["bearded_dragon"])
            finally:
                Path(handle.name).unlink(missing_ok=True)

    def start(self, feedback_root, list_lessons, *, camera_lessons=("primary",), secondary_entity=""):
        try:
            with tempfile.TemporaryFile() as bundle:
                write_teach_bundle(bundle, feedback_root, list_lessons, camera_lessons=camera_lessons,
                                   secondary_entity=secondary_entity)
                bundle.seek(0)
                result = self.request("start", bundle)
        except (OSError, ValueError) as exc:
            return False, str(exc)
        return bool(result["ok"]), result.get("message") or (
            "Windows trainer started. See Windows trainer status for logs."
            if result["ok"] else "Windows trainer could not start.")


def write_teach_bundle(bundle, feedback_root, list_lessons, *,
                       camera_lessons=("primary",), secondary_entity=""):
    """Export original reviewed stills into camera-specific datasets."""
    lessons, _ = list_lessons(feedback_root, limit=None)
    written = False
    with zipfile.ZipFile(bundle, "w") as archive:
        for camera in camera_lessons:
            grouped = [lesson for lesson in lessons if lesson.get("verdict") in {"boxed", "no"}
                       and lesson_camera(lesson, secondary_entity) == camera]
            if not grouped:
                continue
            _write_camera_lessons(archive, camera, feedback_root, grouped)
            if camera == "secondary":
                archive.writestr("secondary/source-key.txt", secondary_source_key(secondary_entity))
            written = True
    if not written:
        raise ValueError("Review boxed and empty snapshots in Teach before starting Learn.")


def secondary_source_key(entity):
    return hashlib.sha256(entity.encode("utf-8")).hexdigest()[:16]


def lesson_camera(lesson, secondary_entity):
    source = Path(str(lesson.get("source_frame") or "")).name
    match = re.fullmatch(r"[0-9]{8}_[0-9]{6}_secondary_([0-9a-f]{16})_[0-9a-f]{12}\.jpg", source)
    if match:
        return "secondary" if secondary_entity and match[1] == secondary_source_key(secondary_entity) else None
    return None if "_secondary_" in source else "primary"


def _write_camera_lessons(archive, camera, feedback_root, lessons):
    groups = defaultdict(list)
    seen = set()
    for lesson in lessons:
        verdict = lesson["verdict"]
        if verdict not in {"boxed", "no"}:
            continue
        image = Path(feedback_root) / verdict / lesson["stored_name"]
        suffix = image.suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png"}:
            continue
        label = image.with_suffix(".txt")
        rows = label.read_text(encoding="utf-8").splitlines() if verdict == "boxed" else []
        rows = [row.split() for row in rows if row.strip()]
        if verdict == "boxed" and (not rows or any(len(row) != 5 or row[0] != "0" for row in rows)):
            raise ValueError("Windows Learn needs a single-class YOLO label for every boxed lesson.")
        with Image.open(image) as decoded:
            digest = hashlib.sha256(str(decoded.size).encode() + decoded.convert("RGB").tobytes()).hexdigest()
        day = str(lesson.get("ts") or "")[:10]
        if digest not in seen and day:
            seen.add(digest)
            groups[day].append((image, suffix, digest, rows))

    # Hold out entire review days so a burst reviewed together stays together.
    splits = {}
    remaining = sorted(groups)
    for split in ("test", "val"):
        days = []
        if remaining:
            days.append(remaining.pop())
        while remaining and len({bool(rows) for day in days for _, _, _, rows in groups[day]}) < 2:
            days.append(remaining.pop())
        splits[split] = days
    splits["train"] = remaining
    if any(len({bool(rows) for day in days for _, _, _, rows in groups[day]}) < 2
           for days in splits.values()):
        raise ValueError(f"{camera.title()} camera needs separate groups of boxed and empty lessons for training, validation and testing.")

    for split, days in splits.items():
        for day in days:
            for image, suffix, digest, rows in groups[day]:
                archive.write(image, f"{camera}/images/{split}/{digest}{suffix}")
                archive.writestr(f"{camera}/labels/{split}/{digest}.txt",
                                 "".join(" ".join(row) + "\n" for row in rows))
