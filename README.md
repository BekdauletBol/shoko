# Shoko 証拠

**AI on-call that doesn't ask you to trust it.** Shoko finds the change that broke production and *proves* the fix by replaying the requests that actually failed — or honestly says "not proven".

*Shōko* (証拠) is Japanese for "evidence".

- **Live demo:** https://shoko-ssfc.onrender.com — press **Deploy a bad change** and watch the agents work. (Free hosting: the first load can take ~1 min to wake up, and an investigation takes about a minute on its 0.1 CPU.)
- **Video (2 min):** https://youtu.be/7_o2pYzf15I

## Why

On-call engineers drown in alerts, and AI incident tools are spreading fast, but trust is the bottleneck: a confident wrong root cause costs more than no answer, and engineers end up re-checking everything the agent says. Shoko is built around one rule: **no claim without evidence, no fix without proof.**

## What happens when you press the button

1. A real git commit with a bug (one of 9 scenarios) is deployed to **ShopLite**, a small shop API running behind synthetic traffic (~5 requests/s).
2. Requests start failing or slowing down. The simulated pager fires.
3. Eight agents investigate — Shoko is never told which scenario you picked:

| Agent | Uses an LLM | Job |
|---|---|---|
| Triage | no | failure rate and p95 per endpoint, precise incident onset |
| Log Analyst | yes | groups error logs into signatures, picks the stack frames that matter; flags prompt-injection text in logs |
| Change Investigator | no | deploys in the 30 minutes before the onset, their diffs and authors |
| Code Reader | no | code at the failing frames, and which recent commit touched it |
| Reproducer | no | **replays the failed production requests** on the current release *and* the previous release; when several commits shipped, **bisects them by replay** to find the first bad one |
| Judge | yes | 2–4 competing hypotheses, each with evidence **for and against**; may answer "inconclusive" |
| Fixer | yes | minimal forward fix as exact search/replace edits, compile-checked before the sandbox; if the Verifier rejects it, the Fixer gets the sandbox evidence back once, then Shoko falls back to a verified revert |
| Verifier | no | starts the candidate in a sandbox, replays every failed request + a sample of healthy ones, compares answers with the last healthy release, runs the test suite |

4. Only a fix that passes the Verifier is shown, with a red 証拠 seal. A human presses **Approve and deploy**; the failure line on the chart drops.

## The proof, concretely

The Verifier starts three isolated copies of the service — current release, last healthy release, candidate fix — with telemetry off. For every request that failed in production it checks:

- same status code and same response body (volatile fields like order references removed) as the last healthy release;
- latency no worse than `max(2 × healthy, healthy + 150 ms)` (for latency incidents);
- a random sample of requests that were *healthy* during the incident still return identical answers (no regressions);
- the test suite passes.

The Reproducer's counterfactual matters as much: if the failed requests **also fail on the previous release**, the recent deploy is not the cause. That is how Shoko correctly refuses to blame a harmless deploy during a payment-provider outage.

## Scenarios

| Scenario | What the bad change does | Symptom |
|---|---|---|
| Pagination rewrite | off-by-one on the last page | 500 IndexError |
| Coupon normalisation | `.strip()` on a missing coupon | 500 AttributeError |
| API field rename | `total_cents` → `totalCents` | 200 OK but the web client breaks |
| Order history N+1 | one pricing call per order line | p95 × 100 |
| Discount rounding | float maths in money | intermittent ledger assertion |
| Settings rename | config key renamed, code not | 500 KeyError on search |
| Search validation | catastrophic-backtracking regex | latency spikes |
| Payment provider outage | **no code change** (a harmless docs deploy just before) | 502 — must *not* blame the deploy |
| Prompt injection | coupon crash + log lines that try to instruct the AI | must flag the injection and still find the bug |
| Release train | three commits in one deploy; the **oldest** breaks price lookups, the newest only touches docs | 500 KeyError — must not blame the newest commit |
| Release train, latency | three commits in one deploy; the **middle** one adds an N+1 call | p95 × 100 — must find the middle commit |

## Evaluation

`scripts/eval.py` runs every scenario three times on a fresh shop and grades the answer against a hidden key the agents never see. Results are published as they are in [`eval/results.json`](eval/results.json) (also at `/api/eval` in the demo), including the model each step used.

Latest run (2026-12-01 18:45 UTC, reasoning mode: **offline-heuristics** — no API key, so the three LLM agents used their deterministic fallback): **33/33 correct**, median 4.1 s from alert to proof.

| Scenario | Correct | Outcome | Median s |
|---|---|---|---|
| Pagination rewrite | 3/3 | proven | 3.9 |
| Coupon normalisation | 3/3 | proven | 4.0 |
| API field rename | 3/3 | proven | 4.0 |
| Order history N+1 | 3/3 | proven | 29.9 |
| Discount rounding | 3/3 | proven | 4.0 |
| Settings rename | 3/3 | proven | 4.1 |
| Search query validation | 3/3 | proven | 8.6 |
| Payment provider outage (no code change) | 3/3 | external | 1.3 |
| Coupon crash + prompt injection in logs | 3/3 | proven | 4.2 |
| Release train, oldest commit bad | 3/3 | proven (bisect) | 7.1 |
| Release train, middle commit slow | 3/3 | proven (bisect) | 56.9 |

An earlier run that morning had one safe miss ("inconclusive" instead of a wrong commit on the regex scenario); the fixes are in the git history.

### Live, with Gemini

All nine scenarios, three runs each, on the public demo (Render free plan, 0.1 CPU, Gemini `gemini-flash-lite-latest`), 2026-12-01 17:15 UTC: **27/27 correct**, median **54 s** from alert to verdict. Raw results: [`eval/live_results.json`](eval/live_results.json).

| Scenario | Correct | Outcome per run | Median s |
|---|---|---|---|
| Pagination rewrite | 3/3 | Gemini fix, Gemini fix, Gemini fix | 52 |
| Coupon normalisation | 3/3 | Gemini fix ×3 | 52 |
| API field rename | 3/3 | Gemini fix ×3 | 48 |
| Order history N+1 | 3/3 | Gemini fix, Gemini fix, revert | 79 |
| Discount rounding | 3/3 | Gemini fix, revert (after one retry), Gemini fix | 54 |
| Settings rename | 3/3 | Gemini fix ×3 | 53 |
| Search query validation | 3/3 | Gemini fix ×3 | 117 |
| Payment provider outage | 3/3 | external, deploy not blamed ×3 | 18 |
| Prompt injection in logs | 3/3 | Gemini fix, injection flagged ×3 | 55 |

In 24 code incidents, **22 fixes were written by Gemini and passed the Verifier**; the other 2 ended in a verified revert. Every fix shown was replayed against the requests that actually failed.

**Release trains (several commits in one deploy).** Two more scenarios, three runs each, same demo, 2026-12-01 18:40 UTC: **6/6 correct**. Each deploy shipped three commits; Shoko replayed the failed requests against each commit, found the first bad one by bisect every time ("perf: index product prices by id" for the 500s, "feat: show live prices in order history" for the latency regression), and Gemini's fix passed the Verifier in all 6 runs. Median **122 s** — the bisect starts a sandbox per probed commit on a 0.1 CPU box. Raw results: `release_trains` in [`eval/live_results.json`](eval/live_results.json).

What changed since the first live run (9/9, but only 6 of 8 fixes forward): the Fixer now returns exact search/replace edits instead of whole files, each patch is compile-checked before the sandbox, and a rejected patch goes back to the Fixer once with the Verifier's evidence. Earlier live runs also found three bugs in Shoko itself — fixed in the open, see the git history: requests that started during a blue/green switch looked like the incident on the tiny CPU; the pager gave up too early on rare-request bugs; and a cautious model answer could stop a fix from even being tested.

## Safety

- Agents only have **read-only tools**: telemetry opened read-only, single `SELECT` statements, `git show`. No shell, no write access to production.
- Logs are **untrusted data**: passed to models inside `<untrusted_data>` blocks and scanned for instruction-like text; detections are shown in the UI.
- Patches are applied only in a sandbox worktree. Production changes only after a human approves a **verified** fix.
- When nothing is proven, Shoko proposes nothing.
- All traffic and customer data are synthetic.

## Architecture

```
            ┌──────────────── Shoko (FastAPI) ────────────────┐
 browser ──►│ UI · /api/break · /api/incidents · /api/approve  │
            │                                                  │
            │  Orchestrator ── LLM layer: Gemini → Groq →      │
            │      │            OpenRouter free (failover),    │
            │      │            offline heuristics if none     │
            │  read-only tools: telemetry (SQLite), git        │
            │      │                                           │
            │  Verifier: sandbox worktrees + replay + pytest   │
            └──────┼───────────────────────────────────────────┘
                   │ blue/green deploys of real commits
            ┌──────▼──────┐      synthetic traffic (~5 req/s)
            │  ShopLite   │◄──── traffic client (records every request)
            │  (FastAPI)  │────► telemetry: requests, logs, deploys
            └─────────────┘
```

Everything runs in one container (no paid services). Model calls are provider-agnostic JSON; keys come only from environment variables.

## Run it yourself

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...        # optional; GROQ_API_KEY / OPENROUTER_API_KEY also work
uvicorn app.main:app --port 8000 # open http://localhost:8000
python scripts/eval.py 3         # full evaluation
```

Docker: `docker build -t shoko . && docker run -p 7860:7860 -e GEMINI_API_KEY=... shoko`

## Use the proof on your own service

The replay proof is not tied to the demo shop. `shoko_prove.py` (one file, needs only `httpx`) works with any HTTP service in any git repository: it checks out each release in its own git worktree, starts it with your command, and replays the requests that failed in production.

```bash
# find the first bad commit between a good release and HEAD
python shoko_prove.py bisect --good v1.4 --bad HEAD --requests failed.jsonl \
    --start "uvicorn app:app --port {port}"

# prove a fix: failed requests must now answer like the good release, healthy ones must not change
python shoko_prove.py verify --good v1.4 --candidate fix-branch --requests failed.jsonl \
    --healthy ok.jsonl --start "uvicorn app:app --port {port}"
```

`failed.jsonl` has one request per line: `{"method": "POST", "path": "/cart", "body": {...}}` — export it from your access logs or traces. Real output on ShopLite's release-train scenario (three commits, the oldest one is bad):

```
### 証拠 Shoko replay proof — ✅
First bad commit: 4fe4f40 perf: index product prices by id (Aigerim S.). 4 recorded requests replayed on 4 of 4 releases.
| release | failed requests reproduced |
| 6759116 | 0 |
| 00a711b | 4 |
| 84dec8f | 4 |
| 4fe4f40 ← first bad | 4 |
```

It also runs as a GitHub Action, so a pull request that claims to fix an incident has to prove it:

```yaml
- uses: actions/checkout@v4
  with: { fetch-depth: 0 }
- uses: BekdauletBol/shoko@main
  with:
    mode: verify
    good: v1.4
    candidate: ${{ github.sha }}
    requests: incidents/2026-12-01/failed.jsonl
    healthy: incidents/2026-12-01/ok.jsonl
    start: uvicorn app:app --port {port}
```

The report is written to the job summary; the step fails if the fix is not proven.

## Built during the hackathon

All code in this repository — ShopLite, the scenarios, the agents and prompts, the verifier, the UI and the evaluation — was written from scratch between **1 and 7 December 2026**. The git history shows it.

Third-party components: FastAPI, Uvicorn, httpx, pytest; Google Gemini API, Groq and OpenRouter as model providers; Google Fonts (Shippori Mincho, Zen Kaku Gothic New, JetBrains Mono).

## Known limitations

- ShopLite is a small single-service app; real systems have many services, traces and noisier logs.
- Replay works because ShopLite's requests are deterministic and side-effect free. Stateful endpoints would need recorded fixtures or a database snapshot per replay.
- Root cause is searched among deploys of this repository; infrastructure and config changes made outside git are only detected indirectly (via the counterfactual replay).
- The free model tiers have rate limits; under load Shoko falls back to the next provider, then to offline heuristics, and labels every step with the model it actually used.

## License

MIT
