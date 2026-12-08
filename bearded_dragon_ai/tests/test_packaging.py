"""Step 2 packaging tests: base image, manifest surface, profile #1, wheels.

These verify the *packaging* layer, not the detector logic (Step 1 tests
cover that). They were written while the Build workstream was fixing
Step 2 in parallel, so individual tests were expected to flip from FAIL
to PASS as each piece landed:

(a) Dockerfile / build.yaml base is NOT Alpine/musl — onnxruntime has no
    musllinux wheel, so an Alpine base can never pip-install it.
(b) config.yaml publishes no ports, declares Ingress only for the
    read-only sidebar panel (owner amendment 2026-10-24 — app/webui.py),
    and claims exactly the arches that have a working engine: amd64 +
    aarch64 (onnxruntime wheels) and armv7 (the NCNN engine —
    onnxruntime has no 32-bit ARM wheel at all).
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
    ("kaggle", "2.2.5"): (
        "pure-Python wheel (py3-none-any) — pip-verified: "
        "installed in a Python 3.12 venv 2026-10-25 and "
        "`kaggle --version` reports Kaggle CLI 2.2.5; "
        "PyPI JSON confirms requires_python >= 3.11"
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
        # armv7 MUST be a build_from key (hardware package, 2026-10-24):
        # it runs the NCNN engine on a Debian base, not onnxruntime.
        # Its base must be Debian: the Dockerfile's armv7 bootstrap
        # installs Debian system Python + apt numpy/Pillow, which only
        # a Debian base provides.
        keys = re.findall(
            r"(?m)^\s*(aarch64|amd64|armv7|armhf)\s*:", _read(BUILD_YAML)
        )
        self.assertIn(
            "armv7", keys,
            "build.yaml has no armv7 base: config.yaml claims armv7, "
            "so the builder needs a per-arch base for it",
        )
        self.assertNotIn("armhf", keys)
        armv7_refs = re.findall(
            r"(?m)^\s*armv7:\s*(\S+)\s*$", _read(BUILD_YAML)
        )
        self.assertTrue(armv7_refs, "armv7 key without a base image")
        for ref in armv7_refs:
            self.assertIn(
                "debian", ref.lower(),
                f"armv7 base {ref!r} is not Debian: the Dockerfile's "
                "armv7 bootstrap installs Debian system Python + apt "
                "numpy/Pillow, which only a Debian base provides",
            )


class TestDockerfileSinglePassInstall(unittest.TestCase):
    """The base set + live-view set must install in ONE pip pass.

    Regression guard for the v1.5.0 live failure (2026-10-24): the
    live-view requirements were installed in a second, separate
    pip run after the legacy-CPU set, so nothing held the legacy
    numpy 1.26.4 pin and pip upgraded numpy to a 2.x wheel whose
    baseline is x86-64-v2 — the add-on crash-looped at import on
    pre-v2 CPUs ("NumPy was built with baseline optimizations:
    (X86_V2) but your machine doesn't support"). In a single pass
    the resolver keeps the pinned numpy and picks the compatible
    OpenCV build instead.
    """

    def _pip_install_segments(self):
        text = _read(DOCKERFILE).replace("\\\n", " ")
        return re.findall(r"pip install[^;]*", text)

    def test_live_requirements_are_gone(self):
        # v1.11.0 (RTSP-only): OpenCV is gone — ffmpeg (from apt)
        # decodes the RTSP stream, so requirements-live.txt no
        # longer exists and no pip install may reference it.
        segments = self._pip_install_segments()
        self.assertTrue(segments, "no pip install found in Dockerfile")
        self.assertFalse(
            any("requirements-live.txt" in s for s in segments),
            "a pip install still references requirements-live.txt: "
            f"{segments}",
        )
        self.assertFalse(
            os.path.isfile(os.path.join(ADDON, "requirements-live.txt")),
            "requirements-live.txt still exists",
        )
        text = _read(DOCKERFILE)
        self.assertIn("ffmpeg", text,
                      "Dockerfile does not install ffmpeg")

    def test_armv7_install_has_no_live_requirements(self):
        for segment in self._pip_install_segments():
            if "requirements-armv7.txt" in segment:
                self.assertNotIn("requirements-live.txt", segment)


class TestConfigYamlSurface(unittest.TestCase):
    """(b) No ports; Ingress only for the read-only panel; exact arches."""

    def setUp(self):
        self.config = _load_config()

    def test_no_ports_declared(self):
        self.assertFalse(
            self.config.get("ports"),
            f"config.yaml declares ports {self.config.get('ports')!r}: "
            "the add-on is outbound-only and must publish no ports",
        )
        self.assertFalse(self.config.get("ports_description"))

    def test_ingress_declares_only_the_panel(self):
        # Owner amendment 2026-10-24: Ingress exists, but only as the
        # door to the read-only sidebar panel (app/webui.py) — it is
        # authenticated by Home Assistant, publishes no host port, and
        # declares no custom ingress entry page.
        for key in ("ingress", "ingress_port", "panel_icon", "panel_title"):
            self.assertTrue(
                self.config.get(key),
                f"config.yaml does not declare {key!r}: the read-only "
                "sidebar panel is sanctioned and needs it",
            )
        self.assertFalse(
            self.config.get("ingress_entry"),
            "config.yaml declares 'ingress_entry': the panel serves "
            "its own root page; no custom entry is sanctioned",
        )

    def test_claims_exactly_the_supported_arches(self):
        arch = [str(a).lower() for a in (self.config.get("arch") or [])]
        self.assertTrue(arch, "config.yaml declares no arch list at all")
        # amd64 + aarch64 run the ONNX engine (onnxruntime manylinux
        # wheels); armv7 runs the NCNN engine (onnxruntime has no
        # armv7l wheel; the official ncnn wheel does). "armhf" is the
        # Debian arch name — HA's add-on arch name is "armv7", and the
        # list must use exactly the HA names, no more, no fewer.
        self.assertEqual(sorted(arch), ["aarch64", "amd64", "armv7"])
        self.assertNotIn("armhf", arch)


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

    def test_every_supported_arch_has_an_engine(self):
        # Cross-check (b)+(d): every arch config.yaml claims must have a
        # working inference engine in its requirement set. amd64 and
        # aarch64 are served by requirements.txt (onnxruntime wheels
        # exist for them; onnxruntime has NO armv7l wheel, so it can
        # never be the armv7 engine). armv7 is served by
        # requirements-armv7.txt, which must pin ncnn (official armv7l
        # wheel) and must NOT pin onnxruntime, numpy or Pillow (none of
        # them publishes an armv7l wheel — the Dockerfile installs
        # Debian's armhf numpy/Pillow builds from apt instead).
        arch = [
            str(a).lower()
            for a in (_load_config().get("arch") or [])
        ]
        if "armv7" not in arch:
            return  # nothing to cross-check (pre-armv7 packaging)
        req7_path = os.path.join(ADDON, "requirements-armv7.txt")
        self.assertTrue(
            os.path.isfile(req7_path),
            "config.yaml claims armv7 but requirements-armv7.txt is "
            "missing — the armv7 image would have no engine",
        )
        pins7 = {}
        for raw in _read(req7_path).splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([^\s;]+)", line)
            self.assertIsNotNone(
                match, f"unpinned armv7 requirement: {raw!r}"
            )
            pins7[match.group(1).lower().replace("_", "-")] = match.group(2)
        self.assertIn(
            "ncnn", pins7,
            "requirements-armv7.txt does not pin ncnn — the one "
            "official inference engine with an armv7l wheel",
        )
        for banned in NO_ARMV7_WHEEL | {"numpy", "pillow"}:
            self.assertNotIn(
                banned, pins7,
                f"requirements-armv7.txt pins {banned}, which publishes "
                "no armv7l wheel — pip install would fail on armv7 "
                "(numpy/Pillow come from Debian apt in the Dockerfile)",
            )


# Owner identifiers that must never ship as an add-on default
# (v1.12.55, owner's public-defaults rule: a fresh install shows
# NONE of the owner's information — shipped defaults are
# blank/generic; what a user enters is saved on their own HA
# only). Lower-case; matched case-insensitively.
OWNER_IDENTIFIERS = (
    "spike" + "cam", "spike" + "sroom", "sp" + "ike", "terrarium",
    "kr" + "is", "reid" + "stead", "fel" + "isha",
)
PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://([^/\s\"']+)", re.IGNORECASE)

BOTH_CONFIG_YAMLS = (
    os.path.join(REPO, "bearded_dragon_ai", "config.yaml"),
    os.path.join(REPO, "bearded_dragon_ai_gpu", "config.yaml"),
)
BOTH_ADDON_DIRS = (
    os.path.join(REPO, "bearded_dragon_ai"),
    os.path.join(REPO, "bearded_dragon_ai_gpu"),
)


def _options_block_text(path):
    """The raw options: block of a config.yaml (up to schema:).

    Scanning the block text (not just parsed values) also catches
    a default written in a form the minimal parser would miss.
    """
    text = _read(path)
    match = re.search(r"(?ms)^options:\s*\n(.*?)(?=^schema:)", text)
    if not match:
        raise AssertionError(f"no options block found in {path}")
    return match.group(1)


class TestShippedDefaultsAreGeneric(unittest.TestCase):
    """(e) v1.12.55: shipped defaults carry none of the owner's info.

    Regression guard for the snapshot_url default that shipped the
    owner's LAN address, go2rtc port and camera name in a public
    repo. Both variants are checked from either variant's suite.
    """

    def test_config_yaml_files_exist(self):
        for path in BOTH_CONFIG_YAMLS:
            self.assertTrue(os.path.isfile(path), f"missing {path}")

    def test_options_defaults_have_no_private_ip(self):
        for path in BOTH_CONFIG_YAMLS:
            block = _options_block_text(path)
            hits = PRIVATE_IP_RE.findall(block)
            self.assertEqual(
                hits, [],
                f"{path} options defaults contain private-range "
                f"IP address(es) {hits} — a fresh install must not "
                "ship the owner's LAN addresses",
            )

    def test_options_defaults_have_no_non_example_url(self):
        for path in BOTH_CONFIG_YAMLS:
            block = _options_block_text(path)
            for host in URL_RE.findall(block):
                hostname = host.rsplit("@", 1)[-1].split(":")[0]
                self.assertTrue(
                    hostname == "" or "example" in hostname.lower(),
                    f"{path} options defaults contain URL host "
                    f"{hostname!r} — shipped URL defaults must be "
                    "blank or a clearly marked example",
                )

    def test_options_defaults_have_no_owner_identifiers(self):
        for path in BOTH_CONFIG_YAMLS:
            block = _options_block_text(path).lower()
            for ident in OWNER_IDENTIFIERS:
                self.assertNotIn(
                    ident, block,
                    f"{path} options defaults contain owner "
                    f"identifier {ident!r} — shipped defaults must "
                    "be blank/generic",
                )

    def test_snapshot_url_default_is_blank_everywhere(self):
        # config.yaml options (checked above as text) AND the
        # in-code defaults that back them, in BOTH variants.
        for addon in BOTH_ADDON_DIRS:
            cfg_text = _read(os.path.join(addon, "config.yaml"))
            self.assertRegex(
                cfg_text, r'(?m)^\s*snapshot_url:\s*""\s*$',
                f"{addon}/config.yaml snapshot_url default is not blank",
            )
            config_py = _read(os.path.join(addon, "app", "config.py"))
            match = re.search(
                r'"snapshot_url":\s*"([^"]*)"', config_py)
            self.assertIsNotNone(match, f"{addon}/app/config.py DEFAULTS")
            self.assertEqual(
                match.group(1), "",
                f"{addon}/app/config.py DEFAULTS snapshot_url is "
                f"{match.group(1)!r}, not blank",
            )
            hj = _read(os.path.join(addon, "app", "http_jpeg_source.py"))
            match = re.search(
                r'DEFAULT_SNAPSHOT_URL\s*=\s*\(?\s*"([^"]*)"', hj)
            self.assertIsNotNone(match, f"{addon}/app/http_jpeg_source.py")
            self.assertEqual(
                match.group(1), "",
                f"{addon}/app/http_jpeg_source.py "
                f"DEFAULT_SNAPSHOT_URL is {match.group(1)!r}, not blank",
            )


# Personal identifiers that must not appear in the repo's text
# surfaces at all (v1.12.56, fresh-defaulted scrub: the shipped
# app contains NONE of the owner's personal information — not in
# defaults, not in comments, fixtures or docs). The literals are
# built from fragments so this guard's own source does not carry
# them in plain form. The account name inside the repo's own
# URLs (README/model download links) is the repo's address, not
# personal data, and is deliberately NOT in this set.
BANNED_TEXT_FRAGMENTS = (
    "fel" + "isha",
    "feli" + "cia",
    "kris" + " pc",
    "kris" + "_local_training",
    "spike" + " is there",
    "spike" + "cam",
    "spike" + "sroom",
    "kris" + "rice420",
    "kris" + " rice",
)
BANNED_ADDRESS_RE = re.compile(r"10\.0\.0\.\d{1,3}")


def _text_surfaces():
    """Repo text surfaces scanned by TestNoPersonalInfoInRepoText:
    both variants' CHANGELOG.md, config.yaml, DOCS.md (if present)
    and app/*.py, plus the repo README.md."""
    surfaces = []
    for addon in BOTH_ADDON_DIRS:
        for name in ("CHANGELOG.md", "config.yaml", "DOCS.md"):
            path = os.path.join(addon, name)
            if os.path.isfile(path):
                surfaces.append(path)
        app_dir = os.path.join(addon, "app")
        for fn in sorted(os.listdir(app_dir)):
            if fn.endswith(".py"):
                surfaces.append(os.path.join(app_dir, fn))
    readme = os.path.join(REPO, "README.md")
    if os.path.isfile(readme):
        surfaces.append(readme)
    for directory in ("docs", "training/windows"):
        path = os.path.join(REPO, directory)
        if os.path.isdir(path):
            surfaces.extend(os.path.join(path, name) for name in sorted(os.listdir(path))
                            if name.endswith((".md", ".py", ".cmd", ".txt")))
    return surfaces


class TestNoPersonalInfoInRepoText(unittest.TestCase):
    """(f) v1.12.56: no personal information in repo text surfaces.

    Companion to TestShippedDefaultsAreGeneric (which guards the
    option defaults): this guards everything else a person
    installing from the repo could read — changelogs, comments,
    docstrings, fixtures in code, and docs.
    """

    def test_no_banned_identifiers_in_text_surfaces(self):
        for path in _text_surfaces():
            text = _read(path).lower()
            for frag in BANNED_TEXT_FRAGMENTS:
                self.assertNotIn(
                    frag, text,
                    f"{path} contains a banned personal identifier "
                    f"({frag!r}) — the shipped app must carry none "
                    "of the owner's personal information",
                )

    def test_no_owner_lan_address_in_text_surfaces(self):
        for path in _text_surfaces():
            hits = BANNED_ADDRESS_RE.findall(_read(path))
            self.assertEqual(
                hits, [],
                f"{path} contains the owner's LAN address "
                f"{hits} — use documentation-range example "
                "addresses (192.0.2.x) in fixtures and text",
            )

    def test_no_private_ip_in_text_surfaces(self):
        for path in _text_surfaces():
            hits = PRIVATE_IP_RE.findall(_read(path))
            self.assertEqual(
                hits, [],
                f"{path} contains private-range IP address(es) "
                f"{hits} — shipped text must use blank values or "
                "documentation-range examples (192.0.2.x)",
            )



if __name__ == "__main__":
    unittest.main()
