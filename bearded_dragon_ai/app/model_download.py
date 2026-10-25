"""One-tap download of Spike's model — exactly one pinned file.

The Teach the AI spot can fetch profile #1's model itself, so the
owner never has to copy files onto the box by hand. This module
downloads EXACTLY ONE file, from EXACTLY ONE address, and checks
it against EXACTLY ONE pinned fingerprint before it lands:

    https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx
    SHA-256 147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d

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

#: The one and only download this feature will ever make.
MODEL_URL = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai"
    "/releases/download/v1.0.0/bearded_dragon.onnx"
)
MODEL_FILENAME = "bearded_dragon.onnx"
EXPECTED_SHA256 = (
    "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d"
)

#: The labelmap written beside the model once it verifies —
#: byte-for-byte examples/profile_01_bearded_dragon/labelmap.txt.
#: Versioned (v1.12.0): the ``# version: 1`` header is what the
#: app records as the label-map version in the model provenance
#: (app/detector.py parses it); the two class names are the
#: model's expected classes.
LABELMAP_FILENAME = "bearded_dragon.txt"
LABELMAP_CONTENT = ("# version: 1\n"
                    "# label map for bearded_dragon.onnx v1.0.0\n"
                    "0 bearded_dragon\n1 heating_lamp\n")

#: The model release this download is: v1.0.0. The provenance
#: (app/detector.py) reports it only when the file on disk
#: matches EXPECTED_SHA256 — anything else has no recorded
#: version, never a guessed one.
MODEL_VERSION = "v1.0.0"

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
    uses the pinned constants above.
    """

    def __init__(self, model_dir: str, transport=None,
                 expected_sha256: str = EXPECTED_SHA256,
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

    @property
    def labelmap_path(self) -> str:
        return os.path.join(self._model_dir, LABELMAP_FILENAME)

    def download(self) -> tuple[bool, str]:
        """Fetch + verify + install, or explain honestly.

        Returns (True, message) when the verified model and its
        labelmap are in place (including the already-present
        no-op), (False, ERROR_MESSAGE) on any failure — with the
        real reason in the log and nothing half-written left
        behind.
        """
        try:
            os.makedirs(self._model_dir, exist_ok=True)
        except OSError as exc:
            return self._fail(f"model folder unusable: {exc}")
        if self._verified_present():
            # Idempotent: the pinned file is already here and
            # still matches its fingerprint. Only the labelmap
            # may still need writing.
            if not self._ensure_labelmap():
                return self._fail("labelmap could not be written")
            return True, ALREADY_MESSAGE
        try:
            body = self._transport(
                MODEL_URL, self._timeout, self._max_bytes)
        except Exception as exc:  # any network failure is one story
            return self._fail(f"fetch failed: {exc}")
        if not isinstance(body, (bytes, bytearray)):
            return self._fail(f"fetch returned {type(body).__name__}")
        if len(body) > self._max_bytes:
            return self._fail(
                f"download too large: {len(body)} bytes "
                f"(cap {self._max_bytes})")
        if not self._install(bytes(body)):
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

    def _verified_present(self) -> bool:
        try:
            return _sha256_file(self.model_path) == self._expected_sha256
        except OSError:
            return False

    def _install(self, body: bytes) -> bool:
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
            if _sha256_file(tmp_path) != self._expected_sha256:
                log.error(
                    "model download failed: fingerprint mismatch "
                    "(the downloaded bytes are not Spike's model)")
                os.remove(tmp_path)
                return False
            os.replace(tmp_path, self.model_path)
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
        labelmap never lands on its own.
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
