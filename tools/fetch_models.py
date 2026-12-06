"""Download and verify every model Buggu needs.

Run this once after ``pip install -r requirements.txt``:

    python tools/fetch_models.py            # download anything missing
    python tools/fetch_models.py --check    # verify what is on disk, download nothing
    python tools/fetch_models.py --force    # re-download even if the file is valid

Every file is verified by SHA-256 against the digest recorded in this module.
The digest is what makes the download trustworthy: a truncated file, a captive
portal HTML page, an MITM proxy, or an upstream model that silently changed all
fail loudly here instead of surfacing later as a weird runtime error.

The five weight files land in ``data/models/`` (gitignored). The offline wake
word uses ``faster-whisper base.en``, which is *not* a single file: it lives in
the Hugging Face cache with a layout only ``faster_whisper`` knows. So that one
is fetched through ``faster_whisper.utils.download_model`` and then verified by
the same SHA-256 rule on its ``model.bin``.

Nothing here is imported by the app at runtime — it is a setup/ops tool.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = ROOT / "data" / "models"

# faster-whisper's CTranslate2 build of OpenAI's Whisper ``base.en``. The digest
# is the Git-LFS SHA-256 published by the Hugging Face API for model.bin, not a
# hash of the LFS pointer file.
WHISPER_MODEL_NAME = "base.en"
WHISPER_FILE = "model.bin"
WHISPER_SHA256 = "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef"
WHISPER_SIZE = 145_216_508


@dataclass(frozen=True)
class ModelSpec:
    """One downloadable file: where it comes from, what it must hash to."""

    filename: str
    url: str
    sha256: str
    size: Optional[int]
    purpose: str


# ---------------------------------------------------------------------------
# Verified catalogue. Every URL returns HTTP 200 and every digest matches the
# upstream bytes; see docs/PREREQUISITES.md for how each was confirmed.
# ---------------------------------------------------------------------------
MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        filename="silero_vad.onnx",
        url="https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx",
        sha256="f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
        size=2_204_103,
        purpose="voice activity detection + wake-phrase boundaries",
    ),
    ModelSpec(
        filename="face_landmarker.task",
        url=(
            "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
            "face_landmarker/float16/1/face_landmarker.task"
        ),
        sha256="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
        size=3_758_596,
        purpose="face landmarks for avatar / attention tracking",
    ),
    ModelSpec(
        filename="hand_landmarker.task",
        url=(
            "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
            "hand_landmarker/float16/1/hand_landmarker.task"
        ),
        sha256="fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1",
        size=7_819_105,
        purpose="hand landmarks (Study Mode gesture path)",
    ),
    ModelSpec(
        # The int8 variant is the one the shipped config expects. The float32
        # and float16 builds of efficientdet_lite0 are *different* files with
        # different digests; the int8 one is 4,602,795 bytes.
        filename="efficientdet_lite0.tflite",
        url=(
            "https://storage.googleapis.com/mediapipe-models/object_detector/"
            "efficientdet_lite0/int8/1/efficientdet_lite0.tflite"
        ),
        sha256="0720bf247bd76e6594ea28fa9c6f7c5242be774818997dbbeffc4da460c723bb",
        size=4_602_795,
        purpose="MediaPipe object detector (phone/book fallback)",
    ),
    ModelSpec(
        filename="yolox_nano.onnx",
        url=(
            "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/"
            "0.1.1rc0/yolox_nano.onnx"
        ),
        sha256="c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d",
        size=3_659_407,
        purpose="Study Mode phone detector (default ONNX backend)",
    ),
    ModelSpec(
        filename="wespeaker_resnet34.onnx",
        url=(
            "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/"
            "resolve/main/voxceleb_resnet34_LM.onnx"
        ),
        sha256="7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068",
        size=26_530_309,
        purpose="speaker verification embeddings (256-d)",
    ),
)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def human(n: Optional[int]) -> str:
    if not n:
        return "?"
    mb = n / (1024 * 1024)
    return f"{mb:.1f} MB"


def verify_file(path: Path, spec: ModelSpec) -> tuple[bool, str]:
    """Return (ok, message). Never downloads."""
    if not path.exists():
        return False, "missing"
    actual = sha256_of(path)
    if actual != spec.sha256:
        return False, (
            f"sha256 mismatch: expected {spec.sha256[:16]}… got {actual[:16]}… "
            f"({path.stat().st_size} bytes; delete it and re-run)"
        )
    return True, f"ok ({human(path.stat().st_size)})"


def _download_to(url: str, dest_tmp: Path) -> None:
    """Stream ``url`` into ``dest_tmp``, following redirects like a browser."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "buggu-fetch-models/1.0 (+local setup tool)"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            total = response.headers.get("Content-Length")
            total_n = int(total) if total and total.isdigit() else None
            with dest_tmp.open("wb") as fh:
                done = 0
                next_mark = 10
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if total_n:
                        pct = 100.0 * done / total_n
                        if pct >= next_mark:
                            print(f"    {min(next_mark, 100):3d}%  {human(done)} / {human(total_n)}")
                            next_mark += 10
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} {exc.reason} for {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"network error for {url}: {exc.reason}. Check the connection/proxy, "
            f"then re-run. Nothing was written."
        ) from exc


def fetch_one(spec: ModelSpec, models_dir: Path, force: bool) -> bool:
    """Download+verify a single file. Returns True on success."""
    dest = models_dir / spec.filename
    print(f"\n[{spec.filename}]  {spec.purpose}")
    print(f"  source: {spec.url}")

    if dest.exists() and not force:
        ok, message = verify_file(dest, spec)
        if ok:
            print(f"  already present, {message}")
            return True
        print(f"  present but unusable ({message}); re-downloading")

    models_dir.mkdir(parents=True, exist_ok=True)
    # Download beside the target, then move into place only after verification,
    # so an interrupted run can never leave a half-valid model behind.
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{spec.filename}.", suffix=".part", dir=models_dir)
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        _download_to(spec.url, tmp_path)
        size = tmp_path.stat().st_size
        if spec.size and size != spec.size:
            raise RuntimeError(
                f"size mismatch: expected {spec.size} bytes, got {size}. "
                f"The download was truncated or the server returned an error page."
            )
        actual = sha256_of(tmp_path)
        if actual != spec.sha256:
            raise RuntimeError(
                f"sha256 mismatch.\n"
                f"    expected: {spec.sha256}\n"
                f"    actual:   {actual}\n"
                f"    The bytes are not the model this project was tested with. "
                f"Refusing to install it. Check the source URL before retrying."
            )
        os.replace(tmp_path, dest)
        print(f"  verified + installed ({human(size)})")
        return True
    except Exception as exc:  # noqa: BLE001 - reported, then surfaced to the caller
        tmp_path.unlink(missing_ok=True)
        print(f"  FAILED: {exc}", file=sys.stderr)
        return False


def whisper_cache_dir() -> Optional[Path]:
    """Best-effort location of the HF cache entry, for verification only."""
    try:
        from faster_whisper.utils import download_model

        return Path(download_model(WHISPER_MODEL_NAME, local_files_only=True))
    except Exception:  # noqa: BLE001 - absent model is an answer, not an error
        return None


def fetch_whisper(force: bool) -> bool:
    print(f"\n[faster-whisper {WHISPER_MODEL_NAME}]  offline wake word")
    print("  source: https://huggingface.co/Systran/faster-whisper-base.en")

    try:
        from faster_whisper.utils import download_model
    except ImportError:
        print(
            "  FAILED: faster-whisper is not installed. Run:\n"
            "    pip install -r requirements.txt",
            file=sys.stderr,
        )
        return False

    cached = whisper_cache_dir()
    if cached and not force:
        model_bin = cached / WHISPER_FILE
        if model_bin.exists() and sha256_of(model_bin) == WHISPER_SHA256:
            print(f"  already present, ok ({human(model_bin.stat().st_size)})")
            return True
        if model_bin.exists():
            print("  cached copy failed verification; re-downloading")

    try:
        snapshot = Path(download_model(WHISPER_MODEL_NAME, force_download=force))
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: could not download from Hugging Face: {exc}", file=sys.stderr)
        return False

    model_bin = snapshot / WHISPER_FILE
    if not model_bin.exists():
        print(f"  FAILED: download finished but {WHISPER_FILE} is not in {snapshot}", file=sys.stderr)
        return False
    actual = sha256_of(model_bin)
    if actual != WHISPER_SHA256:
        print(
            f"  FAILED: sha256 mismatch for {model_bin}\n"
            f"    expected: {WHISPER_SHA256}\n"
            f"    actual:   {actual}",
            file=sys.stderr,
        )
        return False
    print(f"  verified + installed ({human(model_bin.stat().st_size)}) at {snapshot}")
    return True


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Download and SHA-256 verify the models Buggu needs.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify only; never touch the network",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-download even when the local file already verifies",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_MODELS_DIR,
        help=f"model directory (default: {DEFAULT_MODELS_DIR})",
    )
    parser.add_argument(
        "--skip-whisper",
        action="store_true",
        help="do not touch the faster-whisper HF cache",
    )
    args = parser.parse_args(argv)

    if args.check and args.force:
        parser.error("--check and --force are mutually exclusive")

    models_dir = args.dir.resolve()
    print(f"Model directory: {models_dir}")

    failures: list[str] = []
    missing: list[str] = []

    for spec in MODELS:
        dest = models_dir / spec.filename
        if args.check:
            ok, message = verify_file(dest, spec)
            print(f"[{spec.filename}]  {'OK  ' if ok else 'FAIL'}  {message}")
            if not ok:
                missing.append(spec.filename)
            continue
        if not fetch_one(spec, models_dir, force=args.force):
            failures.append(spec.filename)

    if not args.skip_whisper:
        if args.check:
            cached = whisper_cache_dir()
            model_bin = (cached / WHISPER_FILE) if cached else None
            if model_bin and model_bin.exists():
                actual = sha256_of(model_bin)
                ok = actual == WHISPER_SHA256
                print(f"[faster-whisper {WHISPER_MODEL_NAME}]  {'OK  ' if ok else 'FAIL'}  {model_bin}")
                if not ok:
                    missing.append(f"faster-whisper {WHISPER_MODEL_NAME}")
            else:
                print(
                    f"[faster-whisper {WHISPER_MODEL_NAME}]  FAIL  not in the HF cache "
                    f"(wake word will fall back to the hotkey)"
                )
                missing.append(f"faster-whisper {WHISPER_MODEL_NAME}")
        elif not fetch_whisper(force=args.force):
            failures.append(f"faster-whisper {WHISPER_MODEL_NAME}")

    print("\n" + "=" * 70)
    if args.check:
        if missing:
            print(f"{len(missing)} model(s) missing or invalid:")
            for name in missing:
                print(f"  - {name}")
            print("\nFix with:  python tools/fetch_models.py")
            return 1
        print("All models present and SHA-256 verified.")
        return 0

    if failures:
        print(f"{len(failures)} download(s) failed:")
        for name in failures:
            print(f"  - {name}")
        print("\nRe-run the command; files that already verify are skipped.")
        return 1
    print("All models downloaded and SHA-256 verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
