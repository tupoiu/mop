#!/usr/bin/env python3
"""Headless check of the cities web viewer: load, filter, search, strip navigation."""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "cities_viewer"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    args = parser.parse_args()
    SHOTS.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(args.url)
        page.wait_for_selector("article.work")
        cities = page.locator("#city-select option").all_inner_texts()
        print(f"cities in picker: {cities}")

        # kidlington sorts first, so pick newfoundland explicitly for the count checks.
        page.select_option("#city-select", "newfoundland")
        page.wait_for_timeout(300)
        total = page.locator("article.work").count()
        print(f"loaded: {total} works rendered")
        page.screenshot(path=SHOTS / "01_initial_load.png", full_page=False)

        page.click('button.filter[data-f="zeitgeist"]')
        page.wait_for_timeout(200)
        live = page.locator("article.work").count()
        badges_gone = page.locator("span.badge.gone").count()
        print(f"zeitgeist filter: {live} works, {badges_gone} archived badges (want 0)")
        page.screenshot(path=SHOTS / "02_zeitgeist_filter.png")

        page.click('button.filter[data-f="archive"]')
        page.wait_for_timeout(200)
        arch = page.locator("article.work").count()
        print(f"archive filter: {arch} works")

        page.click('button.filter[data-f="all"]')
        page.fill("#q", "stone")
        page.wait_for_timeout(200)
        found = page.locator("article.work").count()
        print(f"search 'stone': {found} works")
        page.screenshot(path=SHOTS / "03_search.png")

        page.fill("#q", "")
        page.wait_for_timeout(200)
        page.locator("#strip i").first.click()
        page.wait_for_timeout(800)
        print("clicked first strip cell")
        page.screenshot(path=SHOTS / "04_strip_click.png")

        page.click("summary")
        page.wait_for_timeout(200)
        rows = page.locator("table.events tr").count()
        print(f"ledger rows: {rows}")
        page.screenshot(path=SHOTS / "05_ledger.png", full_page=False)

        # kidlington is long-form: its works carry their own line breaks, which
        # only survive if .text is pre-wrap.
        page.select_option("#city-select", "kidlington")
        page.wait_for_selector("article.work")
        page.wait_for_timeout(300)
        first = page.locator("article.work p.text").first
        wrap = first.evaluate("el => getComputedStyle(el).whiteSpace")
        one_line = first.evaluate("el => el.getBoundingClientRect().height < 40")
        print(f"kidlington: white-space={wrap}, collapsed-to-one-line={one_line}")
        page.screenshot(path=SHOTS / "06_kidlington_prewrap.png", full_page=False)

        browser.close()

    ok = (
        total == 50 and live == 15 and arch == 35 and badges_gone == 0 and rows == 85
        and wrap == "pre-wrap" and not one_line
    )
    if errors:
        print("✗ console/page errors:", errors)
        return 1
    print("✓ all checks passed" if ok else "✗ unexpected counts")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
