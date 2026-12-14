# 🤖 LinkedIn AI Job Agent — 100% Free Autonomous Job Application & Outcome Pipeline

> **Find high-fit roles, summarize job posts, tailor 1-page CVs without hallucinating, auto-apply on LinkedIn Easy Apply & top Italian/EU company portals, track recruiter emails in Gmail, and visualize everything in a live Executive BI Google Sheet & Local Web UI — all on a 100% free stack.**

⭐ **If this project saves you hours of job hunting, please give it a Star on GitHub!**

---

## ✨ Key Features

- **🎯 Smart Fit Scoring & Job Summarization:** Evaluates every LinkedIn posting (`0–100` fit score) against your verified profile, extracting a concise job summary, work mode (Remote/Hybrid/On-site), salary info, matched skills, and missing skills in a single fast LLM call.
- **📄 Fast Base CV + Optional 1-Page LaTeX Tailoring:** Instantly reuses your polished base PDF for closely related roles (`default_for_related`), or compiles a tailored 1-page A4 LaTeX PDF (`pdflatex`) strictly grounded in your verified facts (**zero fabrication**).
- **⚡ LinkedIn Easy Apply Automation:** Uses your real persistent Chrome session (`./user_data` — **never stores your password**), handles LinkedIn's modern `<dialog>` modals, radio groups, dropdowns, resume upload, and pauses safely for human review whenever a sensitive/unverified question appears.
- **🌐 External ATS Auto-Applier (9 Italian & EU Portals):** Automatically applies to no-login company portals right from your queue:
  - **InRecruiting / Zucchetti** (`*.intervieweb.it` — #1 Italian enterprise ATS)
  - **Ashby** (`jobs.ashbyhq.com`)
  - **Greenhouse** (`job-boards.greenhouse.io` / `boards.greenhouse.io`)
  - **Avature** (`*.avature.net` — e.g., Deloitte Italia guest wizard)
  - **Phenom People** (`jobs-it.pwc.com`, `careers.abb`, `/apply?jobSeqNo=*`)
  - **Recruitee** (`*.recruitee.com` — e.g., Reply & EU tech firms)
  - **Lever** (`jobs.eu.lever.co` / `jobs.lever.co`)
  - **Factorial & Teamtailor** (`*.factorial*.com`, `*.teamtailor.com`)
- **📧 Gmail Recruiter Outcome Intelligence:** Scans your inbox (read-only) to automatically classify **Interview Invitations**, **Technical Assessments**, **Offers**, **Rejections**, and **Application Confirmations** (EN + IT, with a zero-token rule fallback if OpenRouter free-tier quota is reached), and auto-marks silent applications as **Ignored** after 14 days.
- **📊 Live Executive BI Google Sheet + Local Excel Workbook:** Syncs 3 formatted tabs (`Dashboard` with KPI cards, inline sparklines & donut chart, `Applications`, and `Email Log`) to both Google Sheets and `outputs/job_tracker.xlsx`.
- **🖥️ Local Web Control Center (`./ui.sh`):** Clean FastAPI dashboard at `http://127.0.0.1:8765` to inspect applications, manage queues, edit profile/search configs, and trigger runs.
- **⏰ Set-and-Forget Cron Automation:** Ready-to-use scripts for daily auto-apply + weekly Gmail summary sync.

---

## 🏗️ Pipeline Architecture

```text
LinkedIn Search ──► Pre-Filter & AI Fit Scorer (OpenRouter Free)
                         │
          ┌──────────────┴──────────────┐
          ▼                             ▼
   Easy Apply Bot               External ATS Bot (9 Portals)
   (Persistent Chrome)          (InRecruiting, Ashby, Greenhouse,
          │                      Avature, Phenom, Recruitee, Lever...)
          └──────────────┬──────────────┘
                         ▼
               SQLite Database (data/jobs.db)
                         │
         Gmail Outcome Sync (Read-Only OAuth2 / IMAP)
         (Invited / Assessment / Rejected / Ignored 14d+)
                         │
          ┌──────────────┴──────────────┐
          ▼                             ▼
   Google Sheets BI Dashboard     Local Excel + Web UI
```

---

## 🚀 Quick Start (100% Free Setup)

### Prerequisites
- **Python 3.11+** (`python3`, `python3-venv`)
- **Google Chrome** or Chromium (Playwright installs Chromium automatically)
- *(Optional)* `pdflatex` + `pdfinfo` (`sudo apt install texlive-latex-base texlive-latex-extra texlive-fonts-extra poppler-utils`) — only needed if you want dynamic LaTeX CV tailoring; **not required** if you upload your own `config/base_cv.pdf`!

---

### Step 1: Clone & Install (1 Command)

```bash
git clone https://github.com/asadbek08/job-agent.git
cd job-agent
./install.sh
```

`install.sh` creates `.venv`, installs Python packages + Playwright Chromium, and creates your local starter files (`.env`, `config/profile.yaml`, `config/search.yaml`, `config/base_cv.tex`) without touching anything that already exists.

---

### Step 2: Get a FREE OpenRouter API Key

1. Go to **[openrouter.ai](https://openrouter.ai/)** and sign up for free (no credit card required for `:free` models).
2. Open **[openrouter.ai/keys](https://openrouter.ai/keys)** → click **Create Key** → copy your `sk-or-v1-...` key.
3. Open `.env` and paste your key:

```env
OPENROUTER_API_KEY=sk-or-v1-your-free-key-here

# Free models (zero cost!)
OPENROUTER_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
OPENROUTER_FAST_MODEL=nvidia/nemotron-3.5-lightning:free
```

> **Tip:** OpenRouter free accounts include a daily free-model request allowance. If it ever hits the daily cap during Gmail sync, the agent automatically falls back to its built-in zero-token English/Italian email classifier so your pipeline never breaks!

---

### Step 3: Add Your Profile & Base CV

1. **Place your 1-page PDF resume** at:
   ```text
   config/base_cv.pdf
   ```
2. **Edit `config/profile.yaml`** with your real contact info, links, verified work experience, skills, languages, and logistics.
   - *(Optional for Italian portals like InRecruiting, PwC, Deloitte)*: uncomment `date_of_birth` and `gender` under `identity:` if you want those portals auto-filled.
3. **Edit `config/search.yaml`** to customize your target roles, LinkedIn locations/geoIds, daily apply caps, and excluded companies (add your current/past employers!).
4. Run the interactive setup wizard to confirm visa, work authorization, and salary fields:
   ```bash
   ./setup.sh
   ```

---

### Step 4: Connect LinkedIn Safely (No Password Stored)

```bash
./login.sh
```

1. A real Chrome window opens to LinkedIn using a local persistent profile folder (`./user_data`, which is gitignored).
2. Log in manually (including 2FA if enabled).
3. Return to the terminal and press **Enter** — your session is saved locally and reused automatically on future runs.

---

### Step 5: Connect Gmail + Google Sheets (100% Free)

Connecting Gmail & Google Sheets gives you automatic outcome tracking (who invited you, rejected you, or ignored you) and a live cloud BI Dashboard.

#### Option A: Google Cloud OAuth2 (Recommended — Gmail + Live Google Sheets)
1. Go to **[console.cloud.google.com](https://console.cloud.google.com/)** → create a new project (e.g., `Job Tracker`).
2. In the left menu, go to **APIs & Services → Library**, and enable these two free APIs:
   - **Gmail API**
   - **Google Sheets API**
3. Go to **Google Auth Platform → Audience** (or **OAuth consent screen**):
   - Choose **External**, fill in App Name & your email.
   - Under **Test users**, add **your own Gmail address** (required while the app is in Testing mode).
   - *(Optional)* Click **Publish App** later if you want tokens to last indefinitely instead of refreshing every 7 days in Testing mode.
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app** → Create → **Download JSON**.
5. Save the downloaded file as:
   ```bash
   cp ~/Downloads/client_secret_*.json config/google_credentials.json
   chmod 600 config/google_credentials.json
   ```
6. Authorize once in your browser:
   ```bash
   ./google-auth.sh
   ```
   - Click **Continue** on the "Google hasn't verified this app" warning (it's your own private GCP project).
   - The script automatically creates your formatted **AI Job Application Tracker** Google Sheet and saves `GOOGLE_SHEET_ID` into `.env`!

#### Option B: Simpler Gmail-Only Setup (IMAP App Password + Local Excel)
If you don't want to create a Google Cloud project:
1. Enable 2-Step Verification on your Google Account → create a **Gmail App Password** at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
2. Add to `.env`:
   ```env
   GMAIL_ADDRESS=your.email@gmail.com
   GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
   ```
3. Run `./sync-tracker.sh` — Gmail outcomes will sync into your styled local Excel workbook (`outputs/job_tracker.xlsx`).

---

## 🎮 Daily Usage Commands

| Command | What It Does |
| :--- | :--- |
| `.venv/bin/python main.py check` | Preflight check (env, profile, OpenRouter, Google/Gmail, LaTeX) |
| `./dry-run.sh 3` | Safe dry-run: scores jobs, fills forms, takes pre-submit screenshots **without** clicking Submit |
| `./auto-apply.sh` | Live run: discovers jobs, scores fit, submits Easy Apply up to your daily cap, queues external ATS roles |
| `.venv/bin/python main.py apply-queue --auto-submit` | Reviews `needs_review` Easy Apply jobs + auto-applies to supported External ATS portals |
| `.venv/bin/python main.py apply-queue --external-only --auto-submit --headless` | Runs only supported External ATS portals headlessly |
| `./sync-tracker.sh` | Scans Gmail for recruiter responses, marks 14d+ silent roles as `Ignored`, updates Google Sheets + Excel |
| `.venv/bin/python main.py summary` | Prints full pipeline funnel stats & recent recruiter email updates |
| `./ui.sh` | Launches the local Web Control Center at `http://127.0.0.1:8765` |

---

## ⏰ Optional: Automated Daily Apply & Weekly Gmail Summary (Linux Cron)

Run `crontab -e` and add (replace `/path/to/linkedin-job-agent` with your clone path):

```cron
# Daily auto-apply (LinkedIn Easy Apply + supported External ATS) at 09:30
30 9 * * * /path/to/linkedin-job-agent/scripts/cron-daily-apply.sh

# Weekly Gmail outcome sync & summary every Sunday at 19:00
0 19 * * 0 /path/to/linkedin-job-agent/scripts/cron-weekly-gmail-summary.sh
```

Both scripts use `flock` locking (no overlapping runs), automatically import your desktop session `DISPLAY` / `XAUTHORITY` on Linux, and write logs to `logs/`.

---

## 🛡️ Safety, Privacy & Anti-Fabrication Guarantees

- **Zero Credential Leaks:** `.env`, `config/profile.yaml`, `config/search.yaml`, `config/base_cv.pdf`, `config/google_credentials.json`, `data/`, `outputs/`, `logs/`, and `user_data/` are all in `.gitignore`.
- **Zero CV/Answer Fabrication:** Every screening answer and tailored CV bullet is strictly constrained to `config/profile.yaml`. Missing personal/legal fields (`TODO_CONFIRM`, unverified skills, date of birth, gender) pause cleanly as `needs_review` with an audit screenshot in `outputs/audit/`.
- **Respects Anti-Bot & Login Boundaries:** Never attempts to solve or bypass CAPTCHAs, Turnstile, or security checkpoints. Login-wall enterprise portals (Workday, SAP SuccessFactors) are cleanly flagged for manual application with your prepared CV packet.
- **Read-Only Gmail Scope:** Uses `gmail.readonly` — never sends, deletes, or modifies your emails.

---

## 🧪 Running Tests

```bash
.venv/bin/pytest -q tests/
```

---

## ⭐ Support

If this saved you hours of repetitive job applications or helped you land interviews:
- **Give this repo a ⭐ Star** on GitHub!
- Share it with friends who are job hunting.
- Issues and Pull Requests for additional regional ATS adapters are very welcome!

## 📄 License

[MIT License](LICENSE)
