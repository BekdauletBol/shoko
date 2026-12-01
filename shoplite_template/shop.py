"""ShopLite: a deliberately small online shop used as the 'production' service
that Shoko watches. Every request and every error is written to a telemetry
SQLite database so the investigation agents have real evidence to work with.
"""
import json
import os
import re
import sqlite3
import time
import traceback
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from catalog import PRODUCTS, ORDERS
from config import SETTINGS
from payments import charge

VERSION = os.environ.get("SHOP_VERSION", "dev")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "telemetry.db")
LOG_TELEMETRY = os.environ.get("SHOP_TELEMETRY", "1") == "1"

app = FastAPI(title="ShopLite")


def _log(level, message, trace_id=None):
    if not LOG_TELEMETRY:
        return
    con = sqlite3.connect(TELEMETRY_DB, timeout=5)
    con.execute(
        "INSERT INTO logs(ts, level, version, trace_id, message) VALUES (?,?,?,?,?)",
        (time.time(), level, VERSION, trace_id, message[:4000]),
    )
    con.commit()
    con.close()


@app.middleware("http")
async def telemetry(request: Request, call_next):
    trace_id = request.headers.get("x-trace-id") or uuid.uuid4().hex[:12]
    request.state.trace_id = trace_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception as exc:  # unhandled error -> 500
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if "site-packages" not in f.filename]
        tb = "".join(traceback.format_list(frames))
        _log("ERROR", f"{type(exc).__name__}: {exc}\nTraceback (most recent call last, app frames only):\n{tb}", trace_id)
        response = JSONResponse({"error": "internal_error", "trace_id": trace_id}, status_code=500)
        status = 500
    latency_ms = (time.perf_counter() - started) * 1000
    response.headers["x-trace-id"] = trace_id
    response.headers["x-shop-version"] = VERSION
    if LOG_TELEMETRY and request.url.path != "/health":
        con = sqlite3.connect(TELEMETRY_DB, timeout=5)
        con.execute(
            "INSERT INTO server_requests(ts, trace_id, version, method, path, status, latency_ms) VALUES (?,?,?,?,?,?,?)",
            (time.time(), trace_id, VERSION, request.method, request.url.path, status, latency_ms),
        )
        con.commit()
        con.close()
    return response


@app.get("/health")
def health():
    return {"ok": True, "version": VERSION}


@app.get("/products")
def list_products(page: int = 1, size: int = 5):
    start = (page - 1) * size
    items = PRODUCTS[start:start + size]
    pages = (len(PRODUCTS) + size - 1) // size
    return {"page": page, "pages": pages, "items": items}


QUERY_RE = re.compile(r"^[\w\s-]{0,64}$")


@app.get("/search")
def search(q: str = ""):
    if not QUERY_RE.match(q):
        return JSONResponse({"error": "bad_query"}, status_code=400)
    limit = SETTINGS["SEARCH_LIMIT"]
    words = q.lower().split()
    hits = [p for p in PRODUCTS if all(w in p["name"].lower() for w in words)]
    return {"q": q, "hits": hits[:limit]}


def _price(product_id):
    for p in PRODUCTS:
        if p["id"] == product_id:
            return p["price_cents"]
    raise KeyError(f"unknown product {product_id}")


COUPONS = {"WELCOME10": 10, "WINTER20": 20}


def _totals(items, coupon):
    lines = [{"id": i["id"], "qty": i["qty"], "line_cents": _price(i["id"]) * i["qty"]} for i in items]
    subtotal = sum(l["line_cents"] for l in lines)
    percent = COUPONS.get(coupon.upper(), 0) if coupon else 0
    discount_cents = subtotal * percent // 100
    total_cents = subtotal - discount_cents
    # ledger rule: the discount is taken from the subtotal and rounded down
    assert discount_cents == subtotal * percent // 100, "ledger mismatch: discount must be floor(subtotal * percent / 100)"
    return lines, subtotal, discount_cents, total_cents


@app.post("/cart")
async def cart(request: Request):
    body = await request.json()
    coupon = body.get("coupon")
    if coupon and coupon.upper() not in COUPONS:
        _log("WARN", f"unknown coupon code submitted: {coupon!r}", request.state.trace_id)
    lines, subtotal, discount, total = _totals(body.get("items", []), coupon)
    return {"lines": lines, "subtotal_cents": subtotal, "discount_cents": discount, "total_cents": total}


@app.post("/checkout")
async def checkout(request: Request):
    body = await request.json()
    trace_id = request.state.trace_id
    coupon = body.get("coupon")
    if coupon and coupon.upper() not in COUPONS:
        _log("WARN", f"unknown coupon code submitted: {coupon!r}", trace_id)
    lines, subtotal, discount, total = _totals(body.get("items", []), coupon)
    ok, ref = charge(total)
    if not ok:
        _log("ERROR", f"payment provider error: {ref}", trace_id)
        return JSONResponse({"error": "payment_failed", "detail": ref}, status_code=502)
    return {"order_ref": ref, "total_cents": total, "discount_cents": discount}


@app.get("/orders")
def orders(customer: str = "c1"):
    mine = [o for o in ORDERS if o["customer"] == customer]
    out = []
    for o in mine:
        total = sum(_price(l["id"]) * l["qty"] for l in o["lines"])
        out.append({"id": o["id"], "total_cents": total, "lines": len(o["lines"])})
    return {"customer": customer, "orders": out}
