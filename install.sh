#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

echo "=== LinkedIn AI Job Agent — 1-Command Setup ==="
if [[ ! -d ".venv" ]]; then
  python3 -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q
.venv/bin/playwright install chromium

# Bootstrap starter configs without overwriting existing user files
[[ -f .env ]] || { cp .env.example .env; echo "Created .env from .env.example"; }
[[ -f config/profile.yaml ]] || { cp config/profile.example.yaml config/profile.yaml; echo "Created config/profile.yaml from template"; }
[[ -f config/search.yaml ]] || { cp config/search.example.yaml config/search.yaml; echo "Created config/search.yaml from template"; }
[[ -f config/base_cv.tex ]] || { cp config/base_cv.example.tex config/base_cv.tex; echo "Created config/base_cv.tex from template"; }

echo ""
echo "Setup complete! Next steps:"
echo "  1. Add your free OPENROUTER_API_KEY in .env (https://openrouter.ai/keys)"
echo "  2. Edit config/profile.yaml and place your 1-page CV PDF at config/base_cv.pdf"
echo "  3. Run ./setup.sh to confirm visa/salary fields"
echo "  4. Run ./login.sh once to log into LinkedIn"
echo "  5. (Optional) Run ./google-auth.sh to connect Gmail + Google Sheets"
echo "  6. Test with ./dry-run.sh 2  or launch Web UI with ./ui.sh"
