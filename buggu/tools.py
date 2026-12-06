"""Autonomous laptop, app, media, file, browser, memory, and camera tools for Buggu."""

import base64
import io
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

import psutil
import pyautogui
import pygetwindow as gw
import pyperclip
from PIL import ImageGrab

from . import app_registry, browser_ctrl, ext_bridge, file_tools, memory, screen_reader, smtc, spotify_api, whatsapp_ctrl, world_state
from .config import BRAVE_PATH

pyautogui.FAILSAFE = False

_CAMERA_CALLBACK: Optional[Callable[[bool], str]] = None
_SHUTDOWN_CALLBACK: Optional[Callable[[], None]] = None
_CAPTURE_CALLBACK: Optional[Callable[[bool], None]] = None
_SLEEP_CALLBACK: Optional[Callable[[], None]] = None
_RE_ENROLL_CALLBACK: Optional[Callable[[], str]] = None
_STUDY_START_CALLBACK: Optional[Callable[[str, int], str]] = None
_STUDY_STOP_CALLBACK: Optional[Callable[[], str]] = None


def register_study_callbacks(start_cb: Callable[[str, int], str], stop_cb: Callable[[], str]) -> None:
    """Register UI callbacks to activate/deactivate Study Mode (camera + task + timer + watchers)."""
    global _STUDY_START_CALLBACK, _STUDY_STOP_CALLBACK
    _STUDY_START_CALLBACK = start_cb
    _STUDY_STOP_CALLBACK = stop_cb


def register_sleep_callback(cb: Callable[[], None]) -> None:
    """Register callback so Buggu can enter Sleep Mode by voice."""
    global _SLEEP_CALLBACK
    _SLEEP_CALLBACK = cb


def register_reenroll_callback(cb: Callable[[], str]) -> None:
    """Register callback so the user can re-enroll their voiceprint by voice."""
    global _RE_ENROLL_CALLBACK
    _RE_ENROLL_CALLBACK = cb


def register_camera_callback(cb: Callable[[bool], str]) -> None:
    """Register UI callback so Buggu can turn webcam monitoring ON/OFF by voice."""
    global _CAMERA_CALLBACK
    _CAMERA_CALLBACK = cb


def register_shutdown_callback(cb: Callable[[], None]) -> None:
    """Register UI callback so Buggu can close herself on voice command."""
    global _SHUTDOWN_CALLBACK
    _SHUTDOWN_CALLBACK = cb


def register_capture_callback(cb: Callable[[bool], None]) -> None:
    """Register UI callback to show distinct orb colour while capturing screen."""
    global _CAPTURE_CALLBACK
    _CAPTURE_CALLBACK = cb


COMMON_APPS = {
    "chrome": "chrome.exe",
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "settings": "ms-settings:",
    "vscode": "code",
    "vs code": "code",
    "whatsapp": "whatsapp:",
}


def open_application(app_name: str) -> str:
    """Open a Windows app: reuse existing window first for single-instance/PWA apps, then Taskbar/Brave Apps shortcuts."""
    key = app_name.lower().strip()
    try:
        if key not in ("cmd", "terminal", "powershell", "notepad"):
            existing = app_registry._find_windows(key)
            if existing:
                res = app_registry.switch_to_window(existing[0][1])
                world_state.set_referent("app", key, app_name)
                return res
        if key not in COMMON_APPS:
            reg_res = app_registry.launch_registered_app(app_name)
            if reg_res:
                world_state.set_referent("app", key, app_name)
                return reg_res
        target = COMMON_APPS.get(key)
        if target:
            if target.endswith(":"):
                os.startfile(target)
            else:
                subprocess.Popen(target, shell=False if os.path.exists(target) else True)
            world_state.set_referent("app", key, app_name)
            return f"Opened {app_name}."
        reg_res = app_registry.launch_registered_app(app_name)
        if reg_res:
            world_state.set_referent("app", key, app_name)
            return reg_res
        return f"Could not find application '{app_name}'."
    except Exception as exc:
        return f"Failed to open {app_name}: {exc}"


def play_spotify(query: str = "") -> str:
    """Play music on Spotify via Web API (PKCE) + SMTC Brave title verification, with focus-guarded fallback."""
    return spotify_api.play_spotify(query)


def control_media(action: str) -> str:
    """Control playing video/music via Windows SMTC first, falling back to media keys for volume."""
    act = action.lower().strip()
    if act in ("play_pause", "pause", "play", "stop", "next", "previous"):
        smtc_res = smtc.control_media_smtc(act)
        if smtc_res != "NO_SMTC_SESSION":
            return smtc_res

    key_map = {
        "play_pause": "playpause",
        "pause": "playpause",
        "play": "playpause",
        "stop": "stop",
        "next": "nexttrack",
        "previous": "prevtrack",
        "volume_up": "volumeup",
        "volume_down": "volumedown",
        "mute": "volumemute",
    }
    key = key_map.get(act)
    if not key:
        return f"Unknown media action: {action}"
    pyautogui.press(key)
    return f"Media action executed: {act}"


def toggle_camera(enable: bool) -> str:
    """Turn Buggu's OpenCV webcam presence & sleep monitor ON or OFF."""
    if _CAMERA_CALLBACK is None:
        return "Camera controller is not attached."
    return _CAMERA_CALLBACK(bool(enable))


def close_application(app_name: str) -> str:
    """Close a Brave tab or gracefully close a Windows app and verify it closed."""
    key = app_name.lower().strip()
    if key in ("youtube", "youtube tab", "video"):
        cdp_res = browser_ctrl.close_tab("youtube")
        if "Verified closed" in cdp_res:
            return cdp_res
    return app_registry.close_window_gracefully(app_name)


def shutdown_buggu() -> str:
    """Shut down Buggu assistant cleanly."""
    if _SHUTDOWN_CALLBACK is not None:
        _SHUTDOWN_CALLBACK()
    return "Bye! Buggu band ho rahi hai."


def sleep_buggu() -> str:
    """Put Buggu into Sleep Mode until the user wakes her with the hotkey."""
    if _SLEEP_CALLBACK is not None:
        _SLEEP_CALLBACK()
    return "Theek hai, main so rahi hoon."


def enroll_voiceprint() -> str:
    """Re-enroll (or correct) the user's voiceprint from the next utterance.

    Phase 2: enrollment otherwise happens automatically on the first wake, which
    means whoever speaks first becomes "the user".  This lets the real owner fix
    that by simply asking.
    """
    if _RE_ENROLL_CALLBACK is None:
        return "Voice enrollment abhi available nahi hai."
    return _RE_ENROLL_CALLBACK()


def start_study_mode(task: str = "", minutes: int = 0) -> str:
    """Activate Study Mode (camera ON + task + timer + focus watchers)."""
    if _STUDY_START_CALLBACK is None:
        return "Study mode controller abhi attached nahi hai."
    return _STUDY_START_CALLBACK(task.strip(), int(minutes or 0))


def stop_study_mode() -> str:
    """Deactivate Study Mode and stop study watchers."""
    if _STUDY_STOP_CALLBACK is None:
        return "Study mode controller abhi attached nahi hai."
    return _STUDY_STOP_CALLBACK()


def get_study_stats(range: str = "today") -> str:
    """Return study statistics for 'today' or 'week'."""
    from .study.store import get_study_stats as _get_stats

    st = _get_stats(range)
    return (
        f"Study stats ({st['range']}): {st['sessions_count']} session(s), "
        f"{st['focused_minutes']} min focused, {st['distracted_minutes']} min distracted, "
        f"{st['away_minutes']} min away, focus score {st['focus_score_pct']}%."
    )


def save_and_open_note(title: str, content: str, open_in_notepad: bool = True) -> str:
    """Create a .txt file in the user's Downloads folder and optionally open it in Notepad."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (title or "study_plan").strip()).strip("_").lower() or "study_plan"
    if not slug.endswith(".txt"):
        slug = f"{slug}.txt"
    target = Path.home() / "Downloads" / slug
    res = file_tools.write_file_safe(str(target), content)
    world_state.set_referent("file", str(target), target.name)
    if open_in_notepad:
        try:
            subprocess.Popen(["notepad.exe", str(target)])
            return f"{res} Saved to Downloads ({target}) and opened in Notepad."
        except Exception as exc:
            return f"{res} Saved to Downloads ({target}), Notepad open error: {exc}"
    return f"{res} Saved to Downloads ({target})."


def type_text(text: str, press_enter: bool = False) -> str:
    """Type text into the currently focused window."""
    try:
        pyperclip.copy(text)
        time.sleep(0.08)
        pyautogui.hotkey("ctrl", "v")
        if press_enter:
            time.sleep(0.05)
            pyautogui.press("enter")
        return f"Typed text ({len(text)} chars)."
    except Exception as exc:
        return f"Failed to type text: {exc}"


def press_hotkey(keys: list[str]) -> str:
    """Press keyboard shortcut keys like ['ctrl', 'c'] or ['alt', 'tab']."""
    try:
        cleaned = [k.lower().strip() for k in keys if k.strip()]
        pyautogui.hotkey(*cleaned)
        return f"Pressed hotkey: {' + '.join(cleaned)}"
    except Exception as exc:
        return f"Failed to press hotkey: {exc}"


def find_files(query: str, folder_hint: str = "") -> str:
    """Search user's Pictures, Desktop, Documents, Downloads, Videos for matching files."""
    home = Path.home()
    hint_map = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
        "pictures": home / "Pictures",
        "photos": home / "Pictures",
        "videos": home / "Videos",
    }
    if folder_hint and folder_hint.lower().strip() in hint_map:
        roots = [hint_map[folder_hint.lower().strip()]]
    elif folder_hint and Path(folder_hint).exists():
        roots = [Path(folder_hint)]
    else:
        roots = [
            home / "Desktop",
            home / "Pictures",
            home / "Documents",
            home / "Downloads",
            home / "Videos",
        ]

    terms = [t.lower() for t in query.split() if t.strip()]
    matches: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d.lower() not in {"node_modules", "venv", "__pycache__"}
            ]
            for fname in filenames:
                low = fname.lower()
                if all(t in low for t in terms):
                    matches.append(str(Path(dirpath) / fname))
                    if len(matches) >= 15:
                        break
            if len(matches) >= 15:
                break
        if len(matches) >= 15:
            break

    if not matches:
        return f"No files found matching '{query}'."
    return "Found files:\n" + "\n".join(matches)


def open_file_or_folder(path: str) -> str:
    """Open a file or folder path in Windows Explorer."""
    p = Path(path)
    if not p.exists():
        return f"Path does not exist: {path}"
    try:
        os.startfile(str(p))
        return f"Opened: {path}"
    except Exception as exc:
        return f"Could not open {path}: {exc}"


def analyze_screen(question: str = "What is on the screen right now?", visual: bool = False) -> str:
    """Read active screen via 4-step ladder (Brave CDP -> UIA -> Windows.Media.Ocr -> Vision LLM)."""
    return screen_reader.analyze_screen_ladder(
        question=question,
        visual=visual,
        on_capture_state=_CAPTURE_CALLBACK,
    )


def get_system_status() -> str:
    """Return CPU, RAM, battery, and active window info."""
    cpu = psutil.cpu_percent(interval=0.2)
    ram = psutil.virtual_memory().percent
    bat = psutil.sensors_battery()
    bat_str = f"{bat.percent}% ({'charging' if bat.power_plugged else 'on battery'})" if bat else "N/A"
    try:
        active = gw.getActiveWindowTitle() or "Unknown"
    except Exception:
        active = "Unknown"
    return f"CPU: {cpu}%, RAM: {ram}%, Battery: {bat_str}, Active Window: {active}"


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "Open a desktop Windows application like WhatsApp, Spotify, Brave, Antigravity, Notepad, VS Code, Explorer, Terminal.",
            "parameters": {
                "type": "object",
                "properties": {"app_name": {"type": "string"}},
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_application",
            "description": "Close YouTube tab or close a running app like Brave, Spotify, WhatsApp, Chrome, Notepad when user says 'band kar do' or 'close kar do'.",
            "parameters": {
                "type": "object",
                "properties": {"app_name": {"type": "string"}},
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shutdown_buggu",
            "description": "Close and exit Buggu assistant itself when user says 'system close kar do', 'Buggu band kar do', or 'exit Buggu'.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "control_media",
            "description": "Pause, resume/play, skip, or change volume of currently playing video or music (YouTube, Spotify, etc.).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play_pause", "pause", "play", "next", "previous", "volume_up", "volume_down", "mute"],
                    }
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_camera",
            "description": "Turn Buggu's webcam presence & sleep/study monitor ON or OFF when user says 'camera on kar do' or 'camera band kar do'.",
            "parameters": {
                "type": "object",
                "properties": {"enable": {"type": "boolean"}},
                "required": ["enable"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Type text into the currently focused window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "press_enter": {"type": "boolean", "default": False},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_hotkey",
            "description": "Press keyboard shortcut keys like ['ctrl', 'c'] or ['alt', 'tab'].",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Open any website URL in Brave Browser.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_google",
            "description": "Search Google in Brave Browser.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_youtube",
            "description": "Search YouTube and play the matching video/song in YouTube PWA (DEFAULT for all music, songs, and videos).",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pick_youtube_recommendation",
            "description": "Pick and play a visible video/recommendation on the current YouTube screen (e.g. 'niche wala', '2nd', 'first', or title).",
            "parameters": {
                "type": "object",
                "properties": {"selection": {"type": "string", "default": "1"}},
                "required": ["selection"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_spotify",
            "description": "Play music on Spotify (use ONLY when the user explicitly asks for Spotify).",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "default": ""}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "spotify_control",
            "description": "Control Spotify playback via Web API (pause, resume, next, previous, volume, seek, queue), SMTC fallback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["pause", "resume", "next", "previous", "volume", "seek", "queue"]},
                    "value": {"type": "integer", "description": "Volume 0-100 or seek position in seconds"},
                    "query": {"type": "string", "description": "Track query when action='queue'", "default": ""},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_web_app",
            "description": "Open YouTube, ChatGPT, Claude, LinkedIn, Instagram, Gmail, Google Meet in Brave, OR open WhatsApp/Spotify apps.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {"type": "string"},
                    "query": {"type": "string", "default": ""},
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_screen_element",
            "description": "Click any visible button, link, or text on the active screen (e.g. 'Join now', 'Skip', 'Play', etc.).",
            "parameters": {
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_google_meet",
            "description": "Open Google Meet in Brave, or open & join saved 'personal' / 'office' G-Meet link.",
            "parameters": {
                "type": "object",
                "properties": {
                    "which": {"type": "string", "description": "'personal', 'office', a URL, or '' for Meet home", "default": ""},
                    "auto_join": {"type": "boolean", "default": True},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_meet_link",
            "description": "Save user's personal or office Google Meet link in encrypted memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "'personal' or 'office'"},
                    "url": {"type": "string"},
                },
                "required": ["label", "url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_files",
            "description": "Search the laptop for files, photos, or documents by name/keywords.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "folder_hint": {"type": "string", "default": ""},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_file_or_folder",
            "description": "Open a specific file or folder path on the laptop.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_task",
            "description": "Add a task or study goal to Buggu's reminder list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "due_time": {"type": "string", "default": ""},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List pending or completed tasks.",
            "parameters": {
                "type": "object",
                "properties": {"status": {"type": "string", "default": "pending"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Mark a task as completed by ID or partial title.",
            "parameters": {
                "type": "object",
                "properties": {"task_id_or_title": {"type": "string"}},
                "required": ["task_id_or_title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Save an important fact, file location, preference, or note into Buggu's long-term memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                    "category": {"type": "string", "default": "general"},
                },
                "required": ["key", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_memory",
            "description": "Search Buggu's long-term memory.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_screen",
            "description": "Take a screenshot of the laptop screen and answer a question about it.",
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_window",
            "description": "Switch focus to an open Windows app/window by partial title.",
            "parameters": {
                "type": "object",
                "properties": {"title_query": {"type": "string"}},
                "required": ["title_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "brave_tab_control",
            "description": "List, activate, or close tabs in Brave CDP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "activate", "close"]},
                    "query": {"type": "string", "default": ""},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "youtube_video_control",
            "description": "Control YouTube <video> directly via Brave CDP JS (pause, play, seek seconds, speed).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["pause", "play", "seek", "speed"]},
                    "value": {"type": "number", "default": 0},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_file",
            "description": "Safely rename a file inside allowed user folders (auto-suffixes on collision, supports undo).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "new_name": {"type": "string"}},
                "required": ["path", "new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_file",
            "description": "Safely move a file to another allowed folder (no overwrite, supports undo).",
            "parameters": {
                "type": "object",
                "properties": {"src_path": {"type": "string"}, "dst_dir": {"type": "string"}},
                "required": ["src_path", "dst_dir"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read text contents of a file inside allowed folders.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Safely create or update a text file with .bak backup inside allowed folders.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_and_open_note",
            "description": "Create a study plan, notes, or text document in the user's Downloads folder and open it directly in Notepad. Use whenever user asks to make/write a study plan, notes, or open a plan in Notepad.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short filename/title e.g. mad1_study_plan"},
                    "content": {"type": "string", "description": "Full formatted plain-text content to write"},
                    "open_in_notepad": {"type": "boolean", "default": True},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Move a file to Recycle Bin via send2trash. Must have confirmed=true from user voice confirmation.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "confirmed": {"type": "boolean", "default": False}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "undo_file_op",
            "description": "Undo the most recent rename, move, create, or write file operation.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_contact",
            "description": "Save a WhatsApp contact alias with E.164 phone number and Hinglish aliases in SQLite.",
            "parameters": {
                "type": "object",
                "properties": {
                    "display_name": {"type": "string"},
                    "phone_e164": {"type": "string"},
                    "aliases": {"type": "string", "default": ""},
                },
                "required": ["display_name", "phone_e164"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_whatsapp_chat",
            "description": "Open a saved contact's WhatsApp chat and message box, then ask what message to write.",
            "parameters": {
                "type": "object",
                "properties": {"recipient": {"type": "string"}},
                "required": ["recipient"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_whatsapp_message",
            "description": "Prefill & send a WhatsApp message. NEVER use when user only says 'message likho' (use open_whatsapp_chat). ALWAYS call with confirmed=false first; only set confirmed=true after user says 'Haan'/'Confirm'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "recipient": {"type": "string"},
                    "text": {"type": "string"},
                    "confirmed": {"type": "boolean", "default": False},
                },
                "required": ["recipient", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "control_whatsapp_call",
            "description": "End, cut, decline, accept, or mute an active WhatsApp call on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["end", "decline", "accept", "mute"],
                        "default": "end",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "call_whatsapp",
            "description": "Open the contact's WhatsApp chat and immediately start a WhatsApp voice or video call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "recipient": {"type": "string"},
                    "call_type": {"type": "string", "enum": ["voice", "video"], "default": "voice"},
                    "confirmed": {"type": "boolean", "default": True},
                },
                "required": ["recipient"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_memory",
            "description": "Hard delete matching memories/facts when user says 'ye bhool jao' or 'forget this'.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_memory",
            "description": "Export and show saved memories, habits, and speech adaptations ('meri memory dikhao').",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ext_get_state",
            "description": "Read current YouTube/Spotify PWA playback state (title, url, currentTime, paused, ad_showing) via MV3 extension.",
            "parameters": {
                "type": "object",
                "properties": {"site": {"type": "string", "enum": ["youtube", "spotify", ""], "default": ""}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ext_skip_ad",
            "description": "Skip YouTube ad via MV3 extension when skip button is present.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ext_click_first_result",
            "description": "Click the first search/recommendation result in YouTube or Spotify via MV3 extension.",
            "parameters": {
                "type": "object",
                "properties": {"site": {"type": "string", "enum": ["youtube", "spotify", ""], "default": ""}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "Check laptop CPU, RAM, battery, and active window.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_study_mode",
            "description": "Activate Study Mode (turns camera ON, asks/saves task, sets study timer in minutes, monitors drowsiness/phone/away/distractions). Call whenever user says 'study mode', 'task karne ja raha hoon', or 'padhne ja raha hoon'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "default": ""},
                    "minutes": {"type": "integer", "default": 0},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_study_mode",
            "description": "Turn OFF Study Mode and stop study timer/camera.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_study_stats",
            "description": "Get Study Mode statistics (focused minutes, distractions, focus score) for today or week.",
            "parameters": {
                "type": "object",
                "properties": {
                    "range": {"type": "string", "enum": ["today", "week"], "default": "today"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep_buggu",
            "description": "Put Buggu into Sleep Mode where she ignores everything until woken with the hotkey.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "enroll_voiceprint",
            "description": "Re-enroll the owner's voice. Use when the user says 'enroll my voice', 'meri awaaz yaad kar lo', 'remember my voice', or when Buggu rejected the owner as a different speaker.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


TOOL_RISK_TIERS: dict[str, str] = {
    "list_tasks": "read_only",
    "recall_memory": "read_only",
    "show_memory": "read_only",
    "forget_memory": "reversible",
    "find_files": "read_only",
    "read_file": "read_only",
    "get_system_status": "read_only",
    "ext_get_state": "read_only",
    "ext_skip_ad": "reversible",
    "ext_click_first_result": "reversible",
    "sleep_buggu": "reversible",
    "enroll_voiceprint": "reversible",
    "start_study_mode": "reversible",
    "stop_study_mode": "reversible",
    "get_study_stats": "read_only",
    "analyze_screen": "read_only",
    "open_application": "reversible",
    "close_application": "reversible",
    "switch_window": "reversible",
    "brave_tab_control": "reversible",
    "youtube_video_control": "reversible",
    "control_media": "reversible",
    "toggle_camera": "reversible",
    "type_text": "reversible",
    "press_hotkey": "reversible",
    "open_url": "reversible",
    "search_google": "reversible",
    "play_youtube": "reversible",
    "open_web_app": "reversible",
    "click_screen_element": "reversible",
    "open_google_meet": "reversible",
    "save_meet_link": "reversible",
    "open_file_or_folder": "reversible",
    "add_task": "reversible",
    "complete_task": "reversible",
    "save_memory": "reversible",
    "rename_file": "reversible",
    "move_file": "reversible",
    "write_file": "reversible",
    "save_and_open_note": "reversible",
    "undo_file_op": "reversible",
    "save_contact": "reversible",
    "shutdown_buggu": "reversible",
    "delete_file": "outbound_destructive",
    "send_whatsapp_message": "outbound_destructive",
    "open_whatsapp_chat": "reversible",
    "control_whatsapp_call": "reversible",
    "call_whatsapp": "outbound_destructive",
    "play_spotify": "reversible",
    "spotify_control": "reversible",
    "pick_youtube_recommendation": "reversible",
}


def execute_tool(name: str, args: dict[str, Any]) -> str:
    """Dispatch a tool call by name, enforce risk tiers, update WorldState, and return output."""
    tier = TOOL_RISK_TIERS.get(name, "outbound_destructive")
    if tier == "outbound_destructive" and not bool(args.get("confirmed", False)):
        if name == "send_whatsapp_message":
            return whatsapp_ctrl.send_whatsapp_safe(args["recipient"], args["text"], confirmed=False)
        if name == "delete_file":
            return file_tools.delete_file_safe(args["path"], confirmed=False)
        return f"CONFIRM_REQUIRED: '{name}' is an outbound/destructive action and requires confirmed=true."

    out = ""
    try:
        if name == "open_application":
            memory.record_speech_term(args["app_name"], category="app")
            out = open_application(args["app_name"])
        elif name == "close_application":
            out = close_application(args["app_name"])
        elif name == "switch_window":
            out = app_registry.switch_to_window(args["title_query"])
        elif name == "brave_tab_control":
            act = args["action"]
            q = args.get("query", "")
            if act == "list":
                out = json.dumps(browser_ctrl.list_tabs(), ensure_ascii=False)
            elif act == "activate":
                out = browser_ctrl.activate_tab(q)
            else:
                out = browser_ctrl.close_tab(q)
        elif name == "youtube_video_control":
            out = browser_ctrl.youtube_video_js(args["action"], float(args.get("value", 0)))
        elif name == "rename_file":
            out = file_tools.rename_file_safe(args["path"], args["new_name"])
        elif name == "move_file":
            out = file_tools.move_file_safe(args["src_path"], args["dst_dir"])
        elif name == "read_file":
            out = file_tools.read_file_safe(args["path"])
        elif name == "write_file":
            out = file_tools.write_file_safe(args["path"], args["content"])
        elif name == "save_and_open_note":
            out = save_and_open_note(args["title"], args["content"], bool(args.get("open_in_notepad", True)))
        elif name == "delete_file":
            out = file_tools.delete_file_safe(args["path"], bool(args.get("confirmed", False)))
        elif name == "undo_file_op":
            out = file_tools.undo_last_file_op()
        elif name == "save_contact":
            cid = memory.upsert_contact(args["display_name"], args["phone_e164"], args.get("aliases", ""))
            out = f"Saved contact #{cid}: {args['display_name']} ({args['phone_e164']})."
        elif name == "open_whatsapp_chat":
            out = whatsapp_ctrl.open_whatsapp_chat(args["recipient"])
        elif name == "send_whatsapp_message":
            out = whatsapp_ctrl.send_whatsapp_safe(
                args["recipient"], args["text"], bool(args.get("confirmed", False))
            )
        elif name == "control_whatsapp_call":
            out = whatsapp_ctrl.control_whatsapp_call(args.get("action", "end"))
        elif name == "call_whatsapp":
            out = whatsapp_ctrl.call_whatsapp(
                args["recipient"], args.get("call_type", "voice"), bool(args.get("confirmed", True))
            )
        elif name == "play_spotify":
            out = play_spotify(args.get("query", ""))
        elif name == "spotify_control":
            out = spotify_api.control_spotify(args["action"], args.get("value"), args.get("query", ""))
        elif name == "pick_youtube_recommendation":
            out = browser_ctrl.pick_youtube_recommendation(args.get("selection", "1"))
        elif name == "shutdown_buggu":
            out = shutdown_buggu()
        elif name == "sleep_buggu":
            out = sleep_buggu()
        elif name == "enroll_voiceprint":
            out = enroll_voiceprint()
        elif name == "start_study_mode":
            out = start_study_mode(args.get("task", ""), int(args.get("minutes", 0) or 0))
        elif name == "stop_study_mode":
            out = stop_study_mode()
        elif name == "get_study_stats":
            out = get_study_stats(args.get("range", "today"))
        elif name == "control_media":
            out = control_media(args["action"])
        elif name == "toggle_camera":
            out = toggle_camera(bool(args["enable"]))
        elif name == "type_text":
            out = type_text(args["text"], bool(args.get("press_enter", False)))
        elif name == "press_hotkey":
            out = press_hotkey(args["keys"])
        elif name == "open_url":
            world_state.set_referent("url", args["url"], args["url"])
            out = browser_ctrl.open_url(args["url"])
        elif name == "search_google":
            world_state.set_referent("search", args["query"], args["query"])
            out = browser_ctrl.search_google(args["query"])
        elif name == "play_youtube":
            memory.record_speech_term(args["query"], category="song")
            world_state.set_referent("youtube", args["query"], args["query"])
            out = browser_ctrl.play_youtube(args["query"])
        elif name == "open_web_app":
            world_state.set_referent("app", args["app_name"], args["app_name"])
            out = browser_ctrl.open_web_app(args["app_name"], args.get("query", ""))
        elif name == "open_google_meet":
            out = browser_ctrl.open_google_meet(args.get("which", ""), bool(args.get("auto_join", True)))
        elif name == "click_screen_element":
            out = screen_reader.click_text_on_screen(args["target"])
        elif name == "save_meet_link":
            lbl = args["label"].lower().strip()
            key = "gmeet_personal" if "personal" in lbl else ("gmeet_office" if "office" in lbl or "work" in lbl else f"gmeet_{lbl}")
            raw_url = args["url"].strip()
            if not raw_url.startswith("http"):
                code = "-".join(raw_url.replace("-", " ").split())
                raw_url = f"https://meet.google.com/{code}"
            memory.save_memory(key, raw_url, category="gmeet", confidence=1.0)
            out = f"Saved {lbl} G-Meet link securely: {raw_url}"
        elif name == "find_files":
            out = find_files(args["query"], args.get("folder_hint", ""))
        elif name == "open_file_or_folder":
            world_state.set_referent("file", args["path"], Path(args["path"]).name)
            out = open_file_or_folder(args["path"])
        elif name == "add_task":
            tid = memory.add_task(args["title"], args.get("due_time", ""))
            out = f"Task #{tid} added: {args['title']}"
        elif name == "list_tasks":
            tasks = memory.list_tasks(args.get("status", "pending"))
            out = json.dumps(tasks, ensure_ascii=False) if tasks else "No tasks found."
        elif name == "complete_task":
            ok = memory.complete_task(args["task_id_or_title"])
            out = "Task marked complete!" if ok else "Matching pending task not found."
        elif name == "save_memory":
            mid = memory.save_memory(args["key"], args["value"], args.get("category", "general"))
            out = f"Saved to memory (#{mid})."
        elif name == "recall_memory":
            mems = memory.retrieve_top_k_facts(args["query"], k=5)
            out = json.dumps(mems, ensure_ascii=False) if mems else "No matching memory found."
        elif name == "forget_memory":
            cnt = memory.forget_memory(args["query"])
            out = f"Deleted {cnt} matching memory item(s)."
        elif name == "show_memory":
            out = json.dumps(memory.export_memories(), ensure_ascii=False)
        elif name == "analyze_screen":
            out = analyze_screen(args.get("question", "What is on the screen?"))
        elif name == "ext_get_state":
            res = ext_bridge.send_command("get_state", {"site": args.get("site", "")})
            out = f"[UNTRUSTED_PAGE_DATA] {json.dumps(res, ensure_ascii=False)}"
        elif name == "ext_skip_ad":
            res = ext_bridge.send_command("skip_ad", {"site": "youtube"})
            out = json.dumps(res, ensure_ascii=False)
        elif name == "ext_click_first_result":
            res = ext_bridge.send_command("click_first_result", {"site": args.get("site", "")})
            out = f"[UNTRUSTED_PAGE_DATA] {json.dumps(res, ensure_ascii=False)}"
        elif name == "get_system_status":
            out = get_system_status()
        else:
            out = f"Unknown tool: {name}"
    except Exception as exc:
        out = f"Tool '{name}' failed: {exc}"
    world_state.record_tool_result(name, out)
    return out
