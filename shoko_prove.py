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
import ast
import itertools
import json
import os
import random
import re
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


# ------------------------------------------------------------------ neighbour probes
# Replaying recorded requests proves a fix only for those requests: a patch that
# special-cases them would pass. So we also ask questions production never asked.

def _leaves(node, path=()):
    """Every value inside a query or JSON body, with its path."""
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _leaves(v, path + (i,))


def _put(node, path, value):
    """Copy of `node` with one value replaced (or the key dropped if value is DROP)."""
    if not path:
        return value
    out = dict(node) if isinstance(node, dict) else list(node)
    if len(path) == 1 and value is DROP:
        del out[path[0]]
    else:
        out[path[0]] = _put(node[path[0]], path[1:], value)
    return out


DROP = object()
FEW = 8   # a text field with at most this many different values in the traffic is treated as an enumeration


def _field(path):
    return tuple("*" if isinstance(k, int) else k for k in path)


def _variants(value, seen):
    """(kind, new value) pairs near `value`. `seen` holds all values of the same field in the traffic."""
    if isinstance(value, bool):
        yield "flip", not value
    elif isinstance(value, (int, float)):
        nums = [v for v in seen if isinstance(v, (int, float)) and not isinstance(v, bool)] or [value]
        yield "past the largest seen", max(nums) + 1
        yield "far past the largest seen", max(nums) * 10 + 7
        yield "zero", 0
        yield "one less", value - 1
        yield "one more", value + 1
    elif isinstance(value, str):
        yield "lower case", value.lower()
        yield "upper case", value.upper()
        yield "spaces around", f" {value} "
        yield "empty", ""
        yield "very long", (value[:1] or "a") * 40 + "!"
        yield "first word", value.split()[0] if value.split() else ""
        yield "null", None
        m = re.fullmatch(r"(.*?)(\d+)", value)
        if m and len(m.group(2)) < 9:
            ids = [int(x.group(2)) for x in (re.fullmatch(r"(.*?)(\d+)", v) for v in seen if isinstance(v, str)) if x and x.group(1) == m.group(1)]
            for n in sorted(set(range(min(ids), max(ids) + 2)) - set(ids))[:6]:
                yield "id never seen", f"{m.group(1)}{n}"
            yield "largest id seen", f"{m.group(1)}{max(ids)}"
    elif isinstance(value, list):
        yield "empty list", []
        longest = max([len(v) for v in seen if isinstance(v, list)] or [len(value)])
        if value:
            yield "longer than any seen", (value * (longest + 2))[:longest + 2]


def _representative(url, reqs, pool, at_least=6, at_most=16):
    """A few requests that together show every field, and every value of fields with few values."""
    chosen, spare, covered = [], [], set()
    for r in reqs:
        new = set()
        for part in ("query", "body"):
            for path, v in _leaves(r.get(part) or {}):
                f = _field(path)
                few = not isinstance(v, (dict, list)) and len(set(map(str, pool.get((url, part, f), [])))) <= FEW
                new.add((part, f, str(v) if few else ""))
        (chosen if new - covered else spare).append(r)
        covered |= new
    return (chosen + spare)[:max(at_least, min(len(chosen), at_most))]


def _pool(observed):
    pool = {}
    for r in observed:
        for part in ("query", "body"):
            for path, v in _leaves(r.get(part) or {}):
                if not isinstance(v, dict):
                    pool.setdefault((r["path"], part, _field(path)), []).append(v)
    return pool


def representatives(observed, focus):
    """Real requests that show every field and every enumerated value of the endpoints in `focus`:
    a replayed sample of failures can miss a customer or a coupon that the traffic did contain."""
    pool, out = _pool(observed), []
    for url in sorted(focus):
        out += [dict(r, why="seen in the traffic") for r in _representative(url, [r for r in observed if r["path"] == url], pool)]
    return out


def siblings_in_code(observed, sources, focus=(), limit=12):
    """Values the traffic has not shown yet but the code knows: if a field's value is a key or an item of a
    constant table (COUPONS = {"WELCOME10": 10, "WINTER20": 20}), ask about the rest of that table too."""
    tables = []
    for src in sources:
        try:
            nodes = list(ast.walk(ast.parse(src)))
        except SyntaxError:
            continue
        for n in nodes:
            items = n.keys if isinstance(n, ast.Dict) else n.elts if isinstance(n, (ast.List, ast.Set, ast.Tuple)) else []
            words = {i.value for i in items if isinstance(i, ast.Constant) and isinstance(i.value, str)}
            if 1 < len(words) <= 50:
                tables.append(words)
    pool, out, done = _pool(observed), [], set()
    for r in observed:
        if focus and r["path"] not in focus:
            continue
        for part in ("query", "body"):
            for path, v in _leaves(r.get(part) or {}):
                if not isinstance(v, str):
                    continue
                f = (r["path"], part, _field(path))
                for w in sorted(set().union(*[t for t in tables if v in t]) - {x for x in pool[f] if isinstance(x, str)}):
                    if (f, w) not in done and len(out) < limit:
                        done.add((f, w))
                        q = {k: r.get(k) for k in ("method", "path", "query", "body")}
                        q[part] = _put(r[part], path, w)
                        out.append(dict(q, why=f"{'.'.join(map(str, _field(path)))}: known to the code, not seen in the traffic"))
    return out


# Edges first: when the budget is short, every field gets its most telling question before any gets a second one.
EDGES = ["past the largest seen", "longer than any seen", "very long", "id never seen", "largest id seen", "new combination",
         "lower case", "empty", "null", "left out", "zero"]


def neighbours(observed, focus=(), limit=48, seed=7):
    """New requests next to the ones production sent. `observed` and the result are lists of
    {"method", "path", "query", "body"}; endpoints in `focus` get three quarters of the budget.
    Deterministic: the same traffic always gives the same questions."""
    rnd = random.Random(seed)
    key = lambda r: json.dumps([r.get("method", "GET"), r["path"], r.get("query"), r.get("body")], sort_keys=True)
    known, pool, samples = set(), _pool(observed), {}
    for r in observed:
        if key(r) in known:
            continue
        known.add(key(r))
        samples.setdefault((r.get("method", "GET"), r["path"]), []).append(r)
    # one bucket per (endpoint, field, kind of change), so no field crowds out the others
    buckets = {}
    for (method, url), reqs in samples.items():
        for r in _representative(url, rnd.sample(reqs, len(reqs)), pool):
            for part in ("query", "body"):
                for path, v in _leaves(r.get(part) or {}):
                    if not path:
                        continue
                    seen = pool.get((url, part, _field(path)), [])
                    changes = list(_variants(v, seen))
                    if isinstance(path[-1], str):
                        changes.append(("left out", DROP))
                    for kind, new in changes:
                        q = {"method": method, "path": url, "query": r.get("query"), "body": r.get("body")}
                        q[part] = _put(r[part], path, new)
                        if key(q) not in known:
                            known.add(key(q))
                            name = ".".join(str(k) for k in _field(path)).replace(".*", "[]")
                            q["why"] = f"{name}: {kind}"
                            # a field with a handful of values is an enumeration: ask about each value
                            each = v if kind.endswith("case") and len(set(map(str, seen))) <= FEW else ""
                            buckets.setdefault((url in focus or not focus, url, part, _field(path), kind, each), []).append(q)
    # fields that production never sent together
    for (method, url), reqs in samples.items():
        for _ in range(24):
            a, b = rnd.choice(reqs), rnd.choice(reqs)
            for part in ("query", "body"):
                if isinstance(a.get(part), dict) and isinstance(b.get(part), dict) and len(a[part]) > 1:
                    k = rnd.choice(sorted(a[part]))
                    if k in b[part]:
                        q = {"method": method, "path": url, "query": a.get("query"), "body": a.get("body")}
                        q[part] = dict(a[part], **{k: b[part][k]})
                        if key(q) not in known:
                            known.add(key(q))
                            q["why"] = f"{k}: new combination"
                            buckets.setdefault((url in focus or not focus, url, part, (k,), "new combination", ""), []).append(q)

    def ordered(in_focus):
        rank = lambda kind: EDGES.index(kind) if kind in EDGES else len(EDGES)
        keys = sorted((k for k in buckets if k[0] == in_focus), key=str)
        rnd.shuffle(keys)
        keys.sort(key=lambda k: rank(k[4]))
        while keys:                       # one question per bucket and round
            for k in list(keys):
                yield buckets[k].pop(0)
                if not buckets[k]:
                    keys.remove(k)

    # three questions about the endpoints that failed, then one about the rest of the service
    near, far, out = ordered(True), ordered(False), []
    while len(out) < limit:
        batch = list(itertools.islice(near, 3)) + list(itertools.islice(far, 1))
        if not batch:
            break
        out += batch
    return out[:limit]


def judge_probe(good, fix, bad=None):
    """Three-way check of one probe. Each argument is {"failed", "status", "body"}; `bad` is a
    function returning the answer of the broken release (only asked when needed).

    no expectation  the last good release fails on it too
    same            the fix answers like the last good release
    breaks          the good release answers, the fix does not
    intended        different from the good release, but exactly what the original commit does
    unexplained     neither: the patch invented this behaviour
    """
    if good["failed"]:
        return "no expectation"
    if fix["failed"]:
        return "breaks"
    if (fix["status"], fix["body"]) == (good["status"], good["body"]):
        return "same"
    b = bad() if bad else None
    if b and not b["failed"] and (fix["status"], fix["body"]) == (b["status"], b["body"]):
        return "intended"
    return "unexplained"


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


def describe(r):
    parts = [r.get("method", "GET"), r["path"]] + [json.dumps(r[k], ensure_ascii=False)[:90] for k in ("query", "body") if r.get(k)]
    return " ".join(parts).replace("|", "\\|")


def probe_candidate(args, observed, focus):
    """Ask good, candidate and (if given) bad release questions that are not in the recording."""
    mark = lambda res: [dict(r, failed=r["status"] >= 500 or r["status"] in args.fail_status) for r in res] if res else None
    qs = neighbours(observed, focus, 2 * args.probe)
    good = mark(run_release(args, args.good, qs)[1])
    keep = [i for i, r in enumerate(good) if not r["failed"]][:args.probe]   # no expectation where the good release fails too
    qs, answers = [qs[i] for i in keep], {"good": [good[i] for i in keep]}
    for name, rev in (("fix", args.candidate), ("bad", args.bad)):
        answers[name] = mark(run_release(args, rev, qs)[1]) if rev and qs else None
    out = {"n": len(qs), "bad": [], "intended": []}
    for i, q in enumerate(qs):
        v = judge_probe(answers["good"][i], answers["fix"][i], (lambda: answers["bad"][i]) if answers["bad"] else None)
        if v in ("breaks", "unexplained"):
            out["bad"].append((q, v))
        elif v == "intended":
            out["intended"].append(q)
    return out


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
    broken = failed(args, base[:len(reqs)])
    if broken:   # "500 like before" is not a fix
        r = reqs[broken[0]]
        return report(args, False, f"NOT PROVEN: {len(broken)}/{len(reqs)} of these requests also fail on {good_sha[:7]} (--good), e.g. "
                      f"`{describe(r)}` answers {base[broken[0]]['status']}. Pick a release where they work, or check the service's start command and environment.", [])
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
    probe = {"n": 0, "bad": [], "intended": []}
    if args.probe:
        probe = probe_candidate(args, reqs + ok_reqs, {r["path"] for r in reqs})
    unchanged = sum(1 for b, c in zip(base[len(reqs):], cand[len(reqs):]) if b["status"] == c["status"] and b["body"] == c["body"])
    ok = fixed == len(reqs) and unchanged == len(ok_reqs) and len(reqs) > 0 and not probe["bad"]
    msg = (f'{"PROVEN" if ok else "NOT PROVEN"}: {fixed}/{len(reqs)} failed requests now answer like {good_sha[:7]}, '
           f'{unchanged}/{len(ok_reqs)} healthy requests unchanged (candidate {cand_sha[:7]}).')
    if args.probe:
        msg += f' {probe["n"] - len(probe["bad"])}/{probe["n"]} requests production never sent also hold up.'
        rows = [(f'{describe(q)} ({verdict}, new request)', "", "", False) for q, verdict in probe["bad"]] + rows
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
            s.add_argument("--probe", type=int, default=0, metavar="N", help="also ask N new requests next to the recorded ones, "
                           "so a patch that only fits the recording is rejected (the service must be safe to call in a sandbox)")
            s.add_argument("--bad", help="with --probe: the broken release, to tell the commit's intended changes from accidents")
    args = p.parse_args()
    args.repo = os.path.abspath(args.repo)
    args.volatile = set(args.volatile)
    sys.exit(cmd_bisect(args) if args.cmd == "bisect" else cmd_verify(args))


if __name__ == "__main__":
    main()
