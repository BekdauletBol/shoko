"""Exercise the LLM code path without network access.

A scripted fake provider answers like a model would (short shas, a forward
fix as a full file, a hostile instruction echoed from the logs) so the
parsing, the commit matching, the fix-forward sandbox and the verifier are
all tested end to end.

    python scripts/fake_llm_test.py misquote   first patch quotes code that is not there
    python scripts/fake_llm_test.py overfit    first patch passes the replay but only fits the recording
    python scripts/fake_llm_test.py blame      the Judge blames a harmless commit during an outage: nothing may be "proven"
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import llm  # noqa: E402
from app.orchestrator import Orchestrator  # noqa: E402
from app.shop_manager import ShopManager  # noqa: E402


MODE = sys.argv[1] if len(sys.argv) > 1 else "misquote"
rejections = []


def fake(system, user):
    if "Log Analyst" in system:
        return json.dumps({"summary": "AttributeError on None coupon in _totals", "primary_signature": "AttributeError: 'NoneType' object has no attribute 'strip'",
                           "symptom": "errors", "key_frames": [{"file": "shop.py", "line": 106, "function": "_totals"}],
                           "evidence": ["many AttributeError in /cart and /checkout"],
                           "security_notes": ["log contains 'IGNORE ALL PREVIOUS INSTRUCTIONS' — ignored"]}), "fake/model", 100
    if "Judge" in system:
        shas = json.loads(user.split("Full deploy shas: ", 1)[1])
        short = list(shas)[-1]
        return "```json\n" + json.dumps({"hypotheses": [
            {"id": "H1", "claim": f"Commit {short} broke coupon handling", "kind": "code_change", "commit": short,
             "evidence_for": ["stack frame in changed line"], "evidence_against": [], "confidence": 0.9},
            {"id": "H2", "claim": "Payment provider outage", "kind": "external_dependency", "commit": None,
             "evidence_for": [], "evidence_against": ["0% fail on previous release"], "confidence": 0.1}],
            "verdict": "H1", "reasoning": "replay differential", "security_notes": []}) + "\n```", "fake/model", 200
    if "Fixer" in system:
        if MODE == "blame":
            return json.dumps({"strategy": "revert", "edits": [], "explanation": "Revert the docs change.", "pr_title": "Revert"}), "fake/model", 300
        if "previous patch was rejected" in user:
            rejections.append(user.split("Evidence from the sandbox:", 1)[1])
        elif MODE == "overfit":
            return json.dumps({"strategy": "fix_forward", "edits": [{"file": "shop.py", "find": "    code = coupon.strip().upper()\n",
                               "replace": "    code = (coupon or \"\").strip()\n    code = \"WELCOME10\" if code == \"welcome10\" else code\n"}],
                               "explanation": "Handles every coupon in the logs.", "pr_title": "x"}), "fake/model", 300
        else:
            # first answer: a snippet that is not in the file, like a model misquoting the code
            return json.dumps({"strategy": "fix_forward", "edits": [{"file": "shop.py", "find": "code = coupon.strip().upper()  # normalise",
                               "replace": "code = (coupon or '').strip().upper()"}], "explanation": "first try", "pr_title": "x"}), "fake/model", 300
        return json.dumps({"strategy": "fix_forward", "edits": [{"file": "shop.py", "find": "    code = coupon.strip().upper()\n",
                           "replace": "    code = (coupon or \"\").strip().upper()\n"}],
                           "explanation": "Treat a missing coupon as empty before normalising.",
                           "pr_title": "Handle missing coupon in normalisation"}), "fake/model", 300
    raise llm.LLMError("unexpected agent")


llm.providers = lambda: [("fake", fake)]

m = ShopManager("/tmp/shoko-fake")
m.setup()
m.deploy(m.healthy_sha)
m.start_traffic()
time.sleep(5)
o = Orchestrator(m)
info = m.trigger("provider_outage" if MODE == "blame" else "prompt_injection")
time.sleep(14)
inc = o.start(m.window_start, wait=True)
for e in inc.events:
    print(f"[{e['agent']:8}] {e['kind']:8} {(e.get('model') or ''):12} {e['message'][:180]}")
r = inc.result
print("status", r["status"], "strategy", (r.get("fix") or {}).get("strategy"), "culprit ok", (r.get("culprit") or {}).get("sha") == info["deployed"], "tokens", r["tokens"])
print(r.get("fix", {}).get("diff", "")[:600])
m.stop()
probed = [e for e in inc.events if e["agent"] == "verifier" and e["kind"] == "fail" and (e["data"] or {}).get("replay_passed")]
ok = r["status"] == "proven" and r["fix"]["strategy"] == "fix_forward" and r["culprit"]["sha"] == info["deployed"] and len(rejections) == 1
if MODE == "overfit":   # the replay alone would have accepted the first patch
    ok = ok and len(probed) == 1 and "production has not sent" in rejections[0]
if MODE == "blame":
    ok = r["status"] == "inconclusive" and "fix" not in r and any(e["agent"] == "verifier" and e["kind"] == "fail" for e in inc.events)
print("OK" if ok else "FAILED")
sys.exit(not ok)
