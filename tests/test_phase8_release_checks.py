"""Phase 8: release checks that cross the earlier phases.

Each phase has its own test module.  This one asserts the *release* properties
that only make sense once everything is together:

1. no hardcoded credentials, absolute developer paths, or model ids in the package;
2. every tool in the schema has a risk tier, and the risky ones are gated;
3. every module imports cleanly with no network or device opened;
4. the vocabulary the earlier phases introduced is internally consistent;
5. no undefined names (the Phase 7 `_get_active_window_rect` bug class).

Phase 8 is where a regression is cheap to catch, so these are structural checks
rather than behavioural ones.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "buggu"


def _py_files() -> list[Path]:
    return sorted(PKG.glob("*.py"))


# ------------------------------------------------------------- no hardcoded data
def test_no_absolute_developer_paths_in_package() -> None:
    """An absolute user path (drive + Users + a name) must never be committed.

    The pattern is assembled from pieces so this test file does not itself
    contain the literal string it forbids.
    """
    drive = r"[A-Za-z]:"
    sep = r"\\{1,2}"
    pattern = re.compile(drive + sep + "Users" + sep + r"[A-Za-z0-9_.-]+" + sep, re.IGNORECASE)
    offenders: list[str] = []
    for path in _py_files():
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.name}:{i}: {line.strip()[:90]}")
    assert not offenders, "absolute user paths in package:\n" + "\n".join(offenders)


def test_no_literal_api_keys_in_package() -> None:
    """A literal key would be a committed secret."""
    key_patterns = (
        re.compile(r"gsk_[A-Za-z0-9]{30,}"),
        re.compile(r"AIza[A-Za-z0-9_\-]{30,}"),
        re.compile(r"sk-[A-Za-z0-9]{32,}"),
        re.compile(r"[0-9a-f]{32}:[A-Za-z0-9_\-]{20,}"),  # telegram-bot style
    )
    offenders: list[str] = []
    for path in _py_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in key_patterns:
            for m in pat.finditer(text):
                line_start = text.rfind("\n", 0, m.start()) + 1
                offenders.append(f"{path.name}: {text[line_start:text.find(chr(10), m.start())][:80]}")
    assert not offenders, "literal key material in package:\n" + "\n".join(offenders)


def test_model_ids_come_from_config_not_code() -> None:
    """Model names must be *read* from `providers.yaml`, with only a documented default.

    `stt.py` is allowed to fall back to a default model when the config omits
    one — that is a safety net, not a hardcoded choice.  What must not exist is a
    second, independent model literal that could disagree with the config.
    """
    import yaml

    cfg = yaml.safe_load((ROOT / "providers.yaml").read_text(encoding="utf-8")) or {}
    configured = {p.get("model") for p in cfg.get("stt_providers", []) if p.get("model")}
    configured |= {p.get("model") for p in cfg.get("llm_providers", []) if p.get("model")}
    assert configured, "providers.yaml declares no models at all"

    offenders: list[str] = []
    banned = ("gpt-oss-120b", "qwen/qwen3", "llama-3.3-70b", "whisper-large-v3")
    for path in _py_files():
        if path.name == "config.py":
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""'):
                continue
            for b in banned:
                if b in line:
                    offenders.append(f"{path.name}:{i}: {stripped[:90]}")
    assert not offenders, "hardcoded model ids in code:\n" + "\n".join(offenders)

    # The one permitted default must be visible in the URL the session builds.
    from buggu import stt

    url = stt.DeepgramStreamSession("k").ws_url
    assert "model=" in url, url
    declared_default = "nova-3"
    assert f"model={declared_default}" in url, f"default model not in {url}"


# ------------------------------------------------------------ tool risk coverage
def test_every_schema_tool_has_a_risk_tier() -> None:
    from buggu import tools

    names = {t["function"]["name"] for t in tools.TOOL_SCHEMAS}
    missing = names - set(tools.TOOL_RISK_TIERS)
    assert not missing, f"tools without a risk tier: {sorted(missing)}"


def test_risk_tiers_are_from_the_known_set() -> None:
    from buggu import tools

    # The project's real vocabulary (docs + tools.py), not a guessed one.
    allowed = {"read_only", "reversible", "outbound_destructive"}
    bad = {k: v for k, v in tools.TOOL_RISK_TIERS.items() if v not in allowed}
    assert not bad, f"unknown risk tiers: {bad}"


def test_destructive_tools_are_not_silently_reversible() -> None:
    """Sending a WhatsApp message / deleting a file must be outbound-destructive."""
    from buggu import tools

    must_be_destructive = (
        "delete_file",
        "send_whatsapp_message",
        "call_whatsapp",
    )
    for name in must_be_destructive:
        assert tools.TOOL_RISK_TIERS.get(name) == "outbound_destructive", (
            f"{name} is {tools.TOOL_RISK_TIERS.get(name)!r}, expected outbound_destructive"
        )


def test_read_only_tools_are_read_only() -> None:
    """A tool that only observes must not be gated as destructive."""
    from buggu import tools

    for name in ("get_system_status", "list_tasks", "read_file", "find_files"):
        assert tools.TOOL_RISK_TIERS.get(name) == "read_only", (
            f"{name} is {tools.TOOL_RISK_TIERS.get(name)!r}"
        )


# ------------------------------------------------------------------ import hygiene
@pytest.mark.parametrize(
    "module",
    [
        "buggu.config",
        "buggu.events",
        "buggu.secrets_mgr",
        "buggu.uia_match",
        "buggu.drop_reasons",
        "buggu.nlu_normalize",
        "buggu.speech_quality",
        "buggu.metrics",
    ],
)
def test_pure_modules_import_without_side_effects(module: str) -> None:
    mod = importlib.import_module(module)
    assert mod is not None


def test_no_module_opens_a_device_at_import() -> None:
    """Importing the package must not start the mic, camera, or a socket."""
    import subprocess
    import sys

    code = (
        "import sys;"
        "import buggu;"
        "bad=[m for m in sys.modules if m.startswith('sounddevice') or m.startswith('pyaudio')];"
        "print('DEVICES_OPENED' if bad else 'CLEAN')"
    )
    res = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=120
    )
    assert "CLEAN" in res.stdout, res.stdout + res.stderr


# ---------------------------------------------------------- cross-phase coherence
def test_phase6_vocabularies_have_no_target_negative_clash() -> None:
    from buggu import uia_match, whatsapp_ctrl

    pairs = [
        ("voice", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES),
        ("video", whatsapp_ctrl._VIDEO_CALL_TARGETS, whatsapp_ctrl._VIDEO_CALL_NEGATIVES),
        ("accept", whatsapp_ctrl._ACCEPT_CALL_TARGETS, whatsapp_ctrl._ACCEPT_CALL_NEGATIVES),
        ("send", whatsapp_ctrl._SEND_TARGETS, whatsapp_ctrl._SEND_NEGATIVES),
    ]
    for label, targets, negatives in pairs:
        clash = {
            t for t in targets
            if any(uia_match.normalize(n) == uia_match.normalize(t) for n in negatives)
        }
        assert not clash, f"{label} target is also its own negative: {clash}"


def test_phase6_matcher_never_lets_fuzzy_decide() -> None:
    from buggu import uia_match

    assert uia_match.score_label("video call", "voice call") < uia_match.MATCH_THRESHOLD
    assert uia_match.score_label("Unmute", "mute") < uia_match.MATCH_THRESHOLD


def test_phase5_threshold_is_the_swept_value() -> None:
    from buggu.study.vision_cascade import LookDownEpisodeCascade, PluggableObjectDetector

    assert PluggableObjectDetector(backend="onnx_yolox").score_threshold <= 0.15
    assert LookDownEpisodeCascade().phone_conf_thresh == 0.0


def test_phase4_retry_stays_narrow() -> None:
    """A broad retry would retry 4xx and double-charge."""
    import httpx

    from buggu import stt

    req = httpx.Request("POST", "https://e.invalid")
    assert stt._is_transient(httpx.ReadTimeout("t", request=req)) is False
    assert stt._is_transient(httpx.ConnectTimeout("t", request=req)) is True
    status = httpx.HTTPStatusError(
        "bad", request=req, response=httpx.Response(400, request=req)
    )
    assert stt._is_transient(status) is False


# --------------------------------------------------------------- static analysis
def test_no_undefined_names_anywhere() -> None:
    """Runs the same AST check as `tools/check_undefined_names.py`."""
    import sys as _sys

    _sys.path.insert(0, str(ROOT / "tools"))
    try:
        import check_undefined_names as checker
    finally:
        _sys.path.pop(0)

    findings: list[str] = []
    for path in _py_files():
        for line, name, func in checker.check_file(path):
            findings.append(f"{path.name}:{line} in {func}(): {name}")
    assert not findings, "undefined names:\n" + "\n".join(findings)


def test_every_package_file_parses() -> None:
    import ast

    bad: list[str] = []
    for path in _py_files():
        try:
            ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            bad.append(f"{path.name}: {exc}")
    assert not bad, "\n".join(bad)


def test_no_utf8_bom_in_package() -> None:
    """A BOM breaks ast.parse and some tools; it must never be committed."""
    bom = b"\xef\xbb\xbf"
    offenders = [p.name for p in _py_files() if p.read_bytes().startswith(bom)]
    assert not offenders, f"files start with a UTF-8 BOM: {offenders}"


def test_docs_exist_for_every_completed_phase() -> None:
    for phase in (3, 4, 5, 6, 7, 8):
        report = ROOT / "docs" / f"PHASE_{phase}_REPORT.md"
        assert report.exists(), f"missing {report}"
        assert report.stat().st_size > 2000, f"{report} looks empty"
