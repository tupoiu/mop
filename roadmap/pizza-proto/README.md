# pizza-proto: dry-run Domino's UK orderer

Goal: one Vegi Volcano, tomatoes removed, Domino's herbs added, cheapest deal.
This script never checks out or pays. There is no code for that.

## Run

Python 3 standard library only. No install needed.

    python3 order.py --postcode "SW1A 1AA" --dry-run                  # live: fails, see Blocker
    python3 order.py --fixture fixture.json --dry-run                 # offline, collection
    python3 order.py --fixture fixture.json --method delivery         # offline, delivery minimum applied

## What it does

1. Looks up the store for the postcode (`/storefindermap/storesearch`).
2. Fetches the store menu (`/ProductCatalog/GetStoreCatalog`).
3. Finds the Vegi Volcano ("Veggie" is treated the same as "Vegi").
4. Removes `tomatoes` and adds `herbs`. It fails loudly if either is not possible.
   It counts the change as one free speciality swap, as the Domino's blog describes.
5. Prices every size against every deal. It skips deals that need 2+ items.
   It applies the delivery minimum in delivery mode.
6. Prints the cheapest basket and stops.

Only GET requests to the two allowlisted paths are possible (`ALLOWED` in `order.py`).

## Blocker

From this container, every dominos.co.uk URL returns
`403 "Dominos Not Available In Your Location"` from `server: AkamaiGHost`.
The container exits via Hetzner, Germany (AS24940). It is a geo-block, not a captcha.
So live mode stops at step 1. `live_data()` is a stub after that point.
The endpoints come from the 2017-era client tomasbasham/dominos.
They may have changed since the site became a single-page app.

## fixture.json is unverified

- Toppings: a Domino's UK blog snippet seen via web search.
- Prices: a third-party price site (dominosmenuprices.co.uk, "Nov 2026").
- Herb price, store, delivery minimum and fee: placeholders.
- Deals: voucher-aggregator sites. These codes are area-specific.
Do not trust the totals it prints.

## What is left

- Run from a UK IP (residential, or a UK VPN/proxy). Record the real store, menu and deal JSON.
  Then map them into the fixture shape in `live_data()`.
- If the JSON API needs browser-made cookies (Akamai Bot Manager `_abck`/`bm_sz`), use Playwright with
  Chromium from a UK IP. That is about 300 MB+. Podman, Playwright and Chromium are not installed in this container.
- Add the pizza to a basket and read the server's basket total. Do not trust local maths.
  Try each voucher on the server.
- **Checkout and payment: deliberately unimplemented.** This includes guest details, address,
  card from `.env`, and 3-D Secure. A UK card will probably trigger a 3DS challenge. That needs a human, or a card
  that skips the challenge.
