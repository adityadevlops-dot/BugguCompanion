"""Central configuration for Buggu event-driven architecture."""

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ASSETS_DIR = BASE_DIR / "assets"
DATA_DIR = BASE_DIR / "data"
MODELS_DIR = DATA_DIR / "models"
LOGS_DIR = Path(os.getenv("BUGGU_LOGS_DIR") or (BASE_DIR / "logs"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "buggu_memory.db"
STATE_LOG_PATH = LOGS_DIR / "buggu_debug.log"
AVATAR_PATH = ASSETS_DIR / "buggu_avatar.png"
SILERO_VAD_PATH = MODELS_DIR / "silero_vad.onnx"
FACE_LANDMARKER_PATH = MODELS_DIR / "face_landmarker.task"
EFFICIENTDET_LITE0_PATH = MODELS_DIR / "efficientdet_lite0.tflite"
HAND_LANDMARKER_PATH = MODELS_DIR / "hand_landmarker.task"
PORCUPINE_PPN_PATH = MODELS_DIR / "hey_buggu_windows.ppn"

# Pluggable Study Mode vision object detector backend:
#   "mediapipe"   -> EfficientDet-Lite0 TFLite (Apache-2.0)
#   "onnx_yolox"  -> YOLOX-nano ONNX via onnxruntime (Apache-2.0)
#   "onnx_yolov8" -> YOLOv8n ONNX via onnxruntime (AGPL-3.0)
#
# Phase 5 measured both shipped backends on 17 visually verified photos through
# the real 480x360 production crop (docs/PHASE_5_REPORT.md).  YOLOX-nano scored
# recall 1.00 / precision 1.00 at ~20 ms; EfficientDet-Lite0 scored 0.62 / 0.83
# at ~68 ms.  So YOLOX is the default *when its model file is present*, and
# MediaPipe is the fallback when it is not (fresh checkout, no download) — the
# detector also falls back at runtime, this just picks the intended default.
VISION_ONNX_MODEL_PATH = (
    os.getenv("BUGGU_VISION_ONNX_MODEL", "").strip() or str(MODELS_DIR / "yolox_nano.onnx")
)
_DEFAULT_VISION_BACKEND = "onnx_yolox" if Path(VISION_ONNX_MODEL_PATH).exists() else "mediapipe"
VISION_OBJECT_BACKEND = os.getenv(
    "BUGGU_VISION_OBJECT_BACKEND", _DEFAULT_VISION_BACKEND
).strip().lower()

# Detect Brave Browser executable on Windows
_BRAVE_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
    Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
    Path(r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"),
]
BRAVE_PATH = next((str(p) for p in _BRAVE_CANDIDATES if p.exists()), "")

# API Keys (resolved from Windows Credential Manager first via secrets_mgr, fallback to env)
def resolve_api_key(name: str) -> str:
    """Resolve an API key from the credential store, then the environment.

    Phase 7: ``stt``, ``llm_router`` and ``tts_out`` read ``os.getenv`` directly,
    which silently stopped resolving once the plaintext `.env` copy was removed —
    the key was in Credential Manager but those modules never looked there.  Every
    key read goes through this one function so that cannot drift again.
    """
    try:
        import keyring

        val = keyring.get_password("BugguAI", name)
        if val:
            return val.strip()
    except Exception:
        pass
    return os.getenv(name, "").strip()


def _load_key(name: str) -> str:
    return resolve_api_key(name)


GROQ_API_KEY = _load_key("GROQ_API_KEY")
DEEPGRAM_API_KEY = _load_key("DEEPGRAM_API_KEY")
GEMINI_API_KEY = _load_key("GEMINI_API_KEY")
PICOVOICE_ACCESS_KEY = _load_key("PICOVOICE_ACCESS_KEY")

# Persona & Models
USER_NAME = os.getenv("BUGGU_USER_NAME", "Aditya").strip() or "Aditya"
BUGGU_VOICE = os.getenv("BUGGU_VOICE", "en-IN-NeerjaExpressiveNeural").strip()
GROQ_CHAT_MODEL = "openai/gpt-oss-120b"
GROQ_STT_MODEL = "whisper-large-v3-turbo"
GROQ_STT_FALLBACK_MODEL = "whisper-large-v3"
GROQ_VISION_MODEL = "openai/gpt-oss-120b"

# Audio & DSP Pipeline (16 kHz mono, 32 ms = 512 samples)
SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
FRAME_MS = 32
PRE_ROLL_MS = 2000
END_SILENCE_MS = 450
MIN_SPEECH_MS = 220
SILERO_THRESHOLD = 0.62
BARGE_IN_THRESHOLD = 0.92
ENABLE_VAD_BARGE_IN = False

# Wake Words (kept only for stripping the wake word out of a transcript that
# Porcupine already gated; this is NOT a cloud-STT wake path any more).
WAKE_WORDS = ("buggu", "hey buggu", "hi buggu", "hello buggu")

# --- Phase 1/10: Local wake gate ---
# Ladder: Porcupine (if a Picovoice key + .ppn exist) -> offline Whisper keyword
# -> Win32 hotkey.  All three are local; none of them sends audio anywhere.
ENABLE_WAKE_GATE = os.getenv("BUGGU_ENABLE_WAKE_GATE", "true").strip().lower() in ("1", "true", "yes")
WAKE_ENGINE = (os.getenv("BUGGU_WAKE_ENGINE", "auto") or "auto").strip().lower()
# Offline Whisper wake gate.  Whisper decodes a whole phrase (Silero decides the
# boundaries), so the knob that matters is how much trailing quiet makes a phrase
# "finished".
WAKE_WHISPER_MODEL = os.getenv("BUGGU_WAKE_WHISPER_MODEL", "base.en").strip() or "base.en"
# 0.55 s keeps "Hey Buggu" together without adding much lag.
WAKE_WHISPER_SILENCE_END_SEC = float(os.getenv("BUGGU_WAKE_WHISPER_SILENCE_END_SEC", "0.55"))

# Encoder threads for one wake decode.  0 = let faster-whisper decide (the
# default, and what the app has always used).  This is the one MEASURED lever
# that changes the cost profile on this laptop (base.en int8, 3 s window):
#
#   threads   wall      cpu      (docs/WAKE_GATE_MEASUREMENTS.json)
#     1       1408 ms   1594 ms
#     2        919 ms   2031 ms
#     3        745 ms   2172 ms
#     4        627 ms   2516 ms
#
# Fewer threads = less total CPU but a slower answer, so this is a trade-off and
# not a free win.  Default stays 0 (auto) so wake latency does not regress
# silently.  Note what does NOT help: decoding less audio per segment, because
# Whisper pads every input to a 30 s window and one decode costs the same for
# 0.5 s as for 31 s of audio.
WAKE_WHISPER_CPU_THREADS = max(0, int(os.getenv("BUGGU_WAKE_CPU_THREADS", "0") or 0))
WAKE_SENSITIVITY_AWAKE = float(os.getenv("BUGGU_WAKE_SENS_AWAKE", "0.55"))
WAKE_SENSITIVITY_SLEEPING = float(os.getenv("BUGGU_WAKE_SENS_SLEEPING", "0.60"))
WAKE_PRE_ROLL_MS = int(os.getenv("BUGGU_WAKE_PRE_ROLL_MS", "1500"))
WAKE_ARM_WINDOW_SEC = float(os.getenv("BUGGU_WAKE_ARM_WINDOW_SEC", "8.0"))
WAKE_DEGRADED_LOG_INTERVAL_SEC = 300.0
WAKE_HOTKEY = (
    os.getenv("BUGGU_WAKE_HOTKEY")
    or os.getenv("WAKE_HOTKEY")
    or "ctrl+alt+space"
).strip() or "ctrl+alt+space"
ENABLE_HOTKEY_WAKE = os.getenv("BUGGU_ENABLE_HOTKEY_WAKE", "true").strip().lower() in ("1", "true", "yes")
HOTKEY_ALWAYS = os.getenv("BUGGU_HOTKEY_ALWAYS", "false").strip().lower() in ("1", "true", "yes")

# Cloud-audio budget guard (Phase 1): after this many seconds in a rolling
# hour, Buggu goes quiet (wake word only, no FOLLOWUP) and warns once.
ENABLE_CLOUD_BUDGET_GUARD = os.getenv("BUGGU_ENABLE_CLOUD_BUDGET_GUARD", "true").strip().lower() in ("1", "true", "yes")
CLOUD_AUDIO_BUDGET_SEC_PER_HOUR = float(os.getenv("BUGGU_CLOUD_AUDIO_BUDGET_SEC_PER_HOUR", "600"))
CLOUD_BUDGET_WINDOW_SEC = 3600.0

# State Machine Timeouts (seconds)
LISTENING_TIMEOUT_SEC = 15.0
THINKING_TIMEOUT_SEC = 35.0
SPEAKING_MAX_TIMEOUT_SEC = 30.0
FOLLOWUP_TIMEOUT_SEC = 14.0
FOLLOWUP_MEDIA_TIMEOUT_SEC = 4.0
FOLLOWUP_ACTIVE_SEC = float(os.getenv("BUGGU_FOLLOWUP_ACTIVE_SEC", "8.0"))
PAUSE_OTHER_MEDIA = True
WATCHDOG_AUDIO_STALL_SEC = 2.5

# Phase 2/3: Ducking, AEC3, Coherence Gate, and Speaker Verification
DUCK_VOLUME_LEVEL = 0.18
ENABLE_COHERENCE_GATE = True
LOOPBACK_COHERENCE_THRESHOLD = 0.55
ENABLE_AEC3 = os.getenv("BUGGU_ENABLE_AEC3", "true").strip().lower() in ("1", "true", "yes")
ENABLE_SPEAKER_VERIFY = os.getenv("BUGGU_ENABLE_SPEAKER_VERIFY", "false").strip().lower() in ("1", "true", "yes")
# Phase 2: cosine threshold on WeSpeaker embeddings. Same speaker across
# different sentences measured ~0.84; a different voice ~0.20. 0.62 sits well
# clear of both, so genuine speech is not rejected and strangers are.
SPEAKER_VERIFY_THRESHOLD = float(os.getenv("BUGGU_SPEAKER_THRESHOLD", "0.62"))
# Phase 2: an utterance must contain at least this fraction of Silero speech
# frames before its embedding is trusted.  Noise, digital silence and AEC echo
# residual all embed to a "generic" vector that correlates with itself (~0.5),
# which would let a silent clip pass verification.  Measured: real speech
# 0.74-0.89, noise/silence/echo-residual 0.00.
SPEAKER_MIN_SPEECH_RATIO = float(os.getenv("BUGGU_SPEAKER_MIN_SPEECH_RATIO", "0.08"))
# Phase 2: minimum duration before an utterance may *replace* the voiceprint.
# A short mistaken enrolment must never overwrite a good print.
RE_ENROLL_MIN_SEC = float(os.getenv("BUGGU_REENROLL_MIN_SEC", "2.0"))

# Phase 3: Brave CDP, YouTube API, and Safe File Roots
BRAVE_CDP_PORT = 9222
BRAVE_CDP_PROFILE_DIR = DATA_DIR / "brave_cdp_profile"
BRAVE_CDP_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()

# Directories `read_file` / `find_files` / `delete_file` may touch. Everything is
# a Windows known-folder lookup or user-home-derived — never a hardcoded user
# path, so the project can move between machines and out of OneDrive without
# changing which directories are allowed.
ALLOWED_FILE_ROOTS = [
    Path.home() / "Desktop",
    Path.home() / "Documents",
    Path.home() / "Downloads",
    Path.home() / "Pictures",
    Path.home() / "Videos",
    # Agent scratch workspace. Kept because the shipped config allowed it; the
    # path is derived from the user profile instead of naming one person.
    Path.home() / ".gemini" / "antigravity" / "scratch",
]

# Proactive, Vision & Screen Safety Settings
STUDY_STRICT_ENFORCE_ACTION = os.getenv("BUGGU_STUDY_STRICT_ENFORCE", "false").strip().lower() in ("1", "true", "yes")
# Focus music is a real side effect (launches Spotify/YouTube).  Off by default so
# tests and dry runs never start playback; re-enable with BUGGU_FOCUS_MUSIC=1.
ENABLE_FOCUS_MUSIC = os.getenv("BUGGU_FOCUS_MUSIC", "false").strip().lower() in ("1", "true", "yes")
DROWSY_SECONDS_THRESHOLD = 4.0
REMINDER_CHECK_INTERVAL_SEC = 30
TASK_NUDGE_INTERVAL_MIN = 25
DISTRACTION_APPS = ("instagram", "youtube shorts", "netflix", "prime video")
SENSITIVE_SCREEN_KEYWORDS = (
    "bank", "hdfc", "icici", "sbi", "axis", "upi", "paytm", "phonepe",
    "1password", "bitwarden", "keepass", "lastpass", "incognito", "inprivate",
    "password", "vault",
)
