r"""Strictly READ-ONLY staged WhatsApp Desktop UIA & environment probe.

Writes:
  - docs/WHATSAPP_PROBE.md
  - tools/_out/whatsapp_tree_S<n>.json

Run on your interactive Windows desktop:
  .\venv\Scripts\python.exe tools\whatsapp_uia_probe.py
"""

import argparse
import ctypes
import json
from pathlib import Path
import platform
import re
import subprocess
import time
from typing import Any, Optional
import xml.etree.ElementTree as ET

import psutil
import uiautomation as auto
from win32com.propsys import propsys, pscon
import win32gui
import win32process
import winreg

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_MD = BASE_DIR / "docs" / "WHATSAPP_PROBE.md"
OUT_DIR = BASE_DIR / "tools" / "_out"

_KEEP_NAME_TYPES = {
    "Button", "Edit", "MenuItem", "TabItem", "ToolBar", "Menu",
    "CheckBox", "ComboBox", "Pane", "Window", "Custom",
}
_REDACT_NAME_TYPES = {"Text", "ListItem", "DataItem", "Image", "Hyperlink", "Document"}
_VIRTUALIZED_TYPES = {"List", "DataGrid", "Tree"}

_CANDIDATE_RE = re.compile(
    r"call|voice|video|phone|dial|send|message|type|compose|search|attach|emoji|mic|record|more|menu|end|mute|camera|accept|decline|reply",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_OR_DIGITS_RE = re.compile(r"(?:\+?\d[\d\s\-()]{5,}\d|\d{6,})")


def _enable_dpi_v2() -> str:
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "PER_MONITOR_AWARE_V2 (-4)"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "PROCESS_PER_MONITOR_DPI_AWARE (2)"
    except Exception as exc:
        return f"FAILED ({exc})"


def _mask_text(s: str, redact: bool) -> str:
    if not redact or not s:
        return s
    s = _EMAIL_RE.sub("<email>", s)
    s = _PHONE_OR_DIGITS_RE.sub("<num>", s)
    return s


def _sanitize_name(ctrl_type_short: str, raw_name: str, redact: bool) -> str:
    if not redact:
        return raw_name
    if not raw_name:
        return ""
    if ctrl_type_short in _REDACT_NAME_TYPES:
        return f"<redacted len={len(raw_name)}>"
    if ctrl_type_short in _KEEP_NAME_TYPES:
        if len(raw_name) >= 40:
            return f"<redacted len={len(raw_name)}>"
        return _mask_text(raw_name, True)
    return f"<redacted len={len(raw_name)}>"


def _gather_s0() -> dict[str, Any]:
    dpi = _enable_dpi_v2()
    win_ver = platform.platform()
    build_info = ""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            cur_build, _ = winreg.QueryValueEx(k, "CurrentBuild")
            disp_ver, _ = winreg.QueryValueEx(k, "DisplayVersion")
            build_info = f"Build {cur_build} ({disp_ver})"
    except Exception:
        pass

    appx: dict[str, Any] = {}
    deps: list[str] = []
    try:
        ps = "Get-AppxPackage *WhatsAppDesktop* | Select-Object Name,Version,PackageFamilyName,InstallLocation | ConvertTo-Json -Compress"
        out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps], text=True, timeout=8).strip()
        if out:
            parsed = json.loads(out)
            appx = parsed[0] if isinstance(parsed, list) else parsed
            loc = appx.get("InstallLocation")
            if loc:
                manifest = Path(loc) / "AppxManifest.xml"
                if manifest.exists():
                    root = ET.fromstring(manifest.read_text(encoding="utf-8", errors="ignore"))
                    for el in root.iter():
                        if el.tag.endswith("PackageDependency") or el.tag.endswith("TargetDeviceFamily"):
                            deps.append(f"{el.tag.split('}')[-1]}: {dict(el.attrib)}")
    except Exception as exc:
        appx = {"error": str(exc)}

    wa_procs: list[dict[str, Any]] = []
    child_webview: list[dict[str, Any]] = []
    wa_pids: set[int] = set()
    for p in psutil.process_iter(["pid", "name", "ppid", "exe"]):
        try:
            nm = (p.info["name"] or "").lower()
            if "whatsapp" in nm:
                wa_pids.add(p.info["pid"])
                wa_procs.append(dict(p.info))
        except Exception:
            pass
    for p in psutil.process_iter(["pid", "name", "ppid", "exe"]):
        try:
            nm = (p.info["name"] or "").lower()
            if p.info["ppid"] in wa_pids or ("webview" in nm and p.info["ppid"] in wa_pids):
                child_webview.append(dict(p.info))
        except Exception:
            pass

    proto_handler = ""
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"whatsapp\shell\open\command") as k:
            proto_handler, _ = winreg.QueryValueEx(k, "")
    except Exception as exc:
        proto_handler = f"NOT_FOUND ({exc})"

    return {
        "dpi": dpi,
        "windows": f"{win_ver} | {build_info}",
        "appx": appx,
        "manifest_deps": deps[:20],
        "whatsapp_processes": wa_procs,
        "child_processes": child_webview,
        "whatsapp_protocol_handler": proto_handler,
    }


def _get_aumid(hwnd: int) -> str:
    try:
        ps = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        return str(ps.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() or "").strip()
    except Exception:
        return ""


def _find_whatsapp_windows() -> list[dict[str, Any]]:
    wa_pids: set[int] = set()
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if "whatsapp" in (p.info["name"] or "").lower():
                wa_pids.add(p.info["pid"])
        except Exception:
            pass

    wins: list[dict[str, Any]] = []

    def _cb(hwnd: int, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            aumid = _get_aumid(hwnd)
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if pid in wa_pids or "whatsapp" in aumid.lower() or (title and "whatsapp" in title.lower()):
                try:
                    exe = psutil.Process(pid).exe()
                except Exception:
                    exe = ""
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                wins.append({
                    "hwnd": int(hwnd),
                    "class": win32gui.GetClassName(hwnd) or "",
                    "title_len": len(title),
                    "title_is_whatsapp": "whatsapp" in title.lower(),
                    "pid": pid,
                    "exe": exe,
                    "rect": {"left": l, "top": t, "right": r, "bottom": b, "width": r - l, "height": b - t},
                    "visible": bool(win32gui.IsWindowVisible(hwnd)),
                    "minimized": bool(win32gui.IsIconic(hwnd)),
                    "aumid": aumid,
                })
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_cb, None)
    return wins


def _supported_patterns(ctrl) -> list[str]:
    pats: list[str] = []
    for pname, getter in (
        ("Invoke", "GetInvokePattern"),
        ("Value", "GetValuePattern"),
        ("Toggle", "GetTogglePattern"),
        ("Text", "GetTextPattern"),
        ("SelectionItem", "GetSelectionItemPattern"),
    ):
        try:
            p = getattr(ctrl, getter)()
            if p is not None:
                pats.append(pname)
        except Exception:
            pass
    return pats


def _dump_uia_tree(hwnd: int, win_rect: dict[str, int], redact: bool) -> tuple[list[dict[str, Any]], bool]:
    """Read-only UIA tree dump (max depth 25, max 4000 nodes, 30s limit, max 15 children per virtualized container)."""
    nodes: list[dict[str, Any]] = []
    truncated = False
    deadline = time.monotonic() + 30.0
    wl, wt = win_rect["left"], win_rect["top"]
    ww = max(1, win_rect["width"])
    wh = max(1, win_rect["height"])

    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(hwnd)
        if not root:
            return [], False

        stack: list[tuple[Any, int]] = [(root, 0)]
        while stack:
            if len(nodes) >= 4000 or time.monotonic() >= deadline:
                truncated = True
                break
            ctrl, depth = stack.pop()
            if depth > 25:
                continue

            ct_full = getattr(ctrl, "ControlTypeName", "") or ""
            ct_short = ct_full[:-7] if ct_full.endswith("Control") else ct_full
            raw_name = (getattr(ctrl, "Name", "") or "").strip()
            aid = (getattr(ctrl, "AutomationId", "") or "").strip()
            cls = (getattr(ctrl, "ClassName", "") or "").strip()
            fw = (getattr(ctrl, "FrameworkId", "") or "").strip()
            prov = (getattr(ctrl, "ProviderDescription", "") or "").strip()
            help_txt = _mask_text((getattr(ctrl, "HelpText", "") or "").strip(), redact)
            acc_key = (getattr(ctrl, "AccessKey", "") or "").strip()
            loc_ct = (getattr(ctrl, "LocalizedControlType", "") or "").strip()
            enabled = bool(getattr(ctrl, "IsEnabled", False))
            offscreen = bool(getattr(ctrl, "IsOffscreen", False))
            pats = _supported_patterns(ctrl)

            r = getattr(ctrl, "BoundingRectangle", None)
            abs_rect = {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom, "w": r.width(), "h": r.height()} if r else None
            rel_rect = (
                {
                    "x": round((r.left - wl) / ww, 4),
                    "y": round((r.top - wt) / wh, 4),
                    "w": round(r.width() / ww, 4),
                    "h": round(r.height() / wh, 4),
                }
                if r
                else None
            )

            edit_meta: dict[str, Any] = {}
            if ct_short == "Edit" and "Value" in pats:
                try:
                    val = ctrl.GetValuePattern().Value or ""
                    edit_meta = {"value_len": len(val), "equals_test": val.strip() == "test"}
                except Exception:
                    pass

            nodes.append({
                "depth": depth,
                "ControlType": ct_short,
                "LocalizedControlType": loc_ct,
                "Name": _sanitize_name(ct_short, raw_name, redact),
                "NameLen": len(raw_name),
                "AutomationId": aid,
                "ClassName": cls,
                "FrameworkId": fw,
                "ProviderDescription": _mask_text(prov, redact),
                "HelpText": help_txt,
                "AccessKey": acc_key,
                "IsEnabled": enabled,
                "IsOffscreen": offscreen,
                "rect_abs": abs_rect,
                "rect_rel": rel_rect,
                "patterns": pats,
                **({"edit_meta": edit_meta} if edit_meta else {}),
            })

            try:
                children = ctrl.GetChildren() or []
            except Exception:
                children = []
            if ct_short in _VIRTUALIZED_TYPES and len(children) > 15:
                children = children[:15]
            for ch in reversed(children):
                stack.append((ch, depth + 1))

    return nodes, truncated


def _count_nodes_quick(hwnd: int) -> int:
    cnt = 0
    deadline = time.monotonic() + 8.0
    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(hwnd)
        if not root:
            return 0
        stack = [(root, 0)]
        while stack and cnt < 4000 and time.monotonic() < deadline:
            c, d = stack.pop()
            cnt += 1
            if d >= 25:
                continue
            ct = getattr(c, "ControlTypeName", "") or ""
            ct_short = ct[:-7] if ct.endswith("Control") else ct
            try:
                ch = c.GetChildren() or []
            except Exception:
                ch = []
            if ct_short in _VIRTUALIZED_TYPES and len(ch) > 15:
                ch = ch[:15]
            for x in reversed(ch):
                stack.append((x, d + 1))
    return cnt


def _find_candidates(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Precompute selector uniqueness counts
    sel_counts: dict[tuple[str, str, str], int] = {}
    for n in nodes:
        key = (n["ControlType"], n["AutomationId"], n["Name"])
        sel_counts[key] = sel_counts.get(key, 0) + 1

    cands: list[dict[str, Any]] = []
    for n in nodes:
        rel = n.get("rect_rel") or {}
        rx, ry = rel.get("x", -1), rel.get("y", -1)
        in_header = 0.0 <= ry <= 0.15 and rx >= 0.50 and n["ControlType"] == "Button"
        in_composer = ry >= 0.80 and n["ControlType"] in ("Button", "Edit")
        text_blob = f"{n['Name']} {n['AutomationId']} {n['HelpText']} {n['ClassName']}"
        matched = bool(_CANDIDATE_RE.search(text_blob)) or in_header or in_composer
        if not matched:
            continue
        key = (n["ControlType"], n["AutomationId"], n["Name"])
        cands.append({
            "selector": f"{n['ControlType']}(AutomationId={n['AutomationId']!r}, Name={n['Name']!r})",
            "uniqueness": sel_counts.get(key, 1),
            "patterns": n["patterns"],
            "rect_rel": rel,
            "ClassName": n["ClassName"],
            "edit_meta": n.get("edit_meta"),
        })
    return cands


def _classify_framework(nodes: list[dict[str, Any]], s0: dict[str, Any]) -> str:
    fws = {n["FrameworkId"] for n in nodes if n.get("FrameworkId")}
    provs = " ".join(n.get("ProviderDescription", "") for n in nodes[:30]).lower()
    if s0.get("child_processes") or "chrome" in fws or "chromium" in provs or "edge" in fws:
        return f"WebView2/Chromium (FrameworkIds={sorted(fws)})"
    if "XAML" in fws or "WinUI" in provs or "DirectUI" in fws:
        return f"Native WinUI/XAML (FrameworkIds={sorted(fws)})"
    return f"Unknown (FrameworkIds={sorted(fws)})"


def main() -> None:
    ap = argparse.ArgumentParser(description="Strictly read-only staged WhatsApp Desktop UIA probe.")
    ap.add_argument("--no-redact", action="store_true", help="Disable privacy redaction (local debugging only).")
    args = ap.parse_args()
    redact = not args.no_redact

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_MD.parent.mkdir(parents=True, exist_ok=True)

    print("=== S0: Environment & Package Check ===")
    s0 = _gather_s0()
    print("DPI:", s0["dpi"], "| Windows:", s0["windows"])

    stages = [
        ("S1", "Open WhatsApp, stay on the chat list, no chat open.", False),
        ("S2", "Open any one chat.", False),
        ("S3", "Type the word 'test' in the message box but do NOT send.", False),
        ("S4", "Start a voice call to a number of mine, press Enter while it rings, then end the call.", True),
    ]

    stage_data: dict[str, Any] = {}
    for sid, instr, optional in stages:
        prompt = f"\n[{sid}] {instr}\nPress Enter when ready" + (" (or type 'skip' + Enter to skip): " if optional else ": ")
        ans = input(prompt).strip().lower()
        if optional and ans in ("s", "skip"):
            stage_data[sid] = {"skipped": True}
            continue

        wins = _find_whatsapp_windows()
        dumps: list[dict[str, Any]] = []
        lazy_report: dict[str, Any] = {}
        all_nodes: list[dict[str, Any]] = []
        for idx, w in enumerate(wins):
            if idx == 0:
                c0 = _count_nodes_quick(w["hwnd"])
                time.sleep(2.0)
                c2 = _count_nodes_quick(w["hwnd"])
                time.sleep(3.0)
                c5 = _count_nodes_quick(w["hwnd"])
                lazy_report = {"t0": c0, "t2": c2, "t5": c5, "grew": c5 > c0}
            nodes, trunc = _dump_uia_tree(w["hwnd"], w["rect"], redact=redact)
            all_nodes.extend(nodes)
            dumps.append({
                "window": w,
                "node_count": len(nodes),
                "truncated": trunc,
                "candidates": _find_candidates(nodes),
                "nodes": nodes,
            })

        tree_path = OUT_DIR / f"whatsapp_tree_{sid}.json"
        tree_path.write_text(json.dumps({"stage": sid, "redacted": redact, "lazy": lazy_report, "windows": dumps}, indent=2), encoding="utf-8")
        stage_data[sid] = {
            "skipped": False,
            "window_count": len(wins),
            "lazy": lazy_report,
            "framework": _classify_framework(all_nodes, s0),
            "dumps": dumps,
            "tree_json": str(tree_path),
        }
        print(f"  -> Captured {len(wins)} window(s), {len(all_nodes)} nodes -> {tree_path}")

    # Build docs/WHATSAPP_PROBE.md
    md: list[str] = [
        "**REVIEW BEFORE SHARING** (Privacy redaction was " + ("ON" if redact else "OFF") + ")",
        "",
        "# WhatsApp Desktop UIA Probe Report",
        "",
        "## S0: Environment & Protocol",
        f"- **DPI**: `{s0['dpi']}`",
        f"- **Windows**: `{s0['windows']}`",
        f"- **AppxPackage**: `{json.dumps(s0['appx'])}`",
        f"- **Manifest Dependencies**: `{s0['manifest_deps']}`",
        f"- **WhatsApp Processes**: `{s0['whatsapp_processes']}`",
        f"- **Child WebView/Chromium Processes**: `{s0['child_processes']}`",
        f"- **Protocol `whatsapp:`**: `{s0['whatsapp_protocol_handler']}`",
    ]

    for sid in ("S1", "S2", "S3", "S4"):
        st = stage_data.get(sid, {})
        md.extend(["", f"## {sid}"])
        if st.get("skipped"):
            md.append("- *Skipped by user.*")
            continue
        md.append(f"- **Windows**: `{st.get('window_count', 0)}` | **Lazy Check**: `{st.get('lazy')}` | **Framework**: `{st.get('framework')}`")
        md.append(f"- **Tree JSON**: `{st.get('tree_json')}`")
        md.append("### CANDIDATES")
        for d in st.get("dumps", []):
            w = d["window"]
            md.append(f"- **HWND `{w['hwnd']}`** class=`{w['class']}` AUMID=`{w['aumid']}` nodes=`{d['node_count']}` (truncated=`{d['truncated']}`)")
            for c in d["candidates"][:40]:
                extra = f" edit={c['edit_meta']}" if c.get("edit_meta") else ""
                md.append(f"  - `{c['selector']}` | unique=`{c['uniqueness']}` | patterns=`{c['patterns']}` | rel=`{c['rect_rel']}`{extra}")

    # Verdict
    s2_cands = [c for d in stage_data.get("S2", {}).get("dumps", []) for c in d["candidates"]]
    s3_cands = [c for d in stage_data.get("S3", {}).get("dumps", []) for c in d["candidates"]]
    voice_c = [c for c in s2_cands if "voice" in c["selector"].lower() or "audio" in c["selector"].lower()]
    video_c = [c for c in s2_cands if "video" in c["selector"].lower()]
    edit_c = [c for c in s3_cands if c.get("edit_meta")]
    send_c = [c for c in s3_cands if "send" in c["selector"].lower()]
    s4_ok = not stage_data.get("S4", {}).get("skipped") and bool(stage_data.get("S4", {}).get("dumps"))

    md.extend([
        "",
        "## VERDICT",
        f"- **Framework**: `{stage_data.get('S2', {}).get('framework', 'unknown')}`",
        f"- **Lazy Tree**: `{stage_data.get('S2', {}).get('lazy', {})}`",
        f"- **Voice Call candidates (S2)**: `{len(voice_c)}` (`{[c['selector'] for c in voice_c[:3]]}`)",
        f"- **Video Call candidates (S2)**: `{len(video_c)}` (`{[c['selector'] for c in video_c[:3]]}`)",
        f"- **Message Edit Value pattern (S3)**: `{[c['edit_meta'] for c in edit_c[:2]]}`",
        f"- **Send Button exposed after typing 'test' (S3)**: `{len(send_c)}` (`{[c['selector'] for c in send_c[:3]]}`)",
        f"- **Call window controls (S4)**: `{'Captured' if s4_ok else 'Skipped/Not captured'}`",
        "",
        "## STUCK/UNKNOWN",
        "- Review `CANDIDATES` in `S2`/`S3` above if any icon-only button has empty `Name` and `AutomationId`.",
    ])

    OUT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nProbe complete! Report saved to: {OUT_MD}")


if __name__ == "__main__":
    main()
