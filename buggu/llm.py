"""Instant 35+ fast-path intent matcher + streaming multi-provider LLM with Aditya's persona."""

from datetime import datetime
import re
from typing import Callable, Optional

from rapidfuzz import fuzz

from . import memory, metrics, world_state
from .config import USER_NAME
from .events import log_turn
from .llm_router import LLMRouter, validate_tool_args
from .secrets_mgr import redact_pii
from .tools import TOOL_SCHEMAS, execute_tool

_ROUTER = LLMRouter()

IGNORE_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "ignore",
        "description": "Call this tool if the transcript is background noise, song lyrics, or speech not directed at Buggu.",
        "parameters": {"type": "object", "properties": {}},
    },
}

ALL_TOOLS = [IGNORE_TOOL_SCHEMA, *TOOL_SCHEMAS]

_SYSTEM_PROMPT = f"""You are Buggu, {USER_NAME}'s fast, friendly Windows companion.
Always reply in consistent natural Hinglish (Roman script ONLY, NEVER Devanagari/Hindi script) or plain English. NO emojis or markdown.
For quick tool actions keep replies 1-2 short sentences; for normal chat or questions, talk naturally in 2-5 engaging sentences.
For playing any music, song, or video ("play music", "play Kesariya", "gaana chala do"), ALWAYS use play_youtube by default unless the user explicitly asks for Spotify.
For YouTube speed ("2x", "1.5x") use youtube_video_control; for visible recommendations ("niche wala video") use pick_youtube_recommendation.
When user asks to make/write a study plan, notes, or open a plan in Notepad/Downloads, ALWAYS call save_and_open_note(title, content, open_in_notepad=True) — NEVER open blank Notepad.
Use [WorldState] for pronouns ("close it", "pause this"). Call ignore() on background noise/lyrics.
Time: {{now}}."""


_TOOL_GROUPS: dict[str, dict] = {
    "messaging": {
        "tokens": {
            "whatsapp", "message", "msg", "contact", "send", "bhejo", "bhej",
            "call", "cut", "kaat", "decline", "reject", "accept", "uthao",
            "hang", "chat", "likho", "likh", "sms", "reply", "forward",
        },
        "phrases": {"video call", "voice call", "phone call"},
        "tools": {
            "open_whatsapp_chat", "send_whatsapp_message", "control_whatsapp_call",
            "call_whatsapp", "save_contact", "open_application", "close_application",
        },
    },
    "media": {
        "tokens": {
            "youtube", "video", "song", "music", "gaana", "gana", "spotify",
            "play", "pause", "stop", "resume", "next", "previous", "prev",
            "volume", "mute", "unmute", "speed", "2x", "1.5x", "niche", "neeche",
            "recommend", "recommendation", "chala", "chalao", "chalado", "bajao",
            "baja", "queue", "seek", "ad", "skip", "audio", "track", "singer",
        },
        "phrases": {"chala do", "chalao do", "laga do"},
        "tools": {
            "play_spotify", "spotify_control", "play_youtube",
            "pick_youtube_recommendation", "control_media", "youtube_video_control",
            "brave_tab_control", "close_application", "open_application",
            "ext_get_state", "ext_skip_ad", "ext_click_first_result",
        },
    },
    "apps": {
        "tokens": {
            "open", "kholo", "khol", "close", "band", "launch", "switch",
            "tab", "brave", "chrome", "code", "antigravity", "terminal", "hata",
            "chalu", "exit", "quit", "kill", "khatam", "meet", "gmeet",
            "join", "click", "dabao", "press", "notepad", "explorer",
        },
        "phrases": {"g-meet", "google meet", "personal meet", "office meet"},
        "tools": {
            "open_application", "close_application", "switch_window",
            "open_web_app", "open_url", "brave_tab_control", "open_google_meet",
            "save_meet_link", "click_screen_element",
        },
    },
    "search": {
        "tokens": {"search", "google", "find", "dhundo", "khojo"},
        "phrases": set(),
        "tools": {"search_google", "find_files"},
    },
    "files": {
        "tokens": {
            "file", "folder", "rename", "move", "delete", "read", "write",
            "undo", "photo", "picture", "plan", "banao", "bana", "save",
            "download", "downloads", "notes", "note", "document", "txt",
            "create", "roadmap", "schedule", "page", "link", "url", "site",
            "pdf", "desktop", "documents",
        },
        "phrases": {"study plan", "page link"},
        "tools": {
            "find_files", "open_file_or_folder", "rename_file", "move_file",
            "read_file", "write_file", "save_and_open_note", "delete_file",
            "undo_file_op", "open_url", "open_web_app",
        },
    },
    "memory": {
        "tokens": {
            "task", "remind", "reminder", "todo", "remember", "memory", "yaad",
            "rakho", "rakhna", "bhool", "bhoolo", "dikhao", "show", "forget",
            "study", "padh", "padhai", "timer", "ghanta", "ghante", "minutes",
            "minute", "awaaz", "enroll", "voice", "voiceprint",
        },
        "phrases": {"yaad rakho", "yaad kar", "yaad rakhna"},
        "tools": {
            "add_task", "list_tasks", "complete_task", "save_memory",
            "recall_memory", "forget_memory", "show_memory", "start_study_mode",
            "stop_study_mode", "get_study_stats", "enroll_voiceprint",
        },
    },
    "system": {
        "tokens": {
            "cpu", "ram", "battery", "status", "system", "camera", "screen",
            "type", "press", "sleep", "so", "ja", "jao", "see", "dekho", "dekh",
            "shutdown", "band", "karo", "kar", "karu", "karun", "kar", "buggu",
            "exit", "off",
        },
        "phrases": {"so ja", "so jao", "band karo", "kya kar"},
        "tools": {
            "get_system_status", "toggle_camera", "analyze_screen", "type_text",
            "press_hotkey", "shutdown_buggu", "sleep_buggu",
        },
    },
}

# Always offered: cheap schemas that the model needs for follow-ups and safety.
_CORE_TOOLS = {"ignore", "open_application", "close_application", "get_system_status"}


def _matched_groups(user_text: str) -> list[str]:
    """Return the group names whose vocabulary appears in the utterance.

    Matching is on whole tokens and phrases, never raw substrings: the old
    implementation used ``k in low``, so ``read`` matched "already" and any
    utterance containing the letter sequence "play" matched the media group.
    """
    from .nlu_normalize import normalize_hinglish

    norm = normalize_hinglish(user_text) if user_text else ""
    tokens = set(norm.split())
    matched: list[str] = []
    for name, spec in _TOOL_GROUPS.items():
        if tokens & spec["tokens"] or any(p in norm for p in spec["phrases"]):
            matched.append(name)
    return matched


def _select_relevant_tools(user_text: str) -> list[dict]:
    """Send only relevant tool schemas (cuts prompt tokens ~80% for lower TTFT).

    Correctness rule: if no group matches, send **every** tool. Pruning is a
    latency optimisation, so it must only be applied when we are confident; an
    unusual phrasing must never silently hide the tool the model needs.
    """
    groups = _matched_groups(user_text)
    if not groups:
        return list(ALL_TOOLS)

    wanted = set(_CORE_TOOLS)
    for name in groups:
        wanted |= _TOOL_GROUPS[name]["tools"]
    return [t for t in ALL_TOOLS if t["function"]["name"] in wanted]

_WEB_APPS = {"youtube", "chatgpt", "claude", "linkedin", "instagram", "gmail"}

# Phase 0 heuristic: an utterance that clearly asks for an action.  If the model
# answers it with prose and no tool call, that is a tool_miss for the baseline.
_ACTION_VERBS = (
    "khol", "kholo", "kholo", "chala", "chalao", "chalu", "band", "bajao", "baja",
    "bhej", "bhejo", "banao", "bana", "likho", "likh", "save", "open", "close",
    "play", "pause", "stop", "send", "call", "join", "search", "google", "set",
    "delete", "rename", "move", "add", "remind", "start", "launch", "switch",
    "volume", "mute", "type", "press", "download", "schedule", "timer", "sleep",
)


def _looks_like_action_request(text: str) -> bool:
    low = (text or "").lower()
    if any(v in low for v in _ACTION_VERBS):
        return True
    return bool(re.search(r"\b(please|kar\s?do|kar\s?de|dedo|de\s?do)\b", low))


def _selected_group_names(tools_subset: list[dict]) -> str:
    """Stable, low-cardinality label for which keyword group was sent (Phase 0)."""
    names = [t["function"]["name"] for t in tools_subset if isinstance(t, dict)]
    return ",".join(sorted(names)[:6]) or "none"

_DIRECT_REGEX: list[tuple[re.Pattern, str, dict, str]] = [
    (re.compile(r"^(?:pause|stop)(?:\s+(?:the\s+)?(?:video|song|music|audio|track))?$"), "control_media", {"action": "pause"}, "Paused!"),
    (re.compile(r"^(?:play|resume|continue)(?:\s+(?:the\s+)?(?:video|song|music|audio|track))?$"), "control_media", {"action": "play"}, "Playing!"),
    (re.compile(r"^(?:next|skip)(?:\s+(?:song|video|track))?$"), "control_media", {"action": "next"}, "Next!"),
    (re.compile(r"^(?:prev|previous)(?:\s+(?:song|video|track))?$"), "control_media", {"action": "previous"}, "Previous!"),
    (re.compile(r"^(?:volume\s+up|increase\s+volume|louder)$"), "control_media", {"action": "volume_up"}, "Volume up!"),
    (re.compile(r"^(?:volume\s+down|decrease\s+volume|lower\s+volume)$"), "control_media", {"action": "volume_down"}, "Volume down!"),
    (re.compile(r"^(?:mute|unmute)(?:\s+(?:audio|volume|sound))?$"), "control_media", {"action": "mute"}, "Muted!"),
    (re.compile(r"^(?:turn\s+on|start|enable)\s+(?:the\s+)?camera$|^camera\s+on$"), "toggle_camera", {"enable": True}, "Camera on!"),
    (re.compile(r"^(?:turn\s+off|stop|disable)\s+(?:the\s+)?camera$|^camera\s+off$"), "toggle_camera", {"enable": False}, "Camera off!"),
    (re.compile(r"^close\s+(?:youtube|the\s+youtube\s+tab)$"), "close_application", {"app_name": "youtube"}, "Closed!"),
]

_FUZZY_INTENTS: list[tuple[str, str, dict, str]] = [
    ("pause the video", "control_media", {"action": "pause"}, "Paused!"),
    ("pause the song", "control_media", {"action": "pause"}, "Paused!"),
    ("play the video", "control_media", {"action": "play"}, "Playing!"),
    ("next song", "control_media", {"action": "next"}, "Next!"),
    ("previous song", "control_media", {"action": "previous"}, "Previous!"),
    ("volume up", "control_media", {"action": "volume_up"}, "Volume up!"),
    ("volume down", "control_media", {"action": "volume_down"}, "Volume down!"),
    ("close youtube", "close_application", {"app_name": "youtube"}, "Closed!"),
    ("camera on", "toggle_camera", {"enable": True}, "Camera on!"),
    ("camera off", "toggle_camera", {"enable": False}, "Camera off!"),
]


def try_fast_path(text: str, turn_id: int) -> Optional[str]:
    """Bypass LLM for 35+ everyday open/close/switch/media/camera/search commands (<15ms)."""
    low = re.sub(r"[?!.,]+$", "", text.lower().strip())
    if not low:
        return None

    for pat, tool_name, args, ack in _DIRECT_REGEX:
        if pat.match(low):
            log_turn(turn_id, "FASTPATH", f"Matched '{tool_name}' for {text!r}")
            execute_tool(tool_name, args)
            return ack

    # Play <song> on YouTube (e.g. "open youtube and play kesariya", "play kesariya on youtube")
    m_yt = re.match(r"^(?:open\s+youtube\s+(?:and\s+)?play|play)\s+(.+?)(?:\s+(?:on|in)\s+youtube)?$", low)
    if m_yt and "spotify" not in low and "music" not in low:
        q = m_yt.group(1).strip()
        if q and len(q.split()) <= 8 and "open youtube" in low:
            log_turn(turn_id, "FASTPATH", f"play_youtube({q!r})")
            return execute_tool("play_youtube", {"query": q})

    # Play <song> on Spotify (explicit Spotify only)
    m_sp = re.match(r"^(?:play|watch)\s+(.+?)\s+(?:on|in)\s+spotify$", low)
    if m_sp:
        q = m_sp.group(1).strip()
        log_turn(turn_id, "FASTPATH", f"play_spotify({q!r})")
        return execute_tool("play_spotify", {"query": q})

    # Play <query> -> YouTube by default (with or without 'on youtube')
    m_yt = re.match(r"^(?:play|watch)\s+(?:song\s+|music\s+)?(.+?)(?:\s+(?:on|in)\s+youtube)?$", low)
    if m_yt and "spotify" not in low and m_yt.group(1).strip() not in ("the video", "the song", "video", "song"):
        q = m_yt.group(1).strip()
        if q in ("music", "some good music", "good music"):
            q = "trending hindi lofi songs"
        log_turn(turn_id, "FASTPATH", f"play_youtube({q!r})")
        return execute_tool("play_youtube", {"query": q})

    # Search <query> on Google
    m_g = re.match(r"^(?:search|google)\s+(.+?)(?:\s+on\s+google)?$", low)
    if m_g and "youtube" not in low:
        q = m_g.group(1).strip()
        log_turn(turn_id, "FASTPATH", f"search_google({q!r})")
        execute_tool("search_google", {"query": q})
        return "Done!"

    # Open / Launch / Start <app or website>
    m_open = re.match(r"^(?:open|launch|start)\s+(?:the\s+)?(.+)$", low)
    if m_open:
        target = m_open.group(1).strip()
        if target in _WEB_APPS:
            log_turn(turn_id, "FASTPATH", f"open_web_app({target!r})")
            execute_tool("open_web_app", {"app_name": target})
            return "Opening!"
        if len(target.split()) <= 3:
            log_turn(turn_id, "FASTPATH", f"open_application({target!r})")
            execute_tool("open_application", {"app_name": target})
            return "Opening!"

    # Screen-aware "close this" / "close it" -> close active referent or foreground window
    if low in ("close this", "close it", "close tab", "close this tab"):
        ref = world_state.get_referent()
        if ref and ref["type"] in ("youtube", "url"):
            execute_tool("close_application", {"app_name": "youtube"})
            return "Closed!"
        if ref and ref["type"] == "app":
            execute_tool("close_application", {"app_name": ref["label"]})
            return "Closed!"
        fg = world_state.app_registry.get_foreground_window_title()
        if "youtube" in fg.lower():
            execute_tool("close_application", {"app_name": "youtube"})
            return "Closed!"
        if fg:
            execute_tool("close_application", {"app_name": fg})
            return "Closed!"

    # Close <app>
    m_close = re.match(r"^close\s+(?:the\s+)?(.+)$", low)
    if m_close:
        target = m_close.group(1).strip()
        if len(target.split()) <= 3:
            log_turn(turn_id, "FASTPATH", f"close_application({target!r})")
            execute_tool("close_application", {"app_name": target})
            return "Closed!"

    # Switch to <window>
    m_sw = re.match(r"^(?:switch\s+to|focus|go\s+to)\s+(?:the\s+)?(.+)$", low)
    if m_sw:
        target = m_sw.group(1).strip()
        if len(target.split()) <= 3:
            log_turn(turn_id, "FASTPATH", f"switch_window({target!r})")
            execute_tool("switch_window", {"title_query": target})
            return "Switched!"

    for phrase, tool_name, args, ack in _FUZZY_INTENTS:
        if fuzz.ratio(low, phrase) >= 84:
            log_turn(turn_id, "FASTPATH", f"Fuzzy '{tool_name}' ({phrase}) for {text!r}")
            execute_tool(tool_name, args)
            return ack
    return None


def _build_messages(user_text: str) -> list[dict]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    pending = memory.list_tasks("pending")
    task_summary = ", ".join(f"#{t['id']} {t['title']}" for t in pending[:5]) or "None"
    top_facts = memory.retrieve_top_k_facts(user_text, k=4)
    facts_str = "; ".join(f"{f['key']}={f['value']}" for f in top_facts) if top_facts else "None"
    ws_text = world_state.snapshot_text(user_text)
    sys_msg = (
        _SYSTEM_PROMPT.format(now=now)
        + f"\nPending tasks: {task_summary}"
        + f"\nRelevant memories (top-4): {facts_str}"
        + f"\n\n[WorldState]\n{ws_text}"
    )
    msgs: list[dict] = [{"role": "system", "content": sys_msg}]
    msgs.extend(memory.get_recent_messages(limit=14))
    msgs.append({"role": "user", "content": redact_pii(user_text)})
    return msgs


def run_llm_streaming(
    user_text: str,
    turn_id: int,
    on_sentence: Callable[[str], None],
    is_cancelled: Callable[[], bool],
) -> str:
    """Run fast-path or streaming LLM + tools, emitting sentences immediately to TTS."""
    fast_ack = try_fast_path(user_text, turn_id)
    if fast_ack is not None:
        memory.add_message("user", user_text)
        memory.add_message("assistant", fast_ack)
        on_sentence(fast_ack)
        return fast_ack

    messages = _build_messages(user_text)
    memory.add_message("user", user_text)
    tools_subset = _select_relevant_tools(user_text)

    for step in range(4):
        if is_cancelled():
            return ""

        stream = _ROUTER.stream_chat(messages=messages, tools=tools_subset, turn_id=turn_id)

        content_buf = ""
        sentence_buf = ""
        tool_calls_map: dict[int, dict] = {}

        for chunk in stream:
            if is_cancelled():
                return ""
            delta = chunk.choices[0].delta

            if getattr(delta, "tool_calls", None):
                for tc in delta.tool_calls:
                    idx = tc.index
                    entry = tool_calls_map.setdefault(
                        idx, {"id": tc.id or f"call_{idx}", "name": "", "arguments": ""}
                    )
                    if tc.id:
                        entry["id"] = tc.id
                    if tc.function and tc.function.name:
                        entry["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        entry["arguments"] += tc.function.arguments

            if getattr(delta, "content", None):
                tok = delta.content
                content_buf += tok
                sentence_buf += tok
                while True:
                    m = re.search(r"([.!?]+)\s+", sentence_buf)
                    if not m:
                        break
                    sent = sentence_buf[: m.end()].strip()
                    sentence_buf = sentence_buf[m.end() :]
                    if sent:
                        on_sentence(sent)

        if not tool_calls_map:
            rem = sentence_buf.strip()
            if rem:
                on_sentence(rem)
            final = content_buf.strip()
            if final:
                memory.add_message("assistant", final)
            if _looks_like_action_request(user_text):
                # Phase 0: an action-shaped utterance that produced prose only.
                metrics.record_tool_miss()
                log_turn(
                    turn_id,
                    "TOOL_MISS",
                    f"action intent answered without a tool; groups={_selected_group_names(tools_subset)}",
                )
            return final

        tc_list = [tool_calls_map[i] for i in sorted(tool_calls_map)]
        messages.append(
            {
                "role": "assistant",
                "content": content_buf or "",
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments"]},
                    }
                    for tc in tc_list
                ],
            }
        )

        for tc in tc_list:
            fn_name = tc["name"]
            if fn_name == "ignore":
                log_turn(turn_id, "LLM", "Called ignore() for background speech.")
                return "__IGNORE__"
            ok, fn_args, err = validate_tool_args(fn_name, tc["arguments"])
            if not ok:
                log_turn(turn_id, "LLM", f"Pydantic validation failed: {err}")
                result = err
            else:
                idem_key = f"turn_{turn_id}_step_{step}_{fn_name}"
                if not _ROUTER.idempotency.claim(idem_key):
                    log_turn(turn_id, "LLM", f"Skipped duplicate tool execution: {idem_key}")
                    result = "Already executed."
                else:
                    log_turn(turn_id, "LLM", f"Tool call step={step}: {fn_name}({fn_args})")
                    result = execute_tool(fn_name, fn_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": fn_name,
                    "content": str(result),
                }
            )

    return ""
