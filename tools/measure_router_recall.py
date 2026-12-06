"""Phase 3 measurement: does keyword tool-pruning actually offer the right tools?

This measures *router recall* — for each real Hinglish command, is the tool the
LLM would need present in the pruned subset `_select_relevant_tools` sends?
A missing tool is unrecoverable: the model cannot call what it cannot see.
Also reports how much of the tool schema list is dropped (token cost).
"""

import sys
from pathlib import Path

# Resolve the project root from this file's location, so the tool works wherever
# the repository lives (it used to hardcode one developer's absolute path).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu.llm import ALL_TOOLS, _select_relevant_tools

# (utterance, tool that must be reachable)
CASES: list[tuple[str, str]] = [
    ("open whatsapp", "open_application"),
    ("khyati ko message bhejo", "send_whatsapp_message"),
    ("mummy ko whatsapp pe hello likho", "send_whatsapp_message"),
    ("whatsapp pe call lagao khyati ko", "call_whatsapp"),
    ("call cut kar do", "control_whatsapp_call"),
    ("play kesariya on youtube", "play_youtube"),
    ("youtube pe arijit singh chala do", "play_youtube"),
    ("gaana chala do", "play_youtube"),
    ("music chala do", "play_youtube"),
    ("spotify pe lofi chalao", "play_spotify"),
    ("next song", "control_media"),
    ("volume up karo", "control_media"),
    ("pause this", "control_media"),
    ("youtube video 2x pe chalao", "youtube_video_control"),
    ("niche wala video", "pick_youtube_recommendation"),
    ("ad skip karo", "ext_skip_ad"),
    ("open brave", "open_application"),
    ("brave band karo", "close_application"),
    ("notepad kholo", "open_application"),
    ("vs code kholo", "open_application"),
    ("switch to chrome", "switch_window"),
    ("gmeet join karo", "open_google_meet"),
    ("google meet ka link save karo", "save_meet_link"),
    ("google pe python decorators search karo", "search_google"),
    ("downloads mein purani file dhundo", "find_files"),
    ("study plan banao aur notepad mein kholo", "save_and_open_note"),
    ("notes banao photosynthesis pe", "save_and_open_note"),
    ("downloads folder kholo", "open_file_or_folder"),
    ("read file report.txt", "read_file"),
    ("rename file a to b", "rename_file"),
    ("delete file temp.txt", "delete_file"),
    ("undo last file operation", "undo_file_op"),
    ("type hello world", "type_text"),
    ("press ctrl s", "press_hotkey"),
    ("task add karo kal padhna hai", "add_task"),
    ("meri tasks dikhao", "list_tasks"),
    ("task complete karo 3", "complete_task"),
    ("yaad rakho mera exam 12 tareek ko hai", "save_memory"),
    ("mujhe kya yaad hai dikhao", "show_memory"),
    ("bhool jao mera purana address", "forget_memory"),
    ("cpu kitna hai", "get_system_status"),
    ("battery status batao", "get_system_status"),
    ("camera on karo", "toggle_camera"),
    ("screen dekho kya likha hai", "analyze_screen"),
    ("study mode start karo 45 minutes", "start_study_mode"),
    ("study mode band karo", "stop_study_mode"),
    ("aaj ka study stats batao", "get_study_stats"),
    ("so ja", "sleep_buggu"),
    ("buggu band karo", "shutdown_buggu"),
    # Harder / adversarial-but-realistic phrasings
    ("meri awaaz yaad kar lo", "enroll_voiceprint"),
    ("youtube band karo", "close_application"),
    ("screen pe is button pe click karo", "click_screen_element"),
    ("youtube par pehla result kholo", "ext_click_first_result"),
    ("youtube ki state batao", "ext_get_state"),
    ("tab close karo", "brave_tab_control"),
    ("save this page link", "open_url"),
]


def main() -> int:
    total = len(ALL_TOOLS)
    misses: list[tuple[str, str, int]] = []
    hit = 0
    subsets: list[int] = []
    for text, needed in CASES:
        subset = _select_relevant_tools(text)
        names = {t["function"]["name"] for t in subset}
        subsets.append(len(subset))
        if needed in names:
            hit += 1
        else:
            misses.append((text, needed, len(subset)))

    recall = hit / len(CASES)
    print(f"tools offered per turn: mean {sum(subsets)/len(subsets):.1f} of {total}")
    print(f"router recall: {hit}/{len(CASES)} = {recall:.1%}")
    print()
    if misses:
        print("MISSES (the model cannot call a tool it never sees):")
        for text, needed, n in misses:
            print(f"  {text!r:<52} needs {needed:<28} (subset={n})")
    else:
        print("no misses")
    return 0 if recall >= 0.95 else 1


if __name__ == "__main__":
    sys.exit(main())
