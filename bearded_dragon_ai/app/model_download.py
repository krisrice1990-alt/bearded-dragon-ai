"""One-tap download of Spike's model — exactly one pinned file
per model version (v1.12.3).

The Teach the AI spot can fetch the model itself, so the
owner never has to copy files onto the box by hand. This module
downloads EXACTLY ONE file, from EXACTLY ONE address, and checks
it against EXACTLY ONE pinned fingerprint before it lands:

    v1: https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx
        SHA-256 147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d
    v3: https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v3.0.0/bearded_dragon_v3.onnx
        SHA-256 e5ec4b0b2652ab82167b928d25de29d7468f63a90ee3a04c04f65a241f0b2aab

There is no user-supplied URL, no filename choice, and no other
host — the address, the destination name, and the fingerprint
are constants here, not inputs. Anything that does not match
the fingerprint is deleted, never installed, so a truncated,
corrupted, or substituted download cannot become the model.

Flow: fetch through an injectable transport (bounded timeout,
bounded size — the real file is 12.1 MB and the cap is 32 MB)
into a temp file inside the model folder, verify the temp
file's SHA-256, then atomically rename it onto
bearded_dragon.onnx. Only after the model verifies is the
labelmap (bearded_dragon.txt, the profile's two class names)
written beside it. Any failure deletes the temp file, writes
nothing else, logs the real reason, and returns ONE honest
message for the page — the specific reason never goes to the
page. Re-running with the verified file already present is a
no-op success (the fingerprint is re-checked, not trusted).

Standard library only. This module is a client for one pinned
download; it opens no listening anything and holds no path to
detection, presence, or control — it writes two files into the
app's own share folder and nothing else.
"""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import urllib.request

log = logging.getLogger("animal_detector.model_download")

#: The downloads this feature will ever make — one pinned
#: file per model version, each from its own versioned
#: release asset. v3 is NEVER written over v1.0.0: it has
#: its own tag (v3.0.0) and its own filename. The v3 model
#: is the Kaggle 640px retrain (12,774,166 bytes, verified
#: 2026-10-25: SHA matches run_summary.json, loads in
#: onnxruntime, classes bearded_dragon/heating_lamp in the
#: same order as v1 — so the one labelmap serves both).
MODEL_URL = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai"
    "/releases/download/v1.0.0/bearded_dragon.onnx"
)
MODEL_FILENAME = "bearded_dragon.onnx"
EXPECTED_SHA256 = (
    "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d"
)
MODEL_V3_URL = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai"
    "/releases/download/v3.0.0/bearded_dragon_v3.onnx"
)
MODEL_V3_FILENAME = "bearded_dragon_v3.onnx"
EXPECTED_V3_SHA256 = (
    "e5ec4b0b2652ab82167b928d25de29d7468f63a90ee3a04c04f65a241f0b2aab"
)

def _model_spec(version: str) -> dict | None:
    """url / filename / fingerprint / release tag, per version.

    Built from the constants above at call time, not at
    import — the fingerprint a download verifies against is
    always the current pin for that version.
    """
    if version == "v1":
        return {"url": MODEL_URL, "filename": MODEL_FILENAME,
                "sha": EXPECTED_SHA256, "version": "v1.0.0"}
    if version == "v3":
        return {"url": MODEL_V3_URL, "filename": MODEL_V3_FILENAME,
                "sha": EXPECTED_V3_SHA256, "version": "v3.0.0"}
    return None

#: The labelmap written beside the model once it verifies —
#: byte-for-byte examples/profile_01_bearded_dragon/labelmap.txt.
#: Versioned (v1.12.0): the ``# version: 1`` header is what the
#: app records as the label-map version in the model provenance
#: (app/detector.py parses it); the two class names are the
#: model's expected classes. One map serves both models — v3
#: was trained on the same two classes in the same order.
LABELMAP_FILENAME = "bearded_dragon.txt"
LABELMAP_CONTENT = ("# version: 1\n"
                    "# label map for Spike's models "
                    "(bearded_dragon v1.0.0 / v3.0.0)\n"
                    "0 bearded_dragon\n1 heating_lamp\n")

#: The model release this download is: v1.0.0. The provenance
#: (app/detector.py) reports it only when the file on disk
#: matches EXPECTED_SHA256 — anything else has no recorded
#: version, never a guessed one.
MODEL_VERSION = "v1.0.0"

#: The v3 release: reported only when the file on disk
#: matches EXPECTED_V3_SHA256 (same rule as v1).
MODEL_V3_VERSION = "v3.0.0"

#: The real asset is 12.1 MB; anything past 32 MB is not it.
MAX_BYTES = 32 * 1024 * 1024
TIMEOUT_SECONDS = 60.0

#: The only failure wording the page ever gets; the specific
#: reason is logged server-side instead.
ERROR_MESSAGE = (
    "Download didn't finish — check the box's internet "
    "and try again."
)
SUCCESS_MESSAGE = "Spike's model is downloaded and fingerprint-checked."
ALREADY_MESSAGE = "Spike's model is already downloaded and checked."


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_transport(url: str, timeout: float, max_bytes: int) -> bytes:
    """GET ``url`` and return its bytes, reading at most
    ``max_bytes + 1`` so an endless or oversized response cannot
    fill memory — the caller rejects anything over the cap.
    Redirects (the release host redirects to asset storage) are
    followed by the standard opener."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "AnimalDetectorPanel/1"})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        chunks = []
        total = 0
        while total <= max_bytes:
            chunk = resp.read(min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    return b"".join(chunks)


class ModelDownloader:
    """Fetches the pinned model into ``model_dir``, verified.

    ``transport`` is injectable for tests, with the same shape
    as the production fetch: (url, timeout, max_bytes) -> bytes,
    raising on any network failure. The expected fingerprint
    and size cap are injectable for the same reason; production
    uses the pinned constants above. ``expected_sha256``, when
    given, overrides the v1 pin only (the existing tests use
    it with a small fake body); v3 always uses its own pin.
    """

    def __init__(self, model_dir: str, transport=None,
                 expected_sha256: str | None = None,
                 max_bytes: int = MAX_BYTES,
                 timeout: float = TIMEOUT_SECONDS):
        self._model_dir = str(model_dir)
        self._transport = transport or _default_transport
        self._expected_sha256 = expected_sha256
        self._max_bytes = int(max_bytes)
        self._timeout = float(timeout)

    @property
    def model_path(self) -> str:
        return os.path.join(self._model_dir, MODEL_FILENAME)

    def model_path_for(self, version: str) -> str:
        """The on-disk path of a version's file."""
        spec = _model_spec(str(version or "v1").strip().lower())
        if spec is None:
            raise ValueError(f"unknown AI model version: {version!r}")
        return os.path.join(self._model_dir, spec["filename"])

    @property
    def labelmap_path(self) -> str:
        return os.path.join(self._model_dir, LABELMAP_FILENAME)

    def download(self, version: str = "v1") -> tuple[bool, str]:
        """Fetch + verify + install, or explain honestly.

        ``version`` is "v1" (default) or "v3" — the pinned
        file for that version, from its own release asset.
        Returns (True, message) when the verified model and its
        labelmap are in place (including the already-present
        no-op), (False, ERROR_MESSAGE) on any failure — with the
        real reason in the log and nothing half-written left
        behind.
        """
        version = str(version or "v1").strip().lower()
        spec = _model_spec(version)
        if spec is None:
            return False, (
                "Unknown AI model version — pick v1 or v3 in "
                "Settings (AI model).")
        expected_sha = self._expected_sha256 if (
            version == "v1" and self._expected_sha256) else spec["sha"]
        target = os.path.join(self._model_dir, spec["filename"])
        try:
            os.makedirs(self._model_dir, exist_ok=True)
        except OSError as exc:
            return self._fail(f"model folder unusable: {exc}")
        if self._verified_present(target, expected_sha):
            # Idempotent: the pinned file is already here and
            # still matches its fingerprint. Only the labelmap
            # may still need writing.
            if not self._ensure_labelmap():
                return self._fail("labelmap could not be written")
            return True, ALREADY_MESSAGE
        try:
            body = self._transport(
                spec["url"], self._timeout, self._max_bytes)
        except Exception as exc:  # any network failure is one story
            return self._fail(f"fetch failed: {exc}")
        if not isinstance(body, (bytes, bytearray)):
            return self._fail(f"fetch returned {type(body).__name__}")
        if len(body) > self._max_bytes:
            return self._fail(
                f"download too large: {len(body)} bytes "
                f"(cap {self._max_bytes})")
        if not self._install(bytes(body), target, expected_sha):
            return self._fail("install failed")
        if not self._ensure_labelmap():
            # The model itself is verified and in place; a later
            # tap takes the idempotent path and retries just the
            # labelmap, so this stays an honest failure.
            return self._fail("labelmap could not be written")
        return True, SUCCESS_MESSAGE

    # -- internals --------------------------------------------------

    def _fail(self, reason: str) -> tuple[bool, str]:
        log.error("model download failed: %s", reason)
        return False, ERROR_MESSAGE

    def _verified_present(self, target: str, expected_sha: str) -> bool:
        try:
            return _sha256_file(target) == expected_sha
        except OSError:
            return False

    def _install(self, body: bytes, target: str,
                 expected_sha: str) -> bool:
        """Temp file in the model folder -> verify -> rename.

        The destination only ever receives bytes whose SHA-256
        has already matched the pinned fingerprint; a mismatch
        deletes the temp file and installs nothing.
        """
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="wb", dir=self._model_dir,
                    prefix=".bearded_dragon.download-",
                    delete=False) as fh:
                tmp_path = fh.name
                fh.write(body)
            if _sha256_file(tmp_path) != expected_sha:
                log.error(
                    "model download failed: fingerprint mismatch "
                    "(the downloaded bytes are not Spike's model)")
                os.remove(tmp_path)
                return False
            os.replace(tmp_path, target)
            return True
        except OSError as exc:
            log.error("model download failed: install: %s", exc)
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            return False

    def _ensure_labelmap(self) -> bool:
        """Write bearded_dragon.txt if it is missing or differs.

        Called ONLY with the verified model in place — the
        labelmap never lands on its own. One map serves both
        models (same two classes, same order).
        """
        try:
            with open(self.labelmap_path, encoding="utf-8") as fh:
                if fh.read() == LABELMAP_CONTENT:
                    return True
        except OSError:
            pass
        try:
            with open(self.labelmap_path, "w", encoding="utf-8") as fh:
                fh.write(LABELMAP_CONTENT)
            return True
        except OSError as exc:
            log.error("model download: labelmap write failed: %s", exc)
            return False
