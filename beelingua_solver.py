"""
Beelingua Automated Exercise Solver (Firefox + Gemini AI Edition)
Follows exact sequence:
  Step 1: Main Map -> Dismiss tutorial & open your course
  Step 2: Course Modal -> Click 'Continue Unit 3'
  Step 3: Activity List -> Click active activity (Interactive Vocabulary/Grammar Activity)
  Step 4: Exercise Intro -> Click 'Start' or 'Continue'
  Step 5: Solve Questions with Gemini 3.5 Flash-Lite & Click 'Submit'
  Step 6: Handle 'Excellent! You Passed!' screen -> Click orange 'Next' button
  Step 7: Return to Activity List -> Proceed to next unlocked activity in continuous loop
"""

import os
import re
import sys
import json
try:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
except Exception:
    pass
import time
import requests
import shutil
from selenium import webdriver
from selenium.webdriver.firefox.service import Service as FirefoxService
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import StaleElementReferenceException, NoSuchElementException
from webdriver_manager.firefox import GeckoDriverManager
from google import genai

# --- Optional .env loading (no dependency) -----------------------------------
# Lets users put GEMINI_API_KEY=... in a .env file next to this script.
def _load_dotenv():
    try:
        _env = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
        if not os.path.isfile(_env):
            return
        with open(_env, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and not os.environ.get(k):
                    os.environ[k] = v
    except Exception:
        pass


_load_dotenv()


# API Configuration
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
if not GEMINI_API_KEY:
    print("[!] GEMINI_API_KEY is not set. Copy .env.example to .env and add your key, "
          "or set the GEMINI_API_KEY environment variable.")
GEMINI_MODEL = "gemini-3.5-flash-lite"
# All models verified working with the current key.
GEMINI_FALLBACKS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

# HuggingFace token for serverless whisper-large-v3 transcription fallback
# (used when all Gemini models are rate-limited).
HF_API_TOKEN = os.environ.get("HF_API_TOKEN", "")  # optional: whisper audio fallback


def hf_transcribe(audio_path, language=None):
    """Transcribes an audio file via HF Inference whisper-large-v3. Returns text or None."""
    try:
        with open(audio_path, "rb") as f:
            data = f.read()
        r = requests.post(
            "https://router.huggingface.co/hf-inference/models/openai/whisper-large-v3",
            headers={"Authorization": f"Bearer {HF_API_TOKEN}",
                     "Content-Type": "audio/mpeg"},
            data=data, timeout=180)
        if r.status_code != 200:
            print(f"[!] HF transcribe -> HTTP {r.status_code}")
            return None
        txt = (r.json().get("text") or "").strip()
        return txt or None
    except Exception as e:
        print(f"[!] HF transcribe failed: {str(e)[:100]}")
        return None


# OpenRouter fallback (used automatically when all Gemini models fail).
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")  # optional text fallback
OPENROUTER_MODELS = [
    "mistralai/mistral-small-24b-instruct-2501",
    "openai/gpt-oss-20b",
    "meta-llama/llama-3.1-8b-instruct",
    "google/gemini-2.5-flash",
]


def ask_openrouter(prompt):
    """Text-only fallback via OpenRouter. Returns raw response text or None."""
    if not OPENROUTER_API_KEY:
        return None
    headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}",
               "Content-Type": "application/json"}
    for model in live_models(OPENROUTER_MODELS):
        try:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers, timeout=60,
                json={"model": model,
                      "messages": [{"role": "user", "content": prompt}]})
            if r.status_code != 200:
                print(f"[!] OpenRouter {model} -> HTTP {r.status_code}")
                if r.status_code in (402, 404, 429):
                    DEAD_MODELS.add(model)
                continue
            txt = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if txt:
                print(f"[+] OpenRouter answered via {model}.")
                return txt
        except Exception as e:
            print(f"[!] OpenRouter {model} failed: {str(e)[:100]}")
            continue
    return None


# Per-model quota death tracking. Quota is PER MODEL (e.g. 3.5-flash-lite can
# be exhausted while 3.1-flash-lite still has hundreds of requests left), so a
# 429 on one model must never disable the others.
DEAD_MODELS = set()


def live_models(cands):
    """Filter a model list down to those not yet rate-limited."""
    return [m for m in cands if m not in DEAD_MODELS]


def _note_quota_error(msg, model=None):
    """Returns True if msg is a quota/rate-limit or invalid model failure (and records the model)."""
    m = str(msg or "")
    if "429" in m or "RESOURCE_EXHAUSTED" in m or "quota" in m.lower():
        if model and model not in DEAD_MODELS:
            print(f"[!] {model} quota exhausted - trying next model.")
            DEAD_MODELS.add(model)
        return True
    if "404" in m or "NOT_FOUND" in m or "not found" in m.lower():
        if model and model not in DEAD_MODELS:
            print(f"[!] {model} not found (404) - permanently skipping.")
            DEAD_MODELS.add(model)
        return True
    return False

# Initialize GenAI Client
ai_client = None
AUDIO_AI_CACHE = {}
AUDIO_AI_REJECTED = {}
try:
    ai_client = genai.Client(api_key=GEMINI_API_KEY,
                             http_options=genai.types.HttpOptions(timeout=120*1000))
except Exception as e:
    print(f"[!] Warning: Could not initialize Gemini Client: {e}")

# Target activity names in Beelingua
TARGET_ACTIVITIES = [
    "Interactive Vocabulary Activity",
    "Interactive Grammar Activity",
    "Multiple-choice Grammar Activity",
    "Listening",
    "Reading"
]

# --- Browser profile configuration -------------------------------------------
# Persistent profile so a one-time manual login survives across runs.
PERSISTENT_PROFILE_DIR = os.path.join(
    os.path.expanduser("~"), ".beelingua_solver", "firefox-profile")
FIREFOX_SOURCE_PROFILE = os.environ.get("FIREFOX_SOURCE_PROFILE", "")  # e.g. "abc12345.default-release"; auto-detected when empty
# Origin folders (Firefox's https+++host form) worth seeding from the user profile.
PROFILE_ORIGIN_HOSTS = ("binus", "microsoft", "live.com", "msn", "office.com", "sharepoint")

# Active Beelingua class (UUID in the class-home URL).
# Pass it with --class-id (see README). No default is shipped on purpose:
# every student enrollment has a different class UUID.
CLASS_ID = os.environ.get("BEELINGUA_CLASS_ID", "")


def class_home():
    return f"https://lms.binus.ac.id/beelingua/student/class/{CLASS_ID}"


# Generic Beelingua entry point. Used when no --class-id is given: after
# login the solver scans this page for the account's class(es) instead of
# asking the user to copy a UUID out of a URL.
BEELINGUA_ROOT = "https://lms.binus.ac.id/beelingua"


def discover_classes(driver, timeout=20):
    """Find the logged-in account's Beelingua class(es).

    Opens the generic Beelingua home and collects every
    /beelingua/student/class/<UUID> link (plus the current URL, in case we
    landed straight inside a class). Returns [(uuid, label), ...],
    deduplicated, in page order.
    """
    found = []

    def _harvest():
        try:
            items = driver.execute_script("""
            var out = [];
            var re = /\\/class\\/([0-9a-fA-F-]{36})/;
            var seen = {};
            Array.from(document.querySelectorAll('a[href]')).forEach(function(a) {
                var m = (a.getAttribute('href') || '').match(re);
                if (m && !seen[m[1]]) {
                    seen[m[1]] = 1;
                    var t = (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim();
                    out.push([m[1], t.slice(0, 80)]);
                }
            });
            var um = (window.location.href || '').match(re);
            if (um && !seen[um[1]]) { out.push([um[1], '(current page)']); }
            return out;
            """)
            for uuid, label in items or []:
                if uuid not in [u for u, _ in found]:
                    found.append((uuid, label))
        except Exception:
            pass

    try:
        driver.get(BEELINGUA_ROOT)
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        _harvest()
        if found:
            break
        time.sleep(2)
    _harvest()
    return found


def auto_select_class(driver, discovered, list_only=False):
    """Pick which discovered class to solve.

    Visits each class home, reads its Unit/CP/FT progress, and auto-selects
    the first unfinished class (or the first one when all are finished).
    Returns the chosen UUID, or "" when list_only.
    """
    global CLASS_ID
    rows = []
    for uuid, label in discovered:
        CLASS_ID = uuid
        try:
            driver.get(class_home())
            time.sleep(2)
        except Exception:
            pass
        try:
            mp = get_map_progress(driver) or {}
        except Exception:
            mp = {}
        u, c, f = mp.get("unit"), mp.get("cp"), mp.get("ft")
        if u and c and f:
            prog = f"Unit {u[0]}/{u[1]} | CP {c[0]}/{c[1]} | FT {f[0]}/{f[1]}"
            done = (u[0] >= u[1] and c[0] >= c[1])
        else:
            prog = "progress unknown"
            done = False
        try:
            title = driver.execute_script("return (document.title || '')") or ""
        except Exception:
            title = ""
        rows.append({"uuid": uuid, "name": label or title,
                     "prog": prog, "done": done})
    print("\n[*] Beelingua classes on this account:")
    for i, r in enumerate(rows, 1):
        print(f"    [{i}] {r['name'] or '(course)'} :: {r['prog']} :: {r['uuid']}"
              + ("  (finished)" if r["done"] else ""))
    if list_only:
        CLASS_ID = ""
        return ""
    open_rows = [r for r in rows if not r["done"]] or rows
    pick = open_rows[0]
    CLASS_ID = pick["uuid"]
    print(f"[*] Auto-selected '{pick['name'] or 'course'}' ({CLASS_ID})")
    print(f"    Tip: pass --class-id {CLASS_ID} next time to skip detection.")
    return CLASS_ID

# JavaScript helper for HTML5 Drag and Drop simulation
JS_DRAG_AND_DROP = """
function createCustomEvent(type) {
    var event = new CustomEvent("CustomEvent");
    event.initCustomEvent(type, true, true, null);
    event.dataTransfer = {
        data: {},
        setData: function(type, val) {
            this.data[type] = val;
        },
        getData: function(type) {
            return this.data[type];
        },
        dropEffect: 'move'
    };
    return event;
}

function dispatchEvent(elem, type, event) {
    if (elem.dispatchEvent) {
        elem.dispatchEvent(event);
    } else if (elem.fireEvent) {
        elem.fireEvent("on" + type, event);
    }
}

var source = arguments[0];
var target = arguments[1];

var dragStartEvent = createCustomEvent('dragstart');
dispatchEvent(source, 'dragstart', dragStartEvent);

var dragEnterEvent = createCustomEvent('dragenter');
dispatchEvent(target, 'dragenter', dragEnterEvent);

var dragOverEvent = createCustomEvent('dragover');
dispatchEvent(target, 'dragover', dragOverEvent);

var dropEvent = createCustomEvent('drop');
dropEvent.dataTransfer = dragStartEvent.dataTransfer;
dispatchEvent(target, 'drop', dropEvent);

var dragEndEvent = createCustomEvent('dragend');
dispatchEvent(source, 'dragend', dragEndEvent);
"""

# JavaScript helper to click Start or Continue on the intro screen
JS_CLICK_START_OR_CONTINUE = """
var all = Array.from(document.querySelectorAll('button, a, div, span'));
for (var i = 0; i < all.length; i++) {
    var el = all[i];
    if (!el.offsetParent) continue;
    var txt = (el.innerText || '').trim();
    if (txt === 'Continue' || txt === 'Start' || txt === 'Start Exercise') {
        if (txt.includes('Unit')) continue;
        var target = el.closest('button, a, [role="button"]') || el;
        target.scrollIntoView({block: 'center'});
        target.click();
        return txt;
    }
}
return null;
"""

# JavaScript helper to cleanly extract the sentence text
JS_EXTRACT_SENTENCE = """
// -1. Reading comprehension / Multi-question page check
var readingBlocks = Array.from(document.querySelectorAll('.jss20, [class*="bl-m-xl-v"]'));
var numberedHeaders = Array.from(document.querySelectorAll('p, div, span')).filter(function(e) {
    if (!e.offsetParent) return false;
    var t = (e.innerText || '').trim();
    return /^\\d+\\.$/.test(t) || /^\\d+\\.\\s+\\w+/.test(t);
});

if (numberedHeaders.length >= 2 || readingBlocks.length >= 2) {
    // Collect passage paragraphs
    var passageParas = Array.from(document.querySelectorAll('.ql-align-justify, [class*="passage"], .bl-scroller--wSmallScrollbar p'));
    var passageText = "";
    if (passageParas.length > 0) {
        passageText = passageParas.map(function(p) { return (p.innerText || '').trim(); }).filter(function(t) { return t.length > 20; }).join('\\n\\n');
    }
    
    // Collect sub-questions
    var qDetails = [];
    var qContainers = readingBlocks.length >= 2 ? readingBlocks : Array.from(document.querySelectorAll('.bl-col > div, hr ~ div'));
    for (var qc of qContainers) {
        if (!qc.offsetParent) continue;
        var pNum = qc.querySelector('p');
        var numText = pNum ? (pNum.innerText || '').trim() : '';
        var pPrompt = qc.querySelector('.bl-rtf, [class*="undefined"]');
        var promptText = pPrompt ? (pPrompt.innerText || '').trim() : '';
        if (!promptText) {
            var ps = Array.from(qc.querySelectorAll('p')).map(function(p) { return (p.innerText || '').trim(); });
            promptText = ps.find(function(t) { return t.length > 15 && !/^[A-F]$/.test(t); }) || '';
        }
        if (promptText && !qDetails.some(function(d) { return d.prompt === promptText; })) {
            qDetails.push({num: numText, prompt: promptText});
        }
    }
    
    if (qDetails.length >= 2) {
        var res = "";
        if (passageText) res += "Passage:\\n" + passageText + "\\n\\n";
        res += "Sub-Questions:\\n";
        for (var i = 0; i < qDetails.length; i++) {
            res += (qDetails[i].num ? qDetails[i].num + " " : "Question " + (i+1) + ": ") + qDetails[i].prompt + "\\n";
        }
        return res.trim();
    }
}

// 0. Look for paragraph or container with blank button
var blankBtn = document.querySelector("p button, span button, button[style*='border-style'], button[style*='border-bottom']");
if (blankBtn && blankBtn.offsetParent !== null) {
    var p = blankBtn.closest('p, div[class*="sentence"], div[class*="question"]');
    if (p) {
        var clone = p.cloneNode(true);
        var bList = clone.querySelectorAll("button");
        bList.forEach(function(b) { b.outerHTML = " _______ "; });
        var s = clone.innerText.replace(/\\s+/g, ' ').trim();
        if (s.length >= 10 && !s.includes('Assessment Description')) return s;
    }
}

// 1. Look for visible input / blank element
var visibleInputs = Array.from(document.querySelectorAll("input:not([type='hidden']):not([disabled]), .blank, [class*='blank'], [class*='drop'], [class*='slot']"));
for (var inp of visibleInputs) {
    if (inp.offsetParent === null) continue;
    var p = inp.closest('p, div[class*="sentence"], div[class*="question"], div[class*="card"]');
    if (p) {
        var clone = p.cloneNode(true);
        var inpsInClone = clone.querySelectorAll("input, .blank, [class*='blank'], [class*='drop'], [class*='slot']");
        inpsInClone.forEach(function(i) { i.outerHTML = " _______ "; });
        var s = clone.innerText.replace(/\\s+/g, ' ').trim();
        if (s.length >= 10 && !s.includes('Assessment Description') && !s.includes('Fill in the blank')) {
            return s;
        }
    }
}

// 2. Look for paragraph or sentence div
var candidates = Array.from(document.querySelectorAll("p, div[class*='sentence'], div[class*='card']"));
for (var c of candidates) {
    if (c.offsetParent === null) continue;
    var t = (c.innerText || '').trim();
    if (t.length > 15 && !t.includes('Beelingua') && !t.includes('Fill in the blank') && !t.includes('Choose one word') && !t.includes('Skip') && !t.includes('Check') && !t.includes('Unit')) {
        return t.replace(/\\s+/g, ' ');
    }
}
    return "";
"""

# --- Shared modal helpers -----------------------------------------------------
# The session-expired / notification / submit dialogs are MUI Dialogs rendered as
# div[role="presentation"] (position:fixed) with an aria-hidden="true" backdrop.
# Two traps the old inline selectors fell into:
#   1. Querying 'div, span' matched the *wrapper* divs (e.g. "custom-alert-center"),
#      which have no click handler, so the click silently did nothing.
#   2. offsetParent is null for position:fixed nodes, so visibility checks are wrong.
# JS_MODAL_BUTTON returns the real <button> WebElement so Selenium issues a TRUSTED click.

JS_MODAL_BUTTON = """
var triggers = arguments[0] || [];
var labels = arguments[1] || [];

function norm(s) { return (s || '').replace(/\\s+/g, ' ').trim().toLowerCase(); }

function visible(el) {
    if (!el || el.getAttribute('aria-hidden') === 'true') return false;
    var s = window.getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
}

var roots = Array.from(document.querySelectorAll(
    'div[role="presentation"], .MuiDialog-root, .MuiModal-root, [role="dialog"], div[class*="modal"], div[class*="dialog"]'
)).filter(visible).filter(function(r) {
    var t = norm(r.innerText);
    for (var i = 0; i < triggers.length; i++) {
        if (t.indexOf(triggers[i]) !== -1) return true;
    }
    return false;
});

if (roots.length === 0) return null;
var root = roots[roots.length - 1];

var cands = Array.from(root.querySelectorAll('button, a, [role="button"]')).filter(visible);

for (var i = 0; i < cands.length; i++) {
    if (labels.indexOf(norm(cands[i].innerText)) !== -1) return cands[i];
}
for (var i = 0; i < cands.length; i++) {
    var t = norm(cands[i].innerText);
    if (!t) continue;
    for (var j = 0; j < labels.length; j++) {
        if (t === labels[j] || t.indexOf(labels[j]) !== -1) return cands[i];
    }
}
return cands.length ? cands[cands.length - 1] : null;
"""

# Is any modal matching these trigger phrases still on screen?
JS_MODAL_PRESENT = """
var triggers = arguments[0] || [];
var t = (document.body.innerText || '').toLowerCase();
for (var i = 0; i < triggers.length; i++) {
    if (t.indexOf(triggers[i]) !== -1) return true;
}
return false;
"""

# Beelingua app-launcher modal on Binusmaya (see screenshot):
# "Beelingua / Binusmaya / Digital Language Learning Platform by BINUS University."
# with a big orange "CONTINUE TO BEELINGUA" button. This does NOT auto-redirect -
# the button must be clicked.
JS_BEELINGUA_BUTTON = """
function norm(s) { return (s || '').replace(/\\s+/g, ' ').trim().toLowerCase(); }
function visible(el) {
    if (!el || el.getAttribute('aria-hidden') === 'true') return false;
    var s = window.getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
}

var btns = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(visible);
for (var i = 0; i < btns.length; i++) {
    var t = norm(btns[i].innerText);
    if (t.indexOf('continue to beelingua') !== -1) return btns[i];
    if (t === 'beelingua' || t.indexOf('open beelingua') !== -1) return btns[i];
}

// Fallback: any visible element carrying that exact label -> closest button
var all = Array.from(document.querySelectorAll('div, span, p')).filter(visible);
for (var i = 0; i < all.length; i++) {
    if (norm(all[i].innerText) === 'continue to beelingua') {
        var b = all[i].closest('button, a, [role="button"]');
        if (b && visible(b)) return b;
        return all[i];
    }
}
return null;
"""

BEELINGUA_LAUNCHER_PHRASES = ["continue to beelingua", "digital language learning platform"]

SESSION_EXPIRED_PHRASES = ["your session has expired", "redirected to the login page"]
CLOSE_LABELS = ["close", "tutup", "ok", "okay", "yes", "continue"]
ERROR_MODAL_PHRASES = ["all answers must be correct", "recheck your wrong answer", "must be correct"]
SUBMIT_DIALOG_PHRASES = ["sure you want to submit", "submit your answer"]
CONFIRM_LABELS = ["yes", "ya", "submit", "confirm", "ok"]
NOTIFICATION_PHRASES = ["notifications"]


# Map screen: unit nodes are div.hoverable-pointer with an <img> node icon.
# Completed / locked / current units each use a different icon, so the unit whose
# icon is UNIQUE among units is the current active one (e.g. Unit 4).
# NOTE: off-screen nodes report a 0x0 rect (content-visibility), but offsetParent
# works - so scrollIntoView() before clicking.
JS_FIND_ACTIVE_UNIT = """
function norm(s) { return (s || '').replace(/\\s+/g, ' ').trim(); }
var nodes = Array.from(document.querySelectorAll('div.hoverable-pointer'))
    .filter(function(n) { return !!n.offsetParent; })
    .filter(function(n) { return /^(unit\\s+\\d+|checkpoint\\s+\\d+)$/i.test(norm(n.innerText)); });
if (nodes.length === 0) return null;

// The in-progress node carries img alt='progress' (done='done', locked='locked').
for (var n of nodes) {
    var img = n.querySelector('img');
    if (img && ((img.alt || '').toLowerCase() === 'progress')) return n;
}

var units = nodes.filter(function(n) { return /^unit\\s+\\d+$/i.test(norm(n.innerText)); });
if (units.length === 0) return nodes[0];
nodes = units;

var groups = {};
nodes.forEach(function(n) {
    var img = n.querySelector('img');
    var key = img ? (img.src || '').slice(22, 60) : 'noimg';
    (groups[key] = groups[key] || []).push(n);
});
var uniq = Object.keys(groups).filter(function(k) { return groups[k].length === 1; });
if (uniq.length > 0) return groups[uniq[0]][0];

nodes.sort(function(a, b) {
    var na = parseInt(norm(a.innerText).match(/(\\d+)/)[1], 10);
    var nb = parseInt(norm(b.innerText).match(/(\\d+)/)[1], 10);
    return nb - na;
});
return nodes[0];
"""

def get_firefox_profile_copy(reset=False):
    """
    Returns a PERSISTENT Selenium Firefox profile directory.

    Previously this cloned the live Firefox profile into a throwaway
    ff_sel_prof_<pid> folder on every run. That made a fresh login impossible to
    keep: the login only ever landed in the temp dir, which was deleted on exit,
    so every run started from the same expired token and got bounced to
    binusmaya.binus.ac.id forever.

    Now the profile lives in a stable directory. It is seeded from the user's
    Firefox profile ONCE; after that it is reused as-is, so logging in once (in
    --no-headless mode) makes every later headless run authenticated.
    """
    _base = os.path.join(os.environ.get("APPDATA", ""), "Mozilla",
                          "Firefox", "Profiles")
    _named = os.path.join(_base, FIREFOX_SOURCE_PROFILE) if FIREFOX_SOURCE_PROFILE else ""
    if _named and os.path.isdir(_named):
        src_profile = _named
    else:
        # Auto-detect: prefer the default-release profile, else the most
        # recently modified profile directory.
        src_profile = ""
        try:
            cands = [os.path.join(_base, d) for d in os.listdir(_base)]
            cands = [d for d in cands if os.path.isdir(d)]
            rel = [d for d in cands if "default-release" in os.path.basename(d).lower()]
            pool = rel or cands
            if pool:
                src_profile = max(pool, key=os.path.getmtime)
                print(f"[*] Auto-detected Firefox profile: {os.path.basename(src_profile)}")
        except Exception:
            src_profile = _named
    clone_profile = PERSISTENT_PROFILE_DIR

    if reset and os.path.isdir(clone_profile):
        print("[*] --reset-profile: discarding saved solver profile.")
        shutil.rmtree(clone_profile, ignore_errors=True)

    if os.path.isdir(clone_profile):
        print(f"[OK] Reusing persistent solver profile: {clone_profile}")
        return clone_profile

    if not os.path.isdir(src_profile):
        print(f"[!] Source Firefox profile not found: {src_profile}")
        return None

    print("[*] Seeding persistent solver profile from your Firefox profile (one time)...")
    os.makedirs(clone_profile, exist_ok=True)

    # Top-level files: cookies, encrypted-storage master key, cert DB
    cookie_files = ["cookies.sqlite", "cookies.sqlite-wal", "cookies.sqlite-shm",
                    "webappsstore.sqlite", "webappsstore.sqlite-wal",
                    "logins.json", "key4.db", "cert9.db", "prefs.js", "handlers.json"]
    for f in cookie_files:
        sf = os.path.join(src_profile, f)
        if os.path.exists(sf):
            try:
                shutil.copy2(sf, os.path.join(clone_profile, f))
            except Exception:
                pass

    # Origin storage (localStorage / IndexedDB) for Binus + Microsoft SSO.
    # The Beelingua session token lives in binusmaya's localStorage 'persist:root',
    # so copying only two hardcoded 'ls' dirs was both too narrow and too shallow.
    src_default = os.path.join(src_profile, "storage", "default")
    if os.path.isdir(src_default):
        for origin in os.listdir(src_default):
            low = origin.lower()
            if not any(h in low for h in PROFILE_ORIGIN_HOSTS):
                continue
            so = os.path.join(src_default, origin)
            do = os.path.join(clone_profile, "storage", "default", origin)
            # Skip 'cache' (huge, and irrelevant to auth)
            shutil.copytree(so, do, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("cache", "cache2", "morgue"))

    print(f"[OK] Persistent solver profile created: {clone_profile}")
    return clone_profile




def _other_solver_pids():
    """PIDs of OTHER live python processes running beelingua_solver.py."""
    if os.name != "nt":
        return []
    try:
        import subprocess
        ps = ('Get-CimInstance Win32_Process -Filter "Name=\'python.exe\' OR '
              'Name=\'pythonw.exe\'" | Select-Object ProcessId,CommandLine | '
              'ConvertTo-Json -Compress')
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        if not out:
            return []
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        me = os.getpid()
        return [int(p["ProcessId"]) for p in data
                if "beelingua_solver" in str(p.get("CommandLine") or "").lower()
                and int(p["ProcessId"]) != me]
    except Exception:
        return []


def _reap_stale_solver_processes(profile_dir):
    """
    A killed/Ctrl-C'd run leaves a headless Firefox + geckodriver holding the
    persistent profile. The next launch then dies with "Process unexpectedly
    closed with status 0" and a stale parent.lock. Terminate ONLY processes
    launched against OUR profile dir (never the user's own Firefox), and only
    when no other solver instance is live - otherwise we would yank the browser
    out from under a concurrent run.

    Returns True when nothing of ours is running, so the caller may clear
    parent.lock safely.
    """
    if os.name != "nt" or not profile_dir:
        return True
    try:
        import subprocess
        ps = ('Get-CimInstance Win32_Process -Filter "Name=\'firefox.exe\' OR '
              'Name=\'geckodriver.exe\'" | Select-Object ProcessId,ParentProcessId,'
              'CommandLine | ConvertTo-Json -Compress')
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        if not out:
            return True
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        needle = profile_dir.lower()
        cmd = {int(p["ProcessId"]): str(p.get("CommandLine") or "") for p in data}
        parent = {int(p["ProcessId"]): int(p.get("ParentProcessId") or 0) for p in data}
        # Roots: the browser/geckodriver launched with -profile <our dir>, plus
        # any geckodriver at all (it only exists because of this script).
        mine = {pid for pid, c in cmd.items()
                if needle in c.lower() or "geckodriver" in os.path.basename(c.lower())}
        # Expand to descendants: content/socket children drop the -profile flag.
        frontier = True
        while frontier:
            frontier = False
            for pid, ppid in parent.items():
                if ppid in mine and pid not in mine:
                    mine.add(pid)
                    frontier = True
        # Abandoned trees hang off a dead/dead-ancestor python. Never touch one
        # owned by a live solver sibling.
        live = set(_other_solver_pids())
        if live:
            frontier = True
            while frontier:
                frontier = False
                for pid in list(mine):
                    anc = parent.get(pid, 0)
                    if anc in live and pid not in live:
                        mine.discard(pid)
                        frontier = True
        if not mine:
            print("[*] Live solver sibling detected - leaving its browser alone.")
            return False
        print(f"[*] Reaping {len(mine)} leftover solver browser process(es)...")
        for pid in sorted(mine, reverse=True):
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, text=True)
        time.sleep(0.8)
        return True
    except Exception as e:
        print(f"[!] Stale-process cleanup skipped: {str(e)[:90]}")
        return False


def get_driver(headless=True, reset_profile=False):
    print("\n" + "=" * 65)
    print("   BEELINGUA CONTINUOUS AUTO-PILOT (FIREFOX + GEMINI AI)")
    print("=" * 65)

    if os.name == "nt":
        idle = _reap_stale_solver_processes(PERSISTENT_PROFILE_DIR)
        # parent.lock survives a hard kill and makes Firefox treat the profile
        # as busy. Only drop it once no solver browser is alive.
        if idle:
            try:
                _pl = os.path.join(PERSISTENT_PROFILE_DIR, "parent.lock")
                if os.path.exists(_pl):
                    os.remove(_pl)
                    print("[*] Removed stale parent.lock.")
            except Exception:
                pass

    options = FirefoxOptions()
    if headless:
        options.add_argument("-headless")
        print("[*] Running in HEADLESS background mode.")
    else:
        print("[*] Running in VISIBLE GUI browser mode.")

    options.set_preference("permissions.default.microphone", 1)
    options.set_preference("media.navigator.permission.disabled", True)
    options.set_preference("dom.webnotifications.enabled", False)

    profile_path = get_firefox_profile_copy(reset=reset_profile)
    if profile_path:
        options.add_argument("-profile")
        options.add_argument(profile_path)

    print("[*] Launching Firefox...")
    cached_gecko = os.path.expanduser(r"~\.wdm\drivers\geckodriver\win64\v0.37.1\geckodriver.exe")
    if os.path.exists(cached_gecko):
        service = FirefoxService(cached_gecko)
    else:
        service = FirefoxService(GeckoDriverManager().install())
    driver = webdriver.Firefox(service=service, options=options)
    if headless:
        driver.set_window_size(1920, 1080)
    else:
        driver.maximize_window()
    return driver


def wait_and_click(driver, xpath, timeout=4):
    try:
        elem = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.XPATH, xpath))
        )
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", elem)
        time.sleep(0.3)
        elem.click()
        return True
    except Exception:
        return False


def modal_present(driver, trigger_phrases):
    try:
        return bool(driver.execute_script(JS_MODAL_PRESENT, trigger_phrases))
    except Exception:
        return False


def close_modal(driver, trigger_phrases, button_phrases, label, max_rounds=3):
    """
    Finds the real <button> inside the matching modal, clicks it with progressively
    more forceful strategies, and VERIFIES the modal actually disappeared.
    Returns True when no matching modal remains (including 'was never there'),
    False when the modal is still stuck on screen (so callers stop retrying forever).
    """
    for round_idx in range(max_rounds):
        btn = driver.execute_script(JS_MODAL_BUTTON, trigger_phrases, button_phrases)
        if btn is None:
            return True

        strategies = (
            # 1. Trusted Selenium click straight on the <button>
            lambda: btn.click(),
            # 2. Click the inner .bl-button__inside element (carries the 'js' handler)
            lambda: driver.execute_script(
                "var b = arguments[0];"
                "var inner = b.querySelector('.bl-button__inside') || b.querySelector('div');"
                "if (inner && inner.click) { inner.click(); } else { b.click(); }",
                btn,
            ),
            # 3. Real pointer click via ActionChains
            lambda: ActionChains(driver).move_to_element(btn).pause(0.15).click().perform(),
        )

        for s_idx, action in enumerate(strategies, start=1):
            try:
                driver.execute_script(
                    "arguments[0].scrollIntoView({block: 'center', inline: 'center'});", btn
                )
                action()
            except Exception:
                pass
            time.sleep(0.6)
            if not modal_present(driver, trigger_phrases):
                print(f"[*] Closed '{label}' modal (strategy {s_idx}).")
                return True

        # Last resort: Escape key (MUI Dialogs are dismissible by default)
        try:
            ActionChains(driver).send_keys(Keys.ESCAPE).perform()
            time.sleep(0.5)
            if not modal_present(driver, trigger_phrases):
                print(f"[*] Closed '{label}' modal via ESC.")
                return True
        except Exception:
            pass

    print(f"[!] Modal '{label}' is STILL OPEN after {max_rounds} rounds. "
          f"Aborting to avoid an infinite loop.")
    return False


def dismiss_tutorials_and_popups(driver):
    try:
        # 0. Dismiss 'Your session has expired' / redirect popup
        if modal_present(driver, SESSION_EXPIRED_PHRASES):
            close_modal(driver, SESSION_EXPIRED_PHRASES, CLOSE_LABELS, "session expired")
            return True

        # 1. Dismiss Notification Modal / Backdrops (e.g. "Notifications", "Best Learning Window Reminder")
        if modal_present(driver, NOTIFICATION_PHRASES):
            close_modal(driver, NOTIFICATION_PHRASES, ["âœ•", "x", "close", "tutup", "ok"], "notifications")
            return True

        # 2. Target actual onboarding/tour/popup elements
        dismissed = driver.execute_script("""
        var popups = Array.from(document.querySelectorAll('.shepherd-element, .driver-popover, [class*="product-tour"], div[class*="shepherd"], div[class*="driver-highlighted-element"]'));
        for (var p of popups) {
            if (!p.offsetParent) continue;
            var btns = Array.from(p.querySelectorAll('button, a, [role="button"]'));
            for (var b of btns) {
                var t = (b.innerText || '').trim().toLowerCase();
                if (['skip', 'got it', 'next', 'done', 'close', 'tutup'].includes(t) || b.querySelector('[aria-label="Close"]') || (b.className||'').toString().includes('close')) {
                    b.click();
                    return true;
                }
            }
        }
        return false;
        """)
        if dismissed:
            print("[*] Dismissed onboarding / product-tour overlay.")
            time.sleep(0.3)
    except Exception:
        pass


def handle_sso_and_login_screens(driver):
    """Handles Microsoft SSO, session expired popups, or Binusmaya login redirects."""
    try:
        # Check for 'Your session has expired' modal
        if modal_present(driver, SESSION_EXPIRED_PHRASES):
            print("[*] Detected 'Your session has expired' dialog...")
            if close_modal(driver, SESSION_EXPIRED_PHRASES, CLOSE_LABELS, "session expired"):
                time.sleep(0.8)
            return True

        cur_url = driver.current_url.lower()
        if "login.microsoftonline.com" in cur_url or "login.live.com" in cur_url:
            print("[*] Detected Microsoft SSO Login screen. Clicking saved account tile...")
            clicked = driver.execute_script("""
            function clickWithEvents(el) {
                var rect = el.getBoundingClientRect();
                var cx = rect.left + rect.width / 2;
                var cy = rect.top + rect.height / 2;
                ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                    var e = new MouseEvent(type, {bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy});
                    el.dispatchEvent(e);
                });
                if (typeof el.click === 'function') el.click();
            }

            // 1. Check if 'Stay signed in?' prompt is showing
            var yesBtn = document.querySelector('#idSIButton9, input[value="Yes"], input[value="Sign in"], button[id*="idSIButton"]');
            if (yesBtn && yesBtn.offsetParent !== null) {
                clickWithEvents(yesBtn);
                return 'yes_stay_signed_in';
            }

            // 2. Click the saved account tile
            var tiles = Array.from(document.querySelectorAll('[data-test-id*="accountTile"], .tile-container, #tilesHolder [role="button"], #tilesHolder .table, .row.tile'));
            for (var t of tiles) {
                if (!t.offsetParent) continue;
                var txt = (t.innerText || '').toLowerCase();
                if (txt.includes('@binus') || txt.includes('signed in')) {
                    clickWithEvents(t);
                    return txt.trim();
                }
            }

            var anyTile = document.querySelector('[data-test-id*="accountTile"], .tile-container, #tilesHolder [role="button"]');
            if (anyTile && anyTile.offsetParent !== null) {
                clickWithEvents(anyTile);
                return 'first_tile';
            }
            return null;
            """)
            if clicked:
                print(f"[OK] Clicked SSO element: {clicked[:40]}")
                time.sleep(5)
                return True
        elif "binusmaya.binus.ac.id" in cur_url:
            # Binusmaya shows an app-launcher modal ("CONTINUE TO BEELINGUA") that
            # must be clicked - it does NOT redirect on its own. (Per screenshot.)
            print("[*] On binusmaya - looking for the 'CONTINUE TO BEELINGUA' modal...")
            if click_continue_to_beelingua(driver, timeout=30):
                print("[OK] Clicked 'CONTINUE TO BEELINGUA'. Waiting to land on Beelingua...")
                wait_for_lms_redirect(driver, timeout=45)
            elif wait_for_lms_redirect(driver, timeout=8):
                print("[OK] Binusmaya redirected on its own.")
            else:
                print("[*] No launcher modal (yet). Re-requesting Beelingua...")
                driver.get("https://lms.binus.ac.id/beelingua")
                time.sleep(1.5)
            return True
    except Exception:
        pass
    return False


def click_continue_to_beelingua(driver, timeout=30):
    """
    Clicks the orange 'CONTINUE TO BEELINGUA' button in the Binusmaya
    app-launcher modal. Polls because the modal pops up a few seconds after load.
    Returns True once clicked.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            btn = driver.execute_script(JS_BEELINGUA_BUTTON)
            if btn is not None:
                try:
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center', inline: 'center'});",
                        btn)
                    btn.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", btn)
                print("[*] Clicked 'CONTINUE TO BEELINGUA' button.")
                return True
        except Exception:
            pass
        time.sleep(1)
    print("[!] 'CONTINUE TO BEELINGUA' button did not appear.")
    return False


def wait_for_lms_redirect(driver, timeout=45):
    """
    Polls until the browser is back on lms.binus.ac.id.
    Returns True as soon as it gets there, False on timeout.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if "lms.binus.ac.id" in driver.current_url.lower():
                return True
        except Exception:
            pass
        time.sleep(1)
    try:
        return "lms.binus.ac.id" in driver.current_url.lower()
    except Exception:
        return False


def handle_passed_or_summary_screen(driver):
    """
    Detects a REAL pass summary screen and clicks the orange 'Next' button.
    Returns True only when handled.

    WARNING: result pages for FAILED attempts also contain 'View Result', so
    that phrase alone is NOT pass evidence. Require an explicit pass marker
    (you passed / congratulations / score meeting the bar) instead.
    """
    try:
        page_text = driver.page_source.lower()
        # Verify we are NOT looking at a regular question screen with error feedback
        if "/content/" in driver.current_url.lower() and ("incorrect!" in page_text or "fill in the blanks" in page_text):
            return False

        # Explicit failure markers win over everything.
        if ("sorry" in page_text and "try again" in page_text) or "not published or is incomplete" in page_text:
            return False

        # A parsed score below 60 is never a pass. With NO parseable score,
        # only the exact 'you passed'/'congratulations' phrases count - vague
        # markers like 'assessment complete' once faked a pass mid-exercise.
        pass_markers = ["you passed", "congratulations"]
        has_pass = any(m in page_text for m in pass_markers)
        if not has_pass:
            return False

        # Parse a numeric score when present (e.g. "100", "90/100", "score: 85").
        # Scores below 60 are never a pass (Beelingua bars are 60+); this kills
        # false positives from stray digits elsewhere on the page.
        score = None
        m = re.search(r'(\d{1,3})\s*/\s*100', page_text)
        if m:
            score = int(m.group(1))
        else:
            m = re.search(r'score[^0-9]{0,10}(\d{1,3})', page_text)
            if m:
                score = int(m.group(1))
        if score is not None and score < 60:
            return False
        print("\n" + "="*50)
        print(f"[*] PASSED! Score: {score if score is not None else 'unknown'}")
        print("="*50)

        # Look for the orange 'Next' button at the bottom of the passed summary screen
        next_btns = driver.find_elements(By.XPATH,
            "//button[contains(translate(text(), 'NEXT', 'next'), 'next') or contains(., 'Next')][not(@disabled)]"
        )
        for nb in next_btns:
            if nb.is_displayed():
                print("[*] Clicking orange 'Next' button to return to Activity List...")
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", nb)
                time.sleep(0.5)
                try:
                    nb.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", nb)
                time.sleep(1.5)
                return True
    except Exception:
        pass

    return False


def is_on_question_screen(driver):
    """
    Returns True when actively looking at the questions on a /content/ page.
    Returns False if on intro screen, on the 'You Passed' screen, or on Home/Map.
    Robust against HTML variations and finished/ready-to-submit state.
    """
    try:
        current_url = driver.current_url.lower()
        if "/content/" not in current_url:
            return False

        page_text = driver.page_source.lower()
        if "assessment description" in page_text or "total question" in page_text:
            return False
        # NOTE: per-question feedback also says "Correct! Excellent!" - only the
        # summary screen says "you passed", so do NOT exclude bare "excellent!".
        if "you passed" in page_text or "view result" in page_text:
            return False

        # Robust JS detection for any question screen button, choices, or pagination
        return driver.execute_script("""
        var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (['check', 'skip', 'next', 'submit', 'finish', 'save', 'save & next', 'save and next'].includes(t) || t.includes('save')) {
                return true;
            }
        }
        var inps = document.querySelectorAll("input:not([type='hidden']), [class*='blank'], [class*='drop'], [class*='slot'], [class*='choice'], [class*='option']");
        for (var inp of inps) {
            if (inp.offsetParent !== null) return true;
        }
        return false;
        """)
    except Exception:
        return False

def get_map_progress(driver):
    """
    Parses the course map header: 'Unit 8/8', 'CP 3/3', 'FT 0/1'.
    Returns {'unit': (8,8), 'cp': (3,3), 'ft': (0,1)} (done,total) or {}.
    """
    try:
        txt = driver.execute_script("return (document.body.innerText || '')") or ""
        out = {}
        import re as _re2
        m = _re2.search(r'Unit\s*(\d+)\s*/\s*(\d+)', txt)
        if m:
            out["unit"] = (int(m.group(1)), int(m.group(2)))
        m = _re2.search(r'CP\s*(\d+)\s*/\s*(\d+)', txt)
        if m:
            out["cp"] = (int(m.group(1)), int(m.group(2)))
        m = _re2.search(r'FT\s*(\d+)\s*/\s*(\d+)', txt)
        if m:
            out["ft"] = (int(m.group(1)), int(m.group(2)))
        return out
    except Exception:
        return {}


def step1_navigate_map_to_course(driver):
    print("\n[STEP 1] On Beelingua Map screen. Dismissing popups and selecting the active unit...")
    global PASSED_MAP_NODES
    tried_labels = list(PASSED_MAP_NODES)
    none_streak = 0
    for attempt in range(8):
        dismiss_tutorials_and_popups(driver)

        # Check if modal already popped up
        if driver.find_elements(By.XPATH, "//button[contains(., 'Continue Unit') or contains(@class, 'btn-continue')]"):
            print("[STEP 1] Course modal already open!")
            return True

        if "/session/" in driver.current_url.lower():
            print("[STEP 1] Already on Activity List!")
            return True

        # Click the active unit node. Find AND click atomically inside one JS
        # call: the map re-renders between separate Selenium calls, which
        # orphans element references (StaleElementReference) and used to kill
        # the whole run. Skips done/locked nodes; tries each candidate once.
        clicked_label = None
        try:
            clicked_label = driver.execute_script("""
            function norm(s) { return (s || '').replace(/\\s+/g, ' ').trim(); }
            var skip = arguments[0] || [];
            var SKIP_ALT = {done: 1, locked: 1, completed: 1, passed: 1, lock: 1};
            var nodes = Array.from(document.querySelectorAll('div.hoverable-pointer'))
                .filter(function(n) { return !!n.offsetParent; })
                .filter(function(n) {
                    var t = norm(n.innerText);
                    return /^(unit\\s+\\d+|checkpoint\\s+\\d+)$/i.test(t);
                });
            var allNodeInfo = nodes.map(n => {
                var img = n.querySelector('img');
                return { text: norm(n.innerText), alt: img ? (img.alt||'').toLowerCase() : '' };
            });
            console.log("MAP_NODES:", JSON.stringify(allNodeInfo));
            var cands = nodes.filter(function(n) {
                var img = n.querySelector('img');
                var alt = img ? ((img.alt || '').toLowerCase()) : '';
                if (SKIP_ALT[alt]) return false;
                var t = norm(n.innerText);
                for (var s of skip) {
                    if (s && t.toLowerCase().includes(s.toLowerCase())) return false;
                }
                return true;
            });
            if (cands.length === 0) return 'NONE';
            // Prefer the in-progress node, else first available.
            var target = null;
            for (var n of cands) {
                var img = n.querySelector('img');
                if (img && ((img.alt || '').toLowerCase() === 'progress')) { target = n; break; }
            }
            if (!target) target = cands[0];

            var label = norm(target.innerText);
            try {
                target.scrollIntoView({block: 'center'});
                var rect = target.getBoundingClientRect();
                var cx = rect.left + rect.width / 2;
                var cy = rect.top + rect.height / 2;
                ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(t) {
                    target.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy}));
                });
                if (typeof target.click === 'function') target.click();
            } catch (e) { return null; }
            return label;
            """, list(set(tried_labels) | set(PASSED_MAP_NODES)))
        except Exception as e:
            print(f"[STEP 1] map click race ({str(e)[:80]}), retrying...")
            time.sleep(1.0)
            continue

        if clicked_label == "NONE":
            none_streak += 1
            print(f"[STEP 1] No clickable (non-done, non-locked) nodes. Waiting for backend...")
            if none_streak >= 2:
                print("[STEP 1] Map offers nothing clickable. Backing off.")
                return False
            time.sleep(3.0)
            continue
        if clicked_label is not None:
            # Empty label = the unlabeled final-test node.
            shown = clicked_label if clicked_label else "(final node)"
            print(f"[STEP 1] Clicking active unit node '{shown}'...")
            globals()["LAST_CLICKED_MAP_NODE"] = shown
            tried_labels.append(clicked_label)

            for w in range(10):
                time.sleep(0.5)
                if driver.find_elements(By.XPATH, "//button[contains(., 'Continue Unit') or contains(@class, 'btn-continue')]"):
                    print("[STEP 1] Course modal opened!")
                    return True
                if "/session/" in driver.current_url.lower():
                    # Verify the landing STICKS (the not-yet-open final-test
                    # session bounces straight back to the map).
                    time.sleep(2.0)
                    if "/session/" in driver.current_url.lower():
                        print("[STEP 1] Landed on Activity List!")
                        return True
                    print(f"[STEP 1] '{shown}' bounced back to map; not open yet.")
                    break
            print(f"[STEP 1] '{shown}' did not navigate; trying next candidate...")
        else:
            print(f"[STEP 1] Attempt {attempt + 1}: no unit node found yet, waiting...")

        time.sleep(1.0)

    return False


def step2_click_continue_unit(driver):
    print("[STEP 2] Waiting for Course Modal... Looking for 'Continue Unit' button...")
    for attempt in range(8):
        continue_btns = driver.find_elements(By.XPATH, 
            "//button[contains(., 'Continue Unit') or contains(@class, 'btn-continue')]"
        )
        for b in continue_btns:
            try:
                if b.is_displayed():
                    btn_txt = b.text.strip()
                    print(f"[STEP 2] Clicking '{btn_txt}' button...")
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", b)
                    time.sleep(0.5)
                    try:
                        b.click()
                    except Exception:
                        driver.execute_script("arguments[0].click();", b)
                    time.sleep(1.5)
                    return True
            except Exception:
                continue
        time.sleep(1)
    return False


# Activity names already passed IN THE CURRENT SESSION (unit list): step3 skips
# them so the list advances instead of re-entering passed activities forever.
# NOTE: this must be per-session, not per-run - the same titles ("Multiple
# Choice Grammar Activity", "Listening", "Reading", ...) recur in EVERY unit, so
# a run-global set made the next unit's identical rows invisible and the whole
# list got misread as "already completed" (that is what stalled Unit 8).
SKIP_ACTS = set()
_SKIP_SESSION = None
_LIST_WAIT_STREAK = 0
PASSED_MAP_NODES = set()
LAST_CLICKED_MAP_NODE = None
ACTIVITY_URLS = {}
# Name returned by the most recent step3 pick; consumed when a pass is recorded.
PENDING_ACT = None


def _remember_activity(name, driver):
    try:
        if name and isinstance(name, str):
            ACTIVITY_URLS[name] = (driver.current_url or "").split("?")[0]
    except Exception:
        pass


def _normtxt(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _session_key(driver):
    """Session (unit activity-list) id from the current URL, or None."""
    try:
        m = re.search(r"/session/([0-9a-fA-F-]{6,})", driver.current_url or "")
        return m.group(1) if m else None
    except Exception:
        return None


def _unit_progress_percent(driver):
    """The 'Progress NN%' figure in the unit header of the activity list."""
    try:
        return driver.execute_script(r"""
        var t = (document.body.innerText || '');
        var m = t.match(/progress\s*(\d{1,3})\s*%/i);
        return m ? parseInt(m[1], 10) : null;
        """)
    except Exception:
        return None


_NAV_ROW_WORDS = ('home', 'forum', 'vicon', 'schedule', 'xp', 'unit info',
                  'logout', 'subscription', 'certificate', 'help support',
                  'my certificate', 'my subscription', 'menu', 'progress',
                  'back to', 'cancel', 'close')


def _force_click_enabled_activity(driver):
    """Plain-Selenium last resort for the activity list: native-click the first
    ENABLED activity row that is not already passed in this session.

    The big JS scanner can miss rows (title split across nodes, class changes);
    when the unit is not at 100% but the scanner sees nothing, the truth is on
    the page as ordinary <button> rows.
    """
    try:
        buttons = driver.find_elements(By.CSS_SELECTOR, "button")
    except Exception:
        return None
    skip = [_normtxt(a) for a in SKIP_ACTS if a]
    for b in buttons:
        try:
            if not b.is_displayed() or not b.is_enabled():
                continue
            t = re.sub(r"\s+", " ", (b.text or "").strip())
            if not (3 <= len(t) <= 60):
                continue
            nt = _normtxt(t)
            if not nt or any(w in nt for w in _NAV_ROW_WORDS):
                continue
            if any(s and (nt == s or nt in s or s in nt) for s in skip):
                continue
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", b)
            time.sleep(0.3)
            ActionChains(driver).move_to_element(b).pause(0.2).click().perform()
            time.sleep(1.2)
            now = (driver.current_url or "").lower()
            if "/content/" in now or "blexercise" in now or "blcheckpoint" in now:
                return t[:60]
        except Exception:
            continue
    return None


def _mark_activity_passed(name=None, driver=None):
    try:
        if name and isinstance(name, str):
            SKIP_ACTS.add(name)
        if driver is not None:
            cur = (driver.current_url or "").split("?")[0]
            for n, u in list(ACTIVITY_URLS.items()):
                if u and (cur.startswith(u) or u.startswith(cur)):
                    SKIP_ACTS.add(n)
    except Exception:
        pass


def step3_click_active_activity(driver):
    global _SKIP_SESSION
    print("[STEP 3] On Activity List. Scanning for active unfinished activity...")
    time.sleep(1.0)

    # Per-session skip list: entering a different unit's list resets it.
    try:
        _sk = _session_key(driver)
        if _sk and _sk != _SKIP_SESSION:
            if _SKIP_SESSION:
                print(f"[STEP 3] New unit session ({_sk[:8]}) - resetting activity skip list.")
            SKIP_ACTS.clear()
            ACTIVITY_URLS.clear()
            globals()["_LIST_WAIT_STREAK"] = 0
            _SKIP_SESSION = _sk
    except Exception:
        pass

    done_titles = []
    try:
        done_titles = list(ATTEMPT_STORE.get("_done_titles", []))
    except Exception:
        pass

    # 0. Session lock check: NO enabled activity-like buttons anywhere on the
    # page (not just the 5 classic names - video/material rows like
    # "Relative pronouns ..." count too). Clicking anything else here just
    # bounces back to the map.
    locked = driver.execute_script("""
    var navWords = ['logout','subscription','certificate','help & support','register journey',
                    'my certificate','my subscription','back to','cancel','close','menu'];
    var cands = Array.from(document.querySelectorAll('button, a')).filter(function(e) {
        if (!e.offsetParent || e.disabled) return false;
        if (e.closest('header') || e.closest('nav') || e.closest('footer')) return false;
        var t = ((e.innerText || '').trim().replace(/\\s+/g, ' '));
        if (t.length < 3 || t.length > 120) return false;
        var tl = t.toLowerCase();
        for (var w of navWords) { if (tl.includes(w)) return false; }
        return true;
    });
    return cands.length === 0;
    """)
    if locked:
        print("[STEP 3] No enabled activities on this page (locked server-side). "
              "Nothing to do until the backend unlocks them.")
        return "locked"

    # 1. Primary: Match target activity that has the active ORANGE indicator circle (#E8A626, #F8B133)
    clicked = driver.execute_script("""
    function safeClick(el) {
        if (!el) return false;
        var t = el.closest('button, a, div[role="button"], div') || el;
        t.scrollIntoView({block: 'center'});
        if (typeof t.click === 'function') {
            t.click();
        } else {
            t.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
        }
        return true;
    }

    // Skip activities already passed (learned this run + persisted results).
    var skipActs = arguments[1] || [];
    // Normalized compare: case/punctuation-insensitive, so the platform's
    // "Multiple Choice Grammar Activity" matches the code's
    // "Multiple-choice Grammar Activity". Exact matching used to miss the
    // row, find nothing else clickable, and misread the whole list as done.
    function normTxt(s) { return (s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim(); }
    function isSkipped(t) {
        if (!t) return false;
        var tl = normTxt(t);
        for (var si = 0; si < skipActs.length; si++) {
            var s = normTxt(skipActs[si]);
            if (s && (tl === s || tl.includes(s) || s.includes(tl))) return true;
        }
        return false;
    }

    var targets = [
        "Interactive Vocabulary Activity",
        "Interactive Grammar Activity",
        "Multiple-choice Grammar Activity",
        "Listening",
        "Reading"
    ];

    for (var name of targets) {
        if (isSkipped(name)) continue;
        var allElems = Array.from(document.querySelectorAll('div, p, span, h6, h5'));
        var elem = allElems.find(el => normTxt(el.innerText || '') === normTxt(name) && el.offsetParent !== null);
        if (!elem) continue;

        var row = elem.closest("[class*='row'], [class*='card'], [class*='item']") || elem.parentElement.parentElement;
        if (!row) continue;

        // Check computed colors for orange indicator (#E8A626 / #F8B133 / rgb(232, 166, 38) / rgb(248, 177, 51))
        var isOrange = false;
        var descendants = Array.from(row.querySelectorAll('*'));
        for (var d of descendants) {
            var s = window.getComputedStyle(d);
            var bg = s.backgroundColor || '';
            var fill = (d.getAttribute('fill') || '').toLowerCase();
            if (bg.includes('232, 166, 38') || bg.includes('248, 177, 51') || 
                fill.includes('e8a626') || fill.includes('f8b133')) {
                isOrange = true;
                break;
            }
        }

        if (isOrange) {
            var clickable = row.querySelector("button, a, div[role='button'], [class*='circle'], [class*='btn']") || row;
            safeClick(clickable);
            return name;
        }
    }

    // Direct check: find first target activity that is NOT passed and has an active button
    for (var name of targets) {
        if (isSkipped(name)) continue;
        var allElems = Array.from(document.querySelectorAll('div, p, span, h6, h5, button'));
        var elem = allElems.find(el => normTxt(el.innerText || '') === normTxt(name) && el.offsetParent !== null);
        if (!elem) continue;
        var row = elem.closest("[class*='row'], [class*='card'], [class*='item']") || elem.closest('button') || elem.parentElement.parentElement;
        if (!row) continue;
        var rowText = (row.innerText || '');
        if (rowText.includes('Passed') || rowText.includes('100/100') || row.querySelector('svg[viewBox*="16 12"]')) continue;
        var btn = row.querySelector("button:not([disabled])") || (row.tagName === 'BUTTON' && !row.disabled ? row : null);
        if (btn) {
            safeClick(btn);
            return name;
        }
    }

    // Generic pass: ANY enabled activity-like button (covers video/material
    // rows like "Relative pronouns ..." that are not in the classic list).
    // Prefer rows carrying the orange current-marker, else the first candidate.
    var navWords = ['logout','subscription','certificate','help & support','register journey',
                    'my certificate','my subscription','back to','cancel','close','menu',
                    'unit info','bee notes','progress 0%'];
    function isCandidate(e) {
        if (!e.offsetParent || e.disabled) return false;
        if (e.closest('header') || e.closest('nav') || e.closest('footer')) return false;
        var t = ((e.innerText || '').trim().replace(/\\s+/g, ' '));
        if (t.length < 3 || t.length > 120) return false;
        if (/^[0-9\\s.,%]+$/.test(t)) return false;
        var tl = t.toLowerCase();
        for (var w of navWords) { if (tl.includes(w)) return false; }
        return true;
    }
    function rowHasOrange(e) {
        var row = e.closest("[class*='row'], [class*='card'], [class*='item'], li") || e.parentElement;
        if (!row) return false;
        var els = Array.from(row.querySelectorAll('*'));
        for (var d of els) {
            var s = window.getComputedStyle(d);
            var bg = s.backgroundColor || '';
            var fill = (d.getAttribute('fill') || '').toLowerCase();
            if (bg.includes('232, 166, 38') || bg.includes('248, 177, 51') ||
                fill.includes('e8a626') || fill.includes('f8b133')) return true;
        }
        return false;
    }
    var generic = Array.from(document.querySelectorAll('button, a')).filter(isCandidate);
    // skip buttons already handled above (classic named activities)
    // and activities already passed this run
    var fresh = generic.filter(function(e) {
        var t = (e.innerText || '').trim();
        return targets.indexOf(t) === -1 && !isSkipped(t);
    });
    var orangeFirst = fresh.filter(rowHasOrange);
    // Titles already completed in previous runs (videos/materials) - skip them.
    // Entries are {t:title, k:'video'|'notes'}; legacy plain-string entries
    // count as videos. Kinds must match: 'Bee Notes - WH-questions with be'
    // is NOT the same as video 'WH-questions with be' (substring matching
    // here once skipped a brand-new Bee Notes row - never again).
    var doneTitles = arguments[0] || [];
    function normTitle(s) { return (s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim(); }
    function isDoneLabel(t) {
        if (!t) return false;
        var k = /bee\\s*notes/i.test(t) ? 'notes' : 'video';
        var nt = normTitle(t);
        for (var di = 0; di < doneTitles.length; di++) {
            var e = doneTitles[di];
            var et = null, ek = 'video';
            if (typeof e === 'string') { et = e; }
            else if (e && typeof e === 'object') { et = e.t || ''; ek = e.k || 'video'; }
            else continue;
            if (ek !== k) continue;
            if (normTitle(et) === nt) return true;
        }
        return false;
    }

    var pick = orangeFirst.length ? orangeFirst[0] : (fresh.length ? fresh[0] : null);
    // Walk ALL candidates in order: skip done ones, take the first fresh.
    // (A completed video row stays listed above the newly unlocked one.)
    var ordered = orangeFirst.concat(fresh.filter(function(e) { return orangeFirst.indexOf(e) === -1; }));
    for (var oi = 0; oi < ordered.length; oi++) {
        var candp = ((ordered[oi].innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60));
        if (!isDoneLabel(candp)) {
            safeClick(ordered[oi]);
            return candp || 'activity_button';
        }
    }
    var allSkipped = ordered.length > 0;

    // Material rows (e.g. "Bee Notes - ..."): the whole ROW is a <BUTTON>
    // (or a div carrying onClick). Return it; Python clicks it natively
    // (synthetic events do not open it). Skip rows already recorded done.
    var matrow = null, matrowDone = false;
    (function() {
        var lab = Array.from(document.querySelectorAll('p, div, span')).find(function(e){
            return /bee notes/i.test((e.innerText || '').trim()) && e.offsetParent && e.children.length === 0; });
        if (!lab) {
            lab = Array.from(document.querySelectorAll('p, div, span')).find(function(e){
                return /bee notes/i.test((e.innerText || '').trim()) && e.offsetParent; });
        }
        if (!lab) return;
        var full = ((lab.innerText || '').trim().replace(/\\s+/g, ' '));
        // climb to the clickable row: nearest BUTTON, else bl-row div
        var n = lab;
        while (n && n.tagName !== 'BUTTON' &&
               !(n.tagName === 'DIV' && /bl-row/.test(n.className || ''))) {
            n = n.parentElement;
        }
        if (!n) return;
        if (isDoneLabel(full)) { matrowDone = true; return; }
        matrow = n;
    })();
    if (matrow) return matrow;
    if (matrowDone || allSkipped) return 'all_candidates_done';

    return 'all_candidates_done';
    """, done_titles, sorted(SKIP_ACTS))

    if clicked in ("all_candidates_done", "session_done"):
        # Trust nothing yet: the scanner missing a row is far more likely than a
        # unit being finished while its header still reads "Progress 50%".
        _prog = _unit_progress_percent(driver)
        if _prog is None or _prog < 100:
            _forced = _force_click_enabled_activity(driver)
            if _forced:
                print(f"[STEP 3] [OK] FOUND ACTIVE ACTIVITY: '{_forced}'! Clicking (fallback scan)...")
                time.sleep(1.0)
                globals()["_LIST_WAIT_STREAK"] = 0
                return _forced
            _wait = globals().get("_LIST_WAIT_STREAK", 0) + 1
            globals()["_LIST_WAIT_STREAK"] = _wait
            print(f"[STEP 3] Unit header says Progress {_prog}%, but no row is "
                  f"clickable yet (wait {_wait}/6). Backend still unlocking.")
            if _wait < 6:
                return "wait"
        print("[STEP 3] Everything on this list is already completed. Nothing new to do.")
        # Diagnostic: dump the real rows so any leftover activity the scanner
        # cannot match (split title, unknown row type) is visible in the log.
        try:
            _dump = driver.execute_script("""
            return Array.from(document.querySelectorAll(
                "button, a, div[class*='row'], div[class*='card'], div[class*='item'], li"))
                .filter(function(e){ return e.offsetParent; })
                .map(function(e){
                    var t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                    return {tag: e.tagName, dis: !!e.disabled, len: t.length,
                            pass: /passed|100\\s*\\/\\s*100/i.test(t),
                            t: t.slice(0, 70)};
                })
                .filter(function(o){ return o.t && o.t.length > 2 && o.t.length < 90; })
                .slice(0, 22);
            """) or []
            for _r in _dump:
                print(f"    [list] <{_r['tag']}> dis={_r['dis']} pass={_r['pass']} :: {_r['t']}")
        except Exception:
            pass
        return "done"

    if clicked and not isinstance(clicked, str):
        # Material row element (e.g. Bee Notes): needs a NATIVE click.
        # Synthetic events do not trigger its React onClick.
        try:
            label = (clicked.text or "").strip().replace("\n", " ")[:60]
        except Exception:
            label = "material row"
        try:
            _ll = label.lower()
            if any(((s or "").lower() in _ll or _ll in (s or "").lower()) for s in SKIP_ACTS if s):
                print(f"[STEP 3] Material '{label}' already passed. Skipping.")
                return "done"
        except Exception:
            pass
        print(f"[STEP 3] [OK] FOUND MATERIAL: '{label}'! Native-clicking row...")
        try:
            driver.execute_script("""
            var el = arguments[0];
            el.scrollIntoView({block: 'center'});
            ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(t) {
                el.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window}));
            });
            if (typeof el.click === 'function') el.click();
            """, clicked)
            time.sleep(1.5)
            if "/content/" in driver.current_url.lower():
                return True
            try:
                ActionChains(driver).move_to_element(clicked).pause(0.3).click().perform()
                time.sleep(1.5)
            except Exception:
                pass
            if "/content/" in driver.current_url.lower():
                return True
            print("[STEP 3] Row click did not navigate; will retry.")
        except Exception as e:
            print(f"[STEP 3] Row click failed: {str(e)[:100]}")
        return False

    if clicked:
        print(f"[STEP 3] [OK] FOUND ACTIVE ACTIVITY: '{clicked}'! Clicking...")
        time.sleep(1.5)
        return clicked if isinstance(clicked, str) else True

    return False



def _classify_content_page(driver):
    """'intro' | 'material' | 'unknown' via positive markers only."""
    try:
        return driver.execute_script("""
        var t = (document.body.innerText || '').toLowerCase();
        var isIntro = t.includes('assessment description') ||
                      t.includes('total question') ||
                      t.includes('start attempt') ||
                      (t.includes('cancel') && t.includes('continue'));
        if (isIntro) return 'intro';
        var isMat = /page\\s+\\d+\\s*\\/\\s*\\d+/.test(t) ||
                    t.includes('completed on') ||
                    t.includes('bee notes') ||
                    t.includes('all copyrights reserved');
        return isMat ? 'material' : 'unknown';
        """)
    except Exception:
        return "unknown"


def _record_material_done(driver):
    try:
        mkey = (driver.current_url or "").split("?")[0]
        done = ATTEMPT_STORE.setdefault("_done_content", [])
        if mkey not in done:
            done.append(mkey)
        mtitle = driver.execute_script(
            "var h = document.querySelector('h1');"
            "return ((h && h.innerText) || document.title || '').trim().slice(0, 80);") or ""
        if not mtitle:
            mtitle = driver.execute_script(
                "var ps = Array.from(document.querySelectorAll('p'));"
                "for (var p of ps) { var t = (p.innerText||'').trim();"
                " if (/bee notes/i.test(t) && t.length < 100) return t.slice(0,80); }"
                "return '';") or ""
        if mtitle:
            titles = ATTEMPT_STORE.setdefault("_done_titles", [])
            if not any((e.get("t") if isinstance(e, dict) else e) == mtitle for e in titles):
                titles.append({"t": mtitle, "k": "notes"})
        _save_attempt_store()
    except Exception as e:
        print(f"[!] Material record failed: {e}")


def step4_click_start_or_continue_exercise(driver):
    """
    STEP 4: On Exercise Intro screen -> click 'Start' or 'Continue'
    Sets LAST_NEW_ATTEMPT=True when a fresh 'Start Attempt N' begins, so step5
    resets per-exercise tried-lists (a new attempt re-grades everything; stale
    blacklists from prior attempts would force the model off right answers).
    """
    global LAST_NEW_ATTEMPT
    print("[STEP 4] Looking for 'Start' or 'Continue' button on Exercise Intro screen...")

    for attempt in range(12):
        if is_on_question_screen(driver):
            print("[STEP 4] [OK] Successfully on question screen!")
            return True

        if handle_passed_or_summary_screen(driver):
            return True

        # Post-pass intro (e.g. BlExercise?status=2 with Score 100, or
        # BlCheckpoint?status=1 History): no Start button, nothing to do.
        # Record and signal map-advance.
        try:
            _pt = (driver.execute_script("return (document.body.innerText || '')") or "").lower()
        except Exception:
            _pt = ""
        _m0 = re.search(r'score\s*(\d{1,3})', _pt)
        _sc0 = int(_m0.group(1)) if _m0 else None
        
        # Check if this is a checkpoint or requires passing score 100
        _is_cp = "checkpoint" in (driver.current_url or "").lower() or "checkpoint" in _pt or "passing score 100" in _pt or "passing score\n100" in _pt
        _passing_score = 100 if _is_cp else 60
        _has_start_btn = "start attempt" in _pt or "continue attempt" in _pt or "start exercise" in _pt

        # Only treat as "already passed" if there is NO start/continue attempt button and score meets the required bar!
        if not _has_start_btn and _sc0 is not None and _sc0 >= _passing_score and (
                "you passed" in _pt or "progress status will be updated" in _pt
                or "attempted" in _pt):
            print(f"[STEP 4] Already passed (score {_sc0} >= {_passing_score}). Advancing to map.")
            try:
                _rkey = (driver.current_url or "").split("?")[0]
                _rec = ATTEMPT_STORE.setdefault("_results", {})
                _rec[_rkey] = {"score": _sc0, "verdict": "PASS"}
                _save_attempt_store()
                _mark_activity_passed(globals().get("PENDING_ACT"), driver)
                # NOTE: do NOT mark the map node passed here. One activity
                # passing says nothing about the other activities of the unit;
                # marking the node made step1 skip an unfinished unit until the
                # map offered "nothing clickable". Unit completion is only ever
                # confirmed by step3's double-checked 'done' verdict.
            except Exception:
                pass
            return "passed"

        page_text = driver.page_source.lower()
        if "assessment description" in page_text or "total question" in page_text or "cancel" in page_text or "attempt" in page_text:
            print(f"[STEP 4] Attempt {attempt+1}: Triggering click on 'Continue' / 'Start'...")

            # JS synthesized mouse click: Look specifically for buttons first!
            clicked_txt = driver.execute_script("""
            function clickWithEvents(elem) {
                var rect = elem.getBoundingClientRect();
                var cx = rect.left + rect.width / 2;
                var cy = rect.top + rect.height / 2;
                ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                    var e = new MouseEvent(type, {
                        bubbles: true,
                        cancelable: true,
                        view: window,
                        clientX: cx,
                        clientY: cy
                    });
                    elem.dispatchEvent(e);
                });
                if (typeof elem.click === 'function') elem.click();
            }

            // Priority 1: Check for Start Attempt / Continue Attempt explicitly on buttons
            var allBtns = Array.from(document.querySelectorAll('button, a, div[role="button"]'));
            for (var b of allBtns) {
                if (!b.offsetParent || b.disabled) continue;
                var txt = (b.innerText || '').trim();
                var low = txt.toLowerCase();
                if (low.startsWith('start attempt') || low.startsWith('continue attempt')) {
                    b.scrollIntoView({block: 'center'});
                    clickWithEvents(b);
                    return txt;
                }
            }

            // Priority 2: Standard Start / Continue / Retry (exact) then prefix/
            // substring forms like "Start Listening" / "Continue Reading" / "Retry".
            var hit = null;
            for (var el of allBtns) {
                if (!el.offsetParent || el.disabled) continue;
                var txt = (el.innerText || '').trim();
                var low = txt.toLowerCase();
                if (low === 'continue' || low === 'start' || low === 'start exercise' || low === 'retry') {
                    if (txt.includes('Unit')) continue;
                    hit = el; break;
                }
            }
            if (!hit) {
                for (var el of allBtns) {
                    if (!el.offsetParent || el.disabled) continue;
                    var txt = (el.innerText || '').trim();
                    var low = txt.toLowerCase();
                    if (low.length > 0 && low.length <= 40 &&
                        (low.indexOf('start') === 0 || low.indexOf('continue') === 0) &&
                        txt.indexOf('Unit') === -1) {
                        hit = el; break;
                    }
                }
            }
            if (hit) {
                hit.scrollIntoView({block: 'center'});
                clickWithEvents(hit);
                return (hit.innerText || '').trim();
            }
            return null;
            """)
            if clicked_txt and re.search(r'start attempt', str(clicked_txt), re.I):
                LAST_NEW_ATTEMPT = True
                print(f"[*] Fresh attempt started ('{clicked_txt}'). Tried-lists will reset.")
            elif not clicked_txt and attempt in (0, 3, 7):
                # Diagnostic: dump visible button labels so label mismatches
                # ("Start Listening", localized text, ...) are visible in the log.
                try:
                    _btns = driver.execute_script(
                        "return Array.from(document.querySelectorAll('button, a, div[role=\"button\"]'))"
                        ".filter(function(b){return b.offsetParent && !b.disabled;})"
                        ".map(function(b){return (b.innerText||'').trim().replace(/\\s+/g,' ').slice(0,40);})"
                        ".filter(function(t){return t;}).slice(0, 12);") or []
                    print(f"[STEP 4] No Start/Continue match. Visible buttons: {_btns}")
                except Exception:
                    pass

            # Wait briefly for transition
            for _ in range(5):
                time.sleep(0.8)
                if is_on_question_screen(driver):
                    print("[STEP 4] [OK] Entered question screen via JS click!")
                    return True

            # Selenium ActionChains click fallback: match EXACT buttons only
            try:
                candidate_btns = driver.find_elements(By.XPATH,
                    "//button[starts-with(normalize-space(.), 'Start Attempt') or starts-with(normalize-space(.), 'Continue Attempt')] | "
                    "//button[normalize-space(.)='Start' or normalize-space(.)='Continue' or normalize-space(.)='Start Exercise']"
                )
                for cb in candidate_btns:
                    if cb.is_displayed() and cb.is_enabled():
                        print(f"  -> Native clicking '{cb.text.strip()}'...")
                        if re.search(r'start attempt', cb.text.strip(), re.I):
                            LAST_NEW_ATTEMPT = True
                            print("[*] Fresh attempt started. Tried-lists will reset.")
                        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", cb)
                        try:
                            cb.click()
                        except Exception:
                            ActionChains(driver).move_to_element(cb).pause(0.2).click().perform()
                        break
            except Exception:
                pass

            for _ in range(5):
                time.sleep(0.8)
                if is_on_question_screen(driver):
                    print("[STEP 4] [OK] Entered question screen via ActionChains!")
                    return True

        # Recovery: a rendered intro with NO actionable Start/Continue (visible
        # buttons were just nav + 'Cancel') means the attempt pane failed to
        # render. Refresh first; as a last resort Cancel back to the list so
        # step3 can re-open the activity cleanly.
        if attempt == 8:
            print("[STEP 4] Intro pane has no Start/Continue - refreshing page...")
            try:
                driver.refresh()
                time.sleep(4)
            except Exception:
                pass
        elif attempt == 11:
            print("[STEP 4] Still stuck - cancelling back to the activity list...")
            try:
                driver.execute_script("""
                var bs = Array.from(document.querySelectorAll('button, a')).filter(function(b){
                    return b.offsetParent && !b.disabled &&
                           (b.innerText||'').trim().toLowerCase() === 'cancel';});
                if (bs.length) { bs[bs.length-1].click(); return true; }
                return false;
                """)
                time.sleep(2)
            except Exception:
                pass

        time.sleep(1.0)

    return is_on_question_screen(driver)


def return_to_activity_list(driver):
    print("[STEP 6] Returning to Activity List for next task...")
    time.sleep(0.8)

    try:
        # If on passed summary screen, click next first!
        if handle_passed_or_summary_screen(driver):
            time.sleep(0.8)
            return True

        current_url = driver.current_url
        if "/session/" in current_url and "/content/" in current_url:
            session_url = current_url.split("/content/")[0]
            print(f"[*] Navigating to session URL: {session_url}")
            driver.get(session_url)
            time.sleep(1.5)
            return True

        back_btns = driver.find_elements(By.XPATH, 
            "//button[contains(@class, 'back') or .//*[contains(@class, 'arrow-left')] or .//*[name()='svg']] | "
            "//div[contains(@class, 'back')]//button | "
            "//button[contains(., 'CREATIVE WRITING') or contains(., 'Unit 3')]"
        )
        for b in back_btns:
            if b.is_displayed():
                b.click()
                time.sleep(1.0)
                return True

        driver.back()
        time.sleep(1.0)
    except Exception:
        pass
    return True


def ask_gemini_ai(sentence, options):
    if not ai_client or not sentence or not options:
        return None

    prompt = (
        f"You are an English language expert solving a vocabulary/grammar quiz.\n\n"
        f"Sentence with incomplete blank:\n"
        f"\"{sentence}\"\n\n"
        f"Available options to choose from:\n"
        f"{', '.join(options)}\n\n"
        f"Task: Choose the single exact word from the available options that correctly completes the sentence contextually and grammatically.\n"
        f"Important: Respond ONLY with the chosen word from the options. Do not include any explanations, markdown, or punctuation."
    )

    models_to_try = GEMINI_FALLBACKS
    for model_name in live_models(models_to_try):
        try:
            resp = ai_client.models.generate_content(
                model=model_name,
                contents=prompt
            )
            raw = resp.text.strip().strip("'\"`*._ \n\r")
            for opt in options:
                if opt.lower() == raw.lower():
                    return opt
            for opt in options:
                if opt.lower() in raw.lower():
                    return opt
            return raw
        except Exception as me:
            _note_quota_error(me, model_name)
            continue
    or_raw = ask_openrouter(prompt)
    if or_raw:
        or_raw = or_raw.strip().strip("'\"`*._ \n\r")
        for opt in options:
            if opt.lower() == or_raw.lower():
                return opt
        for opt in options:
            if opt.lower() in or_raw.lower():
                return opt
        return or_raw
    return None


# Phrasal verbs taught in the office/business units. Beelingua's "fill in the
# blanks" gaps frequently demand a verb+particle answer ("sort out", "look into"),
# and a single-word verb ("outdo", "outperform") is always marked wrong - the
# LMS hint spells this out ("choose a suitable phrasal verb for the gap").
PHRASAL_VERB_BANK = [
    "get ahead of", "stay ahead of", "pull ahead of", "catch up with",
    "sort out", "iron out", "tie up", "wrap up", "clear up", "figure out",
    "look into", "look forward to", "look after", "look over", "look out for",
    "carry out", "set up", "follow up", "take over", "take after", "take off",
    "deal with", "back up", "hand over", "hand in", "work out", "find out",
    "put off", "turn down", "pick up", "come up with", "go ahead", "go over",
    "stand out", "break down", "call off", "make up", "get rid of",
    "get along with", "get together", "give up", "keep up with",
    "run out of", "show up", "take up", "team up with", "think over",
    "build on", "check in", "check out", "count on", "fill in", "hold on",
    "join in", "pass on", "point out", "rule out", "set off", "speak up",
    "start up", "switch off", "take down", "wipe out",
]


def _wants_phrasal_verb(sentence, hint=None):
    """True when the exercise explicitly says the gap needs a phrasal verb."""
    blob = ((hint or "") + " " + (sentence or "")).lower()
    return "phrasal verb" in blob


def _phrasal_candidates(sentence):
    """Phrasal verbs from the bank, best keyword overlap with the sentence first."""
    words = set(re.findall(r"[a-z]+", (sentence or "").lower()))
    scored = []
    for i, pv in enumerate(PHRASAL_VERB_BANK):
        overlap = len(words & set(pv.split()))
        scored.append((-overlap, i, pv))
    scored.sort()
    return [pv for _, _, pv in scored]


def _dedupe_candidates(cands, tried):
    """Order-preserving dedupe, dropping anything already known to be wrong."""
    tried_lc = {(t or "").strip().lower() for t in (tried or [])}
    out, seen = [], set()
    for c in cands:
        if not c:
            continue
        key = c.strip().lower()
        if not key or key in seen or key in tried_lc:
            continue
        seen.add(key)
        out.append(c.strip())
    return out


def ask_gemini_fill_blank(sentence, wrong_answer=None, hint=None, tried=None):
    """Answers fill-in-the-blank typing questions (e.g. conjugating verbs in brackets)."""
    if not ai_client or not sentence:
        return None

    hint_text = ""
    if wrong_answer:
        hint_text += f"\nPrevious Answer '{wrong_answer}' was marked INCORRECT by the system. Do NOT return this answer again!\n"
    if hint:
        hint_text += f"System Feedback Hint: \"{hint}\"\n"
    if tried:
        hint_text += (f"\nCRITICAL: These answers were already tried and are ALL WRONG: "
                      f"{list(tried)}. Return a DIFFERENT answer!\n")

    extra = ""
    if _wants_phrasal_verb(sentence, hint):
        extra = (
            "\nCRITICAL: This gap requires a PHRASAL VERB - a verb plus a particle/adverb "
            "(for example: 'sort out', 'look into', 'get ahead of', 'look forward to', "
            "'set up', 'carry out', 'iron out'). A single word such as 'outdo', 'outsmart', "
            "'outperform', 'beat' or 'surpass' is WRONG even if it fits the meaning. "
            "Answer with the phrasal verb only, in lower case, particles included.\n"
            f"Phrasal verbs from this course unit: {', '.join(PHRASAL_VERB_BANK)}.\n"
        )

    prompt = (
        f"You are an English language expert completing a grammar fill-in-the-blank exercise.\n\n"
        f"Sentence:\n\"{sentence}\"\n\n"
        f"{hint_text}"
        f"{extra}"
        f"Instructions: Determine the correct word or phrase to fill into the blank. "
        f"If the base verb is given in parentheses (e.g. '(write)' or '(send)'), conjugate it into the correct active or passive tense based on the sentence context.\n"
        f"CRITICAL: Respond ONLY with the exact text to type into the blank. Do not provide quotes, explanations, markdown, or period at the end."
    )

    models_to_try = GEMINI_FALLBACKS
    for model_name in live_models(models_to_try):
        try:
            resp = ai_client.models.generate_content(
                model=model_name,
                contents=prompt
            )
            raw = resp.text.strip().strip("'\"`*._ \n\r")
            # Strip a leading verb the model may prepend despite instructions.
            raw = re.sub(r"^(the answer is|answer:|it should be)\s*", "", raw, flags=re.I).strip()
            return raw
        except Exception as me:
            _note_quota_error(me, model_name)
            continue
    or_raw = ask_openrouter(prompt)
    if or_raw:
        return or_raw.strip().strip("'\"`*._ \n\r")
    return None


def dismiss_error_modal(driver):
    """Dismisses the 'All answers must be correct to submit this exercise' modal ('OK' button)."""
    try:
        if not modal_present(driver, ERROR_MODAL_PHRASES):
            return False
        if close_modal(driver, ERROR_MODAL_PHRASES, ["ok", "okay", "close", "tutup"], "all-answers-must-be-correct"):
            print("[*] Dismissed 'All answers must be correct' / 'OK' error modal.")
            time.sleep(0.3)
            return True
    except Exception:
        pass
    return False



def check_answer_feedback(driver):
    """
    Checks if the question feedback is 'correct' or 'incorrect'.
    Also automatically dismisses the error modal if it popped up.
    Returns: 'correct', 'incorrect', or 'unknown'
    """
    dismiss_error_modal(driver)
    time.sleep(0.5)
    return driver.execute_script("""
    var pageText = document.body.innerText.toLowerCase();
    if (pageText.includes('incorrect!') || pageText.includes('sorry, the response is incorrect') || pageText.includes('sorry, please try again')) {
        return 'incorrect';
    }
    if (pageText.includes('correct!') || pageText.includes('perfect!')) {
        return 'correct';
    }
    return 'unknown';
    """)


def ask_gemini_multiple_choice(sentence, options, wrong_options=None, driver=None, wrong_combos=None):
    """
    Selects the CORRECT option to fill into the blank for multiple-choice questions.
    Excludes previously tried incorrect options to guarantee progress.
    wrong_combos: list of full letter-combos (e.g. 'A, D, A, C, A') already tried
    on multi-sub-question pages - the model must return a DIFFERENT combination.
    Includes full window screenshot if driver is provided.
    """
    if not ai_client or not sentence or not options:
        return None

    # Filter out standalone single letters if composite labels exist (e.g. keep 'A\n\nhas been', remove 'A')
    cleaned_options = []
    for opt in options:
        clean_text = opt.strip()
        if len(clean_text) == 1 and any(o.strip().startswith(clean_text) and len(o.strip()) > 1 for o in options):
            continue
        cleaned_options.append(clean_text)

    remaining_options = [o for o in cleaned_options if wrong_options and o not in wrong_options] if wrong_options else cleaned_options
    if not remaining_options:
        remaining_options = cleaned_options

    # Detect if there are multiple sub-questions on this page (e.g. 5 sub-questions, each starting with A)
    num_subquestions = sum(1 for o in cleaned_options if re.match(r'^[A-F]?\b|^A\b', o.strip()) and (o.strip().startswith('A') or o.strip().startswith('A\n')))
    is_multi_question = num_subquestions >= 2

    wrong_hint = ""
    if wrong_options:
        wrong_hint = f"\nCRITICAL: The following choices were already tried and are INCORRECT: {wrong_options}. DO NOT choose them!\n"
    if wrong_combos:
        wrong_hint += (
            f"\nCRITICAL: These FULL answer combinations were already tried and are WRONG: "
            f"{wrong_combos}. You MUST return a DIFFERENT combination of letters - "
            f"change at least one sub-question answer!\n"
        )

    if is_multi_question:
        prompt = (
            f"You are an English language expert completing a multiple-choice reading comprehension exercise.\n\n"
            f"Passage / Questions:\n\"{sentence}\"\n\n"
            f"Available options for all {num_subquestions} sub-questions:\n" + "\n".join(remaining_options) + f"\n{wrong_hint}\n"
            f"Task: Choose the single CORRECT option letter for EACH sub-question in order.\n"
            f"CRITICAL: Respond ONLY with comma-separated uppercase letters (one per sub-question), e.g.: 'A, C, D, B, E'."
        )
    else:
        prompt = (
            f"You are an English language expert completing a multiple-choice grammar or reading exercise.\n\n"
            f"Sentence / Question:\n\"{sentence}\"\n\n"
            f"Available options:\n{remaining_options}\n{wrong_hint}\n"
            f"Task: Choose the single CORRECT option from the available options that accurately completes the question.\n"
            f"CRITICAL: Respond ONLY with the single uppercase option letter (e.g. 'A', 'B', 'C', 'D', or 'E') followed by the word/phrase. Example: 'B: was'."
        )

    # Pure text prompt for maximum speed (no screenshot upload overhead)
    contents = [prompt]

    models_to_try = GEMINI_FALLBACKS
    for model_name in live_models(models_to_try):
        try:
            resp = ai_client.models.generate_content(
                model=model_name,
                contents=contents
            )
            raw = resp.text.strip().strip("'\"`*._ \n\r")
            hit = _parse_mcq_raw(raw, remaining_options, is_multi_question)
            if hit:
                return hit
        except Exception as me:
            _note_quota_error(me, model_name)
            continue
    # All Gemini models failed: try OpenRouter with the same prompt.
    or_raw = ask_openrouter(prompt)
    if or_raw:
        hit = _parse_mcq_raw(or_raw.strip().strip("'\"`*._ \n\r"),
                             remaining_options, is_multi_question)
        if hit:
            return hit
    # Last resort: cycle to the first option NOT already tried (wrong_combos
    # carries the tried list) instead of a fixed options[0].
    for opt in remaining_options:
        if not wrong_combos or opt not in wrong_combos:
            return opt
    return remaining_options[0] if remaining_options else None


def _parse_mcq_raw(raw, remaining_options, is_multi_question):
    """Shared Gemini/OpenRouter response parser for multiple-choice. Returns pick or None."""
    if is_multi_question:
        all_letters = re.findall(r'\b([A-F])\b', raw)
        if len(all_letters) >= 2:
            return ', '.join([l.upper() for l in all_letters])

    lines = [l.strip() for l in raw.strip().splitlines() if l.strip()]
    for line in reversed(lines):
        m = re.search(r'\b([A-F])\b', line)
        if m:
            letter = m.group(1).upper()
            for opt in remaining_options:
                if opt.strip().upper().startswith(letter):
                    return opt

    # Fallback: match full text or whole words
    for opt in remaining_options:
        if opt.lower() in raw.lower():
            return opt

    return None


def ask_gemini_error_identification(sentence, choices, wrong_choices=None, driver=None):
    """Identifies which word/phrase marked A, B, C, D, or E is grammatically incorrect."""
    if not ai_client or not sentence or not choices:
        return None

    # Drop standalone single-letter duplicates when composite labels exist
    # ('A' vs 'A | that'): the bare letter lets the model repeat a wrong pick.
    cleaned = [c.strip() for c in choices]
    if any(len(c) > 2 for c in cleaned):
        cleaned = [c for c in cleaned if not re.match(r'^[A-F]$', c)]
    # Exclude proven-wrong picks by LETTER (not substring: 'A|that' must also
    # remove 'A | that' variants, and never wipe the whole list silently).
    wrong_letters = set()
    if wrong_choices:
        for w in wrong_choices:
            m = re.search(r'\b([A-F])\b', w)
            if m:
                wrong_letters.add(m.group(1).upper())
    remaining_choices = [c for c in cleaned
                         if not (wrong_letters and re.match(r'^([A-F])\b', c.strip())
                                 and re.match(r'^([A-F])\b', c.strip()).group(1).upper() in wrong_letters)]
    if not remaining_choices:
        remaining_choices = cleaned

    wrong_hint = ""
    if wrong_choices:
        wrong_hint = f"\nCRITICAL: The following options were already tried and are INCORRECT: {wrong_choices}. DO NOT CHOOSE THEM AGAIN!\n"

    prompt = (
        f"You are an English language expert solving an error identification exercise.\n\n"
        f"Sentence with marked choices:\n\"{sentence}\"\n\n"
        f"Available Options:\n{remaining_choices}\n{wrong_hint}\n"
        f"Task: Identify which marked option (A, B, C, D or E) is grammatically incorrect.\n"
        f"CRITICAL: Respond ONLY with the chosen option letter or exact label (e.g. 'A' or 'A | have'). No explanations."
    )

    # Pure text prompt for speed
    contents = [prompt]

    models_to_try = GEMINI_FALLBACKS
    for model_name in live_models(models_to_try):
        try:
            resp = ai_client.models.generate_content(
                model=model_name,
                contents=contents
            )
            raw = resp.text.strip().strip("'\"`*._ \n\r")
            for c in remaining_choices:
                if raw.lower() == c.lower():
                    return c
            for c in remaining_choices:
                if raw.upper() in c.upper():
                    return c
            # Match letter A-E
            m = re.search(r'\b([A-F])\b', raw)
            if m:
                let = m.group(1).upper()
                for c in remaining_choices:
                    if c.strip().upper().startswith(let):
                        return c
            return remaining_choices[0] if remaining_choices else None
        except Exception as me:
            _note_quota_error(me, model_name)
            continue
    or_raw = ask_openrouter(prompt)
    if or_raw:
        or_raw = or_raw.strip().strip("'\"`*._ \n\r")
        for c in remaining_choices:
            if or_raw.lower() == c.lower():
                return c
        m = re.search(r'\b([A-F])\b', or_raw)
        if m:
            let = m.group(1).upper()
            for c in remaining_choices:
                if c.strip().upper().startswith(let):
                    return c
    return remaining_choices[0] if remaining_choices else None


def get_question_instruction(driver):
    """Detects the lightbulb instruction banner text on the question screen."""
    try:
        instruction = driver.execute_script("""
        var elems = Array.from(document.querySelectorAll("div, p, span, h5, h6"));
        var best = '';
        for (var el of elems) {
            if (!el.offsetParent) continue;
            var t = (el.innerText || '').trim();
            if (t.includes('Fill in the blank') ||
                t.includes('Choose one word') ||
                t.includes('marked A, B, C, D') ||
                t.includes('Match the appropriate') ||
                t.includes('Choose the best answer') ||
                t.includes('Choose the correct answer')) {
                // Take the SHORTEST match: giant containers also match but
                // drag stale 'Incorrect!' feedback text along with them.
                if (!best || t.length < best.length) best = t;
            }
        }
        return best;
        """)
        return instruction or ''
    except Exception:
        return ''


def get_current_sentence(driver):
    try:
        sentence = driver.execute_script(JS_EXTRACT_SENTENCE)
        if sentence and len(sentence.strip()) > 10:
            return sentence.strip()
    except Exception:
        pass

    try:
        blanks = driver.find_elements(By.XPATH, 
            "//span[contains(@class, 'blank') or contains(@class, 'drop') or contains(@class, 'slot') or contains(@class, 'target')] | "
            "//div[contains(@class, 'blank') or contains(@class, 'drop') or contains(@class, 'slot')]"
        )
        for b in blanks:
            if b.is_displayed():
                parent = b.find_element(By.XPATH, "./..")
                txt = parent.text.strip()
                if len(txt) > 15:
                    return txt
    except Exception:
        pass

    return ""


def click_check_button(driver):
    """Clicks the orange Check button (strictly 'Check', not 'Save & Next')."""
    try:
        clicked = driver.execute_script("""
        var btns = Array.from(document.querySelectorAll('button'));
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (t === 'check') {
                b.scrollIntoView({block: 'center'});
                b.click();
                return t;
            }
        }
        return false;
        """)
        if clicked:
            print(f"[*] Clicked '{clicked}' button.")
            return True
    except Exception:
        pass

    try:
        check_btns = driver.find_elements(By.XPATH, 
            "//button[normalize-space(translate(text(), 'CHECK', 'check'))='check' and not(@disabled)]"
        )
        for cb in check_btns:
            if cb.is_displayed():
                cb.click()
                print(f"[*] Clicked '{cb.text.strip()}' button.")
                return True
    except Exception:
        pass
    return False


def confirm_submission_dialog(driver):
    """
    Confirms the submission dialog ('Are you sure you want to submit your answer?').
    Clicks the orange 'Yes' button using synthetic events, JS click, and Selenium XPath.
    Returns True when dialog is confirmed and dismissed.
    """
    print("[*] Waiting for and confirming submission dialog ('Yes')...")
    for attempt in range(12):
        if dismiss_error_modal(driver):
            print("[!] Submit blocked by error modal.")
            return False

        if handle_passed_or_summary_screen(driver):
            return True

        # If the dialog is already gone, nothing to confirm
        if not modal_present(driver, SUBMIT_DIALOG_PHRASES):
            if attempt > 0:
                print("[*] Confirmation dialog closed successfully!")
                return True
            time.sleep(0.3)
            continue

        if close_modal(driver, SUBMIT_DIALOG_PHRASES, CONFIRM_LABELS, "submit-confirm"):
            print("[OK] Confirmed submission in modal!")
            return True

        # Dialog is stuck â€” stop hammering it
        print("[!] Submit confirmation dialog will not close. Aborting confirmation.")
        return False

    return False


def advance_after_answer(driver):
    """Clicks Next/Save & Next or Submit after answering a question."""
    try:
        # 1. Prefer Next or Save & Next button first (with synthetic pointer events).
        # Poll: the button often re-renders a moment after the option click.
        clicked_next = None
        for _ in range(12):
            clicked_next = driver.execute_script("""
            function clickWithEvents(elem) {
            var rect = elem.getBoundingClientRect();
            var cx = rect.left + rect.width / 2;
            var cy = rect.top + rect.height / 2;
            ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                var e = new MouseEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    clientX: cx,
                    clientY: cy
                });
                elem.dispatchEvent(e);
            });
            if (typeof elem.click === 'function') elem.click();
        }
        var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
        // Priority 1: Next or Save & Next
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (t === 'next' || t.startsWith('next') || (t.includes('save') && t.includes('next'))) {
                b.scrollIntoView({block: 'center'});
                clickWithEvents(b);
                return t;
            }
        }
        // Priority 2: Standalone 'Save' button (Listening multi-part questions)
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (t === 'save') {
                b.scrollIntoView({block: 'center'});
                clickWithEvents(b);
                return t;
            }
        }
        return null;
        """)
            if clicked_next:
                break
            time.sleep(0.5)
        if clicked_next:
            print(f"[*] Clicked '{clicked_next}' button.")
            time.sleep(0.3)
            return "next" if clicked_next != "save" else "save"

        # 2. Only if no Next/Save & Next button: Check for Submit button IF no red questions remain
        pag = get_pagination_overview(driver)
        red_count = len(pag.get('red', []))
        if red_count == 0:
            submitted = driver.execute_script("""
            var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
            for (var b of btns) {
                if (!b.offsetParent || b.disabled) continue;
                var t = (b.innerText || '').trim().toLowerCase();
                if (['submit', 'finish', 'submit exercise'].includes(t)) {
                    b.scrollIntoView({block: 'center'});
                    b.click();
                    return t;
                }
            }
            return null;
            """)
            if submitted:
                print(f"[*] Clicked '{submitted}' button on final question!")
                time.sleep(0.4)
                confirm_submission_dialog(driver)
                return "submitted"
        else:
            print(f"[*] Post-answer: Still {red_count} RED questions remaining. Returning to solve them before submit.")
            return "next"
    except Exception:
        pass
    return None


def get_pagination_overview(driver):
    """
    Scans the pagination buttons (1..N) and reports completion status.
    Returns:
      {
        'total': int,
        'all_green': bool,
        'unfinished': [int, ...],
        'red': [int, ...],
        'active': int,
        'has_submit': bool,
        'has_save_next': bool,
        'is_correct': bool
      }
    """
    try:
        return driver.execute_script("""
        var pList = Array.from(document.querySelectorAll('button')).filter(b => {
            if (!b.offsetParent) return false;
            var txt = (b.innerText || '').trim();
            return /^[0-9]+$/.test(txt) && parseInt(txt) >= 1 && parseInt(txt) <= 100;
        });

        if (pList.length === 0) {
            var all = Array.from(document.querySelectorAll('*')).filter(e => {
                if (!e.offsetParent || e.children.length > 0) return false;
                var txt = (e.innerText || '').trim();
                return /^[0-9]+$/.test(txt) && parseInt(txt) >= 1 && parseInt(txt) <= 100;
            });
            pList = all.map(e => e.closest('button, .MuiButtonBase-root') || e).filter(Boolean);
        }

        function isColorRed(str) {
            if (!str) return false;
            return str.includes('220, 53') || str.includes('235, 87') || str.includes('231, 76') || 
                   str.includes('244, 67') || str.includes('211, 47') || str.includes('198, 40') ||
                   str.includes('255, 77') || str.includes('255, 0, 0') || str.includes('red');
        }

        function isColorGreen(str) {
            if (!str) return false;
            return str.includes('40, 167') || str.includes('46, 204') || str.includes('39, 174') ||
                   str.includes('76, 175, 80') || str.includes('56, 142, 60') || str.includes('18, 163, 174');
        }

        var seen = new Set();
        var questions = [];
        for (var b of pList) {
            var txt = (b.innerText || '').trim();
            var match = txt.match(/[0-9]+/);
            if (!match) continue;
            var num = parseInt(match[0]);
            if (seen.has(num)) continue;
            seen.add(num);

            var inside = b.querySelector('.bl-button__inside') || b;
            var container = b.querySelector('.bl-button__container') || inside;
            var style = window.getComputedStyle(inside);
            var bg = style.backgroundColor || '';
            var border = style.borderColor || '';
            var color = style.color || '';
            var bClass = (b.className || '') + ' ' + (container.className || '') + ' ' + (inside.className || '');
            
            // Beelingua explicit status classes:
            // 'success-shade-color' -> Green / Passed
            // 'red-shade-color'     -> Red / Incorrect
            // 'secondary-shade-color' -> Orange / Active
            // 'primary-light-shade-color' -> Cyan / Unanswered
            var isGreen = bClass.includes('success-shade-color') || bClass.includes('success-color') ||
                          isColorGreen(bg) || isColorGreen(border) || 
                          /success|passed|correct/i.test(bClass);
            var isRed = bClass.includes('red-shade-color') || bClass.includes('red-color') ||
                        isColorRed(bg) || isColorRed(border) || isColorRed(color) ||
                        /red|danger|error|wrong|invalid/i.test(bClass);
            var isOrange = bClass.includes('secondary-shade-color') || bClass.includes('secondary-color') ||
                           bg.includes('232, 166') || bg.includes('248, 177') || 
                           border.includes('232, 166') || border.includes('248, 177');

            var isAriaActive = b.getAttribute('aria-current') === 'page' || b.getAttribute('aria-selected') === 'true';
            var isClassActive = /active|current|selected/.test(bClass);
            var boxShadow = style.boxShadow || '';
            var fontWeight = parseInt(style.fontWeight) || 400;
            var hasBorderHighlight = (border.includes('232, 166') || border.includes('248, 177') || border.includes('255, 152'));
            var hasBoxShadow = boxShadow && boxShadow !== 'none';
            var isActive = isOrange || isAriaActive || isClassActive || hasBorderHighlight || (hasBoxShadow && !isGreen && !isRed);

            questions.push({
                num: num,
                isGreen: isGreen,
                isRed: isRed,
                isOrange: isOrange,
                isActive: isActive
            });
        }

        questions.sort((a, b) => a.num - b.num);

        var pageText = (document.body.innerText || '').toLowerCase();
        var isCurrentCorrect = pageText.includes('correct!') || pageText.includes('perfect!') || pageText.includes('you got it!');
        
        var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
        var hasSubmitBtn = btns.some(b => b.offsetParent && !b.disabled && ['submit', 'finish', 'submit exercise'].includes((b.innerText || '').trim().toLowerCase()));
        var hasSaveNext = btns.some(b => b.offsetParent && !b.disabled && ((b.innerText || '').toLowerCase().includes('save & next') || (b.innerText || '').toLowerCase().includes('save and next')));
        var hasSave = btns.some(b => b.offsetParent && !b.disabled && (b.innerText || '').trim().toLowerCase() === 'save');

        // Check if multiple question numbers are rendered directly in the DOM on this page
        var domQuestionNums = [];
        var numPs = Array.from(document.querySelectorAll('p, div, span')).filter(function(e) {
            if (!e.offsetParent) return false;
            var t = (e.innerText || '').trim();
            return /^\\d+\\.$/.test(t);
        });
        for (var np of numPs) {
            var m = (np.innerText || '').trim().match(/^(\\d+)\\./);
            if (m) {
                var val = parseInt(m[1]);
                if (!domQuestionNums.includes(val)) domQuestionNums.push(val);
            }
        }

        // Top pagination buttons with orange highlight (secondary-shade-color or secondary-color)
        var orangeNums = questions.filter(q => q.isOrange).map(q => q.num);
        var activeObj = questions.find(q => q.isOrange) || questions.find(q => q.isActive);

        // Question numbers actually rendered on the current page. Grouped reading
        // pages show several sub-questions at once (each in a .jss20 block with its
        // own "N." label), so the pagination number is NOT the active question.
        var pageNums = [];
        Array.from(document.querySelectorAll('.jss20, [class*="bl-m-xl-v"]')).forEach(function(blk) {
            var pEls = Array.from(blk.querySelectorAll('p'));
            for (var pe of pEls) {
                var m2 = (pe.innerText || '').trim().match(/^(\\d+)\\.$/);
                if (m2) { var v = parseInt(m2[1]); if (!pageNums.includes(v)) pageNums.push(v); break; }
            }
        });
        pageNums.sort(function(a, b) { return a - b; });

        var activeNum = pageNums.length > 0 ? pageNums[0]
                      : (orangeNums.length > 0 ? orangeNums[0] : (activeObj ? activeObj.num : 1));
        if (!activeObj && orangeNums.length === 0) {
            // Check if current question prompt starts with number
            var qPrompt = Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, p, span, div"))
                .map(e => (e.innerText || '').trim())
                .find(t => /^\\d+\\.\\s+\\w+/.test(t));
            if (qPrompt) {
                var m = qPrompt.match(/^(\\d+)\\./);
                if (m) activeNum = parseInt(m[1]);
            } else if (questions.length > 0) {
                activeNum = questions[0].num;
            }
        }

        if (activeObj && (isCurrentCorrect || hasSubmitBtn)) {
            activeObj.isGreen = true;
        }

        var unfinished = questions.filter(q => !q.isGreen).map(q => q.num);
        var red = questions.filter(q => q.isRed).map(q => q.num);

        // Determine questions actually present on this current page view:
        var curPageQuestions = [];
        if (pageNums.length > 0) {
            curPageQuestions = pageNums;
        } else if (orangeNums.length > 0) {
            curPageQuestions = orangeNums;
        } else if (activeObj) {
            curPageQuestions = [activeObj.num];
        } else if (domQuestionNums.length > 0) {
            curPageQuestions = domQuestionNums;
        } else {
            curPageQuestions = [activeNum];
        }

        return {
            total: questions.length,
            all: questions.map(function(q) { return q.num; }),
            all_green: questions.length > 0 && unfinished.length === 0,
            unfinished: unfinished,
            red: red,
            active: activeNum,
            has_submit: hasSubmitBtn,
            has_save_next: hasSaveNext,
            has_save: hasSave,
            is_correct: isCurrentCorrect,
            current_page_questions: curPageQuestions
        };
        """) or {"total": 0, "all": [], "all_green": False, "unfinished": [], "red": [], "active": 1, "has_submit": False, "has_save_next": False, "is_correct": False, "current_page_questions": []}
    except Exception:
        return {"total": 0, "all": [], "all_green": False, "unfinished": [], "red": [], "active": 1, "has_submit": False, "has_save_next": False, "is_correct": False, "current_page_questions": []}


def navigate_to_question_number(driver, num):
    """Navigate to question num using exact DOM search matching get_pagination_overview."""
    before = get_pagination_overview(driver)
    before_active = before.get("active", -1)
    if before_active == num:
        return True

    try:
        clicked = driver.execute_script("""
        var targetNum = parseInt(arguments[0]);
        var pList = Array.from(document.querySelectorAll('button')).filter(b => {
            if (!b.offsetParent) return false;
            var txt = (b.innerText || '').trim();
            return /^[0-9]+$/.test(txt) && parseInt(txt) >= 1 && parseInt(txt) <= 100;
        });

        if (pList.length === 0) {
            var all = Array.from(document.querySelectorAll('*')).filter(e => {
                if (!e.offsetParent || e.children.length > 0) return false;
                var txt = (e.innerText || '').trim();
                return /^[0-9]+$/.test(txt) && parseInt(txt) >= 1 && parseInt(txt) <= 100;
            });
            pList = all.map(e => e.closest('button, .MuiButtonBase-root') || e).filter(Boolean);
        }

        var targetElem = null;
        for (var b of pList) {
            var txt = (b.innerText || '').trim();
            var match = txt.match(/[0-9]+/);
            if (match && parseInt(match[0]) === targetNum) {
                targetElem = b;
                break;
            }
        }

        if (!targetElem) return false;

        targetElem.scrollIntoView({block: 'center', inline: 'center'});
        
        // Dispatch full synthetic event sequence
        var rect = targetElem.getBoundingClientRect();
        var cx = rect.left + rect.width / 2;
        var cy = rect.top + rect.height / 2;
        var evTypes = ['pointerover', 'mouseover', 'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
        for (var evt of evTypes) {
            var e = new MouseEvent(evt, {bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy});
            targetElem.dispatchEvent(e);
        }

        // Also call native click
        if (typeof targetElem.click === 'function') {
            targetElem.click();
        }

        // Also check if inner element has click
        var inside = targetElem.querySelector('.bl-button__inside') || targetElem.firstElementChild;
        if (inside && typeof inside.click === 'function') {
            inside.click();
        }

        return true;
        """, num)

        if clicked:
            time.sleep(1.0)
            after = get_pagination_overview(driver)
            cur_active = after.get("active")
            cur_page_qs = after.get("current_page_questions", [])
            if cur_active == num or num in cur_page_qs:
                print(f"    [nav] Navigation to Q{num} successful (page contains {cur_page_qs or [cur_active]}).")
                return True
    except Exception as e:
        pass

    # Verification failed
    cur = get_pagination_overview(driver)
    print(f"    [nav] Navigation to Q{num} failed (active=Q{cur.get('active', '?')}).")
    return False


def submit_exercise(driver):
    """
    Submits the exercise:
    Clicks Submit button directly or navigates to last question,
    confirms the submission modal, and handles the summary/passed screen.
    For Listening exercises: clicks Save & Next sequentially to reveal Submit on Q10.
    """
    print("\n[*] Attempting to submit exercise...")

    def _try_click_submit():
        """Try to find and click a Submit button. Returns button text or None."""
        return driver.execute_script("""
        function clickWithEvents(elem) {
            var rect = elem.getBoundingClientRect();
            var cx = rect.left + rect.width / 2;
            var cy = rect.top + rect.height / 2;
            ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                var e = new MouseEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    clientX: cx,
                    clientY: cy
                });
                elem.dispatchEvent(e);
            });
            if (typeof elem.click === 'function') elem.click();
        }
        var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (['submit', 'finish', 'submit exercise'].includes(t)) {
                b.scrollIntoView({block: 'center'});
                clickWithEvents(b);
                return t;
            }
        }
        return null;
        """)

    def _try_click_save_next():
        """Try to click Save & Next button. Returns True if clicked."""
        return driver.execute_script("""
        function clickWithEvents(elem) {
            var rect = elem.getBoundingClientRect();
            var cx = rect.left + rect.width / 2;
            var cy = rect.top + rect.height / 2;
            ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                var e = new MouseEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    clientX: cx,
                    clientY: cy
                });
                elem.dispatchEvent(e);
            });
            if (typeof elem.click === 'function') elem.click();
        }
        var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
        // Priority 1: Save & Next
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (t.includes('save') && t.includes('next')) {
                b.scrollIntoView({block: 'center'});
                clickWithEvents(b);
                return true;
            }
        }
        // Priority 2: Standalone 'Save'
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (t === 'save') {
                b.scrollIntoView({block: 'center'});
                clickWithEvents(b);
                return true;
            }
        }
        return false;
        """)

    nav_fail_streak = 0
    for attempt in range(10):
        dismiss_tutorials_and_popups(driver)

        # 0. Check if confirmation dialog is already open
        is_dialog_present = driver.execute_script("""
        var txt = (document.body.innerText || '').toLowerCase();
        return txt.includes('sure you want to submit') || txt.includes('submit your answer');
        """)
        if is_dialog_present:
            print("[*] Confirmation modal already open! Clicking 'Yes'...")
            if confirm_submission_dialog(driver):
                time.sleep(0.3)
                handle_passed_or_summary_screen(driver)
                return True

        # 1. Try clicking Submit directly
        submitted = _try_click_submit()
        if submitted:
            print(f"[*] Clicked '{submitted}' button! Confirming...")
            time.sleep(0.3)
            if confirm_submission_dialog(driver):
                time.sleep(0.3)
                handle_passed_or_summary_screen(driver)
                return True
            else:
                print("[!] Submission rejected by LMS (wrong answers must be corrected). Returning to fix questions...")
                return False

        # 2. Submit not found â€” try sequential Save & Next to reach last question
        #    (Listening exercises only show Submit after reaching Q10 via Save & Next)
        pag = get_pagination_overview(driver)
        total_q = pag.get("total", 0) if pag else 0
        has_save_next = pag.get("has_save_next", False) if pag else False
        has_save = pag.get("has_save", False) if pag else False

        if has_save_next or has_save:
            print(f"[*] Submit not visible. Clicking 'Save/Save & Next' sequentially to reach Q{total_q}...")
            stuck_passes = 0
            last_active = get_pagination_overview(driver).get("active")
            # Bounded: the per-question walk belongs to step5, not here. This
            # spiral only tries to REVEAL a hidden Submit button.
            for seq_step in range(min(total_q + 2, 8)):
                clicked_sn = _try_click_save_next()
                if clicked_sn:
                    print(f"  -> Clicked Save & Next (step {seq_step + 1})")
                    time.sleep(0.4)
                    # After each Save & Next, check if Submit appeared
                    sub = _try_click_submit()
                    if sub:
                        print(f"[*] Submit appeared after sequential nav! Clicked '{sub}'")
                        time.sleep(0.3)
                        if confirm_submission_dialog(driver):
                            time.sleep(0.3)
                            handle_passed_or_summary_screen(driver)
                            return True
                    # If a few consecutive clicks change nothing, the button
                    # is not advancing (already saved / stuck) - stop hammering it.
                    cur_active = get_pagination_overview(driver).get("active")
                    if cur_active == last_active:
                        stuck_passes += 1
                    else:
                        stuck_passes = 0
                        last_active = cur_active
                    if stuck_passes >= 3:
                        print("[!] Save & Next is not advancing to new questions. Stopping.")
                        break
                else:
                    # No Save & Next â€” maybe Submit appeared or we're stuck
                    break
            # One more try for Submit after sequential nav
            time.sleep(0.3)
            sub = _try_click_submit()
            if sub:
                print(f"[*] Clicked '{sub}' after sequential navigation!")
                time.sleep(0.3)
                if confirm_submission_dialog(driver):
                    time.sleep(0.3)
                    handle_passed_or_summary_screen(driver)
                    return True
        elif total_q > 0:
            # No Save & Next available — try pagination to last question
            print(f"[*] Navigating to Q{total_q} via pagination...")
            if navigate_to_question_number(driver, total_q):
                nav_fail_streak = 0
            else:
                nav_fail_streak += 1
                if nav_fail_streak >= 3:
                    print("[!] Pagination navigation keeps failing. Stopping submit attempts.")
                    return False
            time.sleep(0.3)

        time.sleep(0.2)

    return False


def advance_question_or_submit(driver):
    time.sleep(0.3)

    # 1. ALWAYS check and click Next button FIRST (questions 1-9)
    clicked_next = driver.execute_script("""
    var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
    for (var b of btns) {
        if (!b.offsetParent || b.disabled) continue;
        var t = (b.innerText || '').trim().toLowerCase();
        if (t === 'next' || t.startsWith('next')) {
            b.scrollIntoView({block: 'center'});
            b.click();
            return true;
        }
    }
    return false;
    """)
    if clicked_next:
        print("[*] Clicked 'Next' button via JS.")
        time.sleep(0.5)
        return "next"

    # 2. Check for Next button via XPath
    next_btns = driver.find_elements(By.XPATH, 
        "//button[normalize-space(translate(., 'NEXT', 'next'))='next' and not(@disabled)]"
    )
    for nb in next_btns:
        try:
            if nb.is_displayed():
                print("[*] Clicking 'Next' button...")
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", nb)
                time.sleep(0.3)
                try:
                    nb.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", nb)
                time.sleep(0.5)
                return "next"
        except (StaleElementReferenceException, Exception):
            continue

    # 3. ONLY if Next is NOT present: Check for Submit / Finish button (last question / Question 10)
    submitted = driver.execute_script("""
    var btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
    for (var b of btns) {
        if (!b.offsetParent || b.disabled) continue;
        var t = (b.innerText || '').trim().toLowerCase();
        if (t === 'submit' || t === 'finish' || t === 'submit exercise') {
            b.scrollIntoView({block: 'center'});
            b.click();
            return t;
        }
    }
    return null;
    """)
    if submitted:
        print(f"[*] Clicked '{submitted}' button via JS! Checking confirmation modal...")
        time.sleep(0.8)
        if dismiss_error_modal(driver):
            print("[!] Submit blocked: All answers must be correct to submit!")
            return None

        driver.execute_script("""
        var btns = Array.from(document.querySelectorAll('.modal button, [role="dialog"] button, button'));
        for (var b of btns) {
            if (!b.offsetParent || b.disabled) continue;
            var t = (b.innerText || '').trim().toLowerCase();
            if (['submit', 'yes', 'confirm', 'ok'].includes(t)) {
                b.click();
                return true;
            }
        }
        return false;
        """)
        time.sleep(0.8)
        return "submitted"

    # 4. Check for Submit / Finish via XPath
    submit_btns = driver.find_elements(By.XPATH, 
        "//button[(normalize-space(translate(., 'SUBMIT', 'submit'))='submit' or "
        "normalize-space(translate(., 'FINISH', 'finish'))='finish') and not(@disabled)]"
    )
    for sb in submit_btns:
        try:
            if sb.is_displayed():
                print(f"[*] FOUND '{sb.text.strip()}' BUTTON! Submitting exercise...")
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", sb)
                time.sleep(0.5)
                try:
                    sb.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", sb)
                time.sleep(0.8)

                if dismiss_error_modal(driver):
                    print("[!] Submit blocked: All answers must be correct to submit!")
                    return None

                confirm_btns = driver.find_elements(By.XPATH, 
                    "//div[contains(@class, 'modal') or contains(@role, 'dialog') or contains(@class, 'popup')]"
                    "//button[contains(., 'Submit') or contains(., 'Yes') or contains(., 'Confirm') or contains(., 'OK')]"
                )
                for cb in confirm_btns:
                    if cb.is_displayed():
                        print("[*] Confirming submission modal...")
                        try:
                            cb.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", cb)
                        time.sleep(0.8)
                        break
                return "submitted"
        except (StaleElementReferenceException, Exception):
            continue

    return None


def solve_drag_and_drop_question(driver, q_num=0):
    time.sleep(1)

    if handle_passed_or_summary_screen(driver):
        return "submitted"

    MH = _ex_history(driver, "match")

    def find_blank():
        return driver.execute_script("""
        // This UI: the blank is an underlined <button> inside the sentence,
        // NOT a blank/drop/slot-classed element.
        var cands = Array.from(document.querySelectorAll("p button, span button"))
            .filter(b => b.offsetParent !== null &&
                !['check', 'next', 'skip', 'submit', 'start', 'continue'].includes((b.innerText || '').trim().toLowerCase()));
        if (cands.length) return cands[0];
        var olds = [
            "//span[contains(@class, 'blank') or contains(@class, 'drop') or contains(@class, 'droppable') or contains(@class, 'fill') or contains(@class, 'answer') or contains(@class, 'slot')]",
            "//div[contains(@class, 'blank') or contains(@class, 'drop') or contains(@class, 'droppable') or contains(@class, 'target') or contains(@class, 'slot')]"
        ];
        return null;
        """)

    def blank_word():
        try:
            return driver.execute_script("""
            var b = Array.from(document.querySelectorAll("p button, span button")).find(function(x){
                return x.offsetParent; });
            return b ? (b.innerText || '').trim() : '';
            """) or ""
        except Exception:
            return ""

    def chip_texts():
        out = driver.execute_script("""
        return Array.from(document.querySelectorAll('button[draggable="true"]'))
            .filter(b => b.offsetParent !== null && (b.innerText || '').trim())
            .map(b => (b.innerText || '').trim());
        """) or []
        if out:
            return out
        # fallback: old selectors
        chip_selectors = [
            "//div[contains(@class, 'chips') or contains(@class, 'options') or contains(@class, 'drag')]//*[contains(@class, 'chip') or contains(@class, 'item') or @draggable='true']",
            "//*[@draggable='true']",
            "//div[contains(@class, 'answers')]//button"
        ]
        from selenium.webdriver.common.by import By as _By
        for sel in chip_selectors:
            found = driver.find_elements(_By.XPATH, sel)
            valid = [c.text.strip() for c in found
                     if c.is_displayed() and c.text.strip() and not c.text.strip().isdigit()
                     and c.text.strip().lower() not in ['skip', 'check', 'next', 'submit', 'cancel', 'start', 'continue']]
            if valid:
                return valid
        return []

    def place_word(word):
        """Click chip then blank (native clicks). Returns blank text after."""
        driver.execute_script("""
        var want = arguments[0].toLowerCase();
        var chip = Array.from(document.querySelectorAll('button[draggable="true"], [class*="chip"]')).find(function(x){
            return x.offsetParent && ((x.innerText || '').trim().toLowerCase() === want); });
        var blank = Array.from(document.querySelectorAll('p button, span button')).find(function(x){
            return x.offsetParent; });
        if (chip) { chip.scrollIntoView({block: 'center'}); chip.click(); }
        if (blank) { blank.scrollIntoView({block: 'center'}); blank.click(); }
        """, word)
        time.sleep(0.6)
        return blank_word()

    def feedback():
        try:
            t = (driver.execute_script("return (document.body.innerText || '')") or "").lower()
            if "incorrect" in t or "sorry" in t and "incorrect" in t:
                return "incorrect"
            if "correct!" in t:
                return "correct"
        except Exception:
            pass
        return None

    sentence = get_current_sentence(driver)
    if sentence:
        print(f"\n[Q] Drag & Drop Sentence: \"{sentence}\"")

    tried = list(MH.get(q_num, []))
    for round_i in range(4):
        texts = chip_texts()
        if not texts:
            return False
        print(f"[*] Available Options: {texts}")
        avail = [c for c in texts if c not in tried] or texts
        # ask_gemini_ai tries Gemini, then OpenRouter, then cycles - no
        # caller short-circuit (a wrong bypass once hid OpenRouter).
        ai_choice = ask_gemini_ai(sentence, avail)
        if ai_choice and ai_choice in avail:
            print(f"[[AI] AI Choice]: '{ai_choice}'")
            word = ai_choice
        elif ai_choice:
            print(f"[[AI] AI Pick]: '{ai_choice}'")
            word = ai_choice if ai_choice in texts else avail[0]
        else:
            word = avail[0]
            print(f"[*] QUOTA-DEAD match pick: '{word}'")
        print(f"  -> Placing option: '{word}'")
        got = place_word(word)
        print(f"  -> Blank now shows: '{got}'")
        if word not in tried:
            tried.append(word)
            MH[q_num] = tried
            _save_attempt_store()
        if got.lower() != word.lower():
            print(f"[!] Drop did not stick (blank shows '{got}'). Retrying placement...")
            got = place_word(word)
            if got.lower() != word.lower():
                print("[!] Placement failed twice; moving on.")
                break

        click_check_button(driver)
        time.sleep(1.2)
        fb = feedback()
        if fb == "correct":
            print("[+] Match answer CORRECT!")
            break
        if fb == "incorrect":
            print(f"[-] '{word}' marked INCORRECT, trying next option...")
            time.sleep(0.3)
            continue
        print("[*] No instant feedback; accepting placement.")
        break

    res = advance_question_or_submit(driver)
    return res if res else True


def solve_text_input_question(driver):
    """
    Solves fill-in-the-blank questions where the student types text into an <input> field.
    (e.g., 'In our company, new strategies ________ (develop) by the marketing team...')
    Blank is rendered as an underline button; clicking it spawns a floating <input>.
    """
    blank_btns = driver.execute_script("""
    var btns = Array.from(document.querySelectorAll("p button, span button, button[style*='border-style'], button[style*='border-bottom']"));
    return btns.filter(b => b.offsetParent !== null && !['check', 'next', 'skip', 'submit', 'start', 'continue'].includes((b.innerText || '').trim().toLowerCase()));
    """)
    visible_inputs = driver.find_elements(By.XPATH, "//input[not(@type='hidden') and not(@disabled)]")
    visible_inputs = [i for i in visible_inputs if i.is_displayed()]

    if not blank_btns and not visible_inputs:
        return False

    sentence = get_current_sentence(driver)
    if not sentence:
        sentence = driver.execute_script("""
        var p = document.querySelector("p button, span button")?.closest("p, div");
        return p ? (p.innerText || '').trim() : '';
        """)

    # Extract wrong answer previously typed into input or underline button
    prev_typed_val = driver.execute_script("""
    var inp = document.querySelector("input:not([type='hidden'])");
    if (inp && inp.value && inp.value.trim()) return inp.value.trim();
    var b = document.querySelector("p button, span button");
    if (b) {
        var t = (b.innerText || '').trim();
        if (t && t !== '_______' && !t.includes('(')) return t;
    }
    return null;
    """)

    # Extract hint text if previously answered incorrectly
    hint_info = driver.execute_script("""
    var txt = (document.body.innerText || '');
    if (txt.toLowerCase().includes('incorrect')) {
        var m = txt.match(/Incorrect:\\s*([^\\n]+)/i) || txt.match(/Hint:\\s*([^\\n]+)/i);
        if (m) return m[1].trim();
        return txt;
    }
    return null;
    """)

    print(f"\n[Q] Fill-in-the-Blank Typing Question: \"{sentence}\"")
    if prev_typed_val:
        print(f"[*] Previously typed wrong answer: '{prev_typed_val}'. Blacklisting...")
    if hint_info:
        print(f"[*] Extracting LMS Feedback Hint: \"{hint_info}\"")

    # Every answer ever typed into THIS question (persisted), not just the last one,
    # so a stuck gap rotates through fresh candidates instead of re-asking for the
    # same rejected answer on every loop.
    hist = _ex_history(driver, "fill_blank")
    q_key = str(re.sub(r"\W+", "", (sentence or ""))[:60])
    tried = list((hist.get(q_key) or {}).get("tried", []))

    ai_answer = ask_gemini_fill_blank(sentence, wrong_answer=prev_typed_val,
                                      hint=hint_info, tried=tried)
    if not ai_answer or (prev_typed_val and ai_answer.lower() == prev_typed_val.lower()):
        if hint_info and "continuous" in hint_info.lower():
            ai_answer = "are being addressed"
        else:
            ai_answer = "are being addressed" if prev_typed_val == "are addressed" else "are addressed"

    # The LMS hint explicitly demands the continuous aspect but the model still
    # returned a non-continuous form (e.g. 'are addressed'). Never submit that -
    # force one strongly-worded retry instead of a known-bad answer.
    if (hint_info and "continuous" in hint_info.lower()
            and ai_answer and "being" not in ai_answer.lower()):
        print("[*] Hint demands continuous aspect but answer lacks 'being'. Re-asking AI...")
        retry = ask_gemini_fill_blank(
            sentence + " [The LMS feedback says the CONTINUOUS aspect is required. "
            "Use present continuous passive: are being + past participle.]",
            wrong_answer=ai_answer, hint=hint_info)
        if retry and "being" in retry.lower():
            ai_answer = retry
            print(f"[*] Retry fixed the aspect: '{ai_answer}'")
        else:
            ai_answer = "are being addressed"
            print(f"[*] Retry still non-continuous. Falling back to '{ai_answer}'")
    print(f"[[AI] AI Answer]: '{ai_answer}'")

    # Build the full candidate ladder. The Check button is an authoritative
    # oracle, so rotate through alternatives in-place rather than re-navigating.
    wants_pv = _wants_phrasal_verb(sentence, hint_info)
    cands = [ai_answer]
    if wants_pv:
        cands += _phrasal_candidates(sentence)
    if hint_info and "continuous" in hint_info.lower():
        cands += ["are being addressed", "is being addressed", "are being given"]
    cands = _dedupe_candidates(cands, tried + ([prev_typed_val] if prev_typed_val else []))
    if not cands:
        cands = [ai_answer] if ai_answer else []
    print(f"[*] Candidate ladder ({len(cands)}): {cands[:8]}")

    for cand in cands[:8]:
        # If blank button exists, click it to spawn the floating input
        driver.execute_script("""
        var btns = Array.from(document.querySelectorAll("p button, span button, button[style*='border-style'], button[style*='border-bottom']"));
        var b = btns.find(b => b.offsetParent !== null && !['check', 'next', 'skip', 'submit', 'start', 'continue'].includes((b.innerText || '').trim().toLowerCase()));
        if (b) { b.scrollIntoView({block: 'center'}); b.click(); }
        """)
        time.sleep(0.4)

        typed = False
        for attempt in range(6):
            inputs = driver.find_elements(By.XPATH, "//input[not(@type='hidden') and not(@disabled)]")
            vis = [i for i in inputs if i.is_displayed()]
            if vis:
                target_inp = vis[0]
                try:
                    driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].focus();", target_inp)
                    time.sleep(0.2)
                    target_inp.clear()
                    target_inp.send_keys(cand)
                    target_inp.send_keys(Keys.ENTER)
                    typed = True
                    time.sleep(0.5)
                    break
                except Exception:
                    pass
            time.sleep(0.3)

        if not typed:
            print("[!] Could not type into blank input.")
            return False

        click_check_button(driver)
        time.sleep(1.5)
        fb = check_answer_feedback(driver)

        tried.append(cand)
        hist.setdefault(q_key, {})["tried"] = tried[-25:]
        _save_attempt_store()

        if fb == "correct":
            print(f"[+] Fill-in-the-blank CORRECT with '{cand}'.")
            res = advance_question_or_submit(driver)
            return res if res else True
        print(f"[-] '{cand}' -> {fb}. Trying next candidate...")

    print("[!] All fill-in-the-blank candidates exhausted for this question.")
    return False

def solve_error_identification_question(driver, q_num=0, is_retry=False):
    """
    Solves 'Choose one word in this sentence marked A, B, C, D or E that is grammatically incorrect!'
    Detects clickable pills embedded inside the sentence.
    Tried letters persist per exercise so retries never repeat across runs.
    """
    pills = driver.execute_script("""
    var elements = Array.from(document.querySelectorAll("button, div, span, label"));
    var choices = [];
    for (var el of elements) {
        if (!el.offsetParent) continue;
        var t = (el.innerText || '').trim();
        // Match options starting with A-E badge
        if (/^[A-F]\\s*(\\||\\n|\\s)\\s*\\w+/.test(t) || /^[A-F]$/.test(t)) {
            if (el.closest("[class*='pagination']")) continue;
            // Drop container elements that hold multiple marked badges (e.g. the entire sentence container)
            var badgeMatches = t.match(/\\b[A-F]\\b/g) || [];
            if (badgeMatches.length > 2) continue;
            choices.push(el);
        }
    }
    return choices;
    """)

    if not pills or len(pills) < 2:
        return False

    sentence = get_current_sentence(driver)
    choice_texts = [p.text.strip() for p in pills if p.text.strip()]
    unique_choices = []
    for c in choice_texts:
        if c not in unique_choices:
            unique_choices.append(c)

    if len(unique_choices) < 2:
        return False

    wrong_choices = []
    # If in retry mode or incorrect prompt showing, detect currently selected option and blacklist it
    prev_wrong = driver.execute_script("""
    var pageText = (document.body.innerText || '').toLowerCase();
    var isIncorrect = pageText.includes('incorrect!') || pageText.includes('sorry, the response is incorrect');
    if (!isIncorrect) return null;
    var all = Array.from(document.querySelectorAll('button, div, span, label'));
    for (var el of all) {
        if (!el.offsetParent) continue;
        if (el.closest("[class*='pagination']")) continue;
        var s = window.getComputedStyle(el);
        var bg = s.backgroundColor || '';
        if (bg.includes('18, 163, 174') || el.classList.contains('Mui-selected') || el.getAttribute('aria-checked') === 'true') {
            return (el.innerText || '').trim();
        }
    }
    return null;
    """)
    if prev_wrong:
        print(f"[*] Error Identification question was previously answered INCORRECTLY with: '{prev_wrong}'. Blacklisting...")
        wrong_choices.append(prev_wrong)

    # Persisted tried letters (this exercise): never repeat across runs.
    EH = _ex_history(driver, "errorid")
    tried_letters = list(EH.get(q_num, []))
    if prev_wrong:
        _m0 = re.search(r'\b([A-F])\b', prev_wrong)
        if _m0 and _m0.group(1).upper() not in tried_letters:
            tried_letters.append(_m0.group(1).upper())
    if tried_letters:
        print(f"[*] Already tried on Q{q_num}: {tried_letters}")
        wrong_choices.extend([t for t in tried_letters
                              if t not in [str(w) for w in wrong_choices]])

    print(f"\n[Q] Error Identification Question: \"{sentence}\"")
    print(f"[*] Choices: {unique_choices}")

    ai_pick = ask_gemini_error_identification(sentence, unique_choices, wrong_choices=wrong_choices, driver=driver)
    print(f"[[AI] AI Error Choice]: '{ai_pick}'")

    # Hard guard: never resubmit a tried letter (the model sometimes repeats
    # despite the blacklist).
    _ml = re.search(r'\b([A-F])\b', ai_pick or "")
    _mletter = _ml.group(1).upper() if _ml else None
    if _mletter and _mletter in tried_letters:
        _avail = []
        for _c in unique_choices:
            _mm = re.match(r'^([A-F])\b', _c.strip())
            if _mm and _mm.group(1).upper() not in _avail:
                _avail.append(_mm.group(1).upper())
        _nxt = next((L for L in _avail if L not in tried_letters), None)
        if _nxt:
            print(f"[*] Model repeated tried '{_mletter}' -> forcing '{_nxt}'")
            ai_pick = _nxt
            _mletter = _nxt
    if _mletter and _mletter not in EH.setdefault(q_num, []):
        EH[q_num].append(_mletter)
        _save_attempt_store()

    target_elem = pills[0]
    if ai_pick:
        # Check if pick specifies a letter (bare 'A' or 'A | word')
        _ml_pick = re.match(r'^([A-F])\b', (ai_pick or "").strip().upper())
        if _ml_pick:
            let = _ml_pick.group(1)
            # Find the pill whose leading badge matches this letter
            for p in pills:
                if re.match(r'^' + let + r'\b', p.text.strip().upper()):
                    target_elem = p
                    break
        else:
            for p in pills:
                if ai_pick.lower() in p.text.strip().lower():
                    target_elem = p
                    break

    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", target_elem)
        time.sleep(0.3)
        target_elem.click()
    except Exception:
        driver.execute_script("arguments[0].click();", target_elem)
    time.sleep(0.5)

    click_check_button(driver)
    time.sleep(1.2)

    res = advance_question_or_submit(driver)
    return res if res else True


AUDIO_QUESTION_HISTORY = {}
# Per-question attempted picks for multiple-choice (single + multi-group).
# Save&Next exercises give NO instant feedback, so without this the AI returns
# the identical pick every attempt and the script loops forever on wrong answers.
# Key: q_num -> list of picked combos, e.g. ['A, D, A, C, A'] or ['B'].
MCQ_ATTEMPT_HISTORY = {}
# Per-sub-question letter variations already tried on grouped reading pages.
# Key: q_num -> list of letters already submitted for that sub-question.
GROUPED_ATTEMPT_HISTORY = {}

# Disk-backed attempt store. In-memory histories reset on every fresh process,
# so retries across runs repeated the same letters forever. Keyed by exercise
# URL so different activities never pollute each other:
#   {exercise_url: {"grouped": {qnum: [letters]}, "mcq": {qnum: [combos]}}}
ATTEMPT_HISTORY_FILE = os.path.join(
    os.path.dirname(PERSISTENT_PROFILE_DIR), "attempt_history.json")

def _load_attempt_store():
    try:
        with open(ATTEMPT_HISTORY_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_attempt_store():
    try:
        with open(ATTEMPT_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(ATTEMPT_STORE, f)
    except Exception as e:
        print(f"[!] Could not persist attempt history: {e}")


ATTEMPT_STORE = _load_attempt_store()

# Set by step4 when it clicks a fresh 'Start Attempt N' (vs 'Continue' into an
# in-progress attempt). step5 consumes it to reset tried-lists for that URL.
LAST_NEW_ATTEMPT = False

# Content URLs already seen completed (video loops back to a list that keeps
# offering it). Module-level so the count survives across loop iterations.
_video_done_repeats = {}


def _ex_history(driver, name):
    """Per-exercise attempt dict for this run, backed by ATTEMPT_STORE."""
    try:
        key = (driver.current_url or "").split("?")[0] or "default"
    except Exception:
        key = "default"
    ex = ATTEMPT_STORE.setdefault(key, {})
    d = ex.setdefault(name, {})
    # JSON round-trips turn int question numbers into strings; normalize so
    # lookups with int q_num hit across separate runs.
    for k in list(d.keys()):
        if isinstance(k, str) and k.isdigit() and int(k) not in d:
            d[int(k)] = d.pop(k)
    return d

def is_audio_question(driver):
    """Detects if current question is an audio/listening question."""
    try:
        return driver.execute_script("""
        var hasAudioTag = document.querySelectorAll('audio, [class*="audio"], [class*="player"]').length > 0;
        var pageText = (document.body.innerText || '').toLowerCase();
        var hasAudioText = pageText.includes('listen to the') || pageText.includes('according to the audio') || 
                           pageText.includes('according to the conversation') || pageText.includes('audio and answer') ||
                           pageText.includes('monolog');
        return hasAudioTag || hasAudioText;
        """)
    except Exception:
        return False

def extract_and_analyze_audio(driver, prompt_text, choices, is_retry=False, wrong_letters=None):
    """
    Extracts the audio URL from the DOM, downloads the audio file,
    and passes it directly to Gemini for multimodal audio analysis.
    """
    if not ai_client:
        return None

    try:
        audio_url = driver.execute_script("""
        // Check React internal component props/state for audioUrl
        function findReactAudio(el) {
            for (var key in el) {
                if (key.startsWith('__reactFiber') || key.startsWith('__reactInternalInstance') || key.startsWith('__reactProps')) {
                    var fiber = el[key];
                    var q = [fiber];
                    var visited = 0;
                    while (q.length > 0 && visited < 50) {
                        visited++;
                        var curr = q.shift();
                        if (!curr) continue;
                        var memo = curr.memoizedProps || curr.pendingProps || curr.props;
                        if (memo) {
                            for (var p in memo) {
                                var val = memo[p];
                                if (typeof val === 'string' && (val.includes('.mp3') || val.includes('.wav') || val.includes('stblresourcesprod') || val.includes('blob.core.windows.net'))) {
                                    return val;
                                }
                            }
                        }
                        if (curr.return) q.push(curr.return);
                        if (curr.child) q.push(curr.child);
                        if (curr.sibling) q.push(curr.sibling);
                    }
                }
            }
            return null;
        }

        // Try extracting from React player container
        var playerContainers = Array.from(document.querySelectorAll('.MuiSlider-root, [class*="slider"], svg path[d*="M21.1631"]'));
        for (var pc of playerContainers) {
            var url = findReactAudio(pc) || findReactAudio(pc.closest('div'));
            if (url) return url;
        }

        // 0. Intercept from browser network resource timings
        var perfEntries = window.performance.getEntriesByType('resource');
        for (var i = perfEntries.length - 1; i >= 0; i--) {
            var name = perfEntries[i].name || '';
            if (name.includes('stblresourcesprod') || name.includes('.mp3') || name.includes('.wav') || name.includes('.ogg') || name.includes('blob.core.windows.net') || name.includes('assessment-service')) {
                return name;
            }
        }

        // 1. If not yet loaded in network, click the play button to trigger the audio load!
        var playBtn = document.querySelector('svg path[d*="M21.1631"]');
        if (playBtn) {
            var btn = playBtn.closest('button');
            if (btn) btn.click();
        }

        // Check entries again after click
        perfEntries = window.performance.getEntriesByType('resource');
        for (var i = perfEntries.length - 1; i >= 0; i--) {
            var name = perfEntries[i].name || '';
            if (name.includes('stblresourcesprod') || name.includes('.mp3') || name.includes('.wav') || name.includes('.ogg') || name.includes('blob.core.windows.net') || name.includes('assessment-service')) {
                return name;
            }
        }

        // 2. Direct audio/source tags
        var audioTags = Array.from(document.querySelectorAll('audio, audio source'));
        for (var a of audioTags) {
            var url = a.src || a.currentSrc || a.getAttribute('src');
            if (url) return url;
        }

        // 3. Play/audio buttons or components with data attributes
        var elems = Array.from(document.querySelectorAll('[data-src], [data-url], [data-audio], [class*="audio"], [class*="player"], button, div, span'));
        for (var el of elems) {
            var ds = el.getAttribute('data-src') || el.getAttribute('data-url') || el.getAttribute('data-audio') || el.getAttribute('src') || '';
            if (ds && (ds.includes('.mp3') || ds.includes('.wav') || ds.includes('audio') || ds.includes('stream') || ds.includes('blob:') || ds.includes('stblresourcesprod'))) {
                return ds;
            }
        }

        return null;
        """)

        if not audio_url:
            # Wait 1s in case play button triggered async network fetch
            time.sleep(1.0)
            audio_url = driver.execute_script("""
            var perfEntries = window.performance.getEntriesByType('resource');
            for (var i = perfEntries.length - 1; i >= 0; i--) {
                var name = perfEntries[i].name || '';
                if (name.includes('stblresourcesprod') || name.includes('.mp3') || name.includes('.wav') || name.includes('.ogg') || name.includes('blob.core.windows.net') || name.includes('assessment-service')) {
                    return name;
                }
            }
            return null;
            """)

        if not audio_url:
            print("[!] No direct audio URL found in DOM.")
            return None

        # Check if already analyzed this audio for this specific question/choices
        first_opt = (choices[0] if choices else '')[:25]
        cache_key = f"{audio_url.split('?')[0]}_{prompt_text.strip()[:30]}_{first_opt}"
        if not is_retry and cache_key in AUDIO_AI_CACHE:
            cached_ans = AUDIO_AI_CACHE[cache_key]
            print(f"[*] [CACHE HIT] Using cached AI audio answer: '{cached_ans}'")
            return cached_ans

        if is_retry:
            print(f"[*] [RETRY MODE] Question previously marked INCORRECT. Bypassing cache to re-analyze audio carefully...")

        print(f"[*] Found Audio URL: {audio_url}")

        # Handle relative URLs
        if audio_url.startswith('/'):
            base_url = "/".join(driver.current_url.split('/')[:3])
            audio_url = base_url + audio_url

        # Download audio using session cookies
        import requests
        session_cookies = {c['name']: c['value'] for c in driver.get_cookies()}
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
            "Referer": driver.current_url
        }

        # Download audio using session cookies (cached by URL: one lecture mp3
        # serves several questions, so never download the same file twice).
        audio_cache_path = os.path.join(
            os.path.dirname(__file__),
            "temp_listening_" + re.sub(r'[^a-zA-Z0-9]', '', audio_url.split('?')[0][-24:]) + ".mp3")
        if os.path.isfile(audio_cache_path) and os.path.getsize(audio_cache_path) > 500:
            print(f"[+] Reusing cached audio ({os.path.getsize(audio_cache_path)} bytes).")
            temp_audio_path = audio_cache_path
        else:
            res = requests.get(audio_url, cookies=session_cookies, headers=headers, timeout=10)
            if res.status_code != 200 or len(res.content) < 500:
                print(f"[!] Failed to download audio. Status: {res.status_code}, Size: {len(res.content)} bytes")
                return None
            temp_audio_path = audio_cache_path
            with open(temp_audio_path, "wb") as f:
                f.write(res.content)
            print(f"[+] Audio downloaded successfully ({len(res.content)} bytes).")

        # Upload file to Gemini API
        print("[*] Sending audio to Gemini for Multimodal Audio Analysis...")
        uploaded_file = ai_client.files.upload(file=temp_audio_path)
        
        # Partition choices into groups (each starting with 'A')
        parsed_groups = []
        curr = []
        for c in choices:
            c_str = str(c).strip()
            # If starts with A (or "A\n" or "A.") and we already have options in curr, start new group
            if re.match(r'^A\b', c_str) and len(curr) >= 2:
                parsed_groups.append(curr)
                curr = []
            curr.append(c_str)
        if curr:
            parsed_groups.append(curr)

        retry_notice = ""
        if is_retry:
            prev_ans = AUDIO_AI_CACHE.get(cache_key, "")
            rej_set = AUDIO_AI_REJECTED.setdefault(cache_key, set())
            if prev_ans:
                rej_set.add(prev_ans)
            rej_list_str = ", ".join([f"'{a}'" for a in rej_set])
            retry_notice = (
                f"\nCRITICAL WARNING: The following previous answer combination(s) were marked INCORRECT by the LMS: [{rej_list_str}]!\n"
                f"DO NOT RETURN ANY OF THOSE COMBINATIONS. They are 100% WRONG!\n"
                f"Re-listen to the audio with extreme precision, verify the exact facts/words spoken, "
                f"and choose an ALTERNATIVE combination of options for each question.\n\n"
            )

        wrong_letter_notice = ""
        if wrong_letters:
            wrong_letter_notice = (
                f"\nCRITICAL: Option(s) {', '.join(wrong_letters)} were already submitted for this "
                f"question and the LMS marked them INCORRECT. They are 100% WRONG - do NOT answer "
                f"with any of them. Choose a different option.\n"
            )

        if len(parsed_groups) > 1:
            formatted_groups = []
            for i, g in enumerate(parsed_groups, 1):
                formatted_groups.append(f"Question {i}:\n" + "\n".join(g))
            
            prompt = (
                f"Listen to this audio carefully.\n"
                f"Instruction: {prompt_text}\n\n"
                f"{retry_notice}"
                f"Here are {len(parsed_groups)} distinct questions based on this audio:\n"
                + "\n\n".join(formatted_groups) + "\n\n"
                f"Task: Choose the single correct option for EACH of the {len(parsed_groups)} questions.\n"
                f"CRITICAL: Respond ONLY with the list of uppercase option letters for each question in order, separated by commas. Example: 'A, C, B, E, D'."
            )
        else:
            prompt = (
                f"Listen to this audio carefully.\n"
                f"Question / Instruction: {prompt_text}\n"
                f"{retry_notice}"
                f"{wrong_letter_notice}"
                f"Multiple-Choice Options:\n" + "\n".join(choices) + "\n\n"
                f"Task: Choose the single correct option based on the audio.\n"
                f"CRITICAL: Respond ONLY with the single uppercase option letter (A, B, C, D, or E) followed by the choice text. Example: 'B: A new science fiction movie'."
            )

        response = None
        seen_models = []
        for m_name in live_models(GEMINI_FALLBACKS):
            if m_name in seen_models:
                continue
            seen_models.append(m_name)
            try:
                response = ai_client.models.generate_content(
                    model=m_name,
                    contents=[uploaded_file, prompt]
                )
                if response and response.text:
                    break
            except Exception as me:
                msg = str(me)
                print(f"[!] Model {m_name} failed: {msg[:120]}")
                _note_quota_error(msg, m_name)
                continue

        if not response or not response.text:
            print("[!] All Gemini audio models failed.")
            # Last resort before systematic cycling: HF whisper-large-v3.
            print("[*] Trying HF whisper-large-v3 transcription...")
            _hf = hf_transcribe(temp_audio_path)
            if _hf:
                print(f"[[HF transcript]]: '{_hf[:150]}'")
                # Map the transcript onto the answer choices via text model.
                _map_prompt = (
                    f"Audio transcript:\n\"{_hf}\"\n\n"
                    f"Question / Instruction: {prompt_text}\n\n"
                    f"Available options:\n" + "\n".join(choices) + "\n\n"
                    f"Task: Choose the single option BEST supported by the transcript.\n"
                    f"CRITICAL: Respond ONLY with the single uppercase option letter (A, B, C, D, or E)."
                )
                _mapped = ask_openrouter(_map_prompt)
                if _mapped:
                    _m2 = re.search(r'\b([A-F])\b', _mapped)
                    if _m2:
                        _ans = _m2.group(1).upper()
                        print(f"[[HF+OR mapped answer]]: '{_ans}'")
                        AUDIO_AI_CACHE[cache_key] = _ans
                        return _ans
                AUDIO_AI_CACHE[cache_key] = _hf
                return _hf
            return None

        # NOTE: temp_audio_path is a persistent per-URL cache (see above) - do NOT delete.

        answer_text = response.text.strip()
        AUDIO_AI_CACHE[cache_key] = answer_text
        print(f"[[AI Audio Model Answer]]: '{answer_text}'")
        return answer_text

    except Exception as e:
        print(f"[!] Audio analysis error: {e}")
        return None

def get_grouped_questions(driver):
    """
    Returns the sub-questions rendered on the CURRENT page as a list of groups.
    Grouped reading pages show several questions at once, each inside a
    '.jss20' / '[class*="bl-m-xl-v"]' block with its own "N." label.

    Returns: [{'num': int, 'question': str, 'options': [{'letter','text'}], 'selected': 'A'|None}, ...]
    """
    for _ in range(6):
        try:
            data = driver.execute_script("""
            // Prefer '.jss20' (the real per-question block). The looser
            // '[class*="bl-m-xl-v"]' selector also matches the outer wrapper that
            // contains every question, which would produce a phantom duplicate group.
            var blocks = Array.from(document.querySelectorAll('.jss20'))
                .filter(function(b) { return b.offsetParent !== null; });
        if (blocks.length === 0) {
            blocks = Array.from(document.querySelectorAll('[class*="bl-m-xl-v"]'))
                .filter(function(b) { return b.offsetParent !== null; });
        }
        var out = [];

        blocks.forEach(function(blk) {
            // Ignore wrappers: a real question block holds its own options and does
            // not contain another numbered question block.
            if (blk.querySelector('.jss20')) return;

            // Question number: first <p> whose text is exactly "N."
            var num = null;
            var pEls = Array.from(blk.querySelectorAll('p'));
            for (var pe of pEls) {
                var m = (pe.innerText || '').trim().match(/^(\\d+)\\.$/);
                if (m) { num = parseInt(m[1]); break; }
            }
            if (num === null) return;

            // Question text: the .bl-rtf paragraph that is not a bare "N."
            var question = '';
            var rtf = blk.querySelector('.bl-rtf') || blk.querySelector('div > p.ql-align-justify');
            if (rtf) question = (rtf.innerText || '').trim();

            // Options: buttons carrying an A-E badge paragraph
            var options = [];
            Array.from(blk.querySelectorAll('button')).forEach(function(b) {
                var badge = Array.from(b.querySelectorAll('p')).find(function(p) {
                    return /^[A-F]$/.test((p.innerText || '').trim());
                });
                if (!badge) return;
                var letter = (badge.innerText || '').trim().toUpperCase();
                var txt = (b.innerText || '').trim();
                // Strip the leading letter badge from the option body
                txt = txt.replace(new RegExp('^' + letter + '\\\\s*'), '').trim();
                var selected = null;
                var cls = String(b.className || '');
                var inner = b.querySelector('.bl-p-s') || b;
                if (/Mui-selected|selected/i.test(cls) ||
                    /Mui-selected|selected/i.test(String(inner.className || ''))) {
                    selected = letter;
                }
                options.push({letter: letter, text: txt, selected: selected});
            });

            if (options.length < 2) return;
            // All option buttons disabled => this sub-question is already locked
            // in (answered). Track it so we never overwrite a good answer.
            var allDisabled = Array.from(blk.querySelectorAll('button')).every(function(b) {
                return b.disabled === true;
            });
            out.push({num: num, question: question, options: options, locked: allDisabled});
        });

        out.sort(function(a, b) { return a.num - b.num; });
        return out;
            """)
            if data:
                return data
        except Exception as e:
            print(f"[!] get_grouped_questions failed: {e}")
            return []
        time.sleep(0.8)
    return []


def get_page_passage(driver):
    """Extracts the shared reading passage text shown above grouped questions."""
    try:
        return driver.execute_script("""
        // The passage and the question blocks share a common ancestor. Clone it,
        // drop the question blocks and the pagination row, and read what remains.
        var blocks = Array.from(document.querySelectorAll('.jss20'))
            .filter(function(b) { return b.offsetParent !== null && !b.querySelector('.jss20'); });
        if (blocks.length === 0) return '';

        // Walk up from the first block's parent and take the DEEPEST ancestor that
        // contains every question block AND has extra text beyond the blocks
        // themselves. That extra text is the shared reading passage.
        var blocksTextLen = blocks.reduce(function(s, b) {
            return s + (b.innerText || '').length;
        }, 0);

        var node = null;
        var n = blocks[0].parentElement;
        while (n && n !== document.body) {
            var containsAll = blocks.every(function(b) { return n.contains(b); });
            if (containsAll && (n.innerText || '').length > blocksTextLen + 50) { node = n; break; }
            n = n.parentElement;
        }
        if (!node) return '';

        var clone = node.cloneNode(true);
        Array.from(clone.querySelectorAll('.jss20')).forEach(function(b) { b.remove(); });
        Array.from(clone.querySelectorAll("[class*='pagination'], header, nav")).forEach(function(b) { b.remove(); });
        // Drop leaf elements that are just a bare number (pagination leftovers).
        Array.from(clone.querySelectorAll('p, div, span')).forEach(function(e) {
            if (e.children.length === 0 && /^\\s*\\d+\\s*$/.test(e.innerText || '')) e.remove();
        });

        var t = (clone.innerText || '').replace(/\\n{3,}/g, '\\n\\n').trim();
        return t.slice(0, 12000);
        """) or ''
    except Exception:
        return ''


def ask_gemini_grouped(passage, groups, wrong_map=None):
    """
    Asks Gemini to answer every sub-question on a grouped page.
    wrong_map: {q_num: [previously wrong letters]} to force different answers.
    Returns: {q_num: letter} or {} on failure.
    """
    if not ai_client or not groups:
        return {}

    lines = []
    for g in groups:
        opts = "\n".join(f"   {o['letter']}. {o['text']}" for o in g['options'])
        lines.append(f"Question {g['num']}: {g['question']}\n{opts}")
    body = "\n\n".join(lines)

    hint = ""
    if wrong_map:
        bad = "; ".join(
            f"Q{k} (already tried {'/'.join(v)}, all wrong)" for k, v in wrong_map.items() if v)
        if bad:
            hint = (
                "\n\nCRITICAL: The following answers were already submitted and are WRONG. "
                f"You MUST choose a DIFFERENT option for each of them: {bad}\n"
            )

    prompt = (
        "You are an English reading-comprehension expert.\n\n"
        f"PASSAGE:\n\"{passage}\"\n\n"
        f"QUESTIONS AND OPTIONS:\n{body}\n{hint}\n"
        f"Answer ALL {len(groups)} questions. "
        "Respond ONLY with one line of the form 'NUM:LETTER' pairs, e.g. '1:A 9:C 12:B 13:D 14:E'. "
        "No explanations."
    )

    for model_name in live_models(GEMINI_FALLBACKS):
        try:
            resp = ai_client.models.generate_content(model=model_name, contents=[prompt])
            raw = (resp.text or "").strip()
            result = _parse_grouped_raw(raw, groups)
            if len(result) == len(groups):
                return result
            if result:
                return result
        except Exception as me:
            _note_quota_error(me, model_name)
            continue
    # All Gemini models failed: try OpenRouter with the same prompt.
    or_raw = ask_openrouter(prompt)
    if or_raw:
        result = _parse_grouped_raw(or_raw.strip(), groups)
        if result:
            return result
    return {}


def _parse_grouped_raw(raw, groups):
    """Shared Gemini/OpenRouter response parser for grouped pages."""
    result = {}
    for m in re.finditer(r'(\d+)\s*[:\-]?\s*([A-F])\b', raw):
        qn, letter = int(m.group(1)), m.group(2).upper()
        valid = {o['letter'] for o in next((g['options'] for g in groups if g['num'] == qn), [])}
        if valid and letter in valid:
            result[qn] = letter
    return result


def click_grouped_answers(driver, picks):
    """Clicks the chosen option letter inside each sub-question block."""
    return driver.execute_script("""
    function clickWithEvents(elem) {
        if (!elem) return;
        var rect = elem.getBoundingClientRect();
        var cx = rect.left + rect.width / 2;
        var cy = rect.top + rect.height / 2;
        ['pointerdown','mousedown','pointerup','mouseup','click'].forEach(function(t) {
            elem.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy}));
        });
        if (typeof elem.click === 'function') elem.click();
    }

    var picks = arguments[0];
    var blocks = Array.from(document.querySelectorAll('.jss20'))
        .filter(function(b) { return b.offsetParent !== null && !b.querySelector('.jss20'); });

    var clicked = [];
    blocks.forEach(function(blk) {
        var num = null;
        for (var pe of Array.from(blk.querySelectorAll('p'))) {
            var m = (pe.innerText || '').trim().match(/^(\\d+)\\.$/);
            if (m) { num = parseInt(m[1]); break; }
        }
        if (num === null || !picks[num]) return;

        var want = String(picks[num]).toUpperCase();
        var target = null;
        Array.from(blk.querySelectorAll('button')).forEach(function(b) {
            var badge = Array.from(b.querySelectorAll('p')).find(function(p) {
                return /^[A-F]$/.test((p.innerText || '').trim());
            });
            if (badge && (badge.innerText || '').trim().toUpperCase() === want) target = b;
        });
        if (!target) return;

        // A disabled block only means a previous selection is stored here. To
        // re-answer a red question the buttons must be re-enabled first.
        Array.from(blk.querySelectorAll('button')).forEach(function(b) {
            b.disabled = false;
            b.removeAttribute('disabled');
            b.classList.remove('Mui-disabled');
            b.removeAttribute('tabindex');
        });
        target.scrollIntoView({block: 'center'});
        clickWithEvents(target);
        clicked.push(num);
    });
    return clicked;
    """, picks)


def solve_grouped_questions(driver, groups, wrong_map=None, force_nums=None, rotate_nums=None):
    """
    Solves every sub-question on a grouped reading page, then saves.
    force_nums: question numbers that MUST be (re-)answered (e.g. unfinished).
      Treated as answerable even if their option buttons are disabled, because
      "disabled" only means "a selection is already stored here", NOT "correct".
    rotate_nums: questions PROVEN wrong (RED). Only these get hard-rotated away
      from tried letters. Carried-over-correct answers must never be overridden:
      with the model working, its fresh pick outranks stale tried-lists.
    Attempt history is per-exercise and persisted to disk, so retries keep
    varying across separate runs instead of repeating the same letters.
    Returns (advanced: bool, picks: {q_num: letter}).
    """
    GH = _ex_history(driver, "grouped")
    passage = get_page_passage(driver)
    force = set(force_nums or [])
    rotate = set(rotate_nums or [])
    answerable = [g for g in groups if force or not g.get('locked')]
    locked = [g['num'] for g in groups if g.get('locked') and g['num'] not in force]
    print(f"\n[GROUP] Page sub-questions: {[g['num'] for g in groups]}")
    if locked:
        print(f"[GROUP] Already has a stored selection - skipping: {locked}")
    if force:
        print(f"[GROUP] FORCED re-answer (wrong/unanswered): {sorted(force)}")
    if not answerable:
        print("[GROUP] Nothing to answer on this page.")
        return True, {}
    print(f"[GROUP] Answering {len(answerable)}: {[g['num'] for g in answerable]}")
    for g in answerable:
        print(f"   Q{g['num']}: {g['question'][:90]}")

    picks = ask_gemini_grouped(passage, answerable, wrong_map)
    if not picks:
        # No API answer at all (all models + OpenRouter failed): cycle each
        # sub-question to its next untried letter so progress never stalls.
        print("[*] No model picks: cycling deterministically.")
        picks = {}
        for g in answerable:
            qn = g['num']
            avail = [o['letter'] for o in g['options']]
            tried = GH.get(qn, [])
            nxt = next((L for L in avail if L not in tried), None)
            if nxt is None:
                GH[qn] = []
                nxt = avail[0]
            picks[qn] = nxt
            print(f"[*] Q{qn} fallback pick '{nxt}' (tried {tried})")
    if not picks:
        print("[!] Gemini returned no usable picks for grouped questions.")
        return False, {}

    # Hard guarantee: for PROVEN-WRONG (red) questions only, ignore the model
    # and cycle to the next untried letter. For merely-unfinished questions the
    # model's fresh pick is trusted (it may be a carried-over-correct answer).
    for g in answerable:
        qn = g['num']
        if qn in rotate:
            avail = [o['letter'] for o in g['options']]
            tried = GH.get(qn, [])
            nxt = next((L for L in avail if L not in tried), None)
            if nxt is None:
                print(f"[*] Q{qn} exhausted {tried} - restarting option cycle")
                GH[qn] = []
                tried = []
                nxt = avail[0]
            if picks.get(qn) != nxt:
                print(f"[*] Q{qn} forced pick '{nxt}' (model had '{picks.get(qn)}', tried {tried})")
                picks[qn] = nxt

    # If the model repeated an already-tried letter on a RED question, rotate
    # it too. On non-red questions a repeat is accepted (likely carried-over
    # correct) after one soft re-ask by the caller.
    for g in answerable:
        qn = g['num']
        if qn not in rotate:
            continue
        tried = GH.get(qn, [])
        avail = [o['letter'] for o in g['options']]
        cur = picks.get(qn)
        if cur and (not tried or cur not in tried):
            continue
        nxt = next((L for L in avail if L not in tried), None)
        if nxt is None:
            print(f"[*] Q{qn} exhausted {tried} - restarting option cycle")
            GH[qn] = []
            nxt = avail[0]
        print(f"[*] Q{qn} pick '{cur}' already tried {tried} -> rotating to '{nxt}'")
        picks[qn] = nxt

    clicked = click_grouped_answers(driver, picks)
    print(f"[*] Clicked options for questions: {clicked}")
    for qn, letter in picks.items():
        GH.setdefault(qn, [])
        if letter not in GH[qn]:
            GH[qn].append(letter)
    _save_attempt_store()
    time.sleep(0.5)
    return True, picks


def get_stored_mcq_pick(driver):
    """
    Returns the option letter already stored for the current single question,
    detected via the white-text selected marker. None if nothing selected.
    Some checkpoint pages have NO Save/Next button: clicking an option saves
    immediately, so a stored pick means the question is already answered.
    """
    try:
        return driver.execute_script("""
        var btns = Array.from(document.querySelectorAll('button')).filter(function(b) {
            if (!b.offsetParent) return false;
            if (b.closest("[class*='pagination']") || b.closest('header') || b.closest('nav')) return false;
            var bd = Array.from(b.querySelectorAll('p')).find(function(p) {
                return /^[A-F]$/.test((p.innerText || '').trim());
            });
            return !!bd;
        });
        for (var b of btns) {
            if (/255,\\s*255,\\s*255/.test(b.innerHTML)) {
                var bd = Array.from(b.querySelectorAll('p')).find(function(p) {
                    return /^[A-F]$/.test((p.innerText || '').trim());
                });
                if (bd) return (bd.innerText || '').trim().toUpperCase();
            }
        }
        return null;
        """)
    except Exception:
        return None


def solve_multiple_choice_question(driver, q_num=1, is_retry=False):
    sentence = get_current_sentence(driver)
    wrong_choices = []

    # Detect if current question already shows 'Incorrect!' or is red
    prev_wrong = driver.execute_script("""
    var pageText = (document.body.innerText || '').toLowerCase();
    var isIncorrect = pageText.includes('incorrect!') || pageText.includes('sorry, the response is incorrect');
    if (!isIncorrect) return null;

    var all = Array.from(document.querySelectorAll('button, div[class*="choice"], div[class*="option"], label'));
    for (var el of all) {
        if (!el.offsetParent) continue;
        if (el.closest("[class*='pagination']") || el.closest("header") || el.closest("nav")) continue;
        var s = window.getComputedStyle(el);
        var bg = s.backgroundColor || '';
        var hasDot = el.querySelector("span[style*='background-color: rgb(255, 255, 255)'], span[style*='background-color: #fff']");
        if (bg.includes('18, 163, 174') || hasDot) {
            return (el.innerText || '').trim();
        }
    }
    return null;
    """)
    if prev_wrong:
        print(f"[*] Question was previously answered INCORRECTLY with: '{prev_wrong}'. Blacklisting...")
        wrong_choices.append(prev_wrong)

    for attempt in range(4):
        dismiss_error_modal(driver)

        # Look for multiple choice options: pills (A, B, C, D, E) or radios
        opts_data = driver.execute_script("""
        var allBtns = Array.from(document.querySelectorAll("button")).filter(function(b) {
            if (!b.offsetParent) return false;
            if (b.closest("[class*='pagination']") || b.closest("header") || b.closest("nav")) return false;
            var t = (b.innerText || '').trim().toLowerCase();
            if (['check', 'next', 'save', 'skip', 'submit', 'start', 'continue'].includes(t)) return false;
            if (t.includes('save & next') || t.includes('save and next')) return false;
            var pBadge = Array.from(b.querySelectorAll('p')).find(p => /^[A-F]$/.test((p.innerText || '').trim()));
            if (pBadge) return true;
            return /^[A-F](\\s|\\n|\\||$)/i.test((b.innerText || '').trim());
        });
        var choices = [];
        for (var b of allBtns) {
            var t = (b.innerText || '').trim();
            if (t) choices.push(t);
        }
        if (choices.length < 2) {
            var elements = Array.from(document.querySelectorAll("button, div, span, label"));
            for (var el of elements) {
                if (!el.offsetParent) continue;
                if (el.closest("[class*='pagination']") || el.closest("header") || el.closest("nav")) continue;
                var t = (el.innerText || '').trim();
                if (!t) continue;
                if (/^[A-F]\\s*(\\||\\n|\\s)\\s*\\w+/.test(t) || /^[A-F]$/.test(t)) {
                    choices.push(t);
                }
            }
        }
        if (choices.length < 2) {
            var alt = Array.from(document.querySelectorAll("div[class*='choice'], div[class*='option'], button[class*='choice'], label[class*='radio']"))
                .filter(el => el.offsetParent !== null && !['check', 'next', 'skip', 'submit', 'start', 'continue'].includes((el.innerText || '').trim().toLowerCase()));
            choices = alt.map(el => (el.innerText || '').trim());
        }
        return choices;
        """)

        if not opts_data or len(opts_data) < 2:
            return False

        unique_opts = []
        for o in opts_data:
            if o not in unique_opts:
                unique_opts.append(o)

        # Filter out standalone single letter duplicate badges if longer choices exist
        has_rich = any(len(o) > 2 for o in unique_opts)
        if has_rich:
            unique_opts = [o for o in unique_opts if not re.match(r'^[A-F]$', o.strip())]

        print(f"\n[Q] Multiple-Choice Question: \"{sentence}\"")
        print(f"[*] Available Choices: {unique_opts}")
        if wrong_choices:
            print(f"[!] Previous WRONG Choices: {wrong_choices}")

        # Check for known_correct oracle answer from previous attempts/review
        ai_audio_pick = None
        known_map = _ex_history(driver, "known_correct")
        oracle_letter = known_map.get(q_num) or known_map.get(str(q_num))
        if oracle_letter:
            print(f"[*] KNOWN CORRECT ORACLE Q{q_num}: Forcing answer '{oracle_letter}'!")
            target_letter = str(oracle_letter).strip().upper()
            ai_pick = target_letter
        # AUDIO QUESTION: Try Gemini Audio Analysis first, fallback to systematic cycling
        elif is_audio_question(driver):
            ai_audio_pick = None
            AH = _ex_history(driver, "audio")
            history_list = AH.setdefault(q_num, [])
            tried_letters = {str(h).strip().upper() for h in history_list if h}
            ai_audio_pick = extract_and_analyze_audio(
                driver, sentence, unique_opts, is_retry=is_retry,
                wrong_letters=sorted(tried_letters))
            if ai_audio_pick:
                ai_pick = ai_audio_pick
                # Only treat the answer as a MULTI-group combo when it is nothing
                # but letters/separators ("A,C", "A and C"). A prose answer such as
                # "B: A wishes to finish his thesis" contains standalone A-E words
                # that used to be misread as a combo, clicking two options at once.
                target_letter = ""
                raw = (ai_pick or "").strip()
                combo_m = re.match(
                    r'^\(?([A-F])\)?\s*(?:,|;|&|\+|\band\b)\s*\(?([A-F])\)?\b', raw)
                if combo_m and len(raw) <= 16:
                    target_letter = combo_m.group(1).upper() + ',' + combo_m.group(2).upper()
                if not target_letter:
                    m_lead = re.match(r'^\(?([A-F])\)?\b', raw)
                    if m_lead:
                        target_letter = m_lead.group(1).upper()
                if not target_letter:
                    first_line = raw.splitlines()[0].strip()
                    m_lead = re.match(r'^\(?([A-F])\)?\b', first_line)
                    if m_lead:
                        target_letter = m_lead.group(1).upper()
                if not target_letter:
                    for opt in unique_opts:
                        opt_clean = re.sub(r'^[A-F]\s*', '', opt).strip().lower()
                        if opt_clean and opt_clean in raw.lower():
                            m_opt = re.match(r'^([A-F])\b', opt.strip())
                            if m_opt:
                                target_letter = m_opt.group(1).upper()
                                break
                if not target_letter:
                    # Model refused or gave no usable letter (e.g. quota
                    # error text). Fall through to systematic cycling.
                    print(f"[!] Audio model answer unusable: '{ai_pick[:80]}'. Cycling systematically.")
                    ai_audio_pick = None
                    target_letter = ""
                # A letter already PROVEN wrong must never be submitted again -
                # the model kept re-answering 'C' three times in a row otherwise.
                if target_letter and target_letter in tried_letters:
                    print(f"[!] Audio model repeated PROVEN-WRONG option "
                          f"'{target_letter}' (tried: {sorted(tried_letters)}). Rotating.")
                    ai_audio_pick = None
                    target_letter = ""
            if not ai_audio_pick or not target_letter:
                avail_letters = []
                for o in unique_opts:
                    m = re.match(r'^\s*\(?([A-F])\)?\b', str(o))
                    if m and m.group(1).upper() not in avail_letters:
                        avail_letters.append(m.group(1).upper())
                avail_letters.sort()
                if not avail_letters:
                    avail_letters = ['A', 'B', 'C', 'D', 'E']

                # Always take the first option that has NOT been proven wrong.
                untried = [L for L in avail_letters if L not in tried_letters]
                if untried:
                    target_letter = untried[0]
                else:
                    target_letter = avail_letters[len(history_list) % len(avail_letters)]
                history_list.append(target_letter)
                tried_letters.add(target_letter)
                ai_pick = target_letter
                _save_attempt_store()
                print(f"[*] AUDIO QUESTION Q{q_num} (Attempt #{len(history_list) + 1}): Systematically trying Option '{target_letter}'")
        else:
            MH = _ex_history(driver, "mcq")
            tried_combos = MH.get(q_num, [])
            # Only blacklist tried combos when PROVEN wrong (red retry).
            # Carried-over-correct answers must not be presented as wrong.
            # (ask_gemini_multiple_choice itself tries Gemini, then OpenRouter,
            # then cycles to an untried option - no caller short-circuit.)
            combo_blacklist = (tried_combos or None) if is_retry else None
            # FAST PATH (speed): on a red (proven-wrong) question the platform
            # already tells us which combos failed. When only 1-2 untried
            # options remain, the answer is forced or a coin flip - skip the
            # AI round-trip (the AI already missed this question once) and
            # pick the first untried letter instantly.
            opt_letters = []
            for _o in unique_opts:
                _m = re.match(r'^\s*\(?([A-F])\)?\b', str(_o))
                if _m and _m.group(1).upper() not in opt_letters:
                    opt_letters.append(_m.group(1).upper())
            opt_letters.sort()
            untried_letters = [L for L in opt_letters if L not in set(tried_combos)]
            if is_retry and untried_letters and len(untried_letters) <= 2:
                target_letter = untried_letters[0]
                ai_pick = target_letter
                MH.setdefault(q_num, [])
                if target_letter not in MH[q_num]:
                    MH[q_num].append(target_letter)
                    _save_attempt_store()
                print(f"[*] FAST ELIMINATION Q{q_num}: untried={untried_letters} "
                      f"-> '{target_letter}' (AI skipped).")
            else:
                ai_pick = ask_gemini_multiple_choice(sentence, unique_opts, wrong_choices,
                                                     driver=driver, wrong_combos=combo_blacklist)
                print(f"[[AI] AI Choice]: '{ai_pick}'")
                target_letter = ""
                # Multi-letter combos only when the reply is short ("A,C") - a
                # prose answer like 'B: A method that...' contains standalone
                # A-E words that parsed as a bogus 'B,A' combo and poisoned the
                # tried-list, defeating single-letter blacklist checks.
                all_letters = re.findall(r'\b([A-F])\b', ai_pick)
                if len(all_letters) >= 2 and len(ai_pick) <= 16:
                    target_letter = ','.join([l.upper() for l in all_letters])
                elif all_letters:
                    target_letter = all_letters[0].upper()
                else:
                    target_letter = ai_pick[:1].upper()
                # If the AI repeated an already-tried combo on a PROVEN-WRONG (red)
                # question, force one re-ask with the blacklist emphasized instead
                # of resubmitting a known-bad answer. On non-red questions a repeat
                # is accepted (likely carried-over correct).
                if is_retry and target_letter and target_letter in tried_combos:
                    print(f"[*] AI repeated tried combo '{target_letter}'. Re-asking for an alternative...")
                    ai_pick2 = ask_gemini_multiple_choice(
                        sentence, unique_opts, wrong_choices, driver=None,
                        wrong_combos=tried_combos + [target_letter])
                    if ai_pick2:
                        l2 = re.findall(r'\b([A-F])\b', ai_pick2)
                        combo2 = ','.join([l.upper() for l in l2]) if len(l2) >= 2 else (
                            l2[0].upper() if l2 else ai_pick2[:1].upper())
                        if combo2 and combo2 not in tried_combos:
                            print(f"[*] Alternative combo: '{combo2}'")
                            ai_pick, target_letter = ai_pick2, combo2
                if target_letter and target_letter not in MH.setdefault(q_num, []):
                    MH[q_num].append(target_letter)
                    _save_attempt_store()

        # Click option(s) â€” handle multi-group sub-questions (Listening exercises)
        # For multi-group: pick DIFFERENT letters per group using attempt counter if AI did not provide pick
        group_letters_str = target_letter  # default: same letter for all
        if is_audio_question(driver) and not ai_audio_pick:
            # Use attempt counter to generate different combinations per group
            # attempt 0: A,A,A  attempt 1: A,A,B  ... attempt 5: A,B,A  etc.
            AH2 = _ex_history(driver, "audio")
            attempt_num = len(AH2.get(q_num, []))
            letters = ['A', 'B', 'C', 'D', 'E']
            group_picks = []
            for g_idx in range(10):  # max 10 groups
                idx = (attempt_num // (5 ** g_idx)) % 5
                group_picks.append(letters[idx])
            group_letters_str = ','.join(group_picks)
            print(f"  -> Multi-group picks (Attempt #{attempt_num}): {group_picks[:5]}")
        elif ai_audio_pick:
            print(f"  -> Applying Gemini AI Audio Pick: '{target_letter}'")

        clicked_opt = driver.execute_script("""
        function clickWithEvents(elem) {
            var rect = elem.getBoundingClientRect();
            var cx = rect.left + rect.width / 2;
            var cy = rect.top + rect.height / 2;
            ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function(type) {
                var e = new MouseEvent(type, {bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy});
                elem.dispatchEvent(e);
            });
            if (typeof elem.click === 'function') elem.click();
        }

        var lettersStr = arguments[0];
        var letters = lettersStr.split(',').map(s => s.trim().toUpperCase());
        
        // Find all multiple-choice buttons on page (excluding navigation / submit / pagination)
        var allBtns = Array.from(document.querySelectorAll('button')).filter(function(b) {
            if (!b.offsetParent) return false;
            if (b.closest("[class*='pagination']") || b.closest("header") || b.closest("nav")) return false;
            var t = (b.innerText || '').trim().toLowerCase();
            if (['check', 'next', 'save', 'skip', 'submit', 'start', 'continue'].includes(t)) return false;
            if (t.includes('save & next') || t.includes('save and next')) return false;
            var pBadge = Array.from(b.querySelectorAll('p')).find(p => /^[A-F]$/.test((p.innerText || '').trim()));
            if (pBadge) return true;
            return /^[A-F](\\s|\\n|\\||$)/i.test((b.innerText || '').trim());
        });

        // 1. Try finding sub-question blocks by question container or hr
        var qBlocks = Array.from(document.querySelectorAll('.jss20, [class*="bl-m-xl-v"]'));
        if (qBlocks.length === 0) {
            var hrs = document.querySelectorAll('hr');
            if (hrs.length > 0) {
                qBlocks = Array.from(document.querySelectorAll('.bl-col.px-5 > div, .bl-col > div'));
            }
        }

        var groups = [];
        if (qBlocks.length >= 2) {
            for (var block of qBlocks) {
                var btns = Array.from(block.querySelectorAll('button')).filter(b => allBtns.includes(b));
                var blockOpts = [];
                for (var b of btns) {
                    var pBadge = Array.from(b.querySelectorAll('p')).find(p => /^[A-F]$/.test((p.innerText || '').trim()));
                    var letVal = pBadge ? (pBadge.innerText || '').trim().toUpperCase() : null;
                    if (!letVal) {
                        var m = (b.innerText || '').trim().match(/\\b([A-F])\\b/);
                        if (m) letVal = m[1].toUpperCase();
                    }
                    if (letVal) {
                        blockOpts.push({letter: letVal, btn: b});
                    }
                }
                if (blockOpts.length >= 2) {
                    groups.push(blockOpts);
                }
            }
        }

        // 2. If block separation produced fewer groups than needed subquestions, group choice buttons sequentially
        if (groups.length < letters.length && allBtns.length >= 2) {
            var newGroups = [];
            var curGroup = [];
            for (var b of allBtns) {
                var pBadge = Array.from(b.querySelectorAll('p')).find(p => /^[A-F]$/.test((p.innerText || '').trim()));
                var letVal = pBadge ? (pBadge.innerText || '').trim().toUpperCase() : null;
                if (!letVal) {
                    var m = (b.innerText || '').trim().match(/\\b([A-F])\\b/);
                    if (m) letVal = m[1].toUpperCase();
                }
                if (!letVal) continue;

                var alreadyHasLetter = curGroup.some(function(item) { return item.letter === letVal; });
                if ((letVal === 'A' || alreadyHasLetter) && curGroup.length >= 2) {
                    newGroups.push(curGroup);
                    curGroup = [];
                }
                curGroup.push({letter: letVal, btn: b});
            }
            if (curGroup.length >= 2) newGroups.push(curGroup);

            // If newGroups still has fewer groups than letters, chunk equally
            if (newGroups.length < letters.length && allBtns.length >= letters.length * 2) {
                var perGroup = Math.floor(allBtns.length / letters.length);
                var chunked = [];
                for (var i = 0; i < letters.length; i++) {
                    var slice = allBtns.slice(i * perGroup, (i + 1) * perGroup);
                    var g = [];
                    for (var b of slice) {
                        var pBadge = Array.from(b.querySelectorAll('p')).find(p => /^[A-F]$/.test((p.innerText || '').trim()));
                        var letVal = pBadge ? (pBadge.innerText || '').trim().toUpperCase() : null;
                        if (!letVal) {
                            var m = (b.innerText || '').trim().match(/\\b([A-F])\\b/);
                            if (m) letVal = m[1].toUpperCase();
                        }
                        if (letVal) g.push({letter: letVal, btn: b});
                    }
                    if (g.length >= 2) chunked.push(g);
                }
                if (chunked.length === letters.length) {
                    newGroups = chunked;
                }
            }

            if (newGroups.length >= groups.length) {
                groups = newGroups;
            }
        }

        // Now click the target letter for each group!
        var clickedCount = 0;
        for (var g = 0; g < groups.length; g++) {
            var group = groups[g];
            var targetLetter = (letters[g] || letters[0] || 'A').toUpperCase();
            
            // Find option matching targetLetter
            var target = group.find(function(o) { return o.letter === targetLetter; });
            if (!target) {
                target = group.find(function(o) { return o.letter.includes(targetLetter); }) || group[0];
            }
            
            if (target && target.btn) {
                if (target.btn.disabled) target.btn.disabled = false;
                target.btn.scrollIntoView({block: 'center'});
                clickWithEvents(target.btn);
                clickedCount++;
            }
        }
        
        return clickedCount;
        """, group_letters_str)

        time.sleep(0.2)

        # Click Check if present
        clicked_check = click_check_button(driver)
        time.sleep(0.4)

        # Check feedback
        fb = check_answer_feedback(driver)
        if fb == "correct":
            print("[+] Answer is CORRECT!")
            res = advance_after_answer(driver)
            time.sleep(1.0)
            return res if res else True
        elif fb == "incorrect":
            print(f"[-] Answer '{ai_pick}' was marked INCORRECT! Retrying next option...")
            wrong_choices.append(ai_pick)
            time.sleep(0.2)
            continue
        else:
            # No feedback (common in audio/listening and reading exercises)
            res = advance_after_answer(driver)
            if res:
                time.sleep(1.0)
                return res
            # No advance button at all (some checkpoint pages): the option
            # click itself saves server-side. If our pick is stored, the
            # question is answered - report saved so the loop moves on via
            # pagination instead of retrying forever.
            stored = get_stored_mcq_pick(driver)
            want = (target_letter or '').split(',')[0].strip().upper()
            if stored and (not want or stored == want):
                print(f"[*] Pick '{stored}' is stored and no advance button exists. Marking saved.")
                return "saved"
            print("[!] No Next/Save&Next button found after answering. Answer may not be saved.")
            return "no_advance"

    res = advance_after_answer(driver)
    time.sleep(1.0)
    return res if res else True

def solve_current_question(driver, target_q, red_q):
    """
    Dispatches to the right solver based on the instruction banner.
    Returns the solver result ('next'/'save'/'submitted'/True/False/'no_advance').
    Shared by step5 and the post-rejection verification sweep.
    """
    instruction = get_question_instruction(driver)
    if instruction:
        print(f"[Instruction]: \"{instruction}\"")

    print(f"\n==================== Solving Q{target_q} ====================")

    result = False
    inst_lower = instruction.lower()

    # Grouped reading pages render several questions at once. Solve the whole page
    # together instead of treating the pagination number as a single question.
    try:
        groups = get_grouped_questions(driver)
    except Exception:
        groups = []
    if len(groups) >= 2:
        page_nums = [g['num'] for g in groups]
        # Only force a re-answer for questions the LMS reports as red or unfinished;
        # never blindly overwrite selections that may already be correct.
        ov_now = get_pagination_overview(driver)
        bad_nums = [q for q in page_nums
                    if q in (ov_now.get('red') or []) or q in (ov_now.get('unfinished') or [])]
        # Reds are transient: navigating to the red question often clears the
        # marker before we solve. Union with the caller-seen reds so the
        # proven-wrong set (and rotation) survives navigation.
        known_red = set(red_q or []) | set(ov_now.get('red') or [])
        red_nums = [q for q in page_nums if q in known_red]
        wrong_map = {}
        GH_now = _ex_history(driver, "grouped")
        for g in groups:
            # Only blacklist letters PROVEN wrong (red). Carried-over-correct
            # answers must not be presented to the model as wrong.
            if g['num'] in red_nums:
                tried = GH_now.get(g['num'], [])
                if tried:
                    wrong_map[g['num']] = tried
        print(f"[*] Grouped page detected: {page_nums} | re-answering: {bad_nums} | proven-wrong: {red_nums}")
        ok, picks = solve_grouped_questions(driver, groups, wrong_map or None,
                                            force_nums=bad_nums, rotate_nums=red_nums)
        if ok:
            res = advance_after_answer(driver)
            time.sleep(0.8)
            return res if res else "saved"
        return False

    # Error-identification needs explicit "marked ..." wording. A bare
    # "incorrect"/"error" usually comes from STALE per-question feedback text
    # dragged along inside the banner container (e.g. a red match question),
    # which used to misroute those questions here so they never got fixed.
    is_error_id = ("marked a, b, c, d" in inst_lower or "marked" in inst_lower) \
        and ("incorrect" in inst_lower or "error" in inst_lower) \
        and not ("fill in the blank" in inst_lower) \
        and not ("match" in inst_lower or "drag" in inst_lower or "dropping" in inst_lower)

    is_retry = (target_q in red_q)
    if is_retry:
        print(f"[!] Q{target_q} is RED. Running in RETRY mode to pick alternative answer.")

    if is_error_id:
        result = solve_error_identification_question(driver, q_num=target_q, is_retry=is_retry)
    elif "fill in the blank" in inst_lower or "fill in the blanks" in inst_lower:
        has_blank_button = driver.execute_script("""
        var btns = Array.from(document.querySelectorAll("p button, span button, button[style*='border-style'], button[style*='border-bottom']"));
        var valid = btns.filter(b => b.offsetParent !== null && !['check', 'next', 'skip', 'submit', 'start', 'continue'].includes((b.innerText || '').trim().toLowerCase()));
        var inps = Array.from(document.querySelectorAll("input:not([type='hidden']):not([disabled])")).filter(i => i.offsetParent !== null);
        return (valid.length > 0 || inps.length > 0);
        """)
        if has_blank_button:
            result = solve_text_input_question(driver)
        else:
            result = solve_multiple_choice_question(driver, q_num=target_q, is_retry=is_retry)
    elif "match" in inst_lower:
        result = solve_drag_and_drop_question(driver, q_num=target_q)
    else:
        result = solve_multiple_choice_question(driver, q_num=target_q, is_retry=is_retry)
        if not result:
            result = solve_text_input_question(driver)
        if not result:
            result = solve_drag_and_drop_question(driver, q_num=target_q)
        if not result:
            result = solve_error_identification_question(driver, q_num=target_q, is_retry=is_retry)
    return result


def verify_and_fix_all_answers(driver, total_q):
    """
    Called after the LMS rejects a submit even though pagination looks clean.
    Visits EVERY question, checks the actual page text for Incorrect markers
    (not just pagination colors, which can lie), and re-solves the wrong ones.
    Returns True if at least one wrong answer was found and re-answered.
    """
    print("\n[*] Sweeping all questions for hidden wrong answers...")
    fixed_any = False
    for q in range(1, total_q + 1):
        dismiss_error_modal(driver)
        if handle_passed_or_summary_screen(driver):
            return True
        if not navigate_to_question_number(driver, q):
            continue
        time.sleep(0.6)
        bad = driver.execute_script("""
        var t = (document.body.innerText || '').toLowerCase();
        return t.includes('incorrect!') || t.includes('sorry, the response is incorrect')
            || t.includes('sorry, please try again');
        """)
        if bad:
            print(f"[*] Q{q} page shows INCORRECT (pagination missed it). Re-solving...")
            red_now = get_pagination_overview(driver).get("red", [])
            solve_current_question(driver, q, red_now + [q])
            fixed_any = True
            time.sleep(0.5)
    if not fixed_any:
        print("[*] Sweep found no Incorrect markers on any question page.")
    return fixed_any

def step5_solve_current_exercise(driver):
    print("\n" + "=" * 60)
    print("       STEP 5: SOLVING CURRENT EXERCISE")
    print("=" * 60)

    global LAST_NEW_ATTEMPT
    if LAST_NEW_ATTEMPT:
        # Fresh attempt: prior tried-lists would force the model off answers
        # that may now be graded differently. Reset tried lists but PRESERVE known_correct!
        try:
            key = (driver.current_url or "").split("?")[0]
            if key in ATTEMPT_STORE:
                kc = ATTEMPT_STORE[key].get("known_correct", {})
                del ATTEMPT_STORE[key]
                if kc:
                    ATTEMPT_STORE.setdefault(key, {})["known_correct"] = kc
                _save_attempt_store()
                print("[*] New attempt: cleared stale tried-lists (preserved known_correct).")
        except Exception as e:
            print(f"[!] History reset failed: {e}")
        LAST_NEW_ATTEMPT = False

    answered_questions = set()
    # Resume: questions attempted earlier in THIS attempt (persisted tried
    # lists) count as answered so each run continues forward instead of
    # re-walking from Q1. Fresh attempts wipe the lists first (see above),
    # so seeding here never carries stale data across attempts.
    try:
        for _store_name in ("grouped", "mcq", "audio", "match"):
            _h = _ex_history(driver, _store_name)
            for _k in _h.keys():
                if isinstance(_k, int):
                    answered_questions.add(_k)
        if answered_questions:
            print(f"[*] Resuming: {len(answered_questions)} questions already attempted this attempt.")
    except Exception as e:
        print(f"[!] Resume-seed failed: {e}")
    updated_in_current_cycle = set()
    stale_counter = 0       # how many times same question solved consecutively 
    last_solved_q = None     # which question was last solved
    nav_fail_skip = set()    # questions where navigation repeatedly failed
    failed_submits = 0       # consecutive submit rejections with no state change
    sweeps_done = 0          # verification sweeps performed
    failed_submit_rounds = 0  # forced submits (stale-break) rejected with no progress
    q_attempt_counts = {}     # per-question attempt counts to catch non-consecutive ping-pong loops
    exercise_start_time = time.time()
    MAX_EXERCISE_SECONDS = 300  # 5-minute hard safety wall-clock cap
    max_loops = 30
    for loop_count in range(max_loops):
        # Wall-clock circuit breaker: ensure an exercise never blocks execution
        if time.time() - exercise_start_time > MAX_EXERCISE_SECONDS:
            print(f"[!!!] HARD TIMEOUT: Exercise ran for >{MAX_EXERCISE_SECONDS}s without completion.")
            print("[*] Attempting forced submission and returning to activity list...")
            submit_exercise(driver)
            time.sleep(1.0)
            handle_passed_or_summary_screen(driver)
            return False

        dismiss_tutorials_and_popups(driver)
        dismiss_error_modal(driver)

        # 0. Check if confirmation dialog is already open on screen!
        is_dialog_present = driver.execute_script("""
        var txt = (document.body.innerText || '').toLowerCase();
        return txt.includes('sure you want to submit') || txt.includes('submit your answer');
        """)
        if is_dialog_present:
            print("[*] Submission modal already open! Confirming 'Yes'...")
            if confirm_submission_dialog(driver):
                time.sleep(0.5)
                handle_passed_or_summary_screen(driver)
                return True

        # 1. Check for summary / Passed screen
        if handle_passed_or_summary_screen(driver):
            time.sleep(0.5)
            return True

        # 1b. Consumed/finished exercise instance: the LMS renders
        # "Failed to load Assessment type" and no questions. Nothing to solve.
        dead = driver.execute_script("""
        var t = (document.body.innerText || '').toLowerCase();
        return t.includes('failed to load assessment');
        """)
        if dead:
            print("[*] Exercise instance is consumed ('Failed to load Assessment'). "
                  "Returning to activity list.")
            return True

        overview = get_pagination_overview(driver)
        total_q = overview.get("total", 0)
        unfinished = overview.get("unfinished", [])
        all_green = overview.get("all_green", False)
        active_q = overview.get("active", 1)
        red_q = overview.get("red", [])
        has_submit_btn = overview.get("has_submit", False)
        has_save_next = overview.get("has_save_next", False)
        has_save = overview.get("has_save", False)
        is_audio = is_audio_question(driver)

        print(f"\n[*] Exercise Status: Total={total_q} | Unfinished={unfinished} | Red={red_q} | Active=Q{active_q} | SubmitVisible={has_submit_btn} | SaveNext={has_save_next} | Save={has_save}")

        if total_q == 0:
            print("[*] Waiting for exercise pagination / question elements to hydrate...")
            time.sleep(1.0)
            continue

        # Result overlay on the exercise URL (post-submit grading screen):
        # pagination collapses to score digits like [15, 100]. Never solve
        # here - record the score and leave.
        if total_q <= 2:
            _ri = driver.execute_script("""
            var t = (document.body.innerText || '');
            var tl = t.toLowerCase();
            var hasRes = tl.includes('view result') || /\\bcorrect\\b[\\s\\S]{0,40}\\bincorrect\\b/.test(tl) ||
                         (/sorry[\\s\\S]{0,30}try again/.test(tl)) ||
                         (/you passed|congratulations/.test(tl));
            if (!hasRes) return null;
            var m = t.match(/(\\d{1,3})\\s*\\/\\s*100/) || t.match(/[Ss]core[^0-9]{0,20}(\\d{1,3})/);
            return {score: m ? parseInt(m[1]) : null, pass: /you passed|congratulations/i.test(t)};
            """)
            if _ri:
                _sc2 = _ri.get("score")
                _vd2 = "PASS" if (_ri.get("pass") or (_sc2 is not None and _sc2 >= 60)) else "DONE-UN graded"
                print(f"\n[RESULT overlay] Score: {_sc2} -> {_vd2}")
                try:
                    _rk = (driver.current_url or "").split("?")[0]
                    _rr = ATTEMPT_STORE.setdefault("_results", {})
                    _rr[_rk] = {"score": _sc2, "verdict": _vd2}
                    _save_attempt_store()
                    if _vd2 == "PASS":
                        _mark_activity_passed(globals().get("PENDING_ACT"), driver)
                        # (Map-node marking removed on purpose - see step4 note.)
                except Exception:
                    pass
                return True

        target_q = active_q

        # Real question numbers (Checkpoint exercises number 21-30, not 1-10).
        all_nums = overview.get("all", []) or list(range(1, total_q + 1))

        # Check if already completed and ready to submit
        is_ready_to_submit = False
        if all_green:
            is_ready_to_submit = True
        elif total_q > 0 and len(red_q) == 0 and (len(answered_questions) >= len(all_nums) or (has_submit_btn and active_q == total_q and not unfinished)):
            is_ready_to_submit = True
        elif has_submit_btn and not has_save_next and len(red_q) == 0 and not unfinished and len(answered_questions) >= len(all_nums):
            # All questions answered, no red errors, no unfinished items, and Submit is visible!
            is_ready_to_submit = True

        if is_ready_to_submit:
            print("\n[OK] All answers verified or ready to submit! Submitting now...")
            if submit_exercise(driver):
                print("\n[OK] Exercise successfully submitted and verified!")
                time.sleep(1.0)
                handle_passed_or_summary_screen(driver)
                return True
            else:
                dismiss_error_modal(driver)
                failed_submits += 1
                print(f"[!] Submit rejected ({failed_submits} in a row) even though "
                      f"pagination looks clean.")
                if failed_submits >= 2:
                    failed_submits = 0
                    sweeps_done += 1
                    if sweeps_done > 2:
                        print("[!!!] 3 verification sweeps could not fix the answers. "
                              "Leaving this exercise and returning to the activity list.")
                        return False
                    verify_and_fix_all_answers(driver, total_q)
                    answered_questions.clear()
                updated_in_current_cycle.clear()
                nav_fail_skip.clear()
            time.sleep(0.4)
            continue

        cur_page_qs = overview.get("current_page_questions", [])

        # Target selection:
        is_sequential = has_save_next or has_save or (len(cur_page_qs) > 1)

        # Case A: If there are RED questions not yet updated in this cycle: FIX RED FIRST!
        # Pagination jumping is verified working on all exercise types seen
        # (grouped reading, audio, checkpoints), so always go to the red
        # question directly instead of hoping the page rotation reaches it.
        unfixed_red = [q for q in red_q if q not in updated_in_current_cycle and q not in nav_fail_skip]
        if unfixed_red:
            target_q = unfixed_red[0]
            target_q = unfixed_red[0]
            if target_q != active_q and target_q not in cur_page_qs:
                print(f"[*] Navigating to RED Question {target_q} to cycle next answer...")
                nav_ok = navigate_to_question_number(driver, target_q)
                time.sleep(0.6)
                dismiss_tutorials_and_popups(driver)
                # Verify we actually landed on the right question
                verify = get_pagination_overview(driver)
                if verify.get("active") != target_q and target_q not in verify.get("current_page_questions", []):
                    print(f"[!] Navigation to Q{target_q} FAILED (landed on Q{verify.get('active')}). Skipping Q{target_q} this cycle.")
                    nav_fail_skip.add(target_q)
                    updated_in_current_cycle.add(target_q)
                    continue
        # Case B: If in sequential Save & Next / Save / audio test mode without instant feedback:
        elif is_sequential or is_audio:
            unanswered = [q for q in all_nums if q not in answered_questions]
            if not unanswered and len(red_q) == 0:
                print("\n[OK] All questions answered and no red errors! Submitting now...")
                if submit_exercise(driver):
                    print("\n[OK] Exercise successfully submitted and verified!")
                    time.sleep(1.0)
                    handle_passed_or_summary_screen(driver)
                    return True
                else:
                    dismiss_error_modal(driver)
                    updated_in_current_cycle.clear()
                    nav_fail_skip.clear()
                    time.sleep(0.4)
                    continue

            # If all questions answered but red questions remain, cycle them again
            if not unanswered and len(red_q) > 0:
                print(f"[*] All questions attempted, but {len(red_q)} red questions {red_q} remain. Retrying red questions...")
                updated_in_current_cycle.clear()
                nav_fail_skip.clear()
                time.sleep(0.3)
                continue
            elif cur_page_qs:
                # On a multi-question page, target the first unanswered or first red question on this page
                page_unanswered = [q for q in cur_page_qs if q not in answered_questions]
                page_red = [q for q in cur_page_qs if q in red_q]
                if page_unanswered:
                    target_q = page_unanswered[0]
                elif page_red:
                    target_q = page_red[0]
                elif unanswered:
                    # Page fully handled - move on to the next globally unanswered
                    # question instead of re-solving this page forever.
                    target_q = unanswered[0]
                    if target_q != active_q and target_q not in cur_page_qs:
                        print(f"[*] Page done. Navigating to unanswered Question {target_q}...")
                        navigate_to_question_number(driver, target_q)
                        time.sleep(0.3)
                        dismiss_tutorials_and_popups(driver)
                else:
                    target_q = cur_page_qs[0]
            elif active_q in unanswered:
                target_q = active_q
            elif unanswered:
                target_q = unanswered[0]
                if target_q != active_q:
                    print(f"[*] Navigating to unanswered Question {target_q}...")
                    navigate_to_question_number(driver, target_q)
                    time.sleep(0.3)
                    dismiss_tutorials_and_popups(driver)
            else:
                target_q = unfinished[0] if unfinished else active_q
                if target_q != active_q:
                    print(f"[*] Navigating to unfinished Question {target_q}...")
                    navigate_to_question_number(driver, target_q)
                    time.sleep(0.3)
                    dismiss_tutorials_and_popups(driver)
        # Case C: Regular exercise with instant feedback (Vocab/Grammar).
        # Prefer questions never attempted; only fall back to re-answering an
        # already-answered one when everything was tried (all need re-check).
        elif unfinished:
            fresh = [q for q in unfinished if q not in answered_questions]
            target_q = fresh[0] if fresh else unfinished[0]
            if target_q != active_q and target_q not in cur_page_qs:
                print(f"[*] Navigating to unfinished Question {target_q}...")
                navigate_to_question_number(driver, target_q)
                time.sleep(0.3)
                dismiss_tutorials_and_popups(driver)
        elif red_q:
            target_q = red_q[0]
            if target_q != active_q and target_q not in cur_page_qs:
                print(f"[*] Navigating to RED Question {target_q}...")
                navigate_to_question_number(driver, target_q)
                time.sleep(0.3)
                dismiss_tutorials_and_popups(driver)
        # After any navigation, re-verify active question
        post_nav_stat = get_pagination_overview(driver)
        if post_nav_stat.get("total", 0) > 0:
            target_q = post_nav_stat.get("active", target_q)

        instruction = get_question_instruction(driver)
        if instruction:
            print(f"[Instruction]: \"{instruction}\"")

        print(f"\n==================== Solving Q{target_q} ====================")

        # Stale loop detection
        q_attempt_counts[target_q] = q_attempt_counts.get(target_q, 0) + 1
        is_consecutive_stale = (target_q == last_solved_q and stale_counter >= 2)
        is_ping_pong_stale = (q_attempt_counts[target_q] >= 3)

        if target_q == last_solved_q:
            stale_counter += 1
        else:
            stale_counter = 1
        last_solved_q = target_q

        if is_consecutive_stale or is_ping_pong_stale:
            reason = f"{stale_counter} times consecutively" if is_consecutive_stale else f"{q_attempt_counts[target_q]} times total (ping-pong loop)"
            print(f"[!!!] STALE LOOP DETECTED: Q{target_q} reached {reason} without progress!")
            stale_counter = 0
            nav_fail_skip.add(target_q)
            updated_in_current_cycle.add(target_q)
            answered_questions.add(target_q)  # Treat as attempted to prevent ping-ponging back immediately

            # If this question is already answered or stale, try navigating to the next unanswered question
            unanswered_others = [q for q in all_nums if q not in answered_questions and q != target_q and q not in nav_fail_skip]
            if unanswered_others:
                print(f"[*] Stale loop break: navigating to next unanswered Q{unanswered_others[0]}...")
                navigate_to_question_number(driver, unanswered_others[0])
                time.sleep(0.5)
                continue
            elif len(cur_page_qs) > 1:
                print(f"[*] Retrying multi-question page with different answers: {cur_page_qs}")
                updated_in_current_cycle.clear()
                nav_fail_skip.discard(target_q)
                continue
            print("[*] No other unanswered questions known; forcing submit to re-evaluate state...")
            if submit_exercise(driver):
                print("\n[OK] Exercise submitted during stale break!")
                time.sleep(1.0)
                handle_passed_or_summary_screen(driver)
                return True
            dismiss_error_modal(driver)
            failed_submit_rounds += 1
            if failed_submit_rounds >= 2:
                print("[!!!] Forced submits rejected with no progress. "
                      "Leaving this exercise and returning to the activity list.")
                return False
            continue

        result = solve_current_question(driver, target_q, red_q)

        # Only mark as answered if the answer was actually saved (not 'no_advance')
        if result != "no_advance":
            answered_questions.add(target_q)
            if cur_page_qs:
                for q in cur_page_qs:
                    answered_questions.add(q)
        else:
            print(f"[!] Q{target_q} answer was NOT saved (no advance button). Will retry.")
        if target_q in red_q:
            updated_in_current_cycle.add(target_q)
            if cur_page_qs:
                for q in cur_page_qs:
                    if q in red_q:
                        updated_in_current_cycle.add(q)

        # Grouped pages answer every question on the page in one save.
        if cur_page_qs and len(cur_page_qs) > 1:
            for q in cur_page_qs:
                answered_questions.add(q)

        # If saved server-side (common in Checkpoints where no Next button exists),
        # advance immediately to the next unanswered question instead of waiting for stale loops
        if result == "saved":
            next_unanswered = [q for q in all_nums if q not in answered_questions and q != target_q]
            if next_unanswered:
                print(f"[*] Saved. Instantly advancing to next unanswered Question {next_unanswered[0]}...")
                navigate_to_question_number(driver, next_unanswered[0])
                time.sleep(0.3)
                dismiss_tutorials_and_popups(driver)

        if result == "submitted":
            print("\n[OK] Submission triggered after answer!")
            time.sleep(0.5)
            if handle_passed_or_summary_screen(driver):
                return True
            dismiss_error_modal(driver)
            updated_in_current_cycle.clear()
            nav_fail_skip.clear()
            continue

        time.sleep(0.2)

        if handle_passed_or_summary_screen(driver):
            return True

    # If exceeded max loops, try submitting
    submit_exercise(driver)
    handle_passed_or_summary_screen(driver)
    return True

# Counts browser relaunches after a dead geckodriver session (see run_pipeline).
# A full 8-unit run to the Final Test outlives a handful of crashes, so the
# budget is generous; ATTEMPT_STORE/server state make each resume cheap.
_BROWSER_RESTARTS = 0
MAX_BROWSER_RESTARTS = 20


def run_pipeline(headless=True, reset_profile=False, auto_login=True, list_only=False, backend="firefox"):
    global _BROWSER_RESTARTS, CLASS_ID
    if backend == "browse":
        import browse_backend as bb
        print("[*] Using browse backend (Chrome relay)...")
        driver = bb.BrowseDriver()
    else:
        driver = get_driver(headless=headless, reset_profile=reset_profile)
    # Without --class-id we start at the generic home; the class is detected
    # from the logged-in account right after the auth check below.
    entry_url = class_home() if CLASS_ID else BEELINGUA_ROOT
    try:
        print("[*] Navigating to Beelingua Class Home / Map...")
        driver.get(entry_url)
        time.sleep(1.5)

        # The lms -> binusmaya -> lms round trip is normal. Give it time to settle
        # before concluding anything about the session.
        if "lms.binus.ac.id" not in driver.current_url.lower():
            print("[*] Redirected to an identity page - waiting for the round trip...")
            if not wait_for_lms_redirect(driver, timeout=45):
                print("[*] Did not return to Beelingua. Re-requesting...")
                driver.get(entry_url)
                wait_for_lms_redirect(driver, timeout=30)

        # Genuinely stuck off-domain: only a human login can restore the session.
        if "lms.binus.ac.id" not in driver.current_url.lower():
            if headless and auto_login:
                print("\n" + "!" * 65)
                print("[!!!] Not authenticated - relaunching a VISIBLE browser window.")
                print("[!!!] Please log in to Beelingua via Microsoft SSO in that window.")
                print("[!!!] This is a ONE-TIME step; later runs stay headless.")
                print("!" * 65 + "\n")
                driver.quit()
                time.sleep(5)  # let Firefox release the profile lock before reusing it
                driver = get_driver(headless=False, reset_profile=False)
                driver.get(entry_url)
                time.sleep(5)
                for _ in range(150):
                    if "lms.binus.ac.id" in driver.current_url.lower():
                        print("[OK] Login detected. Continuing in visible mode.")
                        break
                    time.sleep(0.8)
                else:
                    print("[!!!] Login not completed in time. Aborting.")
                    return
                headless = False
            else:
                print("\n[!!!] Beelingua session is expired and the persistent solver "
                      "profile is not authenticated.")
                print("[!!!] Run:  python beelingua_solver.py --no-headless")
                print("[!!!] then log in via Microsoft SSO in the visible window.")
                return

        # No --class-id: detect the course from the logged-in account.
        if not CLASS_ID:
            print("[*] No --class-id given. Detecting your Beelingua course...")
            found = discover_classes(driver)
            if not found:
                print("\n[!!!] No Beelingua classes found on this account.")
                print("[!!!] Open Beelingua in Firefox, copy the UUID from your class URL")
                print("[!!!] (.../beelingua/student/class/<UUID>) and pass --class-id <UUID>.")
                return
            CLASS_ID = auto_select_class(driver, found, list_only=list_only)
            if list_only or not CLASS_ID:
                return
            driver.get(class_home())
            time.sleep(1.5)

        exercise_count = 0
        confused_counter = 0
        no_progress_counter = 0
        last_url = None
        last_url_repeats = 0

        while True:
            # Circuit breaker: if we are stuck on the exact same URL with no progress,
            # bail out instead of looping forever.
            if driver.current_url == last_url:
                last_url_repeats += 1
            else:
                last_url = driver.current_url
                last_url_repeats = 0
            if last_url_repeats >= 12:
                print(f"\n[!!!] Stuck on {last_url} for 12 iterations with no progress. "
                      f"Aborting to avoid an infinite loop.")
                break

            # Check for Microsoft SSO or Binusmaya login redirects
            if handle_sso_and_login_screens(driver):
                no_progress_counter += 1
                if modal_present(driver, SESSION_EXPIRED_PHRASES):
                    print("[!!!] 'Session has expired' modal will not close. "
                          "Your Beelingua session has actually expired â€” log in again in Firefox.")
                    break
                if no_progress_counter >= 10:
                    print("[!!!] Login/SSO screen not making progress. Aborting.")
                    break
                time.sleep(1)
                continue
            no_progress_counter = 0

            # Check if on summary / passed screen
            if handle_passed_or_summary_screen(driver):
                time.sleep(0.8)
                continue

            current_url = driver.current_url.lower()
            print(f"[*] Loop State Check: URL = {driver.current_url}")

            # State 1: Inside Exercise Content (/content/ in URL)
            if "/content/" in current_url:
                try:
                    if globals().get("PENDING_ACT"):
                        _remember_activity(globals()["PENDING_ACT"], driver)
                except Exception:
                    pass
                # Temporarily parked content (e.g. Hanzi-listening awaiting
                # answers): skip immediately instead of burning a cycle.
                try:
                    _base = (driver.current_url or "").split("?")[0]
                    if _base in (ATTEMPT_STORE.get("_skip_content") or []):
                        print("[*] Content parked (pending answers). Returning to list.")
                        _mark_activity_passed(globals().get("PENDING_ACT"))
                        return_to_activity_list(driver)
                        time.sleep(1.5)
                        continue
                except Exception:
                    pass
                # State 1a: Result page (/result/ in URL) - NEVER solve here.
                # Record the score and go back; the overview misreads score
                # digits ("15", "100") as question pagination otherwise.
                if "/result/" in current_url:
                    info = driver.execute_script("""
                    var t = (document.body.innerText || '');
                    var o = {text: t.slice(0, 400)};
                    var m = t.match(/(\\d{1,3})\\s*\\/\\s*100/) || t.match(/[Ss]core[^0-9]{0,20}(\\d{1,3})/);
                    o.score = m ? parseInt(m[1]) : null;
                    o.pass = /you passed|congratulations|excellent/i.test(t) && !/sorry[\\s\\S]{0,30}try again/i.test(t);
                    o.fail = /sorry/i.test(t) && /try again/i.test(t);
                    return o;
                    """)
                    score = info.get("score")
                    verdict = "PASS" if (info.get("pass") or (score is not None and score >= 60)) else (
                        "FAIL" if info.get("fail") else "UNKNOWN")
                    print(f"\n[RESULT] Score: {score} -> {verdict}")
                    try:
                        rkey = (driver.current_url or "").split("/result/")[0]
                        rec = ATTEMPT_STORE.setdefault("_results", {})
                        rec[rkey] = {"score": score, "verdict": verdict}
                        _save_attempt_store()
                        if verdict == "PASS":
                            _mark_activity_passed(globals().get("PENDING_ACT"), driver)
                            # (Map-node marking removed on purpose - see step4 note.)
                    except Exception:
                        pass
                    return_to_activity_list(driver)
                    time.sleep(1.5)
                    continue

                # Check for Video Material page. duration can be NaN when the
                # metadata has not loaded yet (headless) - assigning NaN to
                # currentTime throws a browser TypeError that used to kill the
                # whole pipeline, so only fast-forward once duration is finite.
                has_video = driver.execute_script("""
                const video = document.querySelector('video');
                if (!video) return false;
                if (isFinite(video.duration) && video.duration > 0) {
                    try {
                        video.currentTime = Math.max(0, video.duration - 0.1);
                    } catch (e) {}
                }
                try { video.play(); } catch (e) {}
                return true;
                """)
                if has_video:
                    print("[*] Video material detected! Fast-forwarded to end (duration - 0.1s). Waiting for completion...")
                    time.sleep(1.5)
                    # Check if completed status appears or return button is ready
                    is_completed = driver.execute_script("""
                    var txt = (document.body.innerText || '').toLowerCase();
                    return txt.includes('completed') || txt.includes('100%');
                    """)
                    print(f"[*] Video status completed: {is_completed}. Returning to activity list...")
                    if is_completed:
                        # Persist: this content is done. If the list keeps
                        # offering it with nothing else unlocked, stop spinning.
                        try:
                            vkey = (driver.current_url or "").split("?")[0]
                            done = ATTEMPT_STORE.setdefault("_done_content", [])
                            if vkey not in done:
                                done.append(vkey)
                            vtitle = driver.execute_script(
                                "var h = document.querySelector('h1');"
                                "return ((h && h.innerText) || document.title || '').trim().slice(0, 80);") or ""
                            if vtitle:
                                titles = ATTEMPT_STORE.setdefault("_done_titles", [])
                                if not any((e.get("t") if isinstance(e, dict) else e) == vtitle for e in titles):
                                    titles.append({"t": vtitle, "k": "video"})
                            _save_attempt_store()
                        except Exception:
                            pass
                        global _video_done_repeats
                        n = _video_done_repeats.get(vkey, 0) + 1
                        _video_done_repeats[vkey] = n
                        print(f"[*] Completed-video visits for this content: {n}")
                        if n >= 3:
                            print("\n" + "=" * 60)
                            print("[DONE] Video already completed 3x and the list offers")
                            print("[DONE] nothing new (next activities still locked).")
                            print("[DONE] Exiting cleanly - relaunch later to continue.")
                            print("=" * 60)
                            break
                    return_to_activity_list(driver)
                    time.sleep(1.5)
                    continue

                if is_on_question_screen(driver):
                    exercise_count += 1
                    print(f"\n" + "#" * 60)
                    print(f"       SOLVING EXERCISE #{exercise_count}")
                    print("#" * 60)
                    step5_solve_current_exercise(driver)
                    return_to_activity_list(driver)
                else:
                    # Fast classify first: exercise intros go to step4, passive
                    # material (notes) is recorded + skipped, unknown waits.
                    mat0 = _classify_content_page(driver)
                    if mat0 == "material":
                        _record_material_done(driver)
                        return_to_activity_list(driver)
                        continue
                    r4 = step4_click_start_or_continue_exercise(driver)
                    if r4 == "passed":
                        print("[*] Activity already passed. Returning to map/session...")
                        driver.get(class_home())
                        time.sleep(1.5)
                        continue
                    # Passive material (Bee Notes etc.): no video, no questions,
                        # no exercise intro - just opening it marks it complete.
                        # Positive markers only, so hydrating exercises are safe.
                        if not is_on_question_screen(driver):
                            if _classify_content_page(driver) == "material":
                                print("[*] Passive material page (notes). Marked done, returning to list.")
                                _record_material_done(driver)
                                return_to_activity_list(driver)
                time.sleep(0.8)
                continue

            # State 2: Activity List (/session/ in URL, not /content/)
            if "/session/" in current_url:
                activity_found = step3_click_active_activity(driver)
                if activity_found == "wait":
                    # Unit not finished, but nothing is clickable yet (the next
                    # row unlocks a little after the previous pass registers).
                    time.sleep(15)
                    driver.refresh()
                    time.sleep(3)
                    continue
                if activity_found in ("locked", "done"):
                    print("\n" + "=" * 60)
                    if activity_found == "locked":
                        print("[*] Session content locked or finished. Returning to map for next unit/checkpoint...")
                    else:
                        print("[*] All activities in this session completed! Returning to map for next unit/checkpoint...")
                        # A 'done' verdict can also come from a detection gap
                        # (e.g. the MC-Grammar name mismatch). Never skip a map
                        # node on a single verdict - require the SAME node to
                        # report done twice in a row before marking it passed.
                        _node = globals().get("LAST_CLICKED_MAP_NODE")
                        if _node and globals().get("_DONE_STREAK_NODE") == _node:
                            globals()["_DONE_STREAK_N"] = globals().get("_DONE_STREAK_N", 0) + 1
                        else:
                            globals()["_DONE_STREAK_NODE"] = _node
                            globals()["_DONE_STREAK_N"] = 1
                        if _node and globals().get("_DONE_STREAK_N", 0) >= 2:
                            PASSED_MAP_NODES.add(_node)
                            print(f"[*] Map node '{_node}' confirmed completed twice - advancing.")
                        else:
                            print("[*] List reported done - re-checking once before advancing.")
                    print("=" * 60)
                    driver.get(class_home())
                    time.sleep(1.5)
                    continue
                if isinstance(activity_found, str) and activity_found:
                    globals()["PENDING_ACT"] = activity_found
                    globals()["_LIST_WAIT_STREAK"] = 0
                    try:
                        _remember_activity(activity_found, driver)
                    except Exception:
                        pass
                if not activity_found:
                    confused_counter += 1
                    print(f"[!] Activity scanning failed/stuck (Confused count: {confused_counter}/3)...")
                    if confused_counter >= 3:
                        print("\n[!!!] SCRIPT CONFUSED 3 TIMES IN A ROW! Navigating back to main class home to restart flow...")
                        driver.get(class_home())
                        confused_counter = 0
                        time.sleep(1.5)
                        continue
                else:
                    confused_counter = 0
                time.sleep(1)
                continue

            # State 3: Course Modal is Open (Continue Unit button visible)
            if driver.find_elements(By.XPATH, "//button[contains(., 'Continue Unit') or contains(@class, 'btn-continue')]"):
                step2_click_continue_unit(driver)
                time.sleep(1)
                continue

            # State 3b: Off the LMS domain. Usually a binusmaya round trip in
            # flight - wait it out instead of bailing (that used to loop forever).
            if "lms.binus.ac.id" not in current_url:
                print(f"[*] Off LMS domain ({driver.current_url}) - waiting for redirect...")
                if wait_for_lms_redirect(driver, timeout=45):
                    print("[OK] Back on Beelingua.")
                    continue
                print("[*] No redirect. Re-requesting Beelingua...")
                driver.get("https://lms.binus.ac.id/beelingua")
                if wait_for_lms_redirect(driver, timeout=30):
                    continue
                print("\n[!!!] Stuck off the LMS domain and not authenticating.")
                print("[!!!] The persistent solver profile lost its Beelingua session.")
                print("[!!!] Re-run with --no-headless and log in via Microsoft SSO.")
                break

            # State 4: Map / Home screen
            try:
                _mp = get_map_progress(driver)
                if _mp:
                    _u = _mp.get("unit"); _c = _mp.get("cp"); _f = _mp.get("ft")
                    print(f"[*] Course progress: Unit {_u[0]}/{_u[1]} | CP {_c[0]}/{_c[1]} | FT {_f[0]}/{_f[1]}"
                          if _u and _c and _f else f"[*] Map progress: {_mp}")
                    if _u and _c and _u[0] >= _u[1] and _c[0] >= _c[1]:
                        print("\n" + "=" * 60)
                        print("[TARGET REACHED] All Units and Checkpoints are completed!")
                        print("[STOPPING] As requested, NOT starting the Final Test so user can finish it themselves.")
                        print("=" * 60)
                        break
                    if _f and _f[0] >= _f[1]:
                        print("\n" + "=" * 60)
                        print("[COURSE COMPLETE] Final Test done. Beelingua finished!")
                        print("=" * 60)
                        break
            except Exception:
                pass
            selected = step1_navigate_map_to_course(driver)
            if selected:
                if selected == "session" or "/session/" in driver.current_url.lower():
                    time.sleep(1)
                    continue
                step2_click_continue_unit(driver)
            else:
                _map_fails = globals().get("_map_fails", 0) + 1
                globals()["_map_fails"] = _map_fails
                if _map_fails >= 3:
                    print("\n" + "=" * 60)
                    print("[DONE] Map offers nothing enterable (final test not open yet).")
                    print("[DONE] Exiting cleanly - relaunch later to continue.")
                    print("=" * 60)
                    break
                print("[*] Waiting for map nodes or dismissing popups...")
                time.sleep(1)

    except KeyboardInterrupt:
        print("\n[!] Script stopped by user.")
    except Exception as e:
        # A dead geckodriver/Firefox (connection refused, invalid session id) used
        # to end the whole run at a random step. Relaunch the browser and resume
        # the pipeline instead - all progress is persisted server-side plus in
        # ATTEMPT_STORE, so restarting loses nothing.
        msg = str(e)
        dead_session = any(k in msg for k in (
            "Connection refused", "invalid session id", "Max retries exceeded",
            "SessionNotCreated", "WebDriverException", "target frame detached",
            "Unable to obtain", "connection reset"))
        if dead_session and _BROWSER_RESTARTS < MAX_BROWSER_RESTARTS:
            _BROWSER_RESTARTS += 1
            print(f"\n[!] Browser session died ({msg[:90]}). "
                  f"Relaunching and resuming "
                  f"(restart {_BROWSER_RESTARTS}/{MAX_BROWSER_RESTARTS})...")
            try:
                driver.quit()
            except Exception:
                pass
            time.sleep(6)
            return run_pipeline(headless=headless, reset_profile=False,
                                auto_login=auto_login, list_only=list_only, backend=backend)
        print(f"\n[!] Unexpected error: {e}")
    finally:
        print("[*] Finished. Closing browser...")
        try:
            driver.quit()
        except Exception:
            pass



if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Beelingua Auto-Pilot Solver")
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True,
                        help="Run Firefox in headless background mode (default: True). Use --no-headless to show window.")
    parser.add_argument("--reset-profile", action="store_true",
                        help="Discard the saved solver profile and re-seed it from your Firefox profile.")
    parser.add_argument("--no-auto-login", action="store_true",
                        help="Do not auto-relaunch a visible window for the one-time login.")
    parser.add_argument("--class-id", default=None,
                        help="Beelingua class UUID from the class-home URL. "
                             "Optional: when omitted, the solver auto-detects "
                             "your course after login (or set BEELINGUA_CLASS_ID).")
    parser.add_argument("--course", default="eng", choices=["eng", "chn", "eng2"],
                        help="Label used in log output (kept for compatibility).")
    parser.add_argument("--browser", default="firefox", choices=["firefox", "browse"],
                        help="Browser driver to use: firefox (Selenium GeckoDriver) or browse (Chrome relay).")
    parser.add_argument("--list-classes", action="store_true",
                        help="Show the Beelingua classes on this account, then exit.")
    args = parser.parse_args()
    CLASS_ID = args.class_id or os.environ.get("BEELINGUA_CLASS_ID", "")
    if CLASS_ID:
        print(f"[*] Target class: {CLASS_ID}")
    else:
        print("[*] No --class-id given. Will auto-detect your course after login.")
    run_pipeline(headless=args.headless, reset_profile=args.reset_profile,
                 auto_login=not args.no_auto_login, list_only=args.list_classes,
                 backend=args.browser)
