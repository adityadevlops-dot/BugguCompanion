"""Phase 4 probe: does an idle pooled HTTP/2 connection to Deepgram go stale?

Root-cause check for the logged ``WriteError [WinError 10053]``: the live log
shows a 6-minute gap between turns, then a write failure on the first request
after the gap.  If httpx reuses a connection Deepgram already closed, the write
fails exactly like that.

We open one connection, then reuse it after increasing idle gaps and record what
happens.  No retry here — we want the raw failure.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from buggu import config

GAPS = [0, 120, 300, 300]


def main() -> int:
    key = config.DEEPGRAM_API_KEY
    if not key:
        print("DEEPGRAM_API_KEY missing")
        return 2

    client = httpx.Client(
        http2=True,
        timeout=httpx.Timeout(6.0, connect=1.5),
        limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=300.0),
    )
    url = "https://api.deepgram.com/v1/projects"
    headers = {"Authorization": f"Token {key}"}

    for gap in GAPS:
        if gap:
            print(f"... idling {gap}s")
            time.sleep(gap)
        t = time.perf_counter()
        try:
            r = client.get(url, headers=headers)
            print(f"gap={gap:>3}s  OK {r.status_code} in {time.perf_counter() - t:.2f}s")
        except Exception as exc:
            cause = exc.__cause__
            print(
                f"gap={gap:>3}s  FAILED after {time.perf_counter() - t:.2f}s: "
                f"{type(exc).__name__}: {exc}"
                + (f"  (cause: {type(cause).__name__}: {cause})" if cause else "")
            )
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
