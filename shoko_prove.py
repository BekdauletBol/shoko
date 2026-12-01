#!/usr/bin/env python3
"""shoko-prove: Shoko's replay proof for any HTTP service in any git repository.

Give it the requests that failed in production (one JSON object per line) and a
command that starts your service. It runs every release in an isolated git
worktree and replays the requests against it:

  bisect   find the first commit where the requests start failing
           shoko_prove.py bisect --good v1.4 --bad main --requests failed.jsonl \
               --start "uvicorn app:app --port {port}"

  verify   prove a fix: every failed request must now answer like the last good
           release, and a sample of healthy requests must not change
           shoko_prove.py verify --good v1.4 --candidate fix-branch \
               --requests failed.jsonl --healthy ok.jsonl --start "..."

Request lines look like {"method": "POST", "path": "/cart", "query": {...}, "body": {...}}.
A request "fails" if the status is 5xx (or one you list with --fail-status), or,
with --latency, if it is more than 2x (and 150 ms) slower than on the good release.
Exit code 0 means proven / found, 1 means not proven, 2 means a usage or setup error.
Writes a Markdown report to --report (handy as a pull-request comment in CI).
"""
import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def strip(data, volatile):
    if isinstance(data, dict):
        return {k: strip(v, volatile) for k, v in data.items() if k not in volatile}
    if isinstance(data, list):
        return [strip(x, volatile) for x in data]
    return data


class Release:
    """One commit checked out in its own worktree and running on its own port."""

    def __init__(self, args, rev):
        self.args, self.rev = args, rev
        self.sha = git(args.repo, "rev-parse", rev)
        self.path = tempfile.mkdtemp(prefix=f"shoko-{self.sha[:7]}-")
        git(args.repo, "worktree", "add", "-q", "--detach", self.path, self.sha)
        self.port = free_port()
        cmd = args.start.format(port=self.port)
        self.proc = subprocess.Popen(shlex.split(cmd), cwd=self.path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                     env=dict(os.environ, PORT=str(self.port), SHOKO_RELEASE=self.sha[:7]))
        self.error = self._wait()

    def _wait(self):
        deadline = time.time() + self.args.boot_timeout
        url = f"http://127.0.0.1:{self.port}{self.args.health}"
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return "exited during startup: " + (self.proc.stderr.read() or "")[-800:]
            try:
                if httpx.get(url, timeout=1).status_code < 500:
                    return None
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        return f"not healthy after {self.args.boot_timeout}s"

    def replay(self, reqs):
        out = []
        with httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=self.args.timeout) as c:
            for r in reqs:
                t0 = time.perf_counter()
                try:
                    resp = c.request(r.get("method", "GET"), r["path"], params=r.get("query"), json=r.get("body"))
                    status = resp.status_code
                    try:
                        body = strip(resp.json(), self.args.volatile)
                    except ValueError:
                        body = resp.text
                except httpx.HTTPError as exc:
                    status, body = 599, f"{type(exc).__name__}"
                out.append({"status": status, "ms": round((time.perf_counter() - t0) * 1000, 1), "body": body})
        return out

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        subprocess.run(["git", "-C", self.args.repo, "worktree", "remove", "--force", self.path], capture_output=True)
        shutil.rmtree(self.path, ignore_errors=True)


def failed(args, res, base=None):
    """Indexes of requests that count as failing on this release."""
    bad = []
    for i, r in enumerate(res):
        if r["status"] >= 500 or r["status"] in args.fail_status:
            bad.append(i)
        elif args.latency and base and r["ms"] > max(2 * base[i]["ms"], base[i]["ms"] + 150):
            bad.append(i)
    return bad


def load(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def run_release(args, rev, reqs):
    rel = Release(args, rev)
    try:
        if rel.error:
            return rel.sha, None, rel.error
        return rel.sha, rel.replay(reqs), None
    finally:
        rel.close()


def cmd_bisect(args):
    reqs = load(args.requests)
    commits = git(args.repo, "rev-list", "--reverse", f"{args.good}..{args.bad}").split()
    if not commits:
        sys.exit("no commits between --good and --bad")
    good_sha, base, err = run_release(args, args.good, reqs)
    if err:
        sys.exit(f"the good release does not start: {err}")
    if len(failed(args, base)) > len(reqs) / 2:
        return report(args, False, f"The requests already fail on {good_sha[:7]} (--good): not caused by these commits.", [])
    need = max(2, -(-len(reqs) // 4))
    probes = [(good_sha, 0, None)]

    def bad(i):
        sha, res, e = run_release(args, commits[i], reqs)
        k = len(failed(args, res, base)) if res else len(reqs)
        probes.append((sha, k, e))
        return k >= need

    lo, hi = 0, len(commits) - 1
    if not bad(hi):
        return report(args, False, f"The requests do not fail on {args.bad}: nothing to bisect.", probes)
    while lo < hi:
        mid = (lo + hi) // 2
        if bad(mid):
            hi = mid
        else:
            lo = mid + 1
    first = commits[lo]
    subject = git(args.repo, "show", "-s", "--format=%h %s (%an)", first)
    return report(args, True, f"First bad commit: **{subject}**. "
                  f"{len(reqs)} recorded requests replayed on {len(probes)} of {len(commits) + 1} releases.", probes, first=first)


def cmd_verify(args):
    reqs, ok_reqs = load(args.requests), (load(args.healthy) if args.healthy else [])
    rows, all_reqs = [], reqs + ok_reqs
    good_sha, base, err = run_release(args, args.good, all_reqs)
    if err:
        sys.exit(f"the good release does not start: {err}")
    cand_sha, cand, err = run_release(args, args.candidate, all_reqs)
    if err:
        return report(args, False, f"The candidate {cand_sha[:7]} does not start: {err}", [])
    fixed = 0
    for i, r in enumerate(reqs):
        b, c = base[i], cand[i]
        same = b["status"] == c["status"] and b["body"] == c["body"]
        fast = c["ms"] <= max(2 * b["ms"], b["ms"] + 150) if args.latency else True
        fixed += same and fast
        rows.append((f'{r.get("method", "GET")} {r["path"]}', f'{b["status"]} {b["ms"]}ms', f'{c["status"]} {c["ms"]}ms', same and fast))
    unchanged = sum(1 for b, c in zip(base[len(reqs):], cand[len(reqs):]) if b["status"] == c["status"] and b["body"] == c["body"])
    ok = fixed == len(reqs) and unchanged == len(ok_reqs) and len(reqs) > 0
    msg = (f'{"PROVEN" if ok else "NOT PROVEN"}: {fixed}/{len(reqs)} failed requests now answer like {good_sha[:7]}, '
           f'{unchanged}/{len(ok_reqs)} healthy requests unchanged (candidate {cand_sha[:7]}).')
    return report(args, ok, msg, [], rows=rows)


def report(args, ok, headline, probes, first=None, rows=None):
    lines = [f"### 証拠 Shoko replay proof — {'✅' if ok else '❌'}", "", headline, ""]
    if probes:
        lines += ["| release | failed requests reproduced |", "|---|---|"]
        lines += [f"| `{sha[:7]}`{' ← first bad' if sha == first else ''} | {('did not start: ' + e[:80]) if e else k} |" for sha, k, e in probes]
    if rows:
        lines += ["| request | last good release | candidate | match |", "|---|---|---|---|"]
        lines += [f"| `{r}` | {b} | {c} | {'✅' if m else '❌'} |" for r, b, c, m in rows[:30]]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.report:
        with open(args.report, "w") as f:
            f.write(text)
    return 0 if ok else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("bisect", "verify"):
        s = sub.add_parser(name)
        s.add_argument("--repo", default=".")
        s.add_argument("--good", required=True, help="a release where the requests worked")
        s.add_argument("--requests", required=True, help="JSONL file of requests that failed in production")
        s.add_argument("--start", required=True, help='command that starts the service; {port} is replaced, e.g. "uvicorn app:app --port {port}"')
        s.add_argument("--health", default="/health")
        s.add_argument("--latency", action="store_true", help="treat slow requests as failing (latency incidents)")
        s.add_argument("--fail-status", type=int, nargs="*", default=[])
        s.add_argument("--volatile", nargs="*", default=["trace_id", "request_id", "timestamp", "order_ref"])
        s.add_argument("--timeout", type=float, default=10)
        s.add_argument("--boot-timeout", type=float, default=30)
        s.add_argument("--report", help="write the Markdown report here")
        if name == "bisect":
            s.add_argument("--bad", required=True, help="a release where they fail (e.g. HEAD)")
        else:
            s.add_argument("--candidate", required=True, help="the commit or branch with the proposed fix")
            s.add_argument("--healthy", help="JSONL of requests that must keep their answers (regression sample)")
    args = p.parse_args()
    args.repo = os.path.abspath(args.repo)
    args.volatile = set(args.volatile)
    sys.exit(cmd_bisect(args) if args.cmd == "bisect" else cmd_verify(args))


if __name__ == "__main__":
    main()
