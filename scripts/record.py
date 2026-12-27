"""Record one real incident from a running Shoko so the page can play it back without a server.

    python scripts/record.py https://shoko-ssfc.onrender.com release_train

Writes docs/replay.json and docs/index.html (the same page as the app). GitHub Pages serves them
instantly, while a free server may need a minute to wake up.
"""
import json
import os
import shutil
import sys
import time

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app.scenarios import SCENARIOS  # noqa: E402


def wait(c, what, ready, timeout):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = c.get("/api/status").json()
            if ready(s):
                return s
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1.5)
    sys.exit(f"timed out: {what}")


def main(url, scenario):
    with httpx.Client(base_url=url, timeout=60) as c:
        wait(c, "server start", lambda s: s["version"] and s["phase"] not in ("breaking", "investigating") and not s["cooldown"], 240)
        c.post("/api/reset").raise_for_status()
        time.sleep(30)                                     # a quiet stretch of healthy traffic for the chart
        started = c.get("/api/metrics").json()["now"]
        c.post("/api/break", json={"scenario": scenario}, timeout=180).raise_for_status()
        status = wait(c, "investigation", lambda s: s["incident"] and s["phase"] in ("resolved-pending", "needs-human"), 900)
        inc = c.get(f"/api/incidents/{status['incident']}").json()
        time.sleep(3)
        metrics = c.get("/api/metrics", params={"seconds": 900}).json()["buckets"]
    lead = 12                                              # seconds of healthy traffic before the bad deploy
    t0 = started - lead
    begins = inc["created"] - t0
    data = {"title": SCENARIOS[scenario]["title"], "recorded_at": time.strftime("%d %B %Y", time.gmtime()),
            "where": "on a local machine" if "localhost" in url or "127.0.0.1" in url else "on the public demo", "t0": round(t0, 1), "investigation_starts": round(begins, 1),
            "status": {k: status[k] for k in ("version", "llm", "agents", "deploys", "boot_error")}, "incident": inc,
            "metrics": [dict(b, t=round(b["t"] - t0, 1)) for b in metrics if b["t"] >= t0 - 170]}
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    with open(os.path.join(ROOT, "docs", "replay.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    shutil.copy(os.path.join(ROOT, "app", "static", "index.html"), os.path.join(ROOT, "docs", "index.html"))
    models = sorted({e["model"] for e in inc["events"] if e.get("model")})
    print(f"recorded {scenario}: {(inc.get('result') or {}).get('status')}, {len(inc['events'])} events, models {models}")


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"), sys.argv[2] if len(sys.argv) > 2 else "release_train")
