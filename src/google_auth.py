from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

# Minimal read-only Gmail + Sheets + Drive (only files created by this app)
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]


def load_google_credentials(
    token_path: Path,
    credentials_path: Path,
    *,
    interactive: bool = False,
) -> Credentials | None:
    """Load/refresh Google OAuth2 credentials. If interactive=True, opens browser consent flow."""
    creds: Credentials | None = None
    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), GOOGLE_SCOPES)
        except Exception:
            creds = None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(token_path, creds)
            return creds
        except Exception:
            creds = None

    if not interactive:
        return None

    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Google OAuth client file not found at: {credentials_path}\n"
            "To enable Google Sheets + Gmail OAuth:\n"
            "  1. Open https://console.cloud.google.com/apis/credentials\n"
            "  2. Enable 'Gmail API' and 'Google Sheets API'\n"
            "  3. Create OAuth Client ID -> Application type: Desktop app -> Download JSON\n"
            f"  4. Save it to: {credentials_path}\n"
            "  5. Re-run: ./google-auth.sh"
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), GOOGLE_SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    _save_token(token_path, creds)
    return creds


def _save_token(token_path: Path, creds: Credentials) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    try:
        token_path.chmod(0o600)
    except OSError:
        pass


def upsert_env_var(env_path: Path, key: str, value: str) -> None:
    """Safely update or append a key=value line in .env without touching other keys."""
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""

    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    if pattern.search(text):
        new_text = pattern.sub(f"{key}={value}", text)
    else:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        new_text = f"{text}{sep}{key}={value}\n"

    env_path.write_text(new_text, encoding="utf-8")
    try:
        env_path.chmod(0o600)
    except OSError:
        pass


def google_auth_status(token_path: Path, credentials_path: Path) -> dict[str, Any]:
    return {
        "credentials_file_exists": credentials_path.exists(),
        "token_file_exists": token_path.exists(),
        "credentials_path": str(credentials_path),
        "token_path": str(token_path),
    }
