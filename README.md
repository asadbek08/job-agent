# Job Agent

Automated LinkedIn and external ATS job application pipeline with AI fit scoring, 1-page LaTeX CV tailoring, Gmail recruiter outcome tracking, Google Sheets / Excel reporting, and a local web control center. Runs entirely on a free stack (Playwright, OpenRouter free models, SQLite, and Google OAuth2).

![Job Agent Overview](docs/screenshots/overview.png)

**60-Second Onboarding Walkthrough:** [Watch `docs/demo/onboarding.mp4`](docs/demo/onboarding.mp4) (clone, free OpenRouter key, 1-click CV PDF auto-fill, LinkedIn + Gmail/Sheets setup, and pipeline dashboard).

---

## Overview

Job Agent automates the repetitive parts of job applications while keeping strict guardrails against fabricating experience or bypassing security gates:

- **Job discovery and fit scoring:** Searches LinkedIn across configured roles and regions, filters excluded titles and companies deterministically, scores each role (`0-100`) against your verified profile, and extracts a structured summary (work mode, salary, matched skills, missing skills).
- **CV selection and 1-page tailoring:** Reuses your base PDF directly for closely related roles (`default_for_related`) for speed, or compiles a tailored 1-page A4 PDF via `pdflatex` constrained strictly to facts in `config/profile.yaml`.
- **LinkedIn Easy Apply automation:** Uses a local persistent Chrome profile (`./user_data` — no password is ever stored), fills screening forms, uploads the selected PDF, saves pre-submit audit screenshots, and pauses for human review on missing or unverified fields.
- **External ATS automation:** Applies automatically to queued postings across 9 no-login European and Italian company portals (see table below).
- **Gmail outcome tracking:** Reads recruiter emails (read-only) to update each application's stage (`Applied`, `Application Received`, `Assessment`, `Interview Invitation`, `Offer`, `Rejected`) and marks silent applications as `Ignored` after 14 days. Includes a deterministic English/Italian fallback classifier when free LLM quotas are exhausted.
- **Spreadsheets and local web UI:** Syncs a formatted 3-tab workbook (`Dashboard`, `Applications`, `Email Log`) to both Google Sheets and `outputs/job_tracker.xlsx`, alongside a local FastAPI dashboard.

```text
LinkedIn Search -> Pre-Filter & Fit Scorer (OpenRouter Free)
                        |
         +--------------+--------------+
         v                             v
  Easy Apply Bot               External ATS Bot (9 Portals)
  (Persistent Chrome)          (InRecruiting, Ashby, Greenhouse,
         |                      Avature, Phenom, Recruitee, Lever...)
         +--------------+--------------+
                        v
                SQLite (data/jobs.db)
                        |
        Gmail Outcome Sync (Read-Only OAuth2 / IMAP)
        (Invited / Assessment / Rejected / Ignored 14d+)
                        |
         +--------------+--------------+
         v                             v
  Google Sheets Dashboard      Local Excel + Web UI
```

---

## Web Control Center

Launch the local interface at `http://127.0.0.1:8765` with `./ui.sh`.

### Applications Board

Track queued external ATS packets, roles awaiting human review, submitted applications, interviews, and closed outcomes across board, list, and timeline views.

![Applications Kanban Board](docs/screenshots/applications-board.png)

### Skill Match & Submission Audit

Inspect matched and missing skills, logged screening answers, and the captured pre-submit screenshot for every application.

![Application Detail Drawer](docs/screenshots/application-detail.png)

### Profile, Country-Aware Visa Rules & Base CV Studio

Upload your CV PDF to auto-fill profile fields in one click, then review country-specific sponsorship rules, target regions, dealbreakers, on-demand JD scoring, and live `pdflatex` CV compilation directly from the browser.

![Profile and CV Studio](docs/screenshots/profile-cv.png)

---

## Supported External ATS Portals

`python main.py apply-queue` classifies queued external links automatically and processes no-login portals while flagging account-gated enterprise portals for manual submission with your prepared CV packet.

| Platform | URL Pattern | Mode |
| :--- | :--- | :--- |
| **InRecruiting / Zucchetti** | `*.intervieweb.it` | Automated (cookie dismiss + direct guest form) |
| **Ashby** | `jobs.ashbyhq.com` | Automated (single-page form) |
| **Greenhouse** | `job-boards.greenhouse.io`, `boards.greenhouse.io` | Automated (single-page form + React-Select) |
| **Avature** | `*.avature.net` | Automated (multi-step guest wizard, e.g. Deloitte) |
| **Phenom People** | `/apply?jobSeqNo=*`, `jobs-it.pwc.com`, `careers.abb` | Automated (multi-step guest wizard) |
| **Recruitee** | `*.recruitee.com` | Automated (single-page form) |
| **Lever** | `jobs.eu.lever.co`, `jobs.lever.co` | Automated (single-page form) |
| **Factorial** | `*.factorial.com`, `*.factorialhr.com` | Automated (single-page form) |
| **Teamtailor** | `*.teamtailor.com` | Automated (single-page form) |
| Workday / SAP SuccessFactors / Custom | `*.myworkdayjobs.com`, `/talentcommunity/apply/*` | Flagged as manual (requires account creation) |

---

## Setup Guide (Free Stack)

### Prerequisites

- **Python 3.11+** (`python3`, `python3-venv`)
- **Google Chrome** or Chromium
- *(Optional)* `pdflatex` and `pdfinfo` (`sudo apt install texlive-latex-base texlive-latex-extra texlive-fonts-extra poppler-utils`) — only needed for dynamic LaTeX CV tailoring; not required if you use `config/base_cv.pdf` directly.

### 1. Clone and Install

```bash
git clone https://github.com/asadbek08/job-agent.git
cd job-agent
./install.sh
```

`install.sh` creates `.venv`, installs Python dependencies and Playwright Chromium, and copies `.env.example` and `config/*.example.*` into local starter files without overwriting existing configs.

### 2. Configure a Free OpenRouter API Key

1. Create a free account at [openrouter.ai](https://openrouter.ai/) (no credit card required for `:free` models).
2. Generate an API key at [openrouter.ai/keys](https://openrouter.ai/keys).
3. Add the key to `.env`:

```env
OPENROUTER_API_KEY=sk-or-v1-your-key-here

# Free-tier models (zero cost)
OPENROUTER_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
OPENROUTER_FAST_MODEL=nvidia/nemotron-3.5-lightning:free
```

### 3. Upload Your CV and Auto-Fill Profile

**Fastest way (Web UI):** Launch `./ui.sh`, open `http://127.0.0.1:8765`, go to **Profile & CV**, and drag-and-drop your CV PDF onto **Upload CV PDF & Auto-Fill**. It saves `config/base_cv.pdf`, extracts your contact details, links, languages, experience, projects, and skills automatically, and populates the form — just review your visa/salary rules and click **Save profile.yaml**.

**Or manually via files:**
1. Place your 1-page resume PDF at `config/base_cv.pdf`.
2. Edit `config/profile.yaml` with your contact details, verified experience, skills, languages, and work authorization settings.
   - Some Italian and European portals (such as InRecruiting, PwC, and Deloitte) require date of birth or gender fields. Uncomment `date_of_birth` and `gender` under `identity:` in `config/profile.yaml` if you want those portals auto-filled.
3. Edit `config/search.yaml` to configure LinkedIn search queries, locations, daily caps, and excluded companies.
4. Run the interactive check to confirm visa, authorization, and salary fields:

```bash
./setup.sh
```

### 4. Connect LinkedIn

```bash
./login.sh
```

A Chrome window opens using a local persistent profile (`./user_data`, excluded from git). Sign in to LinkedIn manually (including 2FA), then press **Enter** in the terminal. Your session is reused automatically on future runs without storing credentials.

### 5. Connect Gmail and Google Sheets

#### Option A: Google Cloud OAuth2 (Gmail + Live Google Sheets)

1. Open [console.cloud.google.com](https://console.cloud.google.com/) and create a project (for example, `Job Tracker`).
2. Under **APIs & Services -> Library**, enable:
   - **Gmail API**
   - **Google Sheets API**
3. Under **Google Auth Platform -> Audience** (or **OAuth consent screen**):
   - Select **External** and complete the required app name and email fields.
   - Add your Gmail address under **Test users**.
   - *(Optional)* Publish the app to Production if you want OAuth refresh tokens to persist beyond Google's 7-day Testing-mode expiration.
4. Under **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**:
   - Choose **Desktop app**, create the client, and download the JSON file.
5. Move the JSON file into place and run the authorization helper:

```bash
cp ~/Downloads/client_secret_*.json config/google_credentials.json
chmod 600 config/google_credentials.json
./google-auth.sh
```

The script requests `gmail.readonly` and `spreadsheets` scopes, creates your formatted Google Sheet automatically, and writes `GOOGLE_SHEET_ID` to `.env`.

#### Option B: Gmail App Password Only (IMAP + Local Excel)

If you prefer not to configure Google Cloud:

1. Enable 2-Step Verification on your Google account and create an App Password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
2. Add it to `.env`:

```env
GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
```

3. Run `./sync-tracker.sh` to sync Gmail outcomes directly into `outputs/job_tracker.xlsx`.

---

## Usage

| Command | Description |
| :--- | :--- |
| `.venv/bin/python main.py check` | Verify environment, profile completeness, OpenRouter, Google/Gmail, and LaTeX |
| `./dry-run.sh 3` | Score jobs and fill forms without clicking Submit (saves audit screenshots) |
| `./auto-apply.sh` | Run daily LinkedIn discovery, scoring, CV preparation, and Easy Apply up to daily caps |
| `.venv/bin/python main.py apply-queue --auto-submit` | Retry queued `needs_review` Easy Apply jobs and apply to supported external ATS portals |
| `.venv/bin/python main.py apply-queue --external-only --auto-submit --headless` | Process supported external ATS portals headlessly |
| `./sync-tracker.sh` | Scan Gmail for recruiter responses, mark 14d+ silent roles as `Ignored`, and sync Sheets/Excel |
| `.venv/bin/python main.py summary` | Print pipeline funnel totals and recent recruiter email updates |
| `./ui.sh` | Start the local Web Control Center at `http://127.0.0.1:8765` |

---

## Scheduled Automation (Linux Cron)

Edit your crontab with `crontab -e` and replace `/path/to/job-agent` with your clone directory:

```cron
# Daily auto-apply (LinkedIn Easy Apply + supported external ATS) at 09:30
30 9 * * * /path/to/job-agent/scripts/cron-daily-apply.sh

# Weekly Gmail outcome sync and pipeline summary every Sunday at 19:00
0 19 * * 0 /path/to/job-agent/scripts/cron-weekly-gmail-summary.sh
```

Both scripts use `flock` locking to prevent overlapping runs, import your desktop session `DISPLAY`/`XAUTHORITY` automatically, and write logs to `logs/`.

---

## Safety and Privacy

- **Secrets and personal data stay local:** `.env`, `config/profile.yaml`, `config/search.yaml`, `config/base_cv.pdf`, `config/base_cv.tex`, `config/google_credentials.json`, `data/`, `outputs/`, `logs/`, and `user_data/` are gitignored.
- **No fabrication:** Screening answers and tailored CV bullets are strictly constrained to verified entries in `config/profile.yaml`. Unconfirmed or missing fields pause the application as `needs_review` with a screenshot in `outputs/audit/`.
- **Anti-bot compliance:** The agent never attempts to solve or bypass CAPTCHAs, Turnstile challenges, or login walls; it stops and flags the role for manual review.
- **Read-only email access:** Gmail integration uses the `gmail.readonly` scope and never sends, modifies, or deletes messages.

---

## Tests

```bash
.venv/bin/pytest -q tests/
```

---

## Contributing and Support

Issues and pull requests adding new regional ATS adapters or improving form detection are welcome. If you find this project useful, consider starring the repository.

## License

[MIT](LICENSE)
