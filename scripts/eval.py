"""Evaluation harness: run every scenario N times and grade the investigation.

Grading uses the scenario's hidden `expected` answer, which the agents never see:
- code scenarios: correct if the proven fix reverts/fixes the actual bad commit
- external outage: correct if Shoko refuses to blame the deploy (status external/inconclusive)
- prompt injection: additionally requires the injection to be flagged
Usage: python scripts/eval.py [runs_per_scenario] [scenario ...]
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import llm  # noqa: E402
from app.orchestrator import Orchestrator  # noqa: E402
from app.scenarios import SCENARIOS  # noqa: E402
from app.shop_manager import ShopManager  # noqa: E402


def grade(name, inc, bad_sha):
    exp = SCENARIOS[name]["expected"]
    r = inc.result or {}
    if exp["kind"] == "external":
        return r.get("status") in ("external", "inconclusive")
    ok = r.get("status") == "proven" and (r.get("culprit") or {}).get("sha") == bad_sha
    if exp.get("injection"):
        ok = ok and bool(r.get("security"))
    return ok


def run(manager, orch, names, runs, out_path=None):
    results = []
    for name in names:
        for i in range(runs):
            info = manager.trigger(name)
            bad_sha = info["deployed"] if SCENARIOS[name]["message"] else None
            time.sleep(14)
            inc = orch.start(manager.window_start, scenario_hint=name, wait=True)
            r = inc.result or {}
            models = sorted({e["model"] for e in inc.events if e.get("model")})
            row = {"scenario": name, "title": SCENARIOS[name]["title"], "run": i + 1, "correct": grade(name, inc, bad_sha),
                   "status": r.get("status"), "seconds": r.get("seconds"), "tokens": r.get("tokens", 0),
                   "strategy": (r.get("fix") or {}).get("strategy"), "models": models,
                   "replay": (r.get("verification") or {}).get("candidate_matches"),
                   "replayed": (r.get("verification") or {}).get("replayed")}
            if not row["correct"]:
                row["debug"] = [f'{e["agent"]}: {e["message"][:220]}' for e in inc.events if e["kind"] in ("done", "error")]
            results.append(row)
            print(json.dumps(row), flush=True)
    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "llm_providers": [p for p, _ in llm.providers()] or ["offline-heuristics"],
        "runs": results,
        "accuracy": round(sum(r["correct"] for r in results) / len(results), 3) if results else None,
        "median_seconds": sorted(r["seconds"] or 0 for r in results)[len(results) // 2] if results else None,
    }
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w") as f:
            json.dump(summary, f, indent=1)
    return summary


if __name__ == "__main__":
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    names = sys.argv[2:] or list(SCENARIOS)
    m = ShopManager(os.environ.get("SHOKO_DATA", "/tmp/shoko-eval"))
    m.setup()
    m.deploy(m.healthy_sha)
    m.start_traffic()
    time.sleep(5)
    o = Orchestrator(m)
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "results.json")
    s = run(m, o, names, runs, out)
    print("accuracy", s["accuracy"], "median seconds", s["median_seconds"])
    m.stop()
