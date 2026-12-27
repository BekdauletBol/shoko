"""Shoko web app: the live demo shop, the 'break it' button, the agent stream."""
import json
import os
import random
import threading
import time

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import llm
from .orchestrator import AGENTS, Orchestrator
from .scenarios import SCENARIOS
from .shop_manager import ShopManager

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("SHOKO_DATA", os.path.join(os.path.dirname(HERE), "workspace"))
COOLDOWN = float(os.environ.get("SHOKO_COOLDOWN", "20"))

app = FastAPI(title="Shoko")
# the read-only API is public so anyone can inspect incidents and eval results from their own tools
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])
manager = ShopManager(DATA)
orch = Orchestrator(manager)
state = {"incident": None, "phase": "healthy", "last_break": 0, "approved": {}, "boot_error": None}
lock = threading.Lock()


@app.on_event("startup")
def boot():
    def _boot():
        try:
            manager.setup()
            manager.deploy(manager.healthy_sha)
            manager.start_traffic()
        except Exception as exc:  # surfaced in /api/status
            state["boot_error"] = str(exc)
    threading.Thread(target=_boot, daemon=True).start()


def _watch_and_investigate(scenario):
    """Simulated pager: wait until the monitors see the problem, then start the agents."""
    t0 = time.time()
    # some bugs only hit rare requests (e.g. the last page), and the free host is slow:
    # give the monitors up to a minute before paging anyway
    while time.time() - t0 < 60:
        time.sleep(1)
        if orch.tools.onset(manager.window_start) and time.time() - t0 > 10:
            break
    state["phase"] = "investigating"
    inc = orch.start(manager.window_start, scenario_hint=scenario)
    state["incident"] = inc.id
    while inc.status == "running":
        time.sleep(0.5)
    state["phase"] = "resolved-pending" if (inc.result or {}).get("status") == "proven" else "needs-human"


@app.post("/api/break")
def break_it(body: dict = None):
    body = body or {}
    with lock:
        if state["phase"] in ("breaking", "investigating"):
            raise HTTPException(409, "An incident is already in progress — watch it finish first.")
        if time.time() - state["last_break"] < COOLDOWN:
            raise HTTPException(429, f"Cool-down: try again in {int(COOLDOWN - (time.time() - state['last_break']))} s.")
        name = body.get("scenario")
        if name not in SCENARIOS:
            name = random.choice(list(SCENARIOS))
        state.update(phase="breaking", last_break=time.time(), incident=None)
    try:
        info = manager.trigger(name)
    except Exception as exc:
        state["phase"] = "healthy"
        raise HTTPException(500, f"could not deploy the change: {exc}")
    threading.Thread(target=_watch_and_investigate, args=(name,), daemon=True).start()
    return {"ok": True, "deployed": info["deployed"][:7]}


@app.post("/api/reset")
def reset():
    if state["phase"] in ("breaking", "investigating"):
        raise HTTPException(409, "Wait for the investigation to finish.")
    manager.reset()
    state.update(phase="healthy", incident=None)
    return {"ok": True}


@app.post("/api/incidents/{iid}/approve")
def approve(iid: str):
    inc = orch.incidents.get(iid)
    if not inc or not inc.result or inc.result.get("status") != "proven":
        raise HTTPException(400, "Only a proven fix can be approved.")
    sha = inc.result["fix"]["candidate_sha"]
    manager.deploy(sha)
    manager.profile = {}
    state["approved"][iid] = time.time()
    state["phase"] = "healthy"
    inc.emit("human", "approved", f"Approved by a human and deployed {sha[:7]}. Watch the error rate fall.")
    return {"ok": True, "deployed": sha[:7]}


@app.get("/api/status")
def status():
    providers = [p for p, _ in llm.providers()]
    return {"phase": state["phase"], "incident": state["incident"], "version": (manager.current or "")[:7],
            "boot_error": state["boot_error"], "llm": providers or ["offline-heuristics"],
            "agents": [{"id": a, "name": n, "llm": u} for a, n, u in AGENTS],
            "cooldown": max(0, int(COOLDOWN - (time.time() - state["last_break"]))),
            "deploys": orch.tools.q("SELECT ts, short, message, author FROM deploys ORDER BY ts DESC LIMIT 6") if manager.current else []}


@app.get("/api/metrics")
def metrics(seconds: int = 180, bucket: int = 5):
    if not manager.current:
        return {"buckets": []}
    since = time.time() - seconds
    rows = orch.tools.q("SELECT ts, client_ok, latency_ms FROM client_requests WHERE ts>=? ORDER BY ts", (since,))
    out = {}
    for r in rows:
        b = int(r["ts"] // bucket) * bucket
        d = out.setdefault(b, {"t": b, "n": 0, "fail": 0, "lat": []})
        d["n"] += 1
        d["fail"] += 1 - r["client_ok"]
        d["lat"].append(r["latency_ms"])
    res = []
    for b in sorted(out):
        d = out[b]
        lat = sorted(d.pop("lat"))
        d["p95"] = round(lat[int(0.95 * (len(lat) - 1))], 1)
        d["fail_rate"] = round(d["fail"] / d["n"], 3)
        res.append(d)
    return {"buckets": res, "now": time.time()}


@app.get("/api/incidents/{iid}")
def incident(iid: str, since: int = 0):
    inc = orch.incidents.get(iid)
    if not inc:
        raise HTTPException(404, "unknown incident")
    d = inc.to_dict()
    d["events"] = d["events"][since:]
    d.pop("scenario_hint", None)
    return JSONResponse(json.loads(json.dumps(d, default=str)))


@app.get("/api/eval")
def eval_results():
    p = os.path.join(os.path.dirname(HERE), "eval", "results.json")
    if not os.path.exists(p):
        return {"runs": []}
    with open(p) as f:
        return json.load(f)


@app.get("/replay.json")
def replay():
    return FileResponse(os.path.join(os.path.dirname(HERE), "docs", "replay.json"))


@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "static", "index.html"))
