#!/usr/bin/env python3
"""Dry-run Domino's UK orderer: one Vegi Volcano, no tomatoes, plus Domino's herbs.

It finds the store, the pizza and the cheapest deal, then stops before checkout.
There is no checkout or payment code in this file. That is deliberate.

Live mode uses the legacy dominos.co.uk endpoints (from tomasbasham/dominos).
From this container they return 403 (Akamai geo-block), so live mode fails fast.
Fixture mode (--fixture) runs the same logic on fixture.json (unverified data).
"""
import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://www.dominos.co.uk"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
PIZZA = "vegi volcano"
REMOVE = ["tomatoes"]
ADD = ["herbs"]

# Paths this script may call. Anything else is refused.
# No checkout, payment, address or account paths are listed.
ALLOWED = ("/storefindermap/storesearch", "/ProductCatalog/GetStoreCatalog")


class Blocked(Exception):
    pass


def get(path, **params):
    assert path in ALLOWED, f"refusing non-allowlisted path {path}"
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{BASE}{path}?{qs}",
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read(2000).decode("utf-8", "replace")
        if e.code == 403 and "Not Available In Your Location" in body:
            raise Blocked(f"{path}: 403 geo-block (Akamai, 'Dominos Not Available In Your Location')")
        raise Blocked(f"{path}: HTTP {e.code} server={e.headers.get('server')}")


def live_data(postcode):
    stores = get("/storefindermap/storesearch", SearchText=postcode)
    # Unverified: response shape from the 2017-era client. Adjust once reachable.
    store = stores["localStore"]
    menu = get("/ProductCatalog/GetStoreCatalog", collectionOnly="false",
               menuVersion=store["menuVersion"], storeId=store["id"])
    raise NotImplementedError(f"menu reached ({len(json.dumps(menu))} bytes); map it to the fixture shape")


def find_pizza(menu):
    for p in menu["pizzas"]:
        if PIZZA in p["name"].lower().replace("veggie", "vegi"):
            return p
    sys.exit(f"{PIZZA!r} not on this store's menu")


def customise(pizza, size, toppings):
    """Return (topping list, extra cost) for one size after the swaps."""
    have = list(pizza["toppings"])
    for t in REMOVE:
        if t not in have:
            sys.exit(f"cannot remove {t!r}: not a topping of {pizza['name']} ({have})")
        have.remove(t)
    extra = 0.0
    swaps_left = toppings.get("free_swaps_on_speciality", 0) if REMOVE else 0
    for t in ADD:
        if t not in toppings["prices"]:
            sys.exit(f"cannot add {t!r}: not in the topping list")
        have.append(t)
        if swaps_left:
            swaps_left -= 1
        else:
            extra += toppings["prices"][t][size]
    return have, extra


def apply_deal(deal, size, price, method):
    """Price after a deal, or None if the deal does not apply to one pizza."""
    if deal.get("method") not in (None, method):
        return None
    if deal.get("min_items", 1) > 1:
        return None
    if deal["type"] == "percent":
        if price < deal.get("min_spend", 0):
            return None
        return round(price * (1 - deal["percent"] / 100), 2)
    if deal["type"] == "fixed_price":
        if size not in deal["sizes"]:
            return None
        return min(price, deal["price"])
    return None


def plan(data, method):
    pizza = find_pizza(data["menu"])
    rows = []
    for size, base in pizza["prices"].items():
        tops, extra = customise(pizza, size, data["menu"]["toppings"])
        price = round(base + extra, 2)
        rows.append((price, size, "no deal", tops))
        for d in data["deals"]:
            p = apply_deal(d, size, price, method)
            if p is not None:
                rows.append((p, size, f"{d['name']} ({d.get('code', 'auto')})", tops))
    skipped = [d["name"] for d in data["deals"] if d.get("min_items", 1) > 1]
    return pizza, sorted(rows), skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--postcode", default="SW1A 1AA")
    ap.add_argument("--method", choices=["collection", "delivery"], default="collection")
    ap.add_argument("--fixture", type=Path, help="use offline data instead of the live site")
    ap.add_argument("--dry-run", action="store_true", default=True,
                    help="always on; there is no non-dry-run mode")
    a = ap.parse_args()

    if a.fixture:
        data = json.loads(a.fixture.read_text())
        print(f"FIXTURE MODE: {data['_source']}")
    else:
        try:
            data = live_data(a.postcode)
        except Blocked as e:
            sys.exit(f"BLOCKED: {e}\nRe-run with --fixture fixture.json, or from a UK residential IP.")

    pizza, rows, skipped = plan(data, a.method)
    store = data["store"]
    print(f"Store: {store['name']} (for {a.postcode}), {a.method}")
    if a.method == "delivery":
        print(f"  delivery min spend £{store['delivery_min']:.2f}, fee £{store['delivery_fee']:.2f}")
    print(f"Pizza: {pizza['name']}  default toppings: {', '.join(pizza['toppings'])}")
    print(f"Changes: remove {REMOVE}, add {ADD}\n")
    print(f"{'price':>8}  {'size':<7} deal")
    for price, size, deal, _ in rows[:8]:
        print(f"£{price:>7.2f}  {size:<7} {deal}")
    if skipped:
        print(f"\nSkipped (need 2+ items): {', '.join(skipped)}")

    if a.method == "delivery":
        # Unverified: whether the minimum is checked before or after discounts.
        ok = [r for r in rows if r[0] >= store["delivery_min"]]
        if not ok:
            sys.exit(f"\nNo single-pizza basket meets the £{store['delivery_min']:.2f} delivery minimum")
        rows = ok
    price, size, deal, tops = rows[0]
    total = price + (store["delivery_fee"] if a.method == "delivery" else 0)
    print(f"\nCHEAPEST: 1x {size} {pizza['name']} [{', '.join(tops)}] via {deal}: £{total:.2f}")
    print("STOP: dry run. Checkout and payment are not implemented.")


if __name__ == "__main__":
    main()
