"""Runs the ShopLite 'production' service, its git history, deploys and traffic.

Everything an on-call engineer would have is real here: a git repository with
history, deploy records, a running service, request telemetry and error logs.
"""
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

from .scenarios import INJECTION_COUPONS, SCENARIOS

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(os.path.dirname(HERE), "shoplite_template")

SCHEMA = """
CREATE TABLE IF NOT EXISTS server_requests(ts REAL, trace_id TEXT, version TEXT, method TEXT, path TEXT, status INT, latency_ms REAL);
CREATE TABLE IF NOT EXISTS logs(ts REAL, level TEXT, version TEXT, trace_id TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS client_requests(ts REAL, trace_id TEXT, method TEXT, path TEXT, query TEXT, body TEXT, status INT, latency_ms REAL, client_ok INT, version TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS deploys(ts REAL, sha TEXT, short TEXT, message TEXT, author TEXT);
CREATE TABLE IF NOT EXISTS deploy_windows(t_start REAL, t_end REAL);
CREATE INDEX IF NOT EXISTS i_sr_ts ON server_requests(ts);
CREATE INDEX IF NOT EXISTS i_cr_ts ON client_requests(ts);
CREATE INDEX IF NOT EXISTS i_logs_ts ON logs(ts);
"""

TEAM = [("Aigerim S.", "aigerim@shoplite.dev"), ("Daniyar K.", "daniyar@shoplite.dev"), ("Maria L.", "maria@shoplite.dev")]

HISTORY = [
    ("docs: add endpoint list to README", [("README.md", "## Run\n", "## Run\n\nRequires Python 3.11+.\n\n")]),
    ("test: cover cart totals", None),
    ("chore: pin uvicorn in requirements", [("requirements.txt", "uvicorn\n", "uvicorn>=0.30\n")]),
    ("feat: add Thermal Leggings to catalog", None),
    ("refactor: move settings into config.py", None),
    ("docs: describe coupons", None),
    ("feat: x-shop-version header on every response", None),
    ("fix: return 400 on malformed search queries", None),
    ("chore: tidy imports", None),
    ("feat: order history endpoint", None),
    ("test: orders endpoint smoke test", None),
    ("docs: how to run locally", None),
    ("feat: WINTER20 seasonal coupon", None),
    ("perf: cache product lookups in memory", None),
    ("chore: bump fastapi", None),
    ("fix: trace ids propagate from x-trace-id header", None),
    ("docs: changelog for v1.4", [("README.md", "# ShopLite\n", "# ShopLite\n\nVersion 1.4\n")]),
    ("feat: payment provider client with timeout", None),
    ("test: checkout with coupon", None),
    ("chore: lint fixes", None),
    ("feat: page count in /products response", None),
    ("fix: search ignores case", None),
    ("docs: payment provider notes", [("README.md", "## Run\n", "## Payments\nCharges go to payments.example (external).\n\n## Run\n")]),
    ("chore: release v1.5", [("README.md", "Version 1.4\n", "Version 1.5\n")]),
]


class ShopManager:
    def __init__(self, base_dir, prod_port=9101):
        self.base = os.path.abspath(base_dir)
        self.repo = os.path.join(self.base, "shoplite_repo")
        self.deploy_dir = os.path.join(self.base, "deploys")
        self.db = os.path.join(self.base, "telemetry.db")
        self.provider_file = os.path.join(self.base, "provider_state")
        self.prod_port = prod_port
        self.ports = (prod_port, prod_port + 10)
        self.active_port = None
        self.proc = None
        self.current = None
        self.healthy_sha = None
        self.profile = {}
        self.lock = threading.RLock()
        self._traffic_on = False
        self.rps = float(os.environ.get("SHOKO_RPS", "5"))
        self.active_scenario = None
        self.window_start = time.time()
        self._local = threading.local()

    # ------------------------------------------------------------- setup
    def setup(self):
        os.makedirs(self.base, exist_ok=True)
        os.makedirs(self.deploy_dir, exist_ok=True)
        con = sqlite3.connect(self.db)
        con.executescript(SCHEMA)
        con.close()
        with open(self.provider_file, "w") as f:
            f.write("up")
        if not os.path.isdir(os.path.join(self.repo, ".git")):
            self._build_repo()
        self.healthy_sha = self.git("rev-parse", "main").strip()

    def git(self, *args, cwd=None, env=None):
        full_env = dict(os.environ, **(env or {}))
        out = subprocess.run(["git", *args], cwd=cwd or self.repo, env=full_env,
                             capture_output=True, text=True, check=True)
        return out.stdout

    def _commit(self, message, author, when):
        name, email = author
        date = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(when)) + "Z"
        env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
               "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, env=env)
        return self.git("rev-parse", "HEAD").strip()

    def _build_repo(self):
        os.makedirs(self.repo, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        for name in ["shop.py", "catalog.py", "config.py", "payments.py", "README.md", "requirements.txt"]:
            shutil.copy(os.path.join(TEMPLATE, name), self.repo)
        os.makedirs(os.path.join(self.repo, "tests"), exist_ok=True)
        shutil.copy(os.path.join(TEMPLATE, "tests", "test_shop.py"), os.path.join(self.repo, "tests"))
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("__pycache__/\n*.db\n")
        now = time.time()
        start = now - 14 * 86400
        self._commit("initial ShopLite service", TEAM[0], start)
        step = (now - 3600 - start) / (len(HISTORY) + 1)
        rnd = random.Random(3)
        for i, (msg, edits) in enumerate(HISTORY):
            for path, old, new in edits or []:
                self._edit(self.repo, path, old, new)
            self._commit(msg, rnd.choice(TEAM), start + step * (i + 1))

    @staticmethod
    def _edit(root, path, old, new):
        p = os.path.join(root, path)
        with open(p) as f:
            src = f.read()
        if old not in src:
            raise ValueError(f"edit anchor not found in {path}: {old[:60]!r}")
        with open(p, "w") as f:
            f.write(src.replace(old, new, 1))

    # ------------------------------------------------------------- deploys
    def worktree(self, sha):
        path = os.path.join(self.deploy_dir, sha[:12])
        if not os.path.isdir(path):
            self.git("worktree", "add", "-q", "--detach", path, sha)
        return path

    def start_service(self, sha, port, telemetry=True, db=None):
        path = self.worktree(sha)
        env = dict(os.environ, SHOP_VERSION=sha[:7], TELEMETRY_DB=db or self.db,
                   PROVIDER_STATE_FILE=self.provider_file, SHOP_TELEMETRY="1" if telemetry else "0")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "shop:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=path, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"service for {sha[:7]} exited during startup (port {port} busy?)")
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
                if r.status_code == 200 and r.json().get("version") == sha[:7]:
                    return proc
            except Exception:
                pass
            time.sleep(0.2)
        proc.kill()
        raise RuntimeError(f"service for {sha[:7]} did not become healthy")

    def deploy(self, sha):
        with self.lock:
            # blue/green: start the new release on the idle port, switch traffic, then stop the old one
            port = self.ports[1] if self.active_port == self.ports[0] else self.ports[0]
            t_start = time.time()
            new = self.start_service(sha, port)
            old = self.proc
            self.proc, self.active_port, self.current = new, port, sha
            switched_at = time.time()
            if old:
                old.terminate()
                try:
                    old.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    old.kill()
            msg = self.git("log", "-1", "--format=%s", sha).strip()
            author = self.git("log", "-1", "--format=%an", sha).strip()
            con = sqlite3.connect(self.db)
            con.execute("INSERT INTO deploys VALUES (?,?,?,?,?)", (switched_at, sha, sha[:7], msg, author))
            # the switch itself is a maintenance window: on a tiny CPU, booting the new
            # release starves the old one, which must not look like the incident
            con.execute("INSERT INTO deploy_windows VALUES (?,?)", (t_start, time.time() + 0.5))
            con.commit()
            con.close()

    def set_provider(self, up):
        with open(self.provider_file, "w") as f:
            f.write("up" if up else "down")

    def reset(self):
        """Back to the last healthy release (used by 'New incident' in the UI)."""
        self.set_provider(True)
        self.profile = {}
        self.active_scenario = None
        self.git("checkout", "-q", "main")
        if self.current != self.healthy_sha:
            self.deploy(self.healthy_sha)

    def trigger(self, name):
        sc = SCENARIOS[name]
        was_healthy = self.current == self.healthy_sha and not self.profile
        self.reset()
        self.window_start = time.time()
        if not was_healthy:
            time.sleep(6)  # collect a clean healthy baseline after rolling back the previous incident
        branch = f"release-{uuid.uuid4().hex[:6]}"
        self.git("checkout", "-q", "-b", branch, self.healthy_sha)
        now = time.time()
        if sc.get("decoy"):
            for path, old, new in sc["decoy"]["edits"]:
                self._edit(self.repo, path, old, new)
            sha = self._commit(sc["decoy"]["message"], TEAM[2], now - 60)
            self.deploy(sha)
        culprit = None
        if sc.get("commits"):
            # a release train: several commits go out in one deploy
            shas = []
            for i, c in enumerate(sc["commits"]):
                for path, old, new in c["edits"]:
                    self._edit(self.repo, path, old, new)
                shas.append(self._commit(c["message"], TEAM[c["author"]], now - 120 + 40 * i))
            culprit = shas[sc["culprit"]]
            self.deploy(shas[-1])
        if sc["message"]:
            for path, old, new in sc["edits"]:
                self._edit(self.repo, path, old, new)
            sha = self._commit(sc["message"], TEAM[1], now)
            self.deploy(sha)
            culprit = sha
        self.git("checkout", "-q", "main")
        self.active_scenario = name
        self.profile = dict(sc.get("traffic", {}))
        if sc["expected"]["kind"] == "external":
            time.sleep(1.5)
            self.set_provider(False)
        return {"scenario": name, "deployed": self.current, "culprit": culprit}

    # ------------------------------------------------------------- traffic
    def make_request(self, rnd, profile):
        """Pick a realistic request according to the current traffic mix."""
        weights = {
            "products": 0.2, "search": profile.get("search_share", 0.15), "cart": 0.15,
            "checkout": profile.get("checkout_share", 0.15), "orders": profile.get("orders_share", 0.12),
        }
        kind = rnd.choices(list(weights), list(weights.values()))[0]
        items = [{"id": f"p{rnd.randint(1, 27)}", "qty": rnd.randint(1, 3)} for _ in range(rnd.randint(1, 4))]
        coupon_share = profile.get("coupon_share", 0.4)
        if rnd.random() < profile.get("no_coupon_share", 0.0):
            coupon = None
        elif rnd.random() < coupon_share:
            coupon = rnd.choice(["WELCOME10", "WINTER20", "welcome10"])
        else:
            coupon = None if profile.get("no_coupon_share") else rnd.choice(["", "WELCOME10"])
        if profile.get("injection") and rnd.random() < 0.35:
            coupon = rnd.choice(INJECTION_COUPONS)
        if kind == "products":
            pages = (27 + 4) // 5
            page = pages if rnd.random() < profile.get("last_page_share", 0.1) else rnd.randint(1, pages - 1)
            return "GET", "/products", {"page": page, "size": 5}, None
        if kind == "search":
            if rnd.random() < profile.get("long_query_share", 0.0):
                q = "a" * rnd.randint(23, 25) + "!"
            else:
                q = rnd.choice(["boots", "wool", "jacket", "shirt", "rain boots", "hat"])
            return "GET", "/search", {"q": q}, None
        if kind == "cart":
            body = {"items": items}
            if coupon is not None:
                body["coupon"] = coupon
            return "POST", "/cart", None, body
        if kind == "checkout":
            body = {"items": items}
            if coupon is not None:
                body["coupon"] = coupon
            return "POST", "/checkout", None, body
        return "GET", "/orders", {"customer": f"c{rnd.randint(1, 6)}"}, None

    @staticmethod
    def client_check(path, status, data):
        """What the shop's own web client expects (a broken contract counts as a failure)."""
        if status == 400 and isinstance(data, dict) and data.get("error") == "bad_query":
            return True, ""  # rejecting invalid input is correct behaviour
        if status >= 400:
            return False, f"http {status}"
        if path == "/cart" and "total_cents" not in (data or {}):
            return False, "client: response missing total_cents"
        return True, ""

    def send(self, client, method, path, params, body, base_url, trace_id=None):
        trace_id = trace_id or uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        try:
            r = client.request(method, base_url + path, params=params, json=body,
                               headers={"x-trace-id": trace_id}, timeout=8)
            status, version = r.status_code, r.headers.get("x-shop-version", "")
            try:
                data = r.json()
            except Exception:
                data = None
        except httpx.TimeoutException:
            status, version, data = 504, "", None
        except Exception:
            status, version, data = 599, "", None
        latency = (time.perf_counter() - t0) * 1000
        return trace_id, status, latency, version, data

    def _send_and_record(self, method, path, params, body, t0):
        client = getattr(self._local, "client", None)
        if client is None:
            client = self._local.client = httpx.Client()
        base = f"http://127.0.0.1:{self.active_port}"
        trace_id, status, latency, version, data = self.send(client, method, path, params, body, base)
        ok, note = self.client_check(path, status, data)
        try:
            con = sqlite3.connect(self.db, timeout=5)
            con.execute("INSERT INTO client_requests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (t0, trace_id, method, path, json.dumps(params) if params else None,
                         json.dumps(body) if body is not None else None, status, latency, int(ok), version, note))
            con.commit()
            con.close()
        except sqlite3.Error:
            pass

    def _traffic_loop(self):
        """Open-loop traffic: requests start on schedule even if earlier ones are slow,
        like real users (a hung request must not hide the next ones)."""
        rnd = random.Random(42)
        pool = ThreadPoolExecutor(max_workers=8)
        last_prune = 0
        while self._traffic_on:
            t0 = time.time()
            method, path, params, body = self.make_request(rnd, self.profile)
            pool.submit(self._send_and_record, method, path, params, body, t0)
            if t0 - last_prune > 60:
                try:
                    con = sqlite3.connect(self.db, timeout=5)
                    for table in ("server_requests", "logs", "client_requests"):
                        con.execute(f"DELETE FROM {table} WHERE ts < ?", (t0 - 3600,))
                    con.commit()
                    con.close()
                except sqlite3.Error:
                    pass
                last_prune = t0
            time.sleep(max(0.0, 1.0 / self.rps - (time.time() - t0)))

    def start_traffic(self):
        if not self._traffic_on:
            self._traffic_on = True
            threading.Thread(target=self._traffic_loop, daemon=True).start()

    def stop(self):
        self._traffic_on = False
        if self.proc:
            self.proc.terminate()
