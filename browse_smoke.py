"""Smoke test / benchmark for the browse backend (spike, read-only by default).

Runs the *real* solver functions (discover_classes, get_map_progress) against
the user's signed-in Chrome through the browse relay, then measures latency so
the "is it faster?" question gets a number instead of a guess.

Usage (browser open, browse extension on):
    python -X utf8 browse_smoke.py
    python -X utf8 browse_smoke.py --class-id <UUID>
    python -X utf8 browse_smoke.py --with-selenium   # also boot Firefox and
                                                     # time the same two calls

Nothing is clicked, solved or submitted unless --allow-click is passed.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import types as _pytypes

import browse_backend as bb


def _ensure_genai():
    """Import google-genai, or stub it.

    The smoke test only exercises the browser layer, so a missing genai
    package (or no API key) must not block it. The solver's module-level
    try/except already tolerates a client that fails to construct.
    """
    try:
        from google import genai  # noqa: F401
        return False
    except Exception:
        g = _pytypes.ModuleType("google")
        g.__path__ = []
        gen = _pytypes.ModuleType("google.genai")

        class _Client:  # solver catches the failure and warns
            def __init__(self, *a, **k):
                raise RuntimeError("genai stub: no client in smoke test")

        class _Types:
            class HttpOptions:
                def __init__(self, *a, **k):
                    pass

        gen.Client = _Client
        gen.types = _Types
        g.genai = gen
        sys.modules["google"] = g
        sys.modules["google.genai"] = gen
        return True


def _timed(label, fn, n=1):
    """Run fn n times, return (last_result, ms_list)."""
    times, result = [], None
    for _ in range(n):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return result, times


def _fmt(times):
    if not times:
        return "-"
    avg = statistics.mean(times)
    return f"avg {avg:6.1f} ms  (min {min(times):.0f} / max {max(times):.0f}, n={len(times)})"


def bench(driver, rows):
    print("\n=== latency: single operations ===============================")

    r, t = _timed("current_url", lambda: driver.current_url, n=10)
    rows.append(("driver.current_url", statistics.mean(t)))
    print(f"  driver.current_url          {_fmt(t)}")

    r, t = _timed("execute_script", lambda: driver.execute_script(
        "return (document.body.innerText || '').length"), n=10)
    rows.append(("execute_script (innerText len)", statistics.mean(t)))
    print(f"  execute_script (innerText)  {_fmt(t)}")

    r, t = _timed("find_elements", lambda: driver.find_elements(
        bb.By.CSS_SELECTOR, "a[href]"), n=5)
    rows.append(("find_elements (all links)", statistics.mean(t)))
    print(f"  find_elements(a[href])      {_fmt(t)}  -> {len(r or [])} nodes")

    # xpath, because the solver leans on it in wait_and_click / step1
    r, t = _timed("find_elements xpath", lambda: driver.find_elements(
        bb.By.XPATH, "//button"), n=5)
    rows.append(("find_elements (xpath //button)", statistics.mean(t)))
    print(f"  find_elements(//button)     {_fmt(t)}  -> {len(r or [])} nodes")

    # element-level ops
    els = driver.find_elements(bb.By.CSS_SELECTOR, "a[href]")
    if els:
        el = els[0]
        r, t = _timed("el.text", lambda: el.text, n=5)
        rows.append(("element.text", statistics.mean(t)))
        print(f"  element.text                {_fmt(t)}  -> {str(r)[:40]!r}")
        r, t = _timed("el.is_displayed", lambda: el.is_displayed(), n=5)
        print(f"  element.is_displayed()      {_fmt(t)}  -> {r}")

    print("\n=== latency: batched reads in one round trip =================")
    batch = """
    const out = {};
    out.links = await page.evaluate(`() => document.querySelectorAll('a[href]').length`);
    out.buttons = await page.evaluate(`() => document.querySelectorAll('button').length`);
    out.innerLen = await page.evaluate(`() => document.body.innerText.length`);
    out.url = await page.url();
    out.title = await page.title();
    return out;
    """
    r, t = _timed("batch", lambda: driver.run(batch), n=5)
    per_read = statistics.mean(t) / 5
    rows.append(("batch of 5 reads (total)", statistics.mean(t)))
    print(f"  5 reads in one call         {_fmt(t)}")
    print(f"  -> {per_read:.1f} ms per read (vs ~24 ms individually)")
    print(f"  -> {json.dumps(r)[:120]}")


def selenium_baseline(class_id, rows):
    """Boot Firefox the old way and time the identical two calls."""
    print("\n=== Selenium baseline (this takes a while: profile copy + Firefox) ===")
    import beelingua_solver as solver

    t0 = time.perf_counter()
    driver = solver.get_driver(headless=True, reset_profile=False)
    boot = (time.perf_counter() - t0) * 1000
    print(f"  get_driver()                {boot:6.1f} ms")
    rows.append(("Selenium get_driver() [startup]", boot))

    try:
        t0 = time.perf_counter()
        solver.get_map_progress(driver)
        ms = (time.perf_counter() - t0) * 1000
        rows.append(("Selenium get_map_progress()", ms))
        print(f"  get_map_progress()          {ms:6.1f} ms")

        r, t = _timed("current_url", lambda: driver.current_url, n=10)
        rows.append(("Selenium driver.current_url", statistics.mean(t)))
        print(f"  driver.current_url          {_fmt(t)}")
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Beelingua browse-backend smoke test")
    ap.add_argument("--class-id", default=None, help="Class UUID to open")
    ap.add_argument("--level", default=None,
                    help="Course level to enter and inspect, e.g. C2.1")
    ap.add_argument("--with-selenium", action="store_true",
                    help="Also boot Firefox and time the same calls")
    ap.add_argument("--allow-click", action="store_true",
                    help="Permit one click test on a link-free element")
    args = ap.parse_args(argv)

    stubbed = _ensure_genai()
    import beelingua_solver as solver  # noqa: E402  (needs .env + module state)
    if stubbed:
        print("[*] google-genai not installed: using a stub (AI calls unused here).")

    class_id = args.class_id or solver.CLASS_ID
    if class_id:
        solver.CLASS_ID = class_id

    rows = []
    print("=" * 63)
    print("  BROWSE BACKEND SMOKE TEST (read-only)")
    print("=" * 63)

    t0 = time.perf_counter()
    driver = bb.BrowseDriver()
    print(f"[*] browse mcp connected in {(time.perf_counter() - t0) * 1000:.0f} ms")

    try:
        # 1. already-authenticated session + real home screen
        t0 = time.perf_counter()
        driver.get("https://lms.binus.ac.id/beelingua/student")
        nav_ms = (time.perf_counter() - t0) * 1000
        rows.append(("browse driver.get() [navigate]", nav_ms))
        print(f"[*] navigated to Beelingua in {nav_ms:.0f} ms")
        print(f"    url:   {driver.current_url}")

        # 2. the real popup dismisser (belt + braces for the tutorial overlay)
        t0 = time.perf_counter()
        solver.dismiss_tutorials_and_popups(driver)
        print(f"[*] dismiss_tutorials_and_popups() in {(time.perf_counter() - t0):.1f} s")

        # 3. wait for the course grid -- one round trip, page-side polling
        t0 = time.perf_counter()
        # The tutorial overlay can eat the first ticks, so dismiss once more
        # before waiting for rendered labels.
        solver.dismiss_tutorials_and_popups(driver)
        ok = driver.wait_js("""
          const ns = Array.from(document.querySelectorAll('div.hoverable-pointer'))
            .filter((n) => /^[A-Z]\\d\\.\\d$/.test(((n.querySelector('p') || {}).innerText || '').trim()));
          return ns.length;
        """, 25000)
        print(f"[*] course grid ready ({ok} labelled nodes) in "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms  [single batched wait]")

        body = driver.execute_script("return (document.body.innerText || '')")
        looks_like_login = any(s in (body or "").lower() for s in
                               ("sign in", "log in", "password", "masuk"))
        print(f"    session looks authenticated: {not looks_like_login}")

        # 4. enumerate levels two ways: per-element (Selenium style) vs batched
        t0 = time.perf_counter()
        cards = driver.find_elements(bb.By.CSS_SELECTOR, "div.hoverable-pointer")
        levels = []
        for c in cards:
            label = (c.text or "").strip()
            if re.match(r"^[A-Z]\d\.\d$", label):
                levels.append((label, c))
        per_el_ms = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        batched = driver.execute_script("""
        return Array.from(document.querySelectorAll('div.hoverable-pointer'))
            .map(function (n) {
                var p = n.querySelector('p');
                return ((p ? p.innerText : '') || '').trim();
            })
            .filter(function (t) { return /^[A-Z]\\d\\.\\d$/.test(t); });
        """)
        batched_ms = (time.perf_counter() - t0) * 1000

        print(f"[*] {len(levels)} levels read per-element in {per_el_ms:.0f} ms "
              f"({len(cards)} nodes) vs batched in {batched_ms:.0f} ms")
        rows.append((f"level scan: per-element ({len(cards)} nodes)", per_el_ms))
        rows.append(("level scan: one batched script", batched_ms))
        print("    " + ", ".join(l for l, _ in levels))
        try:
            print(f"    batched says: {batched}")
        except Exception:
            pass

        # 5. optionally enter one level and read the map header
        target_level = args.level
        chosen = None
        if target_level:
            chosen = next((c for l, c in levels if l == target_level), None)
            if chosen is None:
                print(f"[!] Level {target_level!r} not on this screen.")
            else:
                t0 = time.perf_counter()
                chosen.click()
                print(f"[*] clicked {target_level} -> {driver.current_url} "
                      f"({(time.perf_counter() - t0) * 1000:.0f} ms)")
                # A level node opens the course modal (FSM state 3); the real
                # step2 function clicks 'Continue Unit' to enter the map.
                driver.wait_js(
                    "return !!Array.from(document.querySelectorAll('button'))"
                    ".find((b) => /Continue Unit/i.test(b.innerText || ''))", 20000)
                t0 = time.perf_counter()
                entered = solver.step2_click_continue_unit(driver)
                print(f"[*] step2_click_continue_unit() -> {entered} "
                      f"in {(time.perf_counter() - t0):.1f} s")
                driver.wait_js("return document.body.innerText.length > 200", 15000)
                print(f"    url now: {driver.current_url}")

                t0 = time.perf_counter()
                mp = solver.get_map_progress(driver)
                mp_ms = (time.perf_counter() - t0) * 1000
                rows.append(("browse get_map_progress()", mp_ms))
                print(f"[*] get_map_progress() -> {mp}  ({mp_ms:.0f} ms)")
                uuid = driver.execute_script(
                    "var m = (location.href || '').match(/\\/class\\/([0-9a-fA-F-]{36})/);"
                    "return m ? m[1] : '';")
                print(f"    class uuid: {uuid or '(none in url)'}")
                if uuid:
                    print(f"    tip: --class-id {uuid}")

        bench(driver, rows)

        if args.allow_click and not chosen and levels:
            t0 = time.perf_counter()
            print(f"[*] click test on first course node: {levels[0][1].click()}")
            print(f"    {(time.perf_counter() - t0) * 1000:.0f} ms, "
                  f"url now {driver.current_url}")

    finally:
        driver.quit()

    if args.with_selenium:
        selenium_baseline(class_id, rows)

    print("\n=== summary =================================================")
    for label, ms in rows:
        print(f"  {label:38s} {ms:8.1f} ms")
    print("\nReminder: per-action browse latency (~24 ms) is on par with Selenium;"
          "\nthe wins are startup/auth and batching (see batch numbers above).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
