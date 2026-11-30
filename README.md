# Beelingua Auto-Pilot Solver (Firefox + Gemini & Groq AI)

Automates Beelingua course exercises (vocabulary, grammar, listening comprehension, reading passages, and unit checkpoints) with Selenium + headless Firefox and fast AI reasoning (Groq, Gemini, and OpenRouter).

The solver automatically works through enrolled units and stops before the **Final Test (FT)** so students can take their final exam manually.

> **Disclaimer**: This is an educational automation tool designed for personal study assistance. Use it responsibly and in accordance with your institution's academic integrity policies.

---

## Features & Highlights

- **Multi-Tiered AI Reasoning**:
  - **Primary**: **Groq API** (`qwen/qwen3.8-27b`) answers multiple-choice, error-identification, and reading questions in **~0.20s** with near-100% accuracy.
  - **Audio Transcription**: Groq Whisper (`whisper-large-v3-turbo`) transcribes listening audio in **~0.4s–0.6s**.
  - **Fallback Ladder**: Automatically falls back to Google Gemini (`gemini-3.5-flash-lite`), OpenRouter, and Hugging Face Whisper when quotas are reached or models return 429 errors.
- **Smart Course & Level Navigation**:
  - Auto-detects in-progress levels and class UUIDs directly from your Beelingua dashboard.
  - Supports multi-language switching (`--course chinese`, `--course english`, or custom course codes).
- **Dual Browser Engines**:
  - **Firefox (Default)**: Fully standalone headless runner with cloned session persistence.
  - **Browse Relay**: Ultra-fast mode that drives your existing signed-in Chrome session without re-authenticating.
- **Robust Question Handlers**:
  - Multiple Choice (MCQ) with synthetic event dispatch and fast elimination.
  - Fill-in-the-Blank & Underline buttons with phrasal verb detection.
  - Drag-and-Drop / Matching blank ordering.
  - Grouped reading comprehension with shared passage extraction.
  - Fast-forwards passive video materials automatically.

---

## Requirements

- **Operating System**: Windows 10/11, macOS, or Linux
- **Python**: Version 3.10 or higher
- **Browser**: [Mozilla Firefox](https://www.mozilla.org/firefox/) (for default headless driver)
- **API Keys**:
  - **Google Gemini API Key** (Free): [Get API Key](https://aistudio.google.com/apikey)
  - *(Highly Recommended)* **Groq API Key** (Free tier): [Get API Key](https://console.groq.com/keys) for sub-second responses and fast audio transcription.
  - *(Optional)* **OpenRouter API Key** & **Hugging Face Token** for tertiary fallbacks.

---

## Quickstart & Installation

### 1. Clone & Set Up Virtual Environment

```powershell
# Clone the repository
git clone https://github.com/theonehzx/beelingua-solver.git
cd beelingua-solver

# Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # On Linux/macOS: source .venv/bin/activate

# Install required packages
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example -Destination .env
```

Open `.env` in your text editor and add your API keys:

```ini
# Required: Free Gemini key
GEMINI_API_KEY=AIzaSy...

# Highly Recommended: Groq key for ~25x faster execution & audio transcription
GROQ_API_KEY=gsk_...

# Optional Fallbacks
OPENROUTER_API_KEY=
HF_API_TOKEN=
```

---

## Running the Solver

### First Run: Initial SSO Login (Visible Window)

Run the solver with visible browser mode enabled once to log in via your BINUS Microsoft SSO account:

```powershell
python -X utf8 beelingua_solver.py --no-headless
```

1. Log into your university account in the opened Firefox window.
2. The solver will automatically capture the session profile into `~/.beelingua_solver/firefox-profile`.
3. Once logged in, your session persists across future runs.

### Subsequent Runs: Headless Auto-Pilot

Run the solver in headless background mode:

```powershell
python -X utf8 beelingua_solver.py
```

The solver will auto-detect your active enrolled course, navigate to in-progress units, solve exercises, and report live progress in your terminal.

---

## Command-Line Options

| Flag | Description |
|---|---|
| `--no-headless` | Opens a visible browser window (required for the first login). |
| `--course <NAME>` | Switches active course in multi-course dashboards (e.g. `--course chinese` or `--course english`). |
| `--class-id <UUID>` | Skips auto-detection and targets a specific course UUID directly. |
| `--list-classes` | Lists all classes and completion status discovered on your account. |
| `--browser <firefox\|browse>` | Selects browser backend: `firefox` (default Selenium driver) or `browse` (connects to active Chrome). |
| `--dry-run` | Navigates through maps, units, and content pages without answering or submitting. |
| `--limit-content N` | Stops after inspecting $N$ content pages (useful with `--dry-run`). |
| `--reset-profile` | Resets the saved solver Firefox profile and re-clones from your default browser. |
| `--no-auto-login` | Disables automatic visible relaunch if an expired session is detected. |

---

## Architecture & Developer Guide

For developers looking to extend the solver, debug DOM selectors, or understand the state machine architecture, consult:
- **[AGENTS.md](AGENTS.md)**: Deep technical architecture specification, state machine diagrams, question solver internals, and persistence schemas.
- **[TODO_VERIFY.md](TODO_VERIFY.md)**: Quality assurance checklist and test scenarios.

---

## License & Safety Safeguards

- **Safe Stopping Gate**: By default, the solver will never attempt the Final Test (FT).
- **Rate-Limit Throttling**: Interaction delays are calibrated (0.2s–0.5s) to avoid triggering LMS rate-limit thresholds.
