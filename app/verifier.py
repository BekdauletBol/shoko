"""Verifier: deterministic proof, no LLM involved.

It starts three isolated copies of the service (current release, last healthy
release, and the candidate fix) with telemetry switched off, replays the
requests that failed in production against each, compares the answers, and
runs the test suite on the candidate. A fix is accepted only if the replay
shows it behaves like the last healthy release on every failed request.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import uuid

import httpx

from shoko_prove import judge_probe, neighbours, representatives, siblings_in_code

VOLATILE = {"order_ref", "trace_id"}


def _normalise(data):
    if isinstance(data, dict):
        return {k: _normalise(v) for k, v in data.items() if k not in VOLATILE}
    if isinstance(data, list):
        return [_normalise(x) for x in data]
    return data


class Verifier:
    def __init__(self, manager, base_port=9102):
        self.m = manager
        self.base_port = base_port
        self.sandbox_root = os.path.join(manager.base, "sandbox")
        os.makedirs(self.sandbox_root, exist_ok=True)

    # ---------------------------------------------------------- sandboxes
    def make_candidate(self, base_sha, files=None, revert_sha=None):
        """Create an isolated worktree with the proposed change committed."""
        path = os.path.join(self.sandbox_root, "cand-" + uuid.uuid4().hex[:8])
        self.m.git("worktree", "add", "-q", "--detach", path, base_sha)
        env = {"GIT_AUTHOR_NAME": "Shoko", "GIT_AUTHOR_EMAIL": "shoko@bot", "GIT_COMMITTER_NAME": "Shoko",
               "GIT_COMMITTER_EMAIL": "shoko@bot"}
        if revert_sha:
            self.m.git("revert", "--no-edit", revert_sha, cwd=path, env=env)
        for rel, content in (files or {}).items():
            with open(os.path.join(path, rel), "w") as f:
                f.write(content)
        if files:
            self.m.git("add", "-A", cwd=path)
            self.m.git("commit", "-q", "-m", "shoko: proposed fix", cwd=path, env=env)
        sha = self.m.git("rev-parse", "HEAD", cwd=path).strip()
        diff = self.m.git("diff", "--unified=3", base_sha, sha, cwd=path)
        return path, sha, diff

    def _start(self, path, port, label):
        env = dict(os.environ, SHOP_VERSION=label, SHOP_TELEMETRY="0", PROVIDER_STATE_FILE=self.m.provider_file)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "shop:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=path, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 20
        while time.time() < deadline:
            if proc.poll() is not None:
                return None, (proc.stderr.read() or "")[-1500:]
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
                if r.status_code == 200 and r.json().get("version") == label:
                    return proc, ""
            except Exception:
                pass
            time.sleep(0.2)
        proc.kill()
        return None, "did not become healthy in 20s"

    def _replay(self, port, reqs):
        out = []
        with httpx.Client() as c:
            for r in reqs:
                params = json.loads(r["query"]) if r.get("query") else None
                body = json.loads(r["body"]) if r.get("body") else None
                trace_id, status, latency, _, data = self.m.send(
                    c, r["method"], r["path"], params, body, f"http://127.0.0.1:{port}", trace_id="replay")
                ok, note = self.m.client_check(r["path"], status, data)
                out.append({"status": status, "latency_ms": round(latency, 1), "ok": ok, "note": note,
                            "body": _normalise(data)})
        return out

    def run_tests(self, path):
        t0 = time.time()
        env = dict(os.environ, SHOP_TELEMETRY="0")
        try:
            p = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=path, env=env,
                               capture_output=True, text=True, timeout=120)
            tail = (p.stdout + p.stderr).strip().splitlines()[-1:] or [""]
            return {"passed": p.returncode == 0, "summary": tail[0], "seconds": round(time.time() - t0, 1)}
        except subprocess.TimeoutExpired:
            return {"passed": False, "summary": "tests timed out", "seconds": 120}

    # ---------------------------------------------------------- bisect
    def _probe(self, sha, port, reqs):
        proc, err = self._start(self.m.worktree(sha), port, sha[:7])
        if not proc:
            return None, err
        try:
            return self._replay(port, reqs), None
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def bisect(self, releases, failing, latency_mode=False):
        """Replay the failed production requests on releases in order (oldest = last known good
        candidate) and binary-search the first release where they fail: git bisect, but the test
        is real production traffic. Returns the index of the first bad release (or None)."""
        n = len(failing)
        base, err = self._probe(releases[0], self.base_port + 1, failing)
        if base is None:
            return {"error": f"could not start {releases[0][:7]}: {err}"}
        base_fail = sum(1 for r in base if not r["ok"] and r["status"] >= 500)
        probes = [{"sha": releases[0], "reproduced": base_fail if not latency_mode else 0, "n": n}]
        if n and base_fail / n > 0.5:
            return {"external": True, "probes": probes, "first_bad": None}
        need = max(2, -(-n // 4))

        def bad(i):
            res, e = self._probe(releases[i], self.base_port + 2, failing)
            if res is None:
                probes.append({"sha": releases[i], "error": e})
                return True   # a release that cannot even start counts as bad
            if latency_mode:
                k = sum(1 for r, b in zip(res, base) if r["latency_ms"] > max(2 * b["latency_ms"], b["latency_ms"] + 150))
            else:
                k = sum(1 for r in res if not r["ok"])
            probes.append({"sha": releases[i], "reproduced": k, "n": n})
            return k >= need

        lo, hi = 1, len(releases) - 1
        if not bad(hi):
            return {"probes": probes, "first_bad": None}
        while lo < hi:
            mid = (lo + hi) // 2
            if bad(mid):
                hi = mid
            else:
                lo = mid + 1
        return {"probes": probes, "first_bad": lo}

    # ---------------------------------------------------------- neighbour probes
    def probe(self, observed, focus, limit=int(os.environ.get("SHOKO_PROBES", "48")), sources=()):
        """Ask the candidate questions production never asked (needs the three sandboxes running).

        A patch that only special-cases the recorded requests passes a replay. Here its answer to a
        new request must equal the last healthy release, or the broken release where that one works
        (the change the commit intended). Anything else is an accident, and the patch is rejected."""
        as_dict = lambda r: {"method": r["method"], "path": r["path"], "query": json.loads(r["query"]) if r.get("query") else None,
                             "body": json.loads(r["body"]) if r.get("body") else None}
        as_row = lambda q: dict(q, query=json.dumps(q["query"]) if q["query"] is not None else None,
                                body=json.dumps(q["body"]) if q["body"] is not None else None)
        seen = [as_dict(r) for r in observed]
        # real requests and values from the code's own tables come on top of the budget for new questions
        known = representatives(seen, focus) + (extra := siblings_in_code(seen, sources, focus))
        qs, limit = known + neighbours(seen + extra, focus, 2 * limit), limit + len(known)
        ask = lambda port, q: (lambda a: dict(a, failed=not a["ok"]))(self._replay(port, [as_row(q)])[0])
        out = {"asked": 0, "new": 0, "same": 0, "intended": 0, "no_expectation": 0, "bad": 0, "samples": []}
        for q in qs:
            good = ask(self.base_port + 1, q)
            if good["failed"]:            # the last healthy release fails here too: nothing to compare with
                out["no_expectation"] += 1
                continue
            fix = ask(self.base_port, q)
            verdict = judge_probe(good, fix, lambda: ask(self.base_port + 2, q))
            slow = lambda: fix["latency_ms"] > max(2 * good["latency_ms"], good["latency_ms"] + 300)
            if verdict in ("same", "intended") and slow():
                for _ in range(2):   # one slow timing on a shared CPU is noise
                    again = ask(self.base_port, q)
                    fix["latency_ms"] = min(fix["latency_ms"], again["latency_ms"])
                verdict = "slow" if slow() else verdict
            out["asked"] += 1
            out["new"] += q["why"] != "seen in the traffic"
            bad = verdict in ("breaks", "unexplained", "slow")
            out["bad" if bad else verdict.replace(" ", "_")] += 1
            if bad or verdict == "intended":
                out["samples"].append({"request": f'{q["method"]} {q["path"]} {json.dumps(q["query"] if q["query"] is not None else q["body"])[:110]}',
                                       "why": q["why"], "verdict": verdict, "healthy": f'{good["status"]} {json.dumps(good["body"])[:110]}',
                                       "candidate": f'{fix["status"]} {json.dumps(fix["body"])[:110]}'})
            if out["bad"] >= 3 or out["asked"] >= limit:
                break   # enough evidence to reject; a hanging candidate would time out on every further question
        out["samples"] = sorted(out["samples"], key=lambda s: s["verdict"] == "intended")[:6]
        return out

    # ---------------------------------------------------------- main
    def verify(self, current_sha, healthy_sha, failing, regression, candidate_path=None, latency_mode=False, observed=()):
        """Replay `failing` (+ `regression` sample of previously successful requests); if that passes,
        probe requests near `observed` traffic."""
        report = {"replayed": len(failing), "regression_checked": len(regression)}
        procs = []
        try:
            cur_path = self.m.worktree(current_sha)
            healthy_path = self.m.worktree(healthy_sha)
            p_cur, err1 = self._start(cur_path, self.base_port + 2, current_sha[:7])
            p_ok, err2 = self._start(healthy_path, self.base_port + 1, healthy_sha[:7])
            procs += [p for p in (p_cur, p_ok) if p]
            if not (p_cur and p_ok):
                report["error"] = f"sandbox start failed: {err1 or err2}"
                return report
            cur = self._replay(self.base_port + 2, failing)
            base = self._replay(self.base_port + 1, failing)
            report["reproduced_on_current"] = sum(1 for r in cur if not r["ok"]) if not latency_mode else \
                sum(1 for r, b in zip(cur, base) if r["latency_ms"] > max(2 * b["latency_ms"], b["latency_ms"] + 150))
            report["fail_on_previous_release"] = sum(1 for r in base if not r["ok"] and r["status"] >= 500)
            report["samples"] = []
            if candidate_path:
                p_cand, err3 = self._start(candidate_path, self.base_port, "candidate")
                if not p_cand:
                    report["error"] = f"candidate failed to start: {err3}"
                    report["passed"] = False
                    return report
                procs.append(p_cand)
                cand = self._replay(self.base_port, failing)
                matches = 0
                for i, (c, b, r) in enumerate(zip(cand, base, failing)):
                    same = c["status"] == b["status"] and c["body"] == b["body"]
                    fast = c["latency_ms"] <= max(2 * b["latency_ms"], b["latency_ms"] + 150)
                    c_ms, b_ms = c["latency_ms"], b["latency_ms"]
                    for _ in range(2):
                        # a single slow timing on a shared CPU is noise: re-measure both sides
                        if not same or fast:
                            break
                        c_ms = min(c_ms, self._replay(self.base_port, [r])[0]["latency_ms"])
                        b_ms = min(b_ms, self._replay(self.base_port + 1, [r])[0]["latency_ms"])
                        fast = c_ms <= max(2 * b_ms, b_ms + 150)
                    c = dict(c, latency_ms=c_ms)
                    good = same and fast
                    matches += good
                    if len(report["samples"]) < 6:
                        report["samples"].append({
                            "request": f'{r["method"]} {r["path"]} {r.get("query") or ""}{(" " + r["body"][:80]) if r.get("body") else ""}',
                            "production": f'{cur[i]["status"]} {"" if (cur[i]["note"] or "").startswith("http") else cur[i]["note"]} {cur[i]["latency_ms"]}ms'.replace("  ", " "),
                            "previous_release": f'{b["status"]} {b["latency_ms"]}ms',
                            "candidate": f'{c["status"]} {c["latency_ms"]}ms', "match": good})
                report["candidate_matches"] = matches
                reg_c = self._replay(self.base_port, regression)
                reg_b = self._replay(self.base_port + 1, regression)
                report["regression_matches"] = sum(1 for c, b in zip(reg_c, reg_b)
                                                   if c["status"] == b["status"] and c["body"] == b["body"])
                report["tests"] = self.run_tests(candidate_path)
                report["replay_passed"] = (matches == len(failing) and report["regression_matches"] == len(regression)
                                           and report["tests"]["passed"] and len(failing) > 0
                                           # answering 500 like the previous release did is not a fix
                                           and 2 * report["fail_on_previous_release"] <= len(failing))
                if report["replay_passed"]:
                    code = [self.m.git("show", f"{healthy_sha}:{f}") for f in self.m.git("ls-tree", "-r", "--name-only", healthy_sha).split()
                            if f.endswith(".py") and "test" not in f]
                    report["probes"] = self.probe([*failing, *regression, *observed], {r["path"] for r in failing}, sources=code)
                report["passed"] = report["replay_passed"] and report["probes"]["bad"] == 0
            return report
        finally:
            for p in procs:
                p.terminate()
            for p in procs:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

    def cleanup(self, path):
        try:
            self.m.git("worktree", "remove", "--force", path)
        except Exception:
            shutil.rmtree(path, ignore_errors=True)
