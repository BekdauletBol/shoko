import os
import sys

os.environ["SHOP_TELEMETRY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

import shop  # noqa: E402

client = TestClient(shop.app)


def test_health():
    assert client.get("/health").json()["ok"] is True


def test_products_first_page():
    r = client.get("/products?page=1&size=5")
    assert r.status_code == 200
    assert len(r.json()["items"]) == 5


def test_search_basic():
    r = client.get("/search?q=boots")
    assert r.status_code == 200
    assert all("boots" in h["name"].lower() for h in r.json()["hits"])


def test_cart_totals():
    r = client.post("/cart", json={"items": [{"id": "p1", "qty": 2}], "coupon": "WELCOME10"})
    body = r.json()
    assert r.status_code == 200
    assert body["total_cents"] == body["subtotal_cents"] - body["discount_cents"]


def test_checkout_with_coupon():
    r = client.post("/checkout", json={"items": [{"id": "p2", "qty": 1}], "coupon": "WINTER20"})
    assert r.status_code == 200
    assert r.json()["order_ref"].startswith("pay_")


def test_orders():
    r = client.get("/orders?customer=c1")
    assert r.status_code == 200
    assert isinstance(r.json()["orders"], list)
