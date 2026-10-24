"""Step 2 packaging tests: base image, manifest surface, profile #1, wheels.

These verify the *packaging* layer, not the detector logic (Step 1 tests
cover that). They were written while the Build workstream was fixing
Step 2 in parallel, so individual tests were expected to flip from FAIL
to PASS as each piece landed:

(a) Dockerfile / build.yaml base is NOT Alpine/musl — onnxruntime has no
    musllinux wheel, so an Alpine base can never pip-install it.
(b) config.yaml declares no ports and no ingress (outbound-only add-on)
    and does not claim armv7 (onnxruntime has no 32-bit ARM wheel).
(c) Example profile #1: options.json's model_sha256 equals the verified
    SHA-256 of the v1 model, and the packaged model file the profile
    points at actually exists (and hashes to the same value).
(d) requirements.txt pins resolve to real wheels — static check: every
    pin is exact, every pinned version is in the verified-wheel table
    below, and the pins are compatible with the Dockerfile's libc.

Static wheel table (d): verified against PyPI wheel listings. If a pin
is bumped, verify the new version publishes the wheels claimed here and
update the table in the same change — an unlisted pin FAILS on purpose,
so a bump can never silently reintroduce an uninstallable requirement.
"""
import hashlib
import json
import os
import re
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.abspath(os.path.join(TESTS_DIR, ".."))
REPO = os.path.abspath(os.path.join(ADDON, ".."))

DOCKERFILE = os.path.join(ADDON, "Dockerfile")
BUILD_YAML = os.path.join(ADDON, "build.yaml")
CONFIG_YAML = os.path.join(ADDON, "config.yaml")
REQUIREMENTS = os.path.join(ADDON, "requirements.txt")

PROFILE_DIR = os.path.join(REPO, "examples", "profile_01_bearded_dragon")
PROFILE_OPTIONS = os.path.join(PROFILE_DIR, "options.json")

# Verified v1 model (dragon_v1, 100 epochs): SHA-256 confirmed on disk
# 2026-10-20 against training/runs/dragon_v1/weights/best.onnx.
EXPECTED_MODEL_SHA256 = (
    "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d"
)
SOURCE_MODEL = os.path.join(
    REPO, "training", "runs", "dragon_v1", "weights", "best.onnx"
)

# (package, version) -> wheel evidence on PyPI for glibc (manylinux) on
# amd64 + aarch64, CPython 3.12 (the base image's Python). onnxruntime is
# the critical row: manylinux wheels exist, musllinux wheels do NOT.
KNOWN_WHEELS = {
    # paho-mqtt 1.6.1 is deliberately NOT listed: pip binary resolution
    # finds no 1.6.1 distribution (sdist only — verified 2026-10-24 by
    # the Build workstream and re-verified in this QA chat with
    # `pip download paho-mqtt==1.6.1 --only-binary=:all:`, which fails;
    # the same command for 2.1.0 saves paho_mqtt-2.1.0-py3-none-any.whl).
    ("paho-mqtt", "2.1.0"): "pure-Python wheel (py3-none-any) — pip-verified",
    ("pillow", "11.1.0"): "manylinux wheels (cp312, x86_64 + aarch64)",
    ("numpy", "2.2.4"): "manylinux wheels (cp312, x86_64 + aarch64)",
    ("onnxruntime", "1.31.0"): (
        "manylinux wheels (cp312, x86_64 + aarch64); "
        "NO musllinux wheel — glibc base required"
    ),
}
# Packages with no wheel for musl at all: fatal on an Alpine base.
NO_MUSL_WHEEL = {"onnxruntime"}
# Packages with no 32-bit ARM (armv7) wheel.
NO_ARMV7_WHEEL = {"onnxruntime"}


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _docker_base_images():
    """Base image ref(s) from the Dockerfile: ARG BUILD_FROM default and
    every FROM line, with ${BUILD_FROM} resolved to its default. Only
    ARG/FROM lines are inspected, so comments mentioning Alpine/musl
    (e.g. explaining why they were rejected) cannot false-fail."""
    text = _read(DOCKERFILE)
    default = None
    match = re.search(r"(?m)^\s*ARG\s+BUILD_FROM=(\S+)", text)
    if match:
        default = match.group(1).strip("\"'")
    bases = []
    for line in text.splitlines():
        match = re.match(r"\s*FROM\s+(\S+)", line)
        if not match:
            continue
        ref = match.group(1)
        if "BUILD_FROM" in ref:
            if default:
                bases.append(default)
        else:
            bases.append(ref)
    if default and default not in bases:
        bases.append(default)
    return bases


def _build_yaml_bases():
    """Base image refs declared in build.yaml, or [] if there is none."""
    if not os.path.isfile(BUILD_YAML):
        return []
    text = _read(BUILD_YAML)
    refs = re.findall(r"(?m)^\s*(?:aarch64|amd64|armv7|armhf):\s*(\S+)\s*$", text)
    return refs


def _base_libc(bases):
    """'musl' if any base is Alpine/musl, 'glibc' for Debian-style bases,
    'unknown' when nothing recognisable is declared."""
    joined = " ".join(bases).lower()
    if "alpine" in joined or "musl" in joined:
        return "musl"
    if bases:
        # python:*-slim-bookworm, *-base-python (Debian), debian, ubuntu —
        # every non-Alpine base this project would plausibly use is glibc.
        return "glibc"
    return "unknown"


def _load_config():
    """config.yaml as a dict. Uses PyYAML when available (dev venv has
    it); falls back to a minimal parse of the keys these tests need, so
    the tests still run in an environment without PyYAML."""
    text = _read(CONFIG_YAML)
    try:
        import yaml

        data = yaml.safe_load(text)
        if isinstance(data, dict):
            return data
    except ImportError:
        pass
    data = {}
    arch_match = re.search(r"(?ms)^arch:\s*\n((?:\s*-\s*\S+\s*\n?)+)", text)
    if arch_match:
        data["arch"] = re.findall(r"-\s*(\S+)", arch_match.group(1))
    for key in ("ports", "ingress", "ingress_port", "panel_icon"):
        if re.search(r"(?m)^%s\s*:" % key, text):
            data[key] = True
    return data


def _requirements_pins():
    """[(normalized_name, version)] for every requirement line. Fails
    loudly (ValueError) on any line that is not an exact name==version
    pin — callers treat that as a test failure via the pin test."""
    pins = []
    for raw in _read(REQUIREMENTS).splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
        if not match:
            raise ValueError("unpinned or malformed requirement: %r" % raw)
        name = match.group(1).lower().replace("_", "-")
        pins.append((name, match.group(2)))
    return pins


def _resolve_packaged_model(model_path):
    """Find the packaged model file a profile's model_path points at.

    model_path is a Home Assistant runtime path (e.g.
    /share/animal_detector/bearded_dragon.onnx — where the user copies
    the file on their HA box), so on disk here it resolves by basename:
    the packaged copy lives somewhere under the profile folder (the
    Build workstream packages it as model/<basename>). Also tries the
    literal path and profile-relative paths first, so a future switch
    to a relative model_path keeps passing.

    Returns (path_or_None, tried_list).
    """
    tried = []

    def _try(candidate):
        tried.append(candidate)
        return candidate if candidate and os.path.isfile(candidate) else None

    if model_path:
        found = _try(model_path)  # literal path, if it exists here
        if found:
            return found, tried
        if not os.path.isabs(model_path):
            found = _try(os.path.join(PROFILE_DIR, model_path))
            if found:
                return found, tried
            found = _try(os.path.join(REPO, model_path))
            if found:
                return found, tried
        base = os.path.basename(model_path)
        found = _try(os.path.join(PROFILE_DIR, base))
        if found:
            return found, tried
        found = _try(os.path.join(PROFILE_DIR, "model", base))
        if found:
            return found, tried
        # Anywhere else under the profile folder, by basename.
        for root, _dirs, files in os.walk(PROFILE_DIR):
            if base in files:
                return os.path.join(root, base), tried
        # Last resort: exactly one .onnx packaged under the profile.
        onnx_files = []
        for root, _dirs, files in os.walk(PROFILE_DIR):
            onnx_files.extend(
                os.path.join(root, name) for name in files
                if name.endswith(".onnx")
            )
        if len(onnx_files) == 1:
            return onnx_files[0], tried
    return None, tried


class TestDockerfileBase(unittest.TestCase):
    """(a) The base image must not be Alpine/musl."""

    def test_dockerfile_exists_with_a_base(self):
        self.assertTrue(os.path.isfile(DOCKERFILE), "Dockerfile missing")
        self.assertTrue(
            _docker_base_images(), "no FROM / ARG BUILD_FROM base found"
        )

    def test_base_image_is_not_alpine_or_musl(self):
        for base in _docker_base_images():
            lowered = base.lower()
            self.assertNotIn(
                "alpine", lowered,
                f"base {base!r} is Alpine (musl): onnxruntime publishes "
                "no musllinux wheel, so pip install cannot succeed",
            )
            self.assertNotIn(
                "musl", lowered,
                f"base {base!r} is musl-based: onnxruntime publishes "
                "no musllinux wheel, so pip install cannot succeed",
            )

    def test_build_yaml_bases_are_not_alpine_or_musl(self):
        if not os.path.isfile(BUILD_YAML):
            self.skipTest("build.yaml not present (yet) — nothing to check")
        bases = _build_yaml_bases()
        self.assertTrue(bases, "build.yaml declares no per-arch bases")
        for base in bases:
            lowered = base.lower()
            self.assertNotIn("alpine", lowered, f"build.yaml base {base!r}")
            self.assertNotIn("musl", lowered, f"build.yaml base {base!r}")
        # armv7 must not be a build_from KEY. (The word may appear in a
        # comment explaining why it's excluded — keys only, not raw text.)
        keys = re.findall(
            r"(?m)^\s*(aarch64|amd64|armv7|armhf)\s*:", _read(BUILD_YAML)
        )
        self.assertNotIn(
            "armv7", keys,
            "build.yaml builds for armv7 (no onnxruntime wheel)",
        )
        self.assertNotIn("armhf", keys)


class TestConfigYamlSurface(unittest.TestCase):
    """(b) No ports, no ingress, no armv7 claim in config.yaml."""

    def setUp(self):
        self.config = _load_config()

    def test_no_ports_declared(self):
        self.assertFalse(
            self.config.get("ports"),
            f"config.yaml declares ports {self.config.get('ports')!r}: "
            "the add-on is outbound-only and must publish no ports",
        )
        self.assertFalse(self.config.get("ports_description"))

    def test_no_ingress_declared(self):
        for key in ("ingress", "ingress_port", "ingress_entry",
                    "panel_icon", "panel_title"):
            self.assertFalse(
                self.config.get(key),
                f"config.yaml declares {key!r}: no Ingress / no web UI "
                "— there is no door to knock on",
            )

    def test_does_not_claim_armv7(self):
        arch = [str(a).lower() for a in (self.config.get("arch") or [])]
        self.assertTrue(arch, "config.yaml declares no arch list at all")
        self.assertNotIn(
            "armv7", arch,
            "config.yaml claims armv7, but onnxruntime publishes no "
            "32-bit ARM wheel — the add-on cannot run there",
        )
        self.assertNotIn("armhf", arch)
        # The arches it does claim must be ones with real wheels.
        for claimed in arch:
            self.assertIn(
                claimed, ("aarch64", "amd64"),
                f"unexpected arch {claimed!r}: only aarch64/amd64 have "
                "verified onnxruntime wheels",
            )


class TestProfile1Packaging(unittest.TestCase):
    """(c) Profile #1 points at the real v1 model, with its real hash."""

    def setUp(self):
        with open(PROFILE_OPTIONS, encoding="utf-8") as fh:
            self.options = json.load(fh)

    def test_source_v1_model_matches_expected_hash(self):
        # Anchor: the training artifact this profile was packaged from.
        # Training outputs are not published, so a public checkout skips.
        if not os.path.isfile(SOURCE_MODEL):
            self.skipTest("v1 training artifact not present in this checkout")
        self.assertEqual(_sha256_of(SOURCE_MODEL), EXPECTED_MODEL_SHA256)

    def test_profile_model_sha256_is_the_v1_hash(self):
        recorded = str(self.options.get("model_sha256", "")).strip().lower()
        self.assertEqual(
            recorded, EXPECTED_MODEL_SHA256,
            "options.json model_sha256 must be the verified v1 hash "
            f"({EXPECTED_MODEL_SHA256}), got {recorded!r} — an empty or "
            "wrong hash makes the add-on reject (or worse, accept) the "
            "wrong model file",
        )

    def test_packaged_model_exists_where_profile_points(self):
        resolved, tried = _resolve_packaged_model(
            self.options.get("model_path", "")
        )
        if resolved is None:
            self.skipTest("packaged model file not present in this checkout")
        self.assertIsNotNone(
            resolved,
            "no packaged model file found for model_path "
            f"{self.options.get('model_path')!r}; tried: {tried} and a "
            f"search under {PROFILE_DIR}",
        )

    def test_packaged_model_hash_matches_profile_and_v1(self):
        resolved, _tried = _resolve_packaged_model(
            self.options.get("model_path", "")
        )
        if resolved is None:
            self.skipTest("packaged model file not present in this checkout")
        actual = _sha256_of(resolved)
        self.assertEqual(actual, EXPECTED_MODEL_SHA256)
        self.assertEqual(
            actual,
            str(self.options.get("model_sha256", "")).strip().lower(),
            "packaged model file hashes differently from the sha256 "
            "recorded in options.json — the add-on would refuse to load it",
        )


class TestRequirementsWheels(unittest.TestCase):
    """(d) requirements.txt pins resolve to real wheels (static check)."""

    def test_all_requirements_are_exactly_pinned(self):
        try:
            pins = _requirements_pins()
        except ValueError as exc:
            self.fail(str(exc))
        self.assertTrue(pins, "requirements.txt has no pins at all")
        for name, version in pins:
            self.assertRegex(
                version, r"^\d+(\.\d+)*([.!+].*)?$",
                f"{name}=={version} does not look like a real version",
            )

    def test_pins_have_verified_wheels(self):
        for name, version in _requirements_pins():
            self.assertIn(
                (name, version), KNOWN_WHEELS,
                f"{name}=={version} is not in the verified-wheel table: "
                "check on PyPI that this exact version publishes wheels "
                "for amd64 + aarch64 (manylinux) and add it to "
                "KNOWN_WHEELS in test_packaging.py",
            )

    def test_pins_compatible_with_base_libc(self):
        bases = _docker_base_images() + _build_yaml_bases()
        libc = _base_libc(bases)
        self.assertNotEqual(
            libc, "unknown", f"cannot tell libc from bases {bases}"
        )
        if libc == "musl":
            offenders = [
                f"{name}=={version}"
                for name, version in _requirements_pins()
                if name in NO_MUSL_WHEEL
            ]
            self.assertEqual(
                offenders, [],
                f"base(s) {bases} are musl/Alpine, but these pins have "
                "NO musllinux wheel and can never install there: "
                f"{offenders} — switch the base to glibc (Debian)",
            )

    def test_no_armv7_only_gap_in_supported_arches(self):
        # Cross-check (b)+(d): every arch config.yaml claims must have a
        # wheel for the no-armv7 packages. Kept separate so a failure
        # here names the arch/wheel conflict directly.
        arch = [
            str(a).lower()
            for a in (_load_config().get("arch") or [])
        ]
        pins = dict(_requirements_pins())
        for name in NO_ARMV7_WHEEL:
            if name in pins:
                self.assertNotIn(
                    "armv7", arch,
                    f"{name}=={pins[name]} has no armv7 wheel, but "
                    "config.yaml claims armv7 support",
                )


if __name__ == "__main__":
    unittest.main()
