# Beelingua Auto-Pilot Solver (Firefox + Gemini & Groq AI)

Automates Beelingua course exercises (vocabulary, grammar, listening comprehension, reading passages, and unit checkpoints) with Selenium + headless Firefox and fast AI reasoning (Groq, Gemini, and OpenRouter).

The solver automatically works through enrolled units and stops before the **Final Test (FT)** so students can take their final exam manually.

> **Disclaimer**: This is an educational automation tool designed for personal study assistance. Use it responsibly and in accordance with your institution's academic integrity policies.

---

[📖 **Baca Panduan Bahasa Indonesia (Santai) di Bawah**](#-panduan-bahasa-indonesia-santai)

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

---
---

# 🇮🇩 Panduan Bahasa Indonesia (Santai)

Bot auto-pilot buat ngerjain tugas, quiz, latihan listening, reading, sampai checkpoint di Beelingua secara otomatis pake AI. Bot ini otomatis ngerjain unit yang belum kelar dan **berhenti sebelum Final Test (FT)** biar ujian akhirnya tetep kamu kerjain sendiri secara aman.

> **Catatan**: Script ini dibikin buat bantu belajar dan eksplorasi otomasi. Gunakan dengan bijak dan tetap taati aturan kampus masing-masing ya!

---

### Fitur Keren & Keunggulannya

1. **AI Super Ngebut (Groq + Gemini)**:
   - **Groq API (`qwen3.8-27b`)**: Jawab soal grammar, error identification, dan reading cuma butuh **~0.2 detik** per soal dengan akurasi hampir 100%.
   - **Groq Whisper (`whisper-large-v3-turbo`)**: Transkrip audio listening kelar dalam **~0.5 detik** tanpa makan RAM/GPU lokal.
   - **Fallback Aman**: Kalau Groq atau Gemini lagi kena limit/kuota habis, bot otomatis ganti model cadangan (OpenRouter / Hugging Face).
2. **Auto-Detect Mata Kuliah & Unit**:
   - Gak usah repot copy-paste UUID kelas, bot langsung deteksi level yang lagi aktif/in-progress.
   - Bisa ganti kursus gampang (misal: `--course chinese` buat kelas Mandarin atau `--course english`).
3. **Dua Pilihan Browser**:
   - **Firefox (Bawaan)**: Jalan di background (headless), login sekali langsung kesimpen selamanya di profile lokal.
   - **Browse Relay**: Bisa langsung nebeng ke Google Chrome kamu yang udah kebuka dan udah login.
4. **Support Segala Macam Bentuk Soal**:
   - Pilihan ganda biasa (MCQ) dengan eliminasi opsi salah.
   - Soal isian / garis bawah (fill-in-the-blank) lengkap dengan deteksi verb/phrasal verb.
   - Drag and drop kata/kalimat.
   - Soal reading panjang dengan banyak sub-pertanyaan.
   - Materi video otomatis di-fast-forward sampai selesai.

---

### Yang Perlu Disiapin

- Laptop/PC: Windows 10/11, Mac, atau Linux.
- Python minimal versi 3.10.
- Browser [Mozilla Firefox](https://www.mozilla.org/firefox/) (karena Selenium jalan lewat Firefox headless).
- **API Key** (Gratisan):
  - **Google Gemini API Key** (Wajib): Ambil gratis di [Google AI Studio](https://aistudio.google.com/apikey).
  - **Groq API Key** (Sangat direkomendasikan biar super ngebut): Ambil gratis di [Groq Console](https://console.groq.com/keys).
  - *(Opsional)* OpenRouter atau Hugging Face Token buat cadangan darurat.

---

### Cara Install & Setup (Langkah Cepat)

#### 1. Buka Terminal / PowerShell, Clone & Install

```powershell
# Clone repo ini
git clone https://github.com/theonehzx/beelingua-solver.git
cd beelingua-solver

# Bikin virtual environment biar rapi
python -m venv .venv

# Aktifin virtual environment
.\.venv\Scripts\Activate.ps1   # Kalo di Mac/Linux: source .venv/bin/activate

# Install library yang dibutuhin
pip install -r requirements.txt
```

#### 2. Atur API Key di `.env`

Copy file contoh pengaturan:

```powershell
Copy-Item .env.example -Destination .env
```

Buka file `.env` pakai Notepad atau teks editor favoritmu, terus isi API Key kamu:

```ini
# Wajib diisi (API Key Gemini kamu)
GEMINI_API_KEY=AIzaSy...

# Sangat disarankan diisi biar jawabnya secepat kilat (~0.2 detik!)
GROQ_API_KEY=gsk_...

# Sisanya bisa dikosongin dulu kalau gak ada
OPENROUTER_API_KEY=
HF_API_TOKEN=
```

---

### Cara Pakai

#### Langkah 1: Login Pertama Kali (Jendela Browser Terbuka)

Khusus pas pertama kali pakai, jalanin perintah ini biar jendela browser Firefox kebuka:

```powershell
python -X utf8 beelingua_solver.py --no-headless
```

1. Browser Firefox bakal kebuka otomatis nampilin halaman login Binus / Microsoft SSO.
2. Login akun kamu kayak biasa sampai masuk ke halaman utama Beelingua.
3. Setelah login berhasil, session kamu langsung otomatis disimpen ke folder `~/.beelingua_solver/firefox-profile`. Jadi kamu gak perlu ketik password atau login lagi buat seterusnya!

#### Langkah 2: Tinggal Duduk Manis (Jalan Headless di Background)

Untuk pemakaian seterusnya, kamu tinggal jalanin tanpa flag tambahan:

```powershell
python -X utf8 beelingua_solver.py
```

Bot bakal langsung jalan senyap di background tanpa buka jendela browser. Progres pengerjaan soal dan skor bakal muncul rapi langsung di terminal kamu!

---

### Perintah & Opsi Tambahan yang Sering Dipakai

| Perintah | Fungsinya |
|---|---|
| `python -X utf8 beelingua_solver.py --no-headless` | Buka jendela Firefox biar kelihatan proses klik-kliknya (wajib pas login awal). |
| `python -X utf8 beelingua_solver.py --course chinese` | Ganti kursus aktif ke Bahasa Mandarin (atau ganti nama kursus lain). |
| `python -X utf8 beelingua_solver.py --dry-run` | Cuma ngecek alur jalan (buka unit & soal) tanpa jawab atau submit jawaban apa-apa. |
| `python -X utf8 beelingua_solver.py --list-classes` | Nampilin daftar semua kelas & progres yang ada di akun kamu. |
| `python -X utf8 beelingua_solver.py --class-id <UUID>` | Langsung targetin ID kelas tertentu (kalo gamau pake auto-detect). |
| `python -X utf8 beelingua_solver.py --reset-profile` | Hapus sesi login tersimpan dan mulai ulang seeding profil browser. |

---

### Pertanyaan yang Sering Muncul (FAQ)

- **Apakah Final Test (FT) bakal otomatis dikerjain?**
  > **Gak bakal!** Bot ini punya sistem pengaman yang otomatis berhenti begitu semua Unit dan Checkpoint beres. Final Test sengaja disisain biar kamu kerjain sendiri dengan tenang.
- **Apakah token atau password saya bakal bocor ke GitHub?**
  > **Aman 100%!** File `.env`, data sesi, cookies, dan token login udah masuk ke daftar `.gitignore` dan gak bakal pernah ter-upload ke repository git.
