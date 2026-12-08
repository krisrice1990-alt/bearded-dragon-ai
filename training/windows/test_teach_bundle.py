"""Exercise the Teach archive with both add-on variants and the Windows receiver."""
import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
import importlib.util

from PIL import Image

with patch.dict("os.environ", {"LOCALAPPDATA": tempfile.gettempdir()}):
    from runner import Runner, unpack_teach_bundle


class TeachBundleTests(unittest.TestCase):
    def exporter(self, variant):
        path = Path(__file__).resolve().parents[2] / variant / "app/standalone_trainer.py"
        spec = importlib.util.spec_from_file_location(variant, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.write_teach_bundle

    def test_camera_images_and_labels_are_staged_separately(self):
        for variant in ("bearded_dragon_ai", "bearded_dragon_ai_gpu"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                records = {}
                originals = {}
                for slot_index, slot in enumerate(("primary", "secondary")):
                    camera = root / slot
                    records[camera] = []
                    originals[slot] = set()
                    for index in range(6):
                        verdict = ("boxed", "no")[index % 2]
                        image = camera / verdict / f"{index}.png"
                        image.parent.mkdir(parents=True, exist_ok=True)
                        Image.new("RGB", (16, 16), (slot_index * 100, index * 20, 0)).save(image)
                        if verdict == "boxed":
                            image.with_suffix(".txt").write_text("0 .5 .5 .4 .4", encoding="ascii")
                        records[camera].append({"verdict": verdict, "stored_name": image.name,
                                                "ts": f"2026-01-0{1 + index // 2}"})
                        originals[slot].add(image.read_bytes())

                # A single Teach index stores both sources. Give the images
                # unique archive names and retain their original source markers.
                mixed = root / "mixed"
                mixed_records = []
                source_key = hashlib.sha256(b"camera.secondary").hexdigest()[:16]
                for camera, entries in records.items():
                    for index, entry in enumerate(entries):
                        verdict = entry["verdict"]
                        original = camera / verdict / entry["stored_name"]
                        copy = mixed / verdict / f"{camera.name}-{index}.png"
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        copy.write_bytes(original.read_bytes())
                        if verdict == "boxed":
                            copy.with_suffix(".txt").write_bytes(original.with_suffix(".txt").read_bytes())
                        source = (f"20261101_08123{index}_secondary_{source_key}_0123456789ab.jpg"
                                  if camera.name == "secondary" else f"20261101_08123{index}_bearded_dragon.jpg")
                        mixed_records.append({**entry, "stored_name": copy.name, "source_frame": source})

                def mixed_lessons(camera, limit=None):
                    return mixed_records, len(mixed_records)

                bundle = io.BytesIO()
                self.exporter(variant)(bundle, mixed, mixed_lessons,
                                       camera_lessons=("primary", "secondary"), secondary_entity="camera.secondary")
                slots = unpack_teach_bundle(bundle, root / "staged")
                self.assertEqual([slot.name for slot in slots], ["primary", "secondary"])
                for slot in slots:
                    self.assertEqual({path.read_bytes() for path in slot.glob("images/*/*.png")},
                                     originals[slot.name])
                    self.assertEqual(len(list(slot.glob("labels/*/*.txt"))), 6)

                secondary_only = io.BytesIO()
                self.exporter(variant)(secondary_only, mixed,
                                       lambda root, limit: (mixed_records[6:], 6),
                                       camera_lessons=("primary", "secondary"), secondary_entity="camera.secondary")
                self.assertEqual([slot.name for slot in
                                  unpack_teach_bundle(secondary_only, root / "secondary-only")],
                                 ["secondary"])

    def test_invalid_camera_path_does_not_create_dataset(self):
        with tempfile.TemporaryDirectory() as temp:
            bundle = io.BytesIO()
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr("../images/train/escape.jpg", b"test")
            target = Path(temp) / "staged"
            with self.assertRaises(ValueError):
                unpack_teach_bundle(bundle, target)
            self.assertFalse(target.exists())


class TeachResultTests(unittest.TestCase):
    def test_completed_result_restores_both_camera_exports(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            runner = Runner({"output": str(output)})
            runner.job = "a" * 20
            runner.teach_job = True
            for slot in ("primary", "secondary"):
                directory = output / runner.job / slot
                directory.mkdir(parents=True)
                (directory / "evaluation.json").write_text("{}", encoding="ascii")
                (directory / "bearded_dragon.onnx").write_bytes(b"fixture")
            runner.remember_result()

            restored = Runner({"output": str(output)})
            self.assertEqual(restored.status()["model_job"], runner.job)
            self.assertEqual(restored.status()["model_slots"], ["primary", "secondary"])
            restored.job = "b" * 20
            restored.teach_job = True
            restored.cancelled = True
            next_primary = output / restored.job / "primary"
            next_primary.mkdir(parents=True)
            (next_primary / "evaluation.json").write_text("{}", encoding="ascii")
            (next_primary / "bearded_dragon.onnx").write_bytes(b"fixture")
            restored.remember_result()
            self.assertEqual(Runner({"output": str(output)}).status()["model_job"], runner.job)

            restored.cancelled = False
            restored.remember_result()
            self.assertEqual(Runner({"output": str(output)}).status()["model_jobs"],
                             {"primary": restored.job, "secondary": runner.job})
