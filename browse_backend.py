"""Browse-backed browser driver for the Beelingua solver (spike).

Why this exists
---------------
The solver talks to Firefox through Selenium. This module provides an
alternative driver with the *same* small Selenium surface, backed by the
opencode `browse` relay, so it drives the user's already-signed-in real
Chrome instead of a cloned Firefox profile.

It is drop-in for the subset of Selenium the solver actually uses:

    driver.get(url)                       driver.current_url
    driver.execute_script(js, *args)      driver.find_element(By.XPATH, "//div")
    driver.find_elements(By.CSS_SELECTOR, "div")
    elem.click()  elem.text  elem.is_displayed()  elem.is_enabled()
    elem.get_attribute("alt")  elem.find_element(...)  driver.quit()

Mechanics worth knowing
-----------------------
* Transport: `browse.exe mcp` over stdio (JSON-RPC). A tool call costs ~3-4 ms
  locally plus the extension round trip (measured ~24 ms per `execute`).
* Element handles: browse has no WebElement objects, so elements get a
  `data-bs-ref` attribute. An element handle is just that attribute value,
  re-resolved on every operation (which also survives React re-renders better
  than a Selenium handle does).
* `execute_script(js, *args)`: `arguments[i]` -> resolved node. The body is
  compiled *page-side* as a real arrow function (never `new Function`, which a
  strict page CSP can block) and returned DOM nodes come back as
  BrowseElement handles.
* Clicks go through Playwright's trusted click first (agent-tab input), and
  fall back to `el.click()` for elements Playwright refuses to click (MUI
  overlays, fixed-position dialogs; see AGENTS.md Rule 1).
* Code in `browse execute` runs in a sandbox *outside* the page: `document`
  only exists inside `page.evaluate(...)`. Every DOM touch below respects that.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time

__all__ = ["BrowseDriver", "BrowseElement", "By", "BrowseError", "find_browse_exe",
           "ActionChains", "Keys"]


# Selenium Keys constants, reduced to the ones the solver actually sends.
class Keys:
    NULL = "\ue000"
    BACKSPACE = "\ue003"
    TAB = "\ue004"
    ENTER = "\ue007"
    ESCAPE = "\ue00c"
    SPACE = "\ue00d"
    ARROW_LEFT = "\ue012"
    ARROW_UP = "\ue013"
    ARROW_RIGHT = "\ue014"
    ARROW_DOWN = "\ue015"
    DELETE = "\ue017"


_KEYMAP = {
    Keys.BACKSPACE: "Backspace",
    Keys.TAB: "Tab",
    Keys.ENTER: "Enter",
    Keys.ESCAPE: "Escape",
    Keys.SPACE: " ",
    Keys.ARROW_LEFT: "ArrowLeft",
    Keys.ARROW_UP: "ArrowUp",
    Keys.ARROW_RIGHT: "ArrowRight",
    Keys.ARROW_DOWN: "ArrowDown",
    Keys.DELETE: "Delete",
}


class ActionChains:
    """Tiny stand-in for selenium ActionChains.

    Covers the only chain the solver builds: move_to_element(...).pause(n)
    .click().perform() and driver-level .send_keys(Keys.ESCAPE).perform().
    Real pointer motion is unnecessary here because clicks already go through
    Playwright's trusted input.
    """

    def __init__(self, driver):
        self._driver = driver
        self._element = None
        self._click = False
        self._keys = None

    def move_to_element(self, element):
        self._element = element
        return self

    def pause(self, _seconds=0):
        return self

    def click(self, element=None):
        if element is not None:
            self._element = element
        self._click = True
        return self

    def send_keys(self, keys):
        self._keys = keys
        return self

    def perform(self):
        if self._keys is not None:
            key = _KEYMAP.get(str(self._keys), str(self._keys))
            self._driver._execute(
                "await page.keyboard.press(%s); return 'pressed';" % json.dumps(key))
        if self._click and self._element is not None:
            return self._element.click()
        return True


class BrowseError(RuntimeError):
    """Raised when the browse relay or the browser reports a failure."""


class By:
    """Mirror of selenium.webdriver.common.by.By (same string values)."""

    ID = "id"
    XPATH = "xpath"
    LINK_TEXT = "link text"
    PARTIAL_LINK_TEXT = "partial link text"
    NAME = "name"
    TAG_NAME = "tag name"
    CLASS_NAME = "class name"
    CSS_SELECTOR = "css selector"


def find_browse_exe() -> str:
    """Locate the browse CLI. Override with BROWSE_EXE."""
    override = os.environ.get("BROWSE_EXE")
    if override and os.path.exists(override):
        return override
    candidates = [
        os.path.expanduser(r"~\.local\bin\browse.exe"),
        os.path.expanduser(r"~/.local/bin/browse"),
        os.path.expanduser(r"~/.local/bin/browse.exe"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return "browse"  # hope it's on PATH


# --------------------------------------------------------------------------- #
# Transport: `browse mcp` over stdio
# --------------------------------------------------------------------------- #
class _McpClient:
    def __init__(self, exe: str | None = None, timeout: float = 90.0):
        self.exe = exe or find_browse_exe()
        self.timeout = timeout
        self._id = 0
        self._lock = threading.Lock()
        self._lines: queue.Queue = queue.Queue()
        try:
            self._proc = subprocess.Popen(
                [self.exe, "mcp"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.path.expanduser("~"),
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except FileNotFoundError as e:
            raise BrowseError(
                f"browse CLI not found ({self.exe}). Install it or set BROWSE_EXE."
            ) from e
        threading.Thread(target=self._pump, daemon=True).start()
        self._rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "beelingua-solver", "version": "0.1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _pump(self):
        for line in self._proc.stdout:
            line = line.strip()
            if line:
                self._lines.put(line)
        self._lines.put(None)

    def _send(self, obj):
        payload = json.dumps(obj) + "\n"
        try:
            self._proc.stdin.write(payload)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise BrowseError(f"browse mcp pipe closed: {e}") from e

    def _rpc(self, method, params, timeout=None):
        with self._lock:
            self._id += 1
            mid = self._id
            self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
            deadline = time.time() + (timeout or self.timeout)
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise BrowseError(f"browse mcp timed out on {method}")
                try:
                    line = self._lines.get(timeout=remaining)
                except queue.Empty:
                    raise BrowseError(f"browse mcp timed out on {method}")
                if line is None:
                    raise BrowseError("browse mcp closed its stdout")
                msg = json.loads(line)
                if msg.get("id") != mid:
                    continue  # notification or stale reply
                if "error" in msg:
                    err = msg["error"]
                    raise BrowseError(err.get("message") or str(err))
                return msg.get("result") or {}

    def tool(self, name, args=None, timeout=None):
        """Call a browse tool and return the flattened payload."""
        result = self._rpc("tools/call", {"name": name, "arguments": args or {}}, timeout)
        parts = [c.get("text", "") for c in (result.get("content") or [])
                 if c.get("type") == "text"]
        body = "\n".join(parts)
        if result.get("isError"):
            raise BrowseError(body or f"{name} failed")
        return body

    def close(self):
        try:
            self._proc.kill()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Element handle
# --------------------------------------------------------------------------- #
class BrowseElement:
    """A lazily re-resolved DOM element, addressed by its data-bs-ref marker."""

    def __init__(self, driver: "BrowseDriver", ref: str):
        self._driver = driver
        self._ref = ref

    # -- internals ---------------------------------------------------------- #
    def _sel(self) -> str:
        return f'[data-bs-ref="{self._ref}"]'

    def _eval(self, body: str, arg=None):
        """Run page-side JS with `el` bound to this element and `__arg` set.

        `body` must `return` its value; it executes inside page.evaluate, so
        CSP and CORS are the page's, and results must be JSON-serialisable.
        """
        src = (
            "const el = document.querySelector(__p.sel);\n"
            "if (!el) return null;\n"
            "const __arg = __p.arg;\n"
            + body
        )
        return self._driver._page_eval(src, {"sel": self._sel(), "arg": arg})

    # -- Selenium-ish surface ---------------------------------------------- #
    def click(self):
        """Trusted Playwright click, falling back to a JS click."""
        code = (
            "try {\n"
            "  await page.locator(%s).click({ timeout: 4000 });\n"
            "  return 'trusted';\n"
            "} catch (e) {\n"
            "  const r = await page.evaluate((sel) => {\n"
            "    const n = document.querySelector(sel);\n"
            "    if (!n) return null;\n"
            "    n.click();\n"
            "    return 'js';\n"
            "  }, %s);\n"
            "  if (r === null) throw new Error('element gone: ' + e.message);\n"
            "  return r;\n"
            "}\n"
        ) % (json.dumps(self._sel()), json.dumps(self._sel()))
        return self._driver._execute(code)

    def click_mouse(self):
        """Real pointer click at the element's centre.

        MUI pagination pills swallow Playwright's element click in some scroll
        states (nothing happens at all), and synthetic JS clicks are ignored
        too, while a raw mouse click at the element's coordinates lands.
        """
        sel = json.dumps(self._sel())
        # The pill strip animates when scrolled, so a box measured mid-scroll
        # points at a neighbour by the time the click lands. Scroll instantly,
        # then re-measure until two reads agree and the point really hits the
        # element itself.
        code = (
            "await page.evaluate((sel) => {\n"
            "  const n = document.querySelector(sel);\n"
            "  if (n) n.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });\n"
            "}, %s);\n"
            "let box = null;\n"
            "let prev = null;\n"
            "for (let i = 0; i < 8; i++) {\n"
            "  await page.waitForTimeout(120);\n"
            "  const r = await page.evaluate((sel) => {\n"
            "    const n = document.querySelector(sel);\n"
            "    if (!n) return null;\n"
            "    const b = n.getBoundingClientRect();\n"
            "    const x = b.left + b.width / 2, y = b.top + b.height / 2;\n"
            "    const hit = document.elementFromPoint(x, y);\n"
            "    return { x: x, y: y, hit: !!(hit && (hit === n || n.contains(hit))),\n"
            "             key: Math.round(b.left) + ':' + Math.round(b.top) };\n"
            "  }, %s);\n"
            "  if (!r) throw new Error('element gone');\n"
            "  if (r.hit && prev === r.key) { box = r; break; }\n"
            "  prev = r.key;\n"
            "}\n"
            "if (!box) throw new Error('element never settled');\n"
            "await page.mouse.click(box.x, box.y);\n"
            "return 'mouse';\n"
        ) % (sel, sel)
        return self._driver._execute(code)

    @property
    def text(self) -> str:
        return self._eval(
            "  return (el.innerText || el.textContent || '').trim();") or ""

    def get_attribute(self, name):
        return self._eval("  return el.getAttribute(__arg);", name)

    @property
    def tag_name(self) -> str:
        return (self._eval("  return el.tagName.toLowerCase();") or "").lower()

    def is_displayed(self) -> bool:
        # offsetParent is null for fixed-position MUI dialogs, so measure the box.
        return bool(self._eval("""
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) return false;
          const s = getComputedStyle(el);
          return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
        """))

    def is_enabled(self) -> bool:
        return bool(self._eval(
            "  return !el.disabled && el.getAttribute('aria-disabled') !== 'true';"))

    def send_keys(self, value):
        """Type into the element (Selenium-compatible), mapping Keys constants."""
        text = str(value)
        sel = self._sel()
        if text in _KEYMAP:
            return self._driver._execute(
                "await page.locator(%s).press(%s); return 'pressed';"
                % (json.dumps(sel), json.dumps(_KEYMAP[text])))
        # Mixed content ("abc" + Keys.ENTER) arrives as one string.
        parts = [p for p in re.split("(" + "|".join(re.escape(k) for k in _KEYMAP) + ")", text) if p]
        code = "const l = page.locator(%s);\n" % json.dumps(sel)
        code += "for (const p of %s) {\n" % json.dumps(parts)
        code += "  if (%s.includes(p)) { await l.press(%s[p]); }\n" % (
            json.dumps(list(_KEYMAP)), json.dumps(_KEYMAP))
        code += "  else { await l.fill(p); }\n}\nreturn 'typed';"
        return self._driver._execute(code)

    def clear(self):
        return self._eval(
            "  if (el.value !== undefined) { el.value = ''; return true; } return false;")

    def find_element(self, by, value):
        elems = self._driver._mark_matches(by, value, within=self._sel())
        if not elems:
            raise LookupError(f"no element for {by}={value!r} inside {self._sel()}")
        return BrowseElement(self._driver, elems[0])
    def find_elements(self, by, value):
        return [BrowseElement(self._driver, r)
                for r in self._driver._mark_matches(by, value, within=self._sel())]

    def __repr__(self):
        return f"<BrowseElement {self._ref}>"


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
class BrowseDriver:
    """Selenium-shaped driver backed by the browse relay."""

    def __init__(self, url: str | None = None, tab=None, browser: str | None = None,
                 client: _McpClient | None = None):
        self._client = client or _McpClient()
        self._tab = tab
        self._browser = browser
        if url:
            self.get(url)

    # -- plumbing ----------------------------------------------------------- #
    def _execute(self, code: str, tab=None, timeout=None):
        """Run browse `execute` code and return the JSON result."""
        args = {"code": code}
        target = tab if tab is not None else self._tab
        if target is not None:
            args["tab"] = target
        body = self._client.tool("execute", args, timeout=timeout)
        first_line, _, rest = body.partition("\n\n")
        if first_line.startswith("tab: "):
            val = first_line[5:].strip()
            # browse returns integer tab ids; a chosen slug stays a string.
            self._tab = int(val) if val.isdigit() else val
            body = rest
        if body == "":
            return None
        try:
            return json.loads(body)
        except ValueError:
            return body

    def _open_tab(self, url=None):
        args = {"action": "new"}
        if url:
            args["url"] = url
        if self._browser:
            args["browser"] = self._browser
        data = json.loads(self._client.tool("tabs", args))
        self._tab = data.get("tab", self._tab)
        return self._tab

    def _page_eval(self, body: str, arg=None, timeout=None):
        """Run page-side JS statements and return the JSON result.

        `__p` holds the argument. The payload is embedded as a JSON literal
        because browse's `page.evaluate` ignores the arg when the first
        parameter is a string expression.
        """
        src = "(async () => {\nconst __p = %s;\n%s\n})()" % (json.dumps(arg), body)
        code = "return await page.evaluate(%s);" % json.dumps(src)
        return self._execute(code, timeout=timeout)

    # -- navigation --------------------------------------------------------- #
    def get(self, url: str):
        if self._tab is None:
            self._open_tab(url)
            return
        self._execute(
            "await page.goto(%s, { waitUntil: 'domcontentloaded', timeout: 45000 });\n"
            "return await page.url();" % json.dumps(url), timeout=60)

    def refresh(self):
        self._execute("await page.reload({ waitUntil: 'domcontentloaded' }); return await page.url();")

    def back(self):
        self._execute("await page.goBack(); return await page.url();")

    @property
    def current_url(self) -> str:
        return self._execute("return await page.url();") or ""

    @property
    def title(self) -> str:
        return self._execute("return await page.title();") or ""

    @property
    def page_source(self) -> str:
        """Visible page text.

        Every solver check on `page_source` (question screen, pass summary,
        exercise intro) looks for visible wording only, and browse's
        `page.content()` comes back re-encoded and truncated at ~100 KB, which
        made all of those markers miss. `innerText` is both correct and small.
        """
        text = self._page_eval("return (document.body && document.body.innerText) || '';")
        if isinstance(text, str) and text[:1] == '"' and text[-1:] == '"':
            try:
                text = json.loads(text)
            except ValueError:
                pass
        return text or ""

    def get_cookies(self):
        """Cookie jar as far as the page can see it.

        HttpOnly cookies (the LMS session token) are invisible to JS, so audio
        downloads that need them must use in-page fetch instead.
        """
        raw = self._page_eval(
            "return document.cookie.split('; ').filter(Boolean).map(function (c) {\n"
            "  var i = c.indexOf('=');\n"
            "  return { name: c.slice(0, i), value: c.slice(i + 1), domain: location.hostname,\n"
            "           path: '/', secure: location.protocol === 'https:' };\n"
            "});") or []
        return raw

    def quit(self):
        try:
            if self._tab is not None:
                self._execute("await page.close(); return 'closed';")
        except BrowseError:
            pass
        finally:
            self._client.close()
            self._tab = None

    # -- Selenium compatibility no-ops -------------------------------------- #
    def implicitly_wait(self, *_a, **_k):
        return None

    def set_page_load_timeout(self, *_a, **_k):
        return None

    def maximize_window(self):
        return None

    def set_window_size(self, *_a, **_k):
        return None

    def save_screenshot(self, path):
        """No-op: the solver only uses screenshots as debug artefacts, and browse
        keeps image output inside its own file roots."""
        return False

    # -- DOM ---------------------------------------------------------------- #
    def _mark_matches(self, by, value, within=None) -> list:
        """Tag every match with data-bs-ref and return the refs."""
        if by in (By.LINK_TEXT, By.PARTIAL_LINK_TEXT):
            lit = "'" + value.replace("'", "&apos;") + "'"
            if by == By.LINK_TEXT:
                xp = f"//a[normalize-space(.)={lit}]"
            else:
                xp = f"//a[contains(normalize-space(.),{lit})]"
            return self._mark_matches(By.XPATH, xp, within=within)

        if by == By.XPATH:
            kind, expr = "xpath", value
        else:
            css = value
            if by == By.ID:
                css = f'[id="{value}"]'
            elif by == By.NAME:
                css = f'[name="{value}"]'
            elif by == By.CLASS_NAME:
                css = "." + ".".join(value.split())
            elif by == By.TAG_NAME:
                css = value
            kind, expr = "css", css

        src = """
const scope = __p.within ? document.querySelector(__p.within) : document;
if (!scope) return [];
let nodes = [];
if (__p.kind === 'xpath') {
  const r = document.evaluate(__p.expr, scope, null,
                              XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  for (let i = 0; i < r.snapshotLength; i++) nodes.push(r.snapshotItem(i));
} else {
  nodes = Array.from(scope.querySelectorAll(__p.expr));
}
return nodes.map((n) => {
  if (!n.getAttribute('data-bs-ref')) {
    n.setAttribute('data-bs-ref', 'b' + Math.random().toString(36).slice(2, 10));
  }
  return n.getAttribute('data-bs-ref');
});
"""
        return self._page_eval(src, {"kind": kind, "expr": expr, "within": within}) or []

    def find_element(self, by, value):
        refs = self._mark_matches(by, value)
        if not refs:
            raise LookupError(f"no element for {by}={value!r}")
        return BrowseElement(self, refs[0])

    def find_elements(self, by, value):
        return [BrowseElement(self, r) for r in self._mark_matches(by, value)]

    # `arguments[0]` in solver scripts -> the rewritten parameter array.
    _ARG_RE = re.compile(r"\barguments\s*\[\s*(\d+)\s*\]")

    @staticmethod
    def _is_expression(body: str) -> bool:
        """Heuristic: a bare expression (no `return`, no statements)."""
        s = body.strip().rstrip(";").strip()
        return ("return" not in s
                and ";" not in s
                and "function" not in s
                and "=>" not in s
                and not s.startswith(("if ", "for ", "while ", "var ", "let ", "const ")))

    def execute_script(self, script, *args):
        """Selenium-compatible JS execution.

        `arguments[i]` receives the i-th arg (elements re-resolved by marker),
        `return` works as under WebDriver, and returned DOM nodes come back as
        BrowseElement handles. The body is inlined into a real page function, so
        no `eval`/`new Function` is needed and CSP can't block it.
        """
        js_args = []
        for a in args:
            if isinstance(a, BrowseElement):
                js_args.append({"__bsRef": a._ref})
            else:
                js_args.append(a)

        body = self._ARG_RE.sub(lambda m: f"__bs_args[{m.group(1)}]", script)
        if self._is_expression(script):
            # Expression form: the wrapping parens reject a trailing semicolon.
            fn_def = f"const __fn = async (__bs_args) => (\n{body.strip().rstrip(';')}\n);"
        else:
            fn_def = f"const __fn = async (__bs_args) => {{\n{body}\n}};"

        src = """
const __args = __p.args.map((a) =>
  (a && a.__bsRef) ? document.querySelector('[data-bs-ref="' + a.__bsRef + '"]') : a);
const __mark = (n) => {
  if (!n.getAttribute('data-bs-ref')) {
    n.setAttribute('data-bs-ref', 'b' + Math.random().toString(36).slice(2, 10));
  }
  return { __bsRef: n.getAttribute('data-bs-ref') };
};
const __ser = (v) => {
  if (v && v.nodeType === 1) return __mark(v);
  if (Array.isArray(v)) return v.map(__ser);
  return v;
};
%FN%
const __v = await __fn(__args);
return __ser(__v);
""".replace("%FN%", fn_def)

        out = self._page_eval(src, {"args": js_args})

        def revive(v):
            if isinstance(v, dict) and "__bsRef" in v:
                return BrowseElement(self, v["__bsRef"])
            if isinstance(v, list):
                return [revive(i) for i in v]
            return v

        return revive(out)

    def execute_async_script(self, script, *args):
        return self.execute_script(script, *args)

    # -- batching (this is where browse actually wins) ---------------------- #
    def run(self, code: str, timeout=None):
        """Run raw browse script with the full `page` API. Returns JSON.

        Use this instead of many execute_script calls when a step reads several
        things: one round trip costs ~24 ms, and a batched script amortises to
        a few ms per read.
        """
        return self._execute(code, timeout=timeout)

    def wait_js(self, predicate: str, timeout_ms: int = 15000, interval_ms: int = 150):
        """Poll a page-side predicate in ONE round trip.

        `predicate` is page JS whose `return` value is the wait result (truthy
        wins). The loop runs in the page, so waiting 15 s costs the same as
        waiting 0.2 s: no per-poll Python/browser round trip.
        """
        src = """
const __deadline = Date.now() + __p.timeout;
let __last = null;
while (Date.now() < __deadline) {
  try {
    const __v = (function () {
%s
    })();
    if (__v) return __v;
    __last = __v;
  } catch (e) { __last = String(e); }
  await new Promise((r) => setTimeout(r, __p.interval));
}
return null;
""" % predicate
        return self._page_eval(src, {"timeout": timeout_ms, "interval": interval_ms})

    def __repr__(self):
        return f"<BrowseDriver tab={self._tab}>"
