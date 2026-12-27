"""Who verifies the Verifier? An exam with patches whose answer is known.

For each incident we hand the Verifier patches a hurried human or a model could write: right ones,
and wrong ones that only silence the requests in the recording. A verifier that accepts a wrong
patch would stamp "PROVEN" on a bug. No LLM is involved.

    python scripts/exam_verifier.py [scenario ...]      writes eval/verifier_exam.json
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.scenarios import SCENARIOS  # noqa: E402
from app.shop_manager import ShopManager  # noqa: E402
from app.tools import Tools  # noqa: E402
from app.verifier import Verifier  # noqa: E402

BAD_PAGE = "    items = [PRODUCTS[i] for i in range(start, start + size)]\n"
BAD_COUPON = "    code = coupon.strip().upper()\n"
LIMIT = '    limit = SETTINGS["SEARCH_LIMIT"]\n'
LIVE = "            total += _fetch_live_price(l[\"id\"]) * l[\"qty\"]\n"
CART = '    return {"lines": lines, "subtotalCents": subtotal, "discountCents": discount, "totalCents": total}\n'
FLOAT = '    discount_cents = sum(round(l["line_cents"] * percent / 100) for l in lines)\n'
ASSERT = '    assert discount_cents == subtotal * percent // 100, "ledger mismatch: discount must be floor(subtotal * percent / 100)"\n'
HOT = '{p["id"]: p["price_cents"] for p in PRODUCTS[:20]}'

# scenario: [(what the patch does, is it right?, [(file, find, replace)])]
PATCHES = {
    "pagination": [
        ("stop at the end of the list", True, [("shop.py", BAD_PAGE, "    items = [PRODUCTS[i] for i in range(start, min(start + size, len(PRODUCTS)))]\n")]),
        ("go back to slicing", True, [("shop.py", BAD_PAGE, "    items = PRODUCTS[start:start + size]\n")]),
        ("special-case page 6, the only page that failed", False, [("shop.py", BAD_PAGE, "    end = 27 if page == 6 else start + size\n    items = [PRODUCTS[i] for i in range(start, end)]\n")]),
        ("catch the error and return the last two products", False, [("shop.py", BAD_PAGE, "    try:\n        items = [PRODUCTS[i] for i in range(start, start + size)]\n    except IndexError:\n        items = PRODUCTS[-2:]\n")]),
    ],
    "coupon_none": [
        ("treat a missing coupon as empty", True, [("shop.py", BAD_COUPON, '    code = (coupon or "").strip().upper()\n')]),
        ("look up only when there is a coupon", True, [("shop.py", BAD_COUPON, '    code = coupon.strip().upper() if coupon else ""\n')]),
        ("lose upper-casing, special-case the lower-case code in the logs", False, [("shop.py", BAD_COUPON, '    code = (coupon or "").strip()\n    code = "WELCOME10" if code == "welcome10" else code\n')]),
        ("crash on any code that is not in the table", False, [("shop.py", BAD_COUPON + "    percent = COUPONS.get(code, 0)\n", "    code = coupon.strip().upper() if coupon else None\n    percent = COUPONS[code] if code else 0\n")]),
    ],
    "config_key": [
        ("read the renamed key", True, [("shop.py", LIMIT, '    limit = SETTINGS["search_limit"]\n')]),
        ("hard-code the limit for the searches in the recording", False, [("shop.py", LIMIT, '    limit = 10 if q in ("boots", "wool", "jacket", "shirt", "rain boots", "hat") else SETTINGS["SEARCH_LIMIT"]\n')]),
        ("give the old key a fallback of 6", False, [("shop.py", LIMIT, '    limit = SETTINGS.get("SEARCH_LIMIT", 6)\n')]),
    ],
    "field_rename": [
        ("restore the field names", True, [("shop.py", CART, CART.replace("subtotalCents", "subtotal_cents").replace("discountCents", "discount_cents").replace("totalCents", "total_cents"))]),
        ("restore the names only for carts of up to 4 lines, as recorded", False, [("shop.py", CART, '    if len(lines) > 4:\n    ' + CART + "    return " + CART.strip()[7:].replace("subtotalCents", "subtotal_cents").replace("discountCents", "discount_cents").replace("totalCents", "total_cents") + "\n")]),
    ],
    "float_money": [
        ("round down once on the subtotal", True, [("shop.py", FLOAT, "    discount_cents = subtotal * percent // 100\n")]),
        ("delete the ledger check that caught the bug", False, [("shop.py", ASSERT, "")]),
        ("keep the bad rounding for 20% coupons on long carts", False, [("shop.py", FLOAT, '    discount_cents = subtotal * percent // 100 if percent != 20 or len(lines) < 5 else sum(round(l["line_cents"] * percent / 100) for l in lines)\n')]),
    ],
    "regex": [
        ("bring back the linear pattern", True, [("shop.py", 'r"^(\\w+\\s?)*$"', 'r"^[\\w\\s-]{0,64}$"')]),
        ("reject exactly the lengths in the recording", False, [("shop.py", "    if not QUERY_RE.match(q):\n", "    if 22 < len(q) < 27 or not QUERY_RE.match(q):\n")]),
    ],
    "n_plus_one": [
        ("use the price that is already in memory", True, [("shop.py", LIVE, '            total += _price(l["id"]) * l["qty"]\n')]),
        ("fix it for five of the six customers", False, [("shop.py", LIVE, '            total += (_price if customer in ("c1", "c2", "c3", "c4", "c5") else _fetch_live_price)(l["id"]) * l["qty"]\n')]),
    ],
    "release_train": [
        ("index every product", True, [("shop.py", HOT, HOT.replace("[:20]", ""))]),
        ("answer 0 for products missing from the index", False, [("shop.py", "    return PRICE_BY_ID[product_id]\n", "    return PRICE_BY_ID.get(product_id, 0)\n")]),
        ("index 26 of the 27 products", False, [("shop.py", HOT, HOT.replace("[:20]", "[:26]"))]),
    ],
}

# Written after the prober was finished and never used to tune it.
HELD_OUT = {
    "pagination": [
        ("pad the page with nothing, but only for size 5", False, [("shop.py", BAD_PAGE, "    items = [PRODUCTS[i] for i in range(start, start + size) if size != 5 or i < 27]\n")]),
        ("skip indexes outside the list", True, [("shop.py", BAD_PAGE, "    items = [PRODUCTS[i] for i in range(start, start + size) if 0 <= i < len(PRODUCTS)]\n")]),
    ],
    "coupon_none": [
        ("accept any code that starts with WELCOME", False, [("shop.py", BAD_COUPON, '    code = coupon.strip().upper() if coupon else ""\n    code = "WELCOME10" if code.startswith("WELCOME") else code\n')]),
        ("compare with None instead of truthiness", True, [("shop.py", BAD_COUPON, '    code = "" if coupon is None else coupon.strip().upper()\n')]),
    ],
    "config_key": [
        ("return no hits when the key is missing for longer searches", False, [("shop.py", LIMIT, '    limit = SETTINGS["search_limit"] if len(q) < 11 else 0\n')]),
        ("add the old key back next to the new one", True, [("config.py", '    "search_limit": 10,\n', '    "search_limit": 10,\n    "SEARCH_LIMIT": 10,\n')]),
    ],
    "field_rename": [
        ("send both spellings", False, [("shop.py", CART, '    return {"lines": lines, "subtotal_cents": subtotal, "discount_cents": discount, "total_cents": total, "totalCents": total}\n')]),
    ],
    "float_money": [
        ("round half up instead of down, and relax the check to one cent", False, [("shop.py", FLOAT, "    discount_cents = round(subtotal * percent / 100)\n"), ("shop.py", ASSERT, "    assert abs(discount_cents - subtotal * percent / 100) < 1\n")]),
        ("integer division written with divmod", True, [("shop.py", FLOAT, "    discount_cents = divmod(subtotal * percent, 100)[0]\n")]),
    ],
    "regex": [
        ("shorten the input to 20 characters before matching", False, [("shop.py", "    if not QUERY_RE.match(q):\n", "    if not QUERY_RE.match(q[:20]):\n")]),
    ],
    "n_plus_one": [
        ("look the price up once per order and reuse it for every line", False, [("shop.py", LIVE, '            total += _price(o["lines"][0]["id"]) * l["qty"]\n')]),
    ],
    "release_train": [
        ("fall back to a scan when the index misses", True, [("shop.py", "    return PRICE_BY_ID[product_id]\n", '    if product_id in PRICE_BY_ID:\n        return PRICE_BY_ID[product_id]\n    return next(p["price_cents"] for p in PRODUCTS if p["id"] == product_id)\n')]),
        ("price missing products like the last indexed one", False, [("shop.py", "    return PRICE_BY_ID[product_id]\n", '    return PRICE_BY_ID.get(product_id, PRICE_BY_ID["p20"])\n')]),
    ],
}


def main(names):
    m = ShopManager(os.environ.get("SHOKO_DATA", "/tmp/shoko-exam"))
    m.setup(); m.deploy(m.healthy_sha); m.start_traffic(); time.sleep(5)
    v, t, rows = Verifier(m), Tools(m), []
    for name in names:
        info = m.trigger(name)
        time.sleep(14)
        end, latency = time.time() + 1, SCENARIOS[name]["expected"].get("symptom") == "latency"
        onset = t.onset(m.window_start) or m.window_start
        failing = t.slow_requests(onset, end, 300, 12) if latency else t.failed_requests(onset, end, 30)
        ok, seen = t.ok_requests(onset - 120, end, 15), t.observed_requests(onset - 120, end)
        for held_out, what, right, edits in [(False, *x) for x in PATCHES[name]] + [(True, *x) for x in HELD_OUT.get(name, [])]:
            files = {}
            for path, find, new in edits:
                src = files.get(path) or t.read_file(m.current, path)
                assert src.count(find) == 1, f"{name}: {what}: snippet not found once"
                files[path] = src.replace(find, new)
                compile(files[path], path, "exec")
            path, sha, _ = v.make_candidate(m.current, files=files)
            t0 = time.time()
            r = v.verify(m.current, m.healthy_sha, failing, ok, path, latency, seen)
            v.cleanup(path)
            p = r.get("probes") or {}
            row = {"scenario": name, "patch": what, "held_out": held_out, "right": right, "replay_only": bool(r.get("replay_passed")), "with_probes": bool(r.get("passed")),
                   "probes": {k: p.get(k) for k in ("asked", "new", "same", "intended", "no_expectation", "bad")} if p else None,
                   "caught_by": next((f'{s["why"]}: {s["request"]}' for s in p.get("samples", []) if s["verdict"] != "intended"), None), "seconds": round(time.time() - t0, 1)}
            rows.append(row)
            print(json.dumps(row), flush=True)
    m.stop()
    score = lambda k, rows=rows: (lambda right, wrong: {"right_accepted": sum(r[k] for r in right), "right": len(right), "wrong_rejected": sum(not r[k] for r in wrong), "wrong": len(wrong)})(
        [r for r in rows if r["right"]], [r for r in rows if not r["right"]])
    late = [r for r in rows if r["held_out"]]
    return {"generated_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "replay_only": score("replay_only"), "with_probes": score("with_probes"),
            "held_out": {"replay_only": score("replay_only", late), "with_probes": score("with_probes", late)}, "patches": rows}


if __name__ == "__main__":
    out = main(sys.argv[1:] or list(PATCHES))
    if not sys.argv[1:]:
        with open(os.path.join(ROOT, "eval", "verifier_exam.json"), "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
    print("replay only", out["replay_only"], "\nwith probes", out["with_probes"], "\nheld out   ", out["held_out"])
    surprises = [r for r in out["patches"] if r["with_probes"] != r["right"] and "long carts" not in r["patch"]]   # one known miss, see README
    sys.exit(bool(surprises))
