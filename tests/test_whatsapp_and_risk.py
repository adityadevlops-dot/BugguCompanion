"""Test script for WhatsApp dummy contact alias resolution, risk tiers, and Brave CDP safety.

Marked ``live``: it writes a dummy contact into the real encrypted DB (then removes
it) and probes a real browser CDP port.  Run explicitly with ``-m live``.
"""

import pytest

from buggu import browser_ctrl, memory, tools

pytestmark = pytest.mark.live


def main() -> None:
    # 1. Verify every tool in TOOL_SCHEMAS has an explicit risk tier
    schema_names = {t["function"]["name"] for t in tools.TOOL_SCHEMAS}
    missing = schema_names - set(tools.TOOL_RISK_TIERS.keys())
    assert not missing, f"Missing risk tiers for tools: {missing}"
    print(f"RISK_TIERS_COVERAGE_OK: {len(schema_names)}/{len(schema_names)} tools classified")

    # 2. Save dummy contact & test Hinglish alias fuzzy resolution
    res_save = tools.execute_tool(
        "save_contact",
        {
            "display_name": "Test Bhai",
            "phone_e164": "+919999900001",
            "aliases": "dummy dost, test bro, bhai test",
        },
    )
    print("SAVE_CONTACT:", res_save)
    resolved = memory.resolve_contact("dummy dost")
    assert resolved and resolved["phone_e164"] == "+919999900001"
    print("RESOLVE_ALIAS_OK:", resolved["display_name"], resolved["phone_e164"])

    # 3. Test outbound_destructive confirmation gate on WhatsApp (confirmed=False)
    res_wa_unconfirmed = tools.execute_tool(
        "send_whatsapp_message",
        {"recipient": "dummy dost", "text": "Hi bhai, testing Buggu!", "confirmed": False},
    )
    print("WHATSAPP_UNCONFIRMED:", res_wa_unconfirmed)
    assert res_wa_unconfirmed.startswith("CONFIRM_REQUIRED:")

    # 4. Test outbound_destructive confirmation gate on delete_file (confirmed=False)
    # Use a temp directory: the old version wrote into one developer's absolute
    # path, which does not exist on any other machine.
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmpdir:
        dummy_file = Path(tmpdir) / "__dummy_del_test.txt"
        dummy_file.write_text("dummy", encoding="utf-8")
        try:
            res_del_unconfirmed = tools.execute_tool(
                "delete_file",
                {"path": str(dummy_file), "confirmed": False},
            )
            print("DELETE_UNCONFIRMED:", res_del_unconfirmed)
            assert res_del_unconfirmed.startswith("CONFIRM_REQUIRED:")
        finally:
            dummy_file.unlink(missing_ok=True)

    # 5. Verify Brave CDP localhost check (does not kill user's normal Brave)
    cdp_alive = browser_ctrl._cdp_alive()
    print("BRAVE_CDP_PROBE_LOCALHOST:", cdp_alive)

    # Clean up dummy contact
    with memory._get_conn() as conn:
        conn.execute("DELETE FROM contacts WHERE phone_e164 = '+919999900001'")
    print("PROMPT5_ALL_OK")


def test_whatsapp_and_risk_suite() -> None:
    """Live: writes a dummy contact, probes Brave CDP, then cleans up."""
    main()


if __name__ == "__main__":
    main()
