"""Safe WhatsApp messaging: SQLite contact alias resolution, UIA/DOM verification, voice confirmation."""

import os
import time
import urllib.parse

from . import browser_ctrl, memory, uia_match
from .events import LOG

# --- Control vocabularies -------------------------------------------------
# Names below are the real accessibility labels WhatsApp Desktop exposes, but
# they differ between builds and locales, so each list holds variants and the
# matcher scores them.  The important case is call vs end-call: "Voice call"
# contains the word "call", and so does "End call", so a substring test cannot
# tell them apart.  `uia_match` separates them with explicit negatives.

_VOICE_CALL_TARGETS = ("voice call", "audio call", "start voice call", "voice")
_VIDEO_CALL_TARGETS = ("video call", "start video call", "video")
# Shared exclusions for "press the call button" actions.  Each direction also
# excludes the *other* direction explicitly, so the separation never depends on
# a fuzzy score falling the right side of a threshold.
_CALL_NEGATIVES = (
    "end call", "end", "decline", "hang up", "hangup", "mute", "unmute",
    "missed call", "call history", "add call", "group call", "call back",
)
_VOICE_CALL_NEGATIVES = _CALL_NEGATIVES + ("video", "video call", "camera")
_VIDEO_CALL_NEGATIVES = _CALL_NEGATIVES + ("voice", "audio", "audio call", "microphone")
_END_CALL_TARGETS = ("end call", "end", "decline", "reject", "leave", "hang up", "stop")
_ACCEPT_CALL_TARGETS = ("accept", "answer", "join", "pick up")
# Accept and Decline are adjacent buttons on an incoming-call banner; a wrong
# match here rejects a real person's call, so it is excluded explicitly.
_ACCEPT_CALL_NEGATIVES = ("decline", "reject", "ignore", "dismiss", "block", "end")
_MUTE_TARGETS = ("mute", "unmute")
_SEND_TARGETS = ("send", "send message")
_SEND_NEGATIVES = ("send file", "attach", "schedule", "send documents", "voice message")


def _uia_candidates(win: object, control_types: tuple[str, ...], max_depth: int = 16) -> list[uia_match.Candidate]:
    """Flatten UIA controls of the requested types into matcher candidates."""
    out: list[uia_match.Candidate] = []
    for ctrl, _depth in uia_match.walk_controls(win, max_depth=max_depth):
        try:
            if getattr(ctrl, "ControlTypeName", "") not in control_types:
                continue
            out.append(
                uia_match.Candidate(
                    name=(getattr(ctrl, "Name", "") or "").strip(),
                    automation_id=(getattr(ctrl, "AutomationId", "") or "").strip(),
                    payload=ctrl,
                )
            )
        except Exception as exc:
            # A single unreadable control must not abort the walk, but it should
            # be visible: repeated failures here mean the UIA tree is unusable.
            LOG.info(f"WHATSAPP_UIA: skipped unreadable control ({type(exc).__name__}: {exc})")
            continue
    return out


def _invoke(ctrl: object) -> bool:
    """Invoke a UIA control, falling back to a real click on its centre.

    Each strategy is logged when it fails, so a control that could not be
    activated says *why* instead of looking like "button not found".
    """
    try:
        ctrl.GetInvokePattern().Invoke()
        return True
    except Exception as exc:
        LOG.info(f"WHATSAPP_INVOKE: InvokePattern failed ({type(exc).__name__}); trying coords")
    try:
        rect = ctrl.BoundingRectangle
        if rect and rect.width() > 0 and rect.height() > 0:
            import pyautogui

            pyautogui.FAILSAFE = False
            pyautogui.click(rect.xcenter(), rect.ycenter())
            return True
    except Exception as exc:
        LOG.info(f"WHATSAPP_INVOKE: coordinate click failed ({type(exc).__name__}); trying Click()")
    try:
        ctrl.Click()
        return True
    except Exception as exc:
        LOG.warning(f"WHATSAPP_INVOKE: all activation strategies failed ({type(exc).__name__}: {exc})")
        return False


def _verify_and_send_uia(expected_text: str, do_send: bool) -> tuple[bool, str]:
    """Verify WhatsApp Desktop draft via UI Automation; press Send only when do_send=True."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
            if not win.Exists(2.5):
                return False, "WhatsApp Desktop window not found"
            edit = win.EditControl(searchDepth=8)
            if not edit.Exists(1.5):
                return False, "WhatsApp message box not found via UIA"
            val = ""
            try:
                val = edit.GetValuePattern().Value or ""
            except Exception:
                val = getattr(edit, "Name", "") or ""
            if expected_text not in val:
                return False, f"Draft mismatch in UIA box (got {val!r})"
            if not do_send:
                return True, "Verified in WhatsApp Desktop UIA"

            match, diag = uia_match.find_best_match(
                _uia_candidates(win, ("ButtonControl",), max_depth=14),
                _SEND_TARGETS,
                _SEND_NEGATIVES,
            )
            if match is not None and _invoke(match.candidate.payload):
                return True, f"Sent via WhatsApp Desktop UIA ({match.display})"
            LOG.warning(f"WHATSAPP_SEND: no send button matched ({diag}); trying Enter after re-verify.")

            # Phase 6: the old Enter fallback never checked focus, so it could
            # press Enter into whatever window the user had switched to.  The
            # draft is re-read immediately before the keystroke and abandoned if
            # it no longer matches.
            win.SetActive()
            time.sleep(0.15)
            if not _draft_matches(win, expected_text):
                return False, "Focus/draft changed before Enter; not sent"
            import pyautogui

            pyautogui.FAILSAFE = False
            pyautogui.press("enter")
            return True, "Sent via Enter in re-verified WhatsApp Desktop draft"
    except Exception as exc:
        return False, f"UIA error: {exc}"


def _draft_matches(win: object, expected_text: str) -> bool:
    """Re-read the composer and confirm it still holds exactly what we verified."""
    try:
        edit = win.EditControl(searchDepth=8)
        if not edit.Exists(1.0):
            return False
        try:
            val = edit.GetValuePattern().Value or ""
        except Exception:
            val = getattr(edit, "Name", "") or ""
        return expected_text in val
    except Exception:
        return False


def _verify_and_send_web_dom(phone_digits: str, text: str, do_send: bool) -> tuple[bool, str]:
    """Fallback: open/verify WhatsApp Web in Buggu Brave CDP profile via DOM."""
    url = f"https://web.whatsapp.com/send?phone={phone_digits}&text={urllib.parse.quote(text)}"
    browser_ctrl.open_url(url, reuse_domain="web.whatsapp.com")
    if not browser_ctrl.ensure_brave_cdp():
        return False, "Brave CDP unavailable for WhatsApp Web fallback"
    pw = None
    try:
        pw, browser = browser_ctrl._connect_cdp_with_backoff()
        for ctx in browser.contexts:
            for page in ctx.pages:
                if "web.whatsapp.com" in page.url:
                    box = page.locator("div[contenteditable='true'][data-tab='10']").first
                    box.wait_for(state="visible", timeout=10000)
                    draft = box.inner_text()
                    if text not in draft:
                        return False, "Draft text not found in WhatsApp Web DOM"
                    if not do_send:
                        return True, "Verified in WhatsApp Web DOM"
                    page.locator("button[aria-label='Send']").first.click()
                    return True, "Sent via WhatsApp Web DOM"
        return False, "WhatsApp Web tab not found"
    except Exception as exc:
        return False, f"WhatsApp Web DOM error: {exc}"
    finally:
        if pw is not None:
            try:
                pw.stop()
            except Exception as exc:
                LOG.info(f"WHATSAPP_WEB: page cleanup failed ({type(exc).__name__}: {exc})")


def open_whatsapp_chat(recipient: str) -> str:
    """Open a saved contact's WhatsApp chat & focus the message box, then ask what to type."""
    from . import app_registry, world_state

    contact = memory.resolve_contact(recipient)
    if not contact:
        return f"Contact '{recipient}' SQLite contacts mein nahi mila."
    name = contact["display_name"]
    phone_e164 = contact["phone_e164"]
    digits = "".join(ch for ch in phone_e164 if ch.isdigit())

    # Measured on this machine: WhatsApp is the MSIX package
    # 5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App, and its manifest registers the
    # `whatsapp` protocol, so the deep link works even though there is no
    # WhatsApp.exe under Program Files.  It is still checked rather than assumed:
    # a missing handler makes os.startfile raise nothing and do nothing.
    opened = False
    try:
        os.startfile(f"whatsapp://send?phone={digits}")
        opened = True
    except Exception as exc:  # noqa: BLE001 - launch failure is reported, not fatal
        LOG.warning(f"whatsapp:// chat open failed ({exc})")

    if not opened:
        # Fallback to the registered Start Menu AUMID (MSIX), which measured as a
        # working launch path when the protocol handler is unavailable.
        if app_registry.launch_registered_app("whatsapp", reuse_existing=True):
            LOG.info("WHATSAPP: deep link failed; opened via Start Menu AUMID")
        else:
            return f"WhatsApp khol nahi payi {name} ka chat. App install/registered hai?"

    # Only claim success once a real WhatsApp window exists: `_find_windows` is a
    # title match over live top-level windows, so it cannot be satisfied by a
    # process that failed to start.
    window = app_registry.wait_for_window("whatsapp", timeout=8.0)
    if not window:
        LOG.warning(f"WHATSAPP: no window appeared after opening chat with {name}")
        return (
            f"WhatsApp ne {name} ka chat kholne ka signal bheja, par koi window "
            "nahi mili. App manually kholo aur dobara bolo."
        )

    app_registry.switch_to_window("whatsapp")
    world_state.set_referent("whatsapp_chat", name, phone_e164)
    return f"{name} ka WhatsApp chat aur message box khol diya hai. Bolo, kya message likhna hai?"


_PENDING_WA_DRAFT: tuple[str, str] | None = None


def send_whatsapp_safe(recipient: str, text: str, confirmed: bool = False) -> str:
    """Resolve alias -> prefill whatsapp:// -> verify via UIA/Web DOM -> require confirmation -> send."""
    global _PENDING_WA_DRAFT
    contact = memory.resolve_contact(recipient)
    if not contact:
        return f"Contact '{recipient}' SQLite contacts mein nahi mila. Pehle save_contact se number add karo."

    name = contact["display_name"]
    phone_e164 = contact["phone_e164"]
    digits = "".join(ch for ch in phone_e164 if ch.isdigit())

    # Server-side safety gate: never allow confirmed=True unless a matching draft was read back first
    if confirmed and _PENDING_WA_DRAFT != (digits, text.strip()):
        LOG.warning(f"WHATSAPP_SAFETY: Blocked unprompted confirmed=True for {name}; forcing confirmation first.")
        confirmed = False

    if not confirmed:
        _PENDING_WA_DRAFT = (digits, text.strip())
        deep_link = f"whatsapp://send?phone={digits}&text={urllib.parse.quote(text)}"
        try:
            os.startfile(deep_link)
            time.sleep(1.2)
            ok, msg = _verify_and_send_uia(text, do_send=False)
            if not ok:
                LOG.info(f"WhatsApp UIA prefill check ({msg}); ready for WhatsApp Web fallback.")
        except Exception as exc:
            LOG.warning(f"whatsapp:// launch failed ({exc})")
        return f"CONFIRM_REQUIRED: {name} ({phone_e164}) ko '{text}' bhejun? Confirm bolo to send karungi."

    ok, msg = _verify_and_send_uia(text, do_send=True)
    if ok:
        return f"WhatsApp message sent to {name} ({msg})."
    ok_web, msg_web = _verify_and_send_web_dom(digits, text, do_send=True)
    if ok_web:
        return f"WhatsApp message sent to {name} ({msg_web})."
    return f"Could not verify/send WhatsApp message safely (UIA: {msg}; Web: {msg_web})."


def control_whatsapp_call(action: str = "end") -> str:
    """End/decline/accept/mute an active WhatsApp Desktop call window via UI Automation."""
    act = action.lower().strip()
    negatives: tuple[str, ...] = ()
    if act in ("cut", "end", "hangup", "hang up", "disconnect", "decline", "reject", "stop", "close"):
        targets = _END_CALL_TARGETS
        label = "End Call"
    elif act in ("accept", "answer", "pick", "pickup", "join"):
        targets = _ACCEPT_CALL_TARGETS
        negatives = _ACCEPT_CALL_NEGATIVES
        label = "Accept Call"
    elif act in ("mute", "unmute"):
        targets = _MUTE_TARGETS
        label = "Mute/Unmute"
    else:
        return f"Unknown WhatsApp call action: {action}"

    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            root = auto.GetRootControl()
            call_wins = []
            for child in root.GetChildren():
                cname = (getattr(child, "Name", "") or "").lower()
                if any(k in cname for k in ("whatsapp", "voice call", "video call", "incoming call")):
                    call_wins.append(child)

            for win in call_wins:
                match, diag = uia_match.find_best_match(
                    _uia_candidates(win, ("ButtonControl", "MenuItemControl"), max_depth=10),
                    targets,
                    negatives,
                )
                if match is not None and _invoke(match.candidate.payload):
                    return f"WhatsApp call {label} clicked ({match.display})."
                LOG.info(f"WHATSAPP_CALL({label}): no button in '{getattr(win, 'Name', '?')}' ({diag})")
            return "WhatsApp call window ya matching call button screen par nahi mila."
    except Exception as exc:
        return f"WhatsApp call control error: {exc}"


def call_whatsapp(recipient: str, call_type: str = "voice", confirmed: bool = True) -> str:
    """Resolve contact alias, open chat via whatsapp://send, and click Voice/Video call button via UIA."""
    from . import app_registry

    contact = memory.resolve_contact(recipient)
    if not contact:
        return f"Contact '{recipient}' SQLite contacts mein nahi mila. Pehle save_contact se number add karo."
    name = contact["display_name"]
    phone_e164 = contact["phone_e164"]
    digits = "".join(ch for ch in phone_e164 if ch.isdigit())
    ctype = "video" if "video" in (call_type or "").lower() else "voice"

    try:
        os.startfile(f"whatsapp://send?phone={digits}")
    except Exception as exc:
        LOG.warning(f"whatsapp:// chat open failed ({exc})")

    if not confirmed:
        return f"CONFIRM_REQUIRED: {name} ({phone_e164}) ko WhatsApp {ctype} call lagaun? Confirm bolo to call karungi."

    try:
        import uiautomation as auto

        # Verify the chat window actually exists before hunting for a call button;
        # otherwise a failed launch is reported as "button not found".
        if not app_registry.wait_for_window("whatsapp", timeout=8.0):
            LOG.warning(f"WHATSAPP_CALL: no window appeared for {name}")
            return f"WhatsApp {ctype} call ke liye window nahi khuli {name} ke liye. App manually kholo."
        app_registry.switch_to_window("whatsapp")
        time.sleep(0.5)

        targets = _VIDEO_CALL_TARGETS if ctype == "video" else _VOICE_CALL_TARGETS
        negatives = _VIDEO_CALL_NEGATIVES if ctype == "video" else _VOICE_CALL_NEGATIVES
        # The call panel's video toggle is often *unlabelled and already on*, so a
        # plain "call" button exists too.  When the chat is open but no voice/video
        # button is exposed, fall back to the generic call entry point rather than
        # reporting failure — but still with the direction-specific negatives.
        if ctype == "voice":
            targets = targets + ("call",)
        with auto.UIAutomationInitializerInThread():
            win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
            if not win.Exists(2.5):
                return "WhatsApp Desktop window nahi mila."
            # Phase 6: "Voice call" and "End call" both contain "call", so the old
            # substring/skip-list approach could miss the right button or offer the
            # wrong one.  Targets + negatives are explicit now.
            match, diag = uia_match.find_best_match(
                _uia_candidates(win, ("ButtonControl", "MenuItemControl"), max_depth=16),
                targets,
                negatives,
            )
            if match is not None and _invoke(match.candidate.payload):
                LOG.info(f"WHATSAPP_CALL: {ctype} via '{match.display}' ({match.score:.2f})")
                return f"WhatsApp {ctype} call laga diya hai {name} ko."
            LOG.warning(f"WHATSAPP_CALL: {ctype} button not matched ({diag})")
            return f"WhatsApp chat khol diya hai {name} ka, par {ctype} call button UIA mein nahi mila."
    except Exception as exc:
        return f"WhatsApp call error: {exc}"
