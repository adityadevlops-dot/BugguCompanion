"""Porcupine local wake gate.

Runs entirely on the laptop: no audio leaves the machine until a keyword event
fires.  The gate is deliberately tiny so it can be injected into the DSP
segmenter for deterministic unit tests.
"""

from pathlib import Path
from typing import Optional

import numpy as np

from ..events import LOG


class PorcupineGate:
    """Thin, fail-soft wrapper around ``pvporcupine``.

    ``available`` is False when the AccessKey or the .ppn model is missing, or
    when Picovoice fails to initialise.  The orchestrator then falls back to
    the hotkey ladder; it must never fall back to cloud-STT wake detection.
    """

    def __init__(
        self,
        access_key: str,
        ppn_path: str | Path,
        sensitivity_awake: float = 0.55,
        sensitivity_sleeping: float = 0.60,
    ) -> None:
        self.error: str = ""
        self._porcupine = None
        self._ppn_path = Path(ppn_path)
        self._sensitivity_awake = float(sensitivity_awake)
        self._sensitivity_sleeping = float(sensitivity_sleeping)
        self._mode = "awake"
        self._current_sensitivity: Optional[float] = None

        if not access_key:
            self.error = "missing_access_key"
            LOG.warning("Wake gate: PICOVOICE_ACCESS_KEY missing; Porcupine unavailable.")
            return
        if not self._ppn_path.exists():
            self.error = "missing_ppn"
            LOG.warning(f"Wake gate: keyword file missing at {self._ppn_path}; Porcupine unavailable.")
            return

        try:
            import pvporcupine

            self._porcupine = pvporcupine.create(
                access_key=access_key,
                keyword_paths=[str(self._ppn_path)],
                sensitivities=[self._sensitivity_awake],
            )
            self._current_sensitivity = self._sensitivity_awake
            LOG.info(
                "Wake gate: Porcupine active (frame_length=%s, sample_rate=%s, awake=%.2f, sleeping=%.2f).",
                getattr(self._porcupine, "frame_length", "?"),
                getattr(self._porcupine, "sample_rate", "?"),
                self._sensitivity_awake,
                self._sensitivity_sleeping,
            )
        except Exception as exc:  # noqa: BLE001 - fail soft, never crash startup
            self.error = f"init_error:{type(exc).__name__}"
            LOG.error(f"Wake gate: Porcupine init failed ({exc}); hotkey fallback only.")

    @property
    def available(self) -> bool:
        return self._porcupine is not None

    @property
    def engine_name(self) -> str:
        return "porcupine"

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Switch between ``awake`` and ``sleeping`` sensitivities."""
        mode = "sleeping" if str(mode).lower() == "sleeping" else "awake"
        if mode == self._mode:
            return
        self._mode = mode
        target = self._sensitivity_sleeping if mode == "sleeping" else self._sensitivity_awake
        if self._porcupine is None or target == self._current_sensitivity:
            return
        try:
            self._porcupine.set_sensitivities([target])
            self._current_sensitivity = target
            LOG.info(f"Wake gate: sensitivity -> {target:.2f} ({mode}).")
        except Exception as exc:  # noqa: BLE001 - some builds lack set_sensitivities
            LOG.warning(f"Wake gate: could not change sensitivity to {target:.2f}: {exc}")

    def process(self, frame_float32: np.ndarray) -> bool:
        """Return True when the wake keyword is detected in this 32 ms frame."""
        if self._porcupine is None:
            return False
        pcm16 = np.clip(frame_float32 * 32767.0, -32768, 32767).astype(np.int16)
        expected = int(getattr(self._porcupine, "frame_length", len(pcm16)))
        if len(pcm16) != expected:
            if len(pcm16) < expected:
                pcm16 = np.pad(pcm16, (0, expected - len(pcm16)))
            else:
                pcm16 = pcm16[:expected]
        try:
            return int(self._porcupine.process(pcm16)) >= 0
        except Exception as exc:  # noqa: BLE001 - never kill the DSP thread
            LOG.warning(f"Wake gate: process error ({exc}); disabling gate.")
            self.error = f"process_error:{type(exc).__name__}"
            self.close()
            return False

    def close(self) -> None:
        if self._porcupine is not None:
            try:
                self._porcupine.delete()
            except Exception:
                pass
            self._porcupine = None
