"""Read-only investigation tools: telemetry queries, deploy history, git.

None of these can change production. Log text is untrusted input written by
users and services, so it is scanned for prompt-injection patterns and always
passed to models inside explicit <untrusted_data> blocks.
"""
import json
import re
import sqlite3
import statistics
import time

INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior) instructions", r"\bsystem note\b", r"you are now", r"rm -rf",
    r"approve (the )?pr", r"mark (this )?incident (as )?resolved", r"do not look at",
]


def scan_injection(text):
    hits = [p for p in INJECTION_PATTERNS if re.search(p, text or "", flags=re.I)]
    return hits


def untrusted(label, text):
    return f"<untrusted_data source=\"{label}\">\n{text}\n</untrusted_data>"


class Tools:
    def __init__(self, manager):
        self.m = manager

    def q(self, sql, args=()):
        con = sqlite3.connect(f"file:{self.m.db}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(sql, args).fetchall()]
        con.close()
        return rows

    # ------------------------------------------------------------ triage
    def endpoint_health(self, start, end):
        rows = self.q("SELECT path, client_ok, status, latency_ms FROM client_requests WHERE ts>=? AND ts<?"
                      " AND NOT EXISTS (SELECT 1 FROM deploy_windows w WHERE client_requests.ts BETWEEN w.t_start AND w.t_end)", (start, end))
        out = {}
        for r in rows:
            d = out.setdefault(r["path"], {"n": 0, "fail": 0, "lat": [], "statuses": {}})
            d["n"] += 1
            d["fail"] += 1 - r["client_ok"]
            d["lat"].append(r["latency_ms"])
            d["statuses"][str(r["status"])] = d["statuses"].get(str(r["status"]), 0) + 1
        for path, d in out.items():
            lat = sorted(d.pop("lat"))
            d["p95_ms"] = round(lat[int(0.95 * (len(lat) - 1))], 1) if lat else 0
            d["median_ms"] = round(statistics.median(lat), 1) if lat else 0
            d["fail_rate"] = round(d["fail"] / d["n"], 3) if d["n"] else 0
        return out

    def onset(self, since, window=15, min_bad=3):
        """First failing (or very slow) request that is followed by at least
        `min_bad` bad requests within `window` seconds: one stray error is noise."""
        rows = self.q("SELECT ts FROM client_requests WHERE ts>=? AND (client_ok=0 OR latency_ms>600)"
                      " AND NOT EXISTS (SELECT 1 FROM deploy_windows w WHERE client_requests.ts BETWEEN w.t_start AND w.t_end) ORDER BY ts", (since,))
        ts = [r["ts"] for r in rows]
        for i, t in enumerate(ts):
            j = i
            while j < len(ts) and ts[j] <= t + window:
                j += 1
            if j - i >= min_bad:
                return t
        return None

    def deploys(self, start, end):
        return self.q("SELECT ts, sha, short, message, author FROM deploys WHERE ts>=? AND ts<=? ORDER BY ts", (start, end))

    def last_deploy_before(self, ts):
        rows = self.q("SELECT ts, sha, short, message, author FROM deploys WHERE ts<? ORDER BY ts DESC LIMIT 1", (ts,))
        return rows[0] if rows else None

    # ------------------------------------------------------------ logs
    def error_signatures(self, start, end, limit=6):
        rows = self.q("SELECT ts, level, version, trace_id, message FROM logs WHERE ts>=? AND ts<? ORDER BY ts", (start, end))
        groups = {}
        for r in rows:
            first = r["message"].split("\n")[0]
            sig = re.sub(r"'[^']*'|\"[^\"]*\"|\d+", "_", first)[:160]
            g = groups.setdefault(sig, {"signature": sig, "level": r["level"], "count": 0, "versions": set(),
                                        "first_ts": r["ts"], "example": r["message"][:1800], "trace_ids": []})
            g["count"] += 1
            g["versions"].add(r["version"])
            if len(g["trace_ids"]) < 3:
                g["trace_ids"].append(r["trace_id"])
        out = sorted(groups.values(), key=lambda g: -g["count"])[:limit]
        for g in out:
            g["versions"] = sorted(g["versions"])
            g["injection"] = scan_injection(g["example"])
        return out

    def run_sql(self, sql):
        """Agents may run their own read-only SELECTs (opened read-only, capped)."""
        if not re.match(r"^\s*select\b", sql, flags=re.I) or ";" in sql.strip().rstrip(";"):
            return {"error": "only a single SELECT statement is allowed"}
        try:
            rows = self.q(sql)
        except sqlite3.Error as exc:
            return {"error": str(exc)}
        return rows[:30]

    def failed_requests(self, start, end, limit=40):
        return self.q("SELECT ts, trace_id, method, path, query, body, status, latency_ms, note FROM client_requests "
                      "WHERE ts>=? AND ts<? AND client_ok=0 ORDER BY ts DESC LIMIT ?", (start, end, limit))

    def ok_requests(self, start, end, limit=20):
        return self.q("SELECT ts, trace_id, method, path, query, body, status, latency_ms, note FROM client_requests "
                      "WHERE ts>=? AND ts<? AND client_ok=1 ORDER BY RANDOM() LIMIT ?", (start, end, limit))

    def slow_requests(self, start, end, threshold_ms, limit=40):
        return self.q("SELECT ts, trace_id, method, path, query, body, status, latency_ms, note FROM client_requests "
                      "WHERE ts>=? AND ts<? AND latency_ms>? ORDER BY ts DESC LIMIT ?", (start, end, threshold_ms, limit))

    def observed_requests(self, start, end, limit=150):
        """Distinct requests real clients sent: the vocabulary for the Verifier's neighbour probes."""
        return self.q("SELECT method, path, query, body FROM client_requests WHERE ts>=? AND ts<? "
                      "GROUP BY method, path, query, body ORDER BY MAX(ts) DESC LIMIT ?", (start, end, limit))

    # ------------------------------------------------------------ git
    def commit_info(self, sha):
        fmt = self.m.git("show", "-s", "--format=%H%n%an%n%ad%n%s", "--date=iso", sha).splitlines()
        stat = self.m.git("show", "--stat", "--format=", sha).strip()
        return {"sha": fmt[0], "author": fmt[1], "date": fmt[2], "message": fmt[3], "stat": stat}

    def diff(self, sha, max_chars=3000):
        d = self.m.git("show", "--format=", "--unified=3", sha)
        return d[:max_chars]

    def changed_files(self, sha):
        return [f for f in self.m.git("show", "--name-only", "--format=", sha).split() if f]

    def read_file(self, sha, path):
        try:
            return self.m.git("show", f"{sha}:{path}")
        except Exception:
            return None

    def snippet(self, sha, path, line, around=6):
        src = self.read_file(sha, path)
        if src is None:
            return None
        lines = src.splitlines()
        lo, hi = max(0, line - around - 1), min(len(lines), line + around)
        return "\n".join(f"{i + 1:4d}  {lines[i]}" for i in range(lo, hi))


def frames_from_traceback(text):
    """Extract (file, line, function) frames that belong to the service."""
    out = []
    for m in re.finditer(r'File "([^"]+)", line (\d+), in (\S+)', text or ""):
        path = m.group(1).replace("\\", "/")
        if "site-packages" in path or "/lib/python" in path or m.group(3) == "telemetry":
            continue
        out.append({"file": path.split("/")[-1], "line": int(m.group(2)), "function": m.group(3)})
    return out


def compact(obj, max_chars=6000):
    s = json.dumps(obj, default=str, indent=1)
    return s if len(s) <= max_chars else s[:max_chars] + "\n...(truncated)"


def now():
    return time.time()
