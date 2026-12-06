"""Release checks for model provisioning.

Two things must hold and neither needs the real model files:

1. ``tools/fetch_models.py`` refuses to install bytes that do not match the
   recorded SHA-256, and reports the failure instead of half-writing a file;
2. the self-test names each missing model rather than printing one opaque
   "model missing" line.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import pytest

from buggu import config, selftest

ROOT = Path(__file__).resolve().parent.parent


def _load_fetch_models():
    path = ROOT / "tools" / "fetch_models.py"
    spec = importlib.util.spec_from_file_location("buggu_fetch_models", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclass() looks the defining module up in sys.modules, so register it
    # before executing; otherwise the decorator sees a None module.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


fetch_models = _load_fetch_models()


# ------------------------------------------------------------------ catalogue
def test_every_catalogue_entry_is_fully_specified() -> None:
    assert fetch_models.MODELS, "catalogue must not be empty"
    for entry in fetch_models.MODELS:
        assert entry.filename.endswith((".onnx", ".tflite", ".task")), entry.filename
        assert entry.url.startswith("https://"), entry.url
        assert len(entry.sha256) == 64, entry.filename
        assert entry.sha256 == entry.sha256.lower()
        assert entry.size and entry.size > 0, entry.filename
        assert entry.purpose.strip(), entry.filename


def test_catalogue_has_no_duplicate_targets() -> None:
    names = [entry.filename for entry in fetch_models.MODELS]
    assert len(names) == len(set(names))


def test_whisper_digest_is_a_real_sha256() -> None:
    assert len(fetch_models.WHISPER_SHA256) == 64
    int(fetch_models.WHISPER_SHA256, 16)  # raises if not hex
    assert fetch_models.WHISPER_SIZE > 100_000_000


# ------------------------------------------------------------- verification
def test_verify_file_reports_missing(tmp_path: Path) -> None:
    spec = fetch_models.MODELS[0]
    ok, message = fetch_models.verify_file(tmp_path / spec.filename, spec)
    assert ok is False
    assert "missing" in message


def test_verify_file_rejects_wrong_bytes(tmp_path: Path) -> None:
    spec = fetch_models.MODELS[0]
    target = tmp_path / spec.filename
    target.write_bytes(b"not the model")
    ok, message = fetch_models.verify_file(target, spec)
    assert ok is False
    assert "sha256 mismatch" in message


def test_verify_file_accepts_matching_bytes(tmp_path: Path) -> None:
    spec = fetch_models.ModelSpec(
        filename="tiny.bin", url="https://example.invalid/tiny.bin",
        sha256=fetch_models.sha256_of_bytes(b"abc"), size=3, purpose="test",
    )
    target = tmp_path / "tiny.bin"
    target.write_bytes(b"abc")
    ok, message = fetch_models.verify_file(target, spec)
    assert ok is True
    assert "ok" in message


# -------------------------------------------------------------- fetch failure
def test_fetch_one_install_nothing_on_digest_mismatch(tmp_path: Path, monkeypatch) -> None:
    """A server that returns the wrong bytes must not produce a usable file."""
    spec = fetch_models.ModelSpec(
        filename="bad.onnx", url="https://example.invalid/bad.onnx",
        sha256="0" * 64, size=None, purpose="deliberately wrong",
    )

    def fake_download(url: str, dest: Path) -> None:
        dest.write_bytes(b"corrupted response")

    monkeypatch.setattr(fetch_models, "_download_to", fake_download)
    assert fetch_models.fetch_one(spec, tmp_path, force=True) is False
    assert not (tmp_path / "bad.onnx").exists(), "failed file must not be installed"
    assert not list(tmp_path.glob("*.part")), "no temp leftovers"


def test_fetch_one_rejects_truncated_download(tmp_path: Path, monkeypatch) -> None:
    payload = b"x" * 10
    spec = fetch_models.ModelSpec(
        filename="short.onnx", url="https://example.invalid/short.onnx",
        sha256=fetch_models.sha256_of_bytes(payload), size=11, purpose="size check",
    )

    def fake_download(url: str, dest: Path) -> None:
        dest.write_bytes(payload)

    monkeypatch.setattr(fetch_models, "_download_to", fake_download)
    assert fetch_models.fetch_one(spec, tmp_path, force=True) is False
    assert not (tmp_path / "short.onnx").exists()


# ---------------------------------------------------------------- selftest
def test_selftest_model_list_covers_the_shipped_config() -> None:
    names = {name for name, _ in selftest._required_models()}
    assert "Silero VAD" in names
    for expected in ("face_landmarker", "efficientdet_lite0", "hand_landmarker"):
        assert expected in names
    assert any("YOLOX" in n for n in names)
    assert any("WeSpeaker" in n for n in names)


def test_selftest_reports_each_missing_model_by_name(tmp_path: Path, monkeypatch) -> None:
    missing_dir = tmp_path / "empty-models"
    missing_dir.mkdir()
    fake = [(name, missing_dir / path.name) for name, path in selftest._required_models()]
    monkeypatch.setattr(selftest, "_required_models", lambda: fake)

    required, optional = selftest._missing_models()
    labels = " ".join(required + optional)
    assert "Silero VAD" in labels
    assert "hand_landmarker" in labels
    assert "WeSpeaker" in labels
    # Silero is the only one that stops the audio pipeline outright.
    assert required == ["Silero VAD (silero_vad.onnx)"]


def test_selftest_missing_models_are_empty_when_all_paths_exist(tmp_path: Path, monkeypatch) -> None:
    present = [(name, tmp_path / path.name) for name, path in selftest._required_models()]
    for _, path in present:
        path.write_bytes(b"stub")
    monkeypatch.setattr(selftest, "_required_models", lambda: present)
    assert selftest._missing_models() == ([], [])
