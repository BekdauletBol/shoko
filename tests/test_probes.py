"""The questions production never asked, and how their answers are judged."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shoko_prove import judge_probe, neighbours, representatives, siblings_in_code  # noqa: E402

PAGES = [{"method": "GET", "path": "/products", "query": {"page": p, "size": 5}, "body": None} for p in range(1, 7)]
CARTS = [{"method": "POST", "path": "/cart", "query": None, "body": {"items": [{"id": f"p{i}", "qty": 1}], "coupon": c}}
         for i, c in enumerate(["WELCOME10", "WINTER20", "welcome10", ""] * 5, 1)]
ok = lambda body, status=200: {"failed": status >= 500, "status": status, "body": body}
key = lambda q: json.dumps([q["path"], q["query"], q["body"]], sort_keys=True)


def test_questions_are_new_unique_and_repeatable():
    a, b = neighbours(PAGES + CARTS, {"/products"}), neighbours(PAGES + CARTS, {"/products"})
    assert a == b and len({key(q) for q in a}) == len(a) == 48
    assert not {key(q) for q in a} & {key(q) for q in PAGES + CARTS}


def test_the_page_after_the_last_one_is_asked_first():
    assert any(q["query"] == {"page": 7, "size": 5} for q in neighbours(PAGES, {"/products"}, limit=6))


def test_every_enumerated_value_gets_its_case_question():
    asked = {q["body"].get("coupon") for q in neighbours(CARTS, {"/cart"})}
    assert {"winter20", "WELCOME11"} <= asked


def test_the_input_is_not_modified():
    before = json.dumps(CARTS)
    neighbours(CARTS, {"/cart"})
    assert json.dumps(CARTS) == before


def test_other_endpoints_get_some_questions_too():
    paths = [q["path"] for q in neighbours(PAGES + CARTS, {"/cart"})]
    assert 0 < paths.count("/products") < paths.count("/cart")


def test_representatives_cover_every_customer():
    seen = [{"method": "GET", "path": "/orders", "query": {"customer": f"c{i % 6}"}, "body": None} for i in range(60)]
    assert {r["query"]["customer"] for r in representatives(seen, {"/orders"})} == {f"c{i}" for i in range(6)}


def test_a_value_known_to_the_code_but_not_to_the_traffic_is_asked():
    seen = [r for r in CARTS if r["body"]["coupon"] != "WINTER20"]
    code = ['COUPONS = {"WELCOME10": 10, "WINTER20": 20}\nPAGES = ["a", "b"]', "not python ("]
    assert {r["body"]["coupon"] for r in siblings_in_code(seen, code, {"/cart"})} == {"WINTER20"}
    assert siblings_in_code(CARTS, code, {"/cart"}) == []


def test_no_traffic_no_questions():
    assert neighbours([], {"/x"}) == [] and representatives([], set()) == []


def test_three_way_verdicts():
    assert judge_probe(ok(1), ok(1)) == "same"
    assert judge_probe(ok(1, 500), ok(2)) == "no expectation"
    assert judge_probe(ok(1), ok(None, 500), lambda: ok(1)) == "breaks"
    assert judge_probe(ok(1), ok(2), lambda: ok(2)) == "intended"
    assert judge_probe(ok(1), ok(2), lambda: ok(3)) == "unexplained"
    assert judge_probe(ok(1), ok(2), lambda: ok(2, 500)) == "unexplained"
    assert judge_probe(ok(1), ok(2)) == "unexplained"


def test_the_broken_release_is_only_asked_when_needed():
    def never():
        raise AssertionError("asked")
    judge_probe(ok(1), ok(1), never)
    judge_probe(ok(1), ok(1, 500), never)
