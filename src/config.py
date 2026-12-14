from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
DATA_DIR = ROOT_DIR / "data"
OUTPUTS_DIR = ROOT_DIR / "outputs"
USER_DATA_DIR = ROOT_DIR / "user_data"


@dataclass
class AppConfig:
    root_dir: Path
    env_path: Path
    openrouter_api_key: str
    openrouter_model: str
    openrouter_fast_model: str
    telegram_bot_token: str
    telegram_chat_id: str
    google_credentials_path: Path
    google_token_path: Path
    google_sheet_id: str
    gmail_address: str
    gmail_app_password: str
    tracker_xlsx_path: Path
    profile: dict[str, Any]
    search: dict[str, Any]
    base_cv_tex: Path
    base_cv_pdf: Path
    db_path: Path
    outputs_dir: Path
    user_data_dir: Path


def load_yaml(path: Path) -> dict[str, Any]:
    target = path
    if not target.exists():
        example = path.with_name(f"{path.stem}.example{path.suffix}")
        if example.exists():
            target = example
    with target.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_config(root_dir: Path | None = None) -> AppConfig:
    base = root_dir or ROOT_DIR
    env_path = base / ".env"
    load_dotenv(env_path, override=False)

    cfg_dir = base / "config"
    data_dir = base / "data"
    outputs_dir = base / "outputs"
    user_data_dir = base / "user_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    outputs_dir.mkdir(parents=True, exist_ok=True)
    user_data_dir.mkdir(parents=True, exist_ok=True)

    creds_env = os.getenv("GOOGLE_CREDENTIALS_PATH", "").strip()
    google_creds = Path(creds_env).expanduser() if creds_env else (cfg_dir / "google_credentials.json")

    return AppConfig(
        root_dir=base,
        env_path=env_path,
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free").strip(),
        openrouter_fast_model=os.getenv("OPENROUTER_FAST_MODEL", "nvidia/nemotron-3.5-lightning:free").strip(),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        google_credentials_path=google_creds,
        google_token_path=data_dir / "google_token.json",
        google_sheet_id=os.getenv("GOOGLE_SHEET_ID", "").strip(),
        gmail_address=os.getenv("GMAIL_ADDRESS", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
        tracker_xlsx_path=outputs_dir / "job_tracker.xlsx",
        profile=load_yaml(cfg_dir / "profile.yaml"),
        search=load_yaml(cfg_dir / "search.yaml"),
        base_cv_tex=cfg_dir / "base_cv.tex",
        base_cv_pdf=cfg_dir / "base_cv.pdf",
        db_path=data_dir / "jobs.db",
        outputs_dir=outputs_dir,
        user_data_dir=user_data_dir,
    )


def find_unconfirmed_profile_fields(profile: dict[str, Any]) -> list[str]:
    """Return dotted paths for any TODO_CONFIRM placeholder still in profile.yaml."""
    missing: list[str] = []

    def _walk(obj: Any, prefix: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, f"{prefix}.{k}" if prefix else str(k))
        elif isinstance(obj, list):
            for idx, v in enumerate(obj):
                _walk(v, f"{prefix}[{idx}]")
        elif isinstance(obj, str) and "TODO_CONFIRM" in obj:
            missing.append(prefix)

    _walk(profile)
    return missing
