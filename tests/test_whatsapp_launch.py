"""Regression tests for WhatsApp launch honesty.

Measured bug: `open_whatsapp_chat` fired `os.startfile("whatsapp://send?...")`,
waited 4 s, then returned "chat khol diya hai" unconditionally.  On this machine
`os.startfile` raises nothing when a URL handler does nothing, so a failed launch
was indistinguishable from a successful one.

The launch itself is verified live elsewhere; these tests pin the decision logic:
success is only reported when a window is really found, and the MSIX AUMID is used
as a fallback rather than a Program Files path scan.
"""

from __future__ import annotations

import pytest

from buggu import app_registry
from buggu import whatsapp_ctrl
from buggu import world_state as world_state_mod


@pytest.fixture()
def contact(monkeypatch):
    monkeypatch.setattr(
        whatsapp_ctrl.memory,
        "resolve_contact",
        lambda name: {"display_name": "Aditya", "phone_e164": "+919999999999"},
    )
    monkeypatch.setattr(world_state_mod, "set_referent", lambda *a, **k: None)


def test_no_window_means_no_success_claim(monkeypatch, contact) -> None:
    """A silent deep link must not be reported as an opened chat."""
    monkeypatch.setattr(whatsapp_ctrl.os, "startfile", lambda *a, **k: None)
    monkeypatch.setattr(app_registry, "wait_for_window", lambda *a, **k: None)
    switched: list[str] = []
    monkeypatch.setattr(app_registry, "switch_to_window", lambda n: switched.append(n) or "ok")

    out = whatsapp_ctrl.open_whatsapp_chat("aditya")

    assert "khol diya" not in out, f"claimed success without a window: {out!r}"
    assert "nahi mili" in out
    assert switched == [], "switched to a window that does not exist"


def test_window_present_reports_success(monkeypatch, contact) -> None:
    monkeypatch.setattr(whatsapp_ctrl.os, "startfile", lambda *a, **k: None)
    monkeypatch.setattr(app_registry, "wait_for_window", lambda *a, **k: (4242, "WhatsApp"))
    switched: list[str] = []
    monkeypatch.setattr(app_registry, "switch_to_window", lambda n: switched.append(n) or "ok")

    out = whatsapp_ctrl.open_whatsapp_chat("aditya")

    assert "khol diya" in out
    assert switched == ["whatsapp"]


def test_missing_contact_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(whatsapp_ctrl.memory, "resolve_contact", lambda name: None)

    out = whatsapp_ctrl.open_whatsapp_chat("nobody")

    assert "nahi mila" in out


def test_msix_app_is_launchable_by_aumid(monkeypatch) -> None:
    """WhatsApp is MSIX here; the launch path must be the AUMID, not a file path."""
    launched: list[list[str]] = []
    monkeypatch.setattr(
        app_registry.subprocess,
        "Popen",
        lambda args, **k: launched.append(args),
    )
    monkeypatch.setattr(app_registry, "build_app_registry", lambda: {
        "whatsapp": {
            "name": "WhatsApp",
            "type": "aumid",
            "target": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
        }
    })
    monkeypatch.setattr(app_registry, "_find_windows", lambda q: [])

    out = app_registry.launch_registered_app("whatsapp", reuse_existing=False)

    assert out == "Launched WhatsApp."
    assert launched and "shell:AppsFolder\\5319275A.WhatsAppDesktop" in launched[0][1]
