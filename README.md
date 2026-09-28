# Beelingua Auto-Pilot Solver (Firefox + Gemini AI)

Automates Beelingua course exercises (vocabulary, grammar, listening, reading)
with Selenium + headless Firefox and Google Gemini. It stops before the Final
Test so you can finish that yourself.

> Educational automation tool. Use it on your own coursework responsibly and in
> line with your institution's academic-integrity rules.

---

## What you need

- Windows 10/11, Python 3.10+, [Mozilla Firefox](https://www.mozilla.org/firefox/)
- A Google Gemini API key (free): https://aistudio.google.com/apikey
- A Beelingua account with an enrolled course (the solver auto-detects it
  after login; no course ID needed)

## Setup

```powershell
cd publish
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example -Destination .env
notepad .env   # paste your GEMINI_API_KEY
```

No extra config needed beyond your own Gemini key. `HF_API_TOKEN` and
`OPENROUTER_API_KEY` are optional fallbacks (audio transcription / text backup)
and can stay empty.

## Usage

First run (one-time login, visible browser):

```powershell
python -X utf8 beelingua_solver.py --no-headless
```

Log in via Microsoft SSO in the window that opens. The solver detects your
enrolled course automatically (if several, it picks the first unfinished one
and shows the rest). Re-run headless after:

```powershell
python -X utf8 beelingua_solver.py
```

Useful flags:

| Flag | Effect |
| --- | --- |
| `--class-id <UUID>` | Solve a specific class (skips auto-detect; the UUID is the end of your class URL `.../beelingua/student/class/<UUID>`) |
| `--list-classes` | Show the classes on this account with progress, then exit |
| `--no-headless` | Show the Firefox window (needed for the first login) |
| `--reset-profile` | Discard the saved solver profile and re-seed from Firefox |
| `--no-auto-login` | Don't auto-relaunch a visible window for login |

The solver saves its Firefox profile under `~/.beelingua_solver/firefox-profile`,
so one login survives across runs. Progress is also persisted server-side plus
in `~/.beelingua_solver/attempt_history.json`.

## Notes

- Stops automatically when all Units + Checkpoints are done; the Final Test is
  left untouched for you.
- If Gemini is rate-limited (429), the solver rotates fallback models, then
  tries OpenRouter (if configured), then the HuggingFace whisper fallback for
  audio questions.
- Never commit your `.env` — it is already in `.gitignore`.

## Disclaimer

For personal study automation only. You are responsible for complying with your
school's policies.
