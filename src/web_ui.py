from __future__ import annotations

import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import AppConfig, ROOT_DIR, find_unconfirmed_profile_fields, load_config
from .cv_parser import extract_pdf_text, parse_cv_to_profile
from .cv_tailor import CVTailor
from .db import JobDatabase
from .llm import OpenRouterClient
from .matcher import JobMatcher
from .models import JobPosting, PipelineStage
from .runner import cmd_check, cmd_sync
from .tracker_sheets import sync_all_spreadsheets


UI_DIR = Path(__file__).resolve().parent / "ui"

COMMON_GEOS = [
    {"id": "105968381", "displayName": "Turin, Piedmont, Italy"},
    {"id": "103350119", "displayName": "Italy"},
    {"id": "101282230", "displayName": "Germany"},
    {"id": "106693272", "displayName": "Switzerland"},
    {"id": "105015875", "displayName": "France"},
    {"id": "106049128", "displayName": "Kazakhstan"},
    {"id": "107734735", "displayName": "Uzbekistan"},
    {"id": "102478259", "displayName": "Milan, Lombardy, Italy"},
    {"id": "102975856", "displayName": "Rome, Latium, Italy"},
    {"id": "106967730", "displayName": "Berlin, Germany"},
    {"id": "100477049", "displayName": "Munich, Bavaria, Germany"},
    {"id": "102436504", "displayName": "Zurich, Switzerland"},
    {"id": "101643778", "displayName": "Paris, Île-de-France, France"},
    {"id": "105633514", "displayName": "Almaty, Kazakhstan"},
    {"id": "118368896", "displayName": "Tashkent, Uzbekistan"},
]


class RunActionRequest(BaseModel):
    auto_submit: bool = False
    max_apply: int | None = Field(default=None, ge=1, le=50)
    cv_mode: Literal["auto", "default_only", "always_tailor"] = "auto"
    clear_stamp: bool = False


class SyncActionRequest(BaseModel):
    sheets_only: bool = False


class TailorActionRequest(BaseModel):
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    location: str = "Turin, Italy"
    jd_text: str = Field(min_length=20)


class ApplicationPatchRequest(BaseModel):
    pipeline_stage: PipelineStage | None = None
    reason: str | None = None
    sync_spreadsheets: bool = False


class SearchConfigPayload(BaseModel):
    config: dict[str, Any]


class ProfileConfigPayload(BaseModel):
    profile: dict[str, Any]


class BaseCvPayload(BaseModel):
    tex: str = Field(min_length=20)
    compile_pdf: bool = True


class CronUpdatePayload(BaseModel):
    daily_enabled: bool = True
    daily_start_hour: int = Field(default=9, ge=0, le=23)
    daily_start_minute: int = Field(default=30, ge=0, le=59)
    daily_interval_minutes: int = Field(default=15, ge=5, le=60)
    weekly_enabled: bool = True
    weekly_day_of_week: int = Field(default=0, ge=0, le=6)
    weekly_hour: int = Field(default=19, ge=0, le=23)
    weekly_minute: int = Field(default=0, ge=0, le=59)


def _find_running_agent_pids(root_dir: Path) -> list[dict[str, Any]]:
    try:
        out = subprocess.check_output(
            ["pgrep", "-af", str(root_dir / "main.py")],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return []
    except Exception:
        return []

    procs: list[dict[str, Any]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        pid_str, cmd = parts
        if "main.py ui" in cmd:
            continue
        try:
            pid_val = int(pid_str)
            if pid_val == os.getpid():
                continue
            procs.append({"pid": pid_val, "cmd": cmd})
        except ValueError:
            continue
    return procs


def _read_stamp(path: Path) -> str | None:
    if not path.exists():
        return None
    val = path.read_text(encoding="utf-8").strip()
    return val or None


def _safe_artifact_path(cfg: AppConfig, raw_path: str) -> Path:
    if not raw_path:
        raise HTTPException(status_code=400, detail="Missing artifact path")
    candidate = Path(raw_path).expanduser().resolve()
    allowed_roots = [
        cfg.outputs_dir.resolve(),
        cfg.base_cv_pdf.resolve(),
        cfg.base_cv_tex.resolve(),
    ]
    for root in allowed_roots:
        if candidate == root or root in candidate.parents:
            if not candidate.exists() or not candidate.is_file():
                raise HTTPException(status_code=404, detail="Artifact file not found")
            return candidate
    raise HTTPException(status_code=403, detail="Access outside outputs/config denied")


def _parse_cron_lines(crontab_text: str, root_dir: Path) -> dict[str, Any]:
    lines = crontab_text.splitlines()
    daily_cmd = str(root_dir / "scripts" / "cron-daily-apply.sh")
    weekly_cmd = str(root_dir / "scripts" / "cron-weekly-gmail-summary.sh")

    daily_entries: list[str] = []
    weekly_entries: list[str] = []
    other_lines: list[str] = []

    for line in lines:
        s = line.strip()
        if daily_cmd in s or "cron-daily-apply.sh" in s:
            if not s.startswith("#"):
                daily_entries.append(s)
        elif weekly_cmd in s or "cron-weekly-gmail-summary.sh" in s:
            if not s.startswith("#"):
                weekly_entries.append(s)
        elif s.startswith("# linkedin-job-agent:"):
            continue
        else:
            other_lines.append(line)

    # Best-effort parse of schedule settings
    daily_hour, daily_min, daily_interval = 9, 30, 15
    if daily_entries:
        first = daily_entries[0].split()
        if len(first) >= 5:
            m_tok, h_tok = first[0], first[1]
            if "," in m_tok:
                try:
                    mins = [int(x) for x in m_tok.split(",")]
                    daily_min = mins[0]
                    if len(mins) > 1:
                        daily_interval = max(5, mins[1] - mins[0])
                except ValueError:
                    pass
            elif m_tok.startswith("*/"):
                try:
                    daily_interval = int(m_tok[2:])
                except ValueError:
                    pass
            elif m_tok.isdigit():
                daily_min = int(m_tok)
            if "-" in h_tok:
                try:
                    daily_hour = int(h_tok.split("-")[0])
                except ValueError:
                    pass
            elif h_tok.isdigit():
                daily_hour = int(h_tok)

    weekly_dow, weekly_hour, weekly_min = 0, 19, 0
    if weekly_entries:
        parts = weekly_entries[0].split()
        if len(parts) >= 5:
            if parts[0].isdigit():
                weekly_min = int(parts[0])
            if parts[1].isdigit():
                weekly_hour = int(parts[1])
            if parts[4].isdigit():
                weekly_dow = int(parts[4])

    return {
        "daily_enabled": len(daily_entries) > 0,
        "daily_entries": daily_entries,
        "daily_start_hour": daily_hour,
        "daily_start_minute": daily_min,
        "daily_interval_minutes": daily_interval,
        "weekly_enabled": len(weekly_entries) > 0,
        "weekly_entries": weekly_entries,
        "weekly_day_of_week": weekly_dow,
        "weekly_hour": weekly_hour,
        "weekly_minute": weekly_min,
        "other_lines": [l for l in other_lines if l.strip()],
        "raw": crontab_text,
    }


def _build_daily_cron_lines(
    script_path: Path, start_hour: int, start_minute: int, interval: int
) -> list[str]:
    mins_first_hour = list(range(start_minute, 60, interval))
    mins_str = ",".join(str(m) for m in mins_first_hour) if mins_first_hour else str(start_minute)
    lines = [
        f"# linkedin-job-agent: ensure daily LinkedIn auto-apply runs once per day once laptop is up (>= {start_hour:02d}:{start_minute:02d})",
        f"{mins_str} {start_hour} * * * {script_path}",
    ]
    if start_hour < 23:
        lines.append(f"*/{interval} {start_hour + 1}-23 * * * {script_path}")
    return lines


def create_app(root_dir: Path | None = None) -> FastAPI:
    app_root = (root_dir or ROOT_DIR).resolve()
    app = FastAPI(title="LinkedIn AI Job Agent Control Center", version="1.0.0")
    action_lock = threading.Lock()

    def get_cfg() -> AppConfig:
        return load_config(app_root)

    def get_db(cfg: AppConfig | None = None) -> JobDatabase:
        c = cfg or get_cfg()
        return JobDatabase(c.db_path)

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_file = UI_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="UI assets missing")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

    @app.get("/api/overview")
    def api_overview() -> dict[str, Any]:
        cfg = get_cfg()
        db = get_db(cfg)
        summary = db.get_pipeline_summary()
        limits = cfg.search.get("daily_limits", {})
        max_easy = int(limits.get("max_easy_apply_per_day", 8))
        max_ext = int(limits.get("max_external_packets_per_day", 10))
        max_inspect = int(limits.get("max_jobs_to_inspect_per_run", 60))

        today_str = date.today().isoformat()
        easy_today = db.count_today_by_status(["applied"], today_str)
        ext_today = db.count_today_by_status(["external_ready"], today_str)
        dry_today = db.count_today_by_status(["dry_run_ready"], today_str)

        logs_dir = app_root / "logs"
        done_stamp = _read_stamp(logs_dir / ".daily-apply-done")
        paused_stamp = _read_stamp(logs_dir / ".daily-apply-paused")

        unconfirmed = find_unconfirmed_profile_fields(cfg.profile)
        running_procs = _find_running_agent_pids(app_root)

        sheet_url = (
            f"https://docs.google.com/spreadsheets/d/{cfg.google_sheet_id}/edit"
            if cfg.google_sheet_id
            else ""
        )

        return {
            "today": today_str,
            "summary": summary,
            "quotas": {
                "easy_done_today": easy_today,
                "max_easy_apply_per_day": max_easy,
                "ext_done_today": ext_today,
                "max_external_packets_per_day": max_ext,
                "dry_run_today": dry_today,
                "max_jobs_to_inspect_per_run": max_inspect,
            },
            "automation": {
                "daily_done_stamp": done_stamp,
                "is_done_today": done_stamp == today_str,
                "daily_paused_stamp": paused_stamp,
                "is_paused_today": paused_stamp == today_str,
                "running_processes": running_procs,
                "is_running": len(running_procs) > 0,
            },
            "health": {
                "pdflatex_ok": bool(shutil.which("pdflatex")),
                "pdfinfo_ok": bool(shutil.which("pdfinfo")),
                "openrouter_ok": bool(
                    cfg.openrouter_api_key and not cfg.openrouter_api_key.startswith("sk-or-v1-...")
                ),
                "base_cv_exists": cfg.base_cv_pdf.exists(),
                "google_oauth_ok": cfg.google_token_path.exists(),
                "gmail_imap_ok": bool(cfg.gmail_address and cfg.gmail_app_password),
                "unconfirmed_profile_fields": unconfirmed,
                "ready_for_auto_submit": len(unconfirmed) == 0 and cfg.base_cv_pdf.exists(),
            },
            "links": {
                "google_sheet_url": sheet_url,
                "excel_path": str(cfg.tracker_xlsx_path),
                "base_cv_pdf": str(cfg.base_cv_pdf),
            },
            "models": {
                "smart": cfg.openrouter_model,
                "fast": cfg.openrouter_fast_model,
            },
            "queries_count": len(cfg.search.get("queries", [])),
        }

    @app.get("/api/applications")
    def api_list_applications(
        stage: str | None = None,
        status: str | None = None,
        q: str | None = None,
        easy_only: bool = False,
        include_skipped: bool = True,
        limit: int = Query(default=250, ge=1, le=2000),
    ) -> dict[str, Any]:
        db = get_db()
        rows = db.list_all_applications(include_skipped=include_skipped)
        filtered: list[dict[str, Any]] = []
        q_low = (q or "").strip().lower()

        for row in rows:
            if stage and stage != "all" and row.get("pipeline_stage") != stage:
                continue
            if status and status != "all" and row.get("status") != status:
                continue
            if easy_only and not row.get("is_easy_apply"):
                continue
            if q_low:
                hay = " ".join(
                    str(row.get(k) or "")
                    for k in ("title", "company", "location", "job_summary", "reason")
                ).lower()
                if q_low not in hay:
                    continue
            filtered.append(row)

        return {
            "total": len(filtered),
            "items": filtered[:limit],
        }

    @app.get("/api/applications/{job_id}")
    def api_get_application(job_id: str) -> dict[str, Any]:
        cfg = get_cfg()
        db = get_db(cfg)
        row = db.get_application(job_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Application not found")

        packet_text = ""
        packet_path = row.get("packet_path") or ""
        if packet_path:
            try:
                p = _safe_artifact_path(cfg, packet_path)
                packet_text = p.read_text(encoding="utf-8")
            except HTTPException:
                packet_text = ""

        return {
            "item": row,
            "packet_text": packet_text,
        }

    @app.patch("/api/applications/{job_id}")
    def api_patch_application(job_id: str, payload: ApplicationPatchRequest) -> dict[str, Any]:
        cfg = get_cfg()
        db = get_db(cfg)
        existing = db.get_application(job_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Application not found")

        status_override: str | None = None
        if payload.pipeline_stage == "applied" and existing.get("status") == "external_ready":
            status_override = "applied"
        elif payload.pipeline_stage == "skipped" and existing.get("status") not in ("skipped_low_fit", "skipped_filter"):
            status_override = "skipped_low_fit"

        updated = db.update_application(
            job_id,
            pipeline_stage=payload.pipeline_stage,
            status=status_override,
            reason=payload.reason,
        )
        sync_res: dict[str, Any] | None = None
        if updated and payload.sync_spreadsheets:
            sync_res = sync_all_spreadsheets(cfg, db)

        return {
            "updated": updated,
            "item": db.get_application(job_id),
            "sync": sync_res,
        }

    @app.delete("/api/applications/{job_id}")
    def api_delete_application(job_id: str) -> dict[str, Any]:
        db = get_db()
        deleted = db.delete_application(job_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Application not found")
        return {"deleted": True, "job_id": job_id}

    @app.get("/api/emails")
    def api_emails(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        db = get_db()
        return {"items": db.list_email_events(limit=limit)}

    @app.get("/api/config/search")
    def api_get_search_config() -> dict[str, Any]:
        cfg = get_cfg()
        return {"config": cfg.search, "common_geos": COMMON_GEOS}

    @app.put("/api/config/search")
    def api_put_search_config(payload: SearchConfigPayload) -> dict[str, Any]:
        data = payload.config
        for required_key in ("daily_limits", "scoring", "queries", "filters"):
            if required_key not in data:
                raise HTTPException(status_code=400, detail=f"Missing required section: {required_key}")
        if not isinstance(data["queries"], list) or len(data["queries"]) == 0:
            raise HTTPException(status_code=400, detail="At least one search query is required")

        target = app_root / "config" / "search.yaml"
        rendered = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        target.write_text(rendered, encoding="utf-8")
        return {"saved": True, "config": load_config(app_root).search}

    @app.get("/api/geo-search")
    def api_geo_search(q: str = Query(min_length=2, max_length=80)) -> dict[str, Any]:
        q_clean = q.strip()
        local_matches = [g for g in COMMON_GEOS if q_clean.lower() in g["displayName"].lower()]
        remote_items: list[dict[str, str]] = []
        error_msg = ""
        try:
            url = (
                "https://www.linkedin.com/jobs-guest/api/typeaheadHits?"
                + urllib.parse.urlencode({"query": q_clean, "typeaheadType": "GEO"})
            )
            resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6.0)
            if resp.status_code == 200:
                raw = resp.json()
                for item in raw[:8]:
                    if item.get("id") and item.get("displayName"):
                        remote_items.append(
                            {"id": str(item["id"]), "displayName": str(item["displayName"])}
                        )
            else:
                error_msg = f"LinkedIn typeahead returned HTTP {resp.status_code}"
        except Exception as exc:
            error_msg = str(exc)

        merged: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in remote_items + local_matches:
            if item["id"] not in seen:
                seen.add(item["id"])
                merged.append(item)

        return {"items": merged, "warning": error_msg}

    @app.get("/api/config/profile")
    def api_get_profile_config() -> dict[str, Any]:
        cfg = get_cfg()
        return {
            "profile": cfg.profile,
            "unconfirmed": find_unconfirmed_profile_fields(cfg.profile),
        }

    @app.put("/api/config/profile")
    def api_put_profile_config(payload: ProfileConfigPayload) -> dict[str, Any]:
        data = payload.profile
        for required_key in ("identity", "logistics", "languages", "education", "preferences"):
            if required_key not in data:
                raise HTTPException(status_code=400, detail=f"Missing required section: {required_key}")

        target = app_root / "config" / "profile.yaml"
        rendered = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        target.write_text(rendered, encoding="utf-8")
        new_cfg = load_config(app_root)
        return {
            "saved": True,
            "profile": new_cfg.profile,
            "unconfirmed": find_unconfirmed_profile_fields(new_cfg.profile),
        }


    @app.post("/api/config/upload-cv")
    async def api_upload_cv(
        file: UploadFile = File(...),
        auto_fill: bool = Form(True),
        save_profile: bool = Form(False),
    ) -> dict[str, Any]:
        filename = (file.filename or "").strip()
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Please upload a PDF file (.pdf)")
        raw = await file.read()
        if not raw or len(raw) < 100:
            raise HTTPException(status_code=400, detail="Uploaded PDF appears empty")
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="PDF file exceeds 10 MB limit")
        if not raw.lstrip().startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail="Invalid PDF file header")

        cfg = get_cfg()
        cfg.base_cv_pdf.parent.mkdir(parents=True, exist_ok=True)
        cfg.base_cv_pdf.write_bytes(raw)

        parsed_profile = cfg.profile
        parse_meta: dict[str, Any] = {"parser_mode": "upload_only", "extracted_chars": 0}
        if auto_fill:
            cv_text = extract_pdf_text(cfg.base_cv_pdf)
            if not cv_text or len(cv_text.strip()) < 20:
                parse_meta = {
                    "parser_mode": "no_text_extracted",
                    "extracted_chars": 0,
                    "warning": "PDF saved as base_cv.pdf, but no selectable text could be extracted (scanned image PDF).",
                }
            else:
                llm = (
                    OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model, timeout=35.0)
                    if cfg.openrouter_api_key
                    else None
                )
                parsed_profile, parse_meta = parse_cv_to_profile(cv_text, cfg.profile, llm=llm)
                if save_profile:
                    target = app_root / "config" / "profile.yaml"
                    target.write_text(yaml.safe_dump(parsed_profile, sort_keys=False, allow_unicode=True), encoding="utf-8")

        return {
            "uploaded": True,
            "filename": filename,
            "pdf_path": str(cfg.base_cv_pdf),
            "saved_profile": bool(save_profile and auto_fill),
            "profile": parsed_profile,
            "parse_meta": parse_meta,
            "unconfirmed": find_unconfirmed_profile_fields(parsed_profile),
        }

    @app.get("/api/config/base-cv")
    def api_get_base_cv() -> dict[str, Any]:
        cfg = get_cfg()
        tex = cfg.base_cv_tex.read_text(encoding="utf-8") if cfg.base_cv_tex.exists() else ""
        return {
            "tex": tex,
            "tex_path": str(cfg.base_cv_tex),
            "pdf_exists": cfg.base_cv_pdf.exists(),
            "pdf_path": str(cfg.base_cv_pdf),
        }

    @app.put("/api/config/base-cv")
    def api_put_base_cv(payload: BaseCvPayload) -> dict[str, Any]:
        cfg = get_cfg()
        backup = cfg.base_cv_tex.with_suffix(".tex.bak")
        if cfg.base_cv_tex.exists():
            shutil.copy2(cfg.base_cv_tex, backup)
        cfg.base_cv_tex.write_text(payload.tex, encoding="utf-8")

        compile_log = ""
        compiled_ok = True
        if payload.compile_pdf:
            pdflatex = shutil.which("pdflatex")
            if not pdflatex:
                raise HTTPException(status_code=400, detail="pdflatex is not installed in PATH")
            proc = subprocess.run(
                [
                    pdflatex,
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    "-output-directory",
                    str(cfg.base_cv_tex.parent),
                    str(cfg.base_cv_tex),
                ],
                capture_output=True,
                text=True,
                timeout=45,
            )
            compile_log = (proc.stdout or "") + "\n" + (proc.stderr or "")
            compiled_ok = proc.returncode == 0
            if not compiled_ok and backup.exists():
                shutil.copy2(backup, cfg.base_cv_tex)
                raise HTTPException(
                    status_code=400,
                    detail=f"pdflatex failed; restored previous base_cv.tex.\n{compile_log[-1500:]}",
                )
        return {
            "saved": True,
            "compiled": compiled_ok,
            "log": compile_log[-1500:],
        }

    @app.post("/api/actions/run")
    def api_action_run(payload: RunActionRequest) -> dict[str, Any]:
        with action_lock:
            running = _find_running_agent_pids(app_root)
            if running:
                raise HTTPException(
                    status_code=409,
                    detail=f"An agent run is already active (PID {running[0]['pid']}). Stop it first or wait.",
                )

            cfg = get_cfg()
            if payload.auto_submit:
                unconfirmed = find_unconfirmed_profile_fields(cfg.profile)
                if unconfirmed:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Confirm profile.yaml fields first: {', '.join(unconfirmed)}",
                    )

            logs_dir = app_root / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            if payload.clear_stamp:
                for p in (logs_dir / ".daily-apply-done", logs_dir / ".daily-apply-paused"):
                    if p.exists():
                        p.unlink()

            log_file = logs_dir / "daily-apply.log"
            py_bin = app_root / ".venv" / "bin" / "python"
            python_exe = str(py_bin if py_bin.exists() else sys.executable)

            cmd = [python_exe, "-u", str(app_root / "main.py"), "run"]
            cmd.append("--auto-submit" if payload.auto_submit else "--dry-run")
            if payload.max_apply is not None:
                cmd.extend(["--max", str(payload.max_apply)])
            if payload.cv_mode == "default_only":
                cmd.append("--default-cv")
            elif payload.cv_mode == "always_tailor":
                cmd.append("--always-tailor")

            uid_num = os.getuid()
            env = os.environ.copy()
            env.setdefault("DISPLAY", ":0")
            env.setdefault("WAYLAND_DISPLAY", "wayland-0")
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid_num}")
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid_num}/bus")

            with log_file.open("a", encoding="utf-8") as lf:
                lf.write(
                    "\n============================================================\n"
                    f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] "
                    f"Starting manual UI run ({'AUTO-SUBMIT' if payload.auto_submit else 'DRY-RUN'})\n"
                )
                lf.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(app_root),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )

            return {"started": True, "pid": proc.pid, "cmd": " ".join(cmd)}

    @app.post("/api/actions/stop")
    def api_action_stop() -> dict[str, Any]:
        procs = _find_running_agent_pids(app_root)
        if not procs:
            return {"stopped": False, "message": "No active agent process found"}
        killed: list[int] = []
        for p in procs:
            try:
                os.killpg(os.getpgid(p["pid"]), signal.SIGTERM)
                killed.append(p["pid"])
            except Exception:
                try:
                    os.kill(p["pid"], signal.SIGTERM)
                    killed.append(p["pid"])
                except Exception:
                    pass
        return {"stopped": True, "pids": killed}

    @app.post("/api/actions/sync")
    def api_action_sync(payload: SyncActionRequest) -> dict[str, Any]:
        cfg = get_cfg()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_sync(cfg, skip_gmail=payload.sheets_only)
        return {"exit_code": rc, "output": buf.getvalue()}

    @app.post("/api/actions/check")
    def api_action_check() -> dict[str, Any]:
        cfg = get_cfg()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_check(cfg)
        return {"exit_code": rc, "output": buf.getvalue()}

    @app.post("/api/actions/stamp/clear")
    def api_action_clear_stamp() -> dict[str, Any]:
        logs_dir = app_root / "logs"
        removed: list[str] = []
        for name in (".daily-apply-done", ".daily-apply-paused"):
            p = logs_dir / name
            if p.exists():
                p.unlink()
                removed.append(name)
        return {"cleared": removed}

    @app.post("/api/actions/tailor")
    def api_action_tailor(payload: TailorActionRequest) -> dict[str, Any]:
        cfg = get_cfg()
        if not cfg.openrouter_api_key:
            raise HTTPException(status_code=400, detail="OPENROUTER_API_KEY is missing in .env")
        llm = OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model)
        matcher = JobMatcher(llm, cfg.profile, cfg.search)
        tailor = CVTailor(llm, cfg.profile, cfg.base_cv_pdf, cfg.outputs_dir)
        job = JobPosting(
            job_id=f"manual_{int(time.time())}",
            title=payload.title.strip(),
            company=payload.company.strip(),
            location=payload.location.strip(),
            url="manual",
            description=payload.jd_text.strip(),
            is_easy_apply=True,
        )
        ev = matcher.evaluate(job)
        compiled = tailor.tailor_and_compile(job, ev, subdir="manual_tailored")
        return {
            "evaluation": ev.model_dump(),
            "compiled": compiled.model_dump(),
        }

    @app.get("/api/cron")
    def api_get_cron() -> dict[str, Any]:
        try:
            raw = subprocess.check_output(["crontab", "-l"], text=True, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            raw = "" if "no crontab" in (exc.stderr or "").lower() else (exc.stdout or "")

        parsed = _parse_cron_lines(raw, app_root)
        try:
            cron_active = (
                subprocess.run(["pgrep", "-x", "cron"], capture_output=True).returncode == 0
            )
        except Exception:
            cron_active = False

        logs_dir = app_root / "logs"
        today_str = date.today().isoformat()
        done_stamp = _read_stamp(logs_dir / ".daily-apply-done")
        paused_stamp = _read_stamp(logs_dir / ".daily-apply-paused")

        return {
            "cron_daemon_active": cron_active,
            "schedule": parsed,
            "daily_done_stamp": done_stamp,
            "is_done_today": done_stamp == today_str,
            "daily_paused_stamp": paused_stamp,
            "is_paused_today": paused_stamp == today_str,
        }

    @app.put("/api/cron")
    def api_put_cron(payload: CronUpdatePayload) -> dict[str, Any]:
        try:
            raw = subprocess.check_output(["crontab", "-l"], text=True, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError:
            raw = ""

        parsed = _parse_cron_lines(raw, app_root)
        new_lines: list[str] = list(parsed["other_lines"])

        if payload.daily_enabled:
            daily_script = app_root / "scripts" / "cron-daily-apply.sh"
            new_lines.extend(
                _build_daily_cron_lines(
                    daily_script,
                    payload.daily_start_hour,
                    payload.daily_start_minute,
                    payload.daily_interval_minutes,
                )
            )

        if payload.weekly_enabled:
            weekly_script = app_root / "scripts" / "cron-weekly-gmail-summary.sh"
            new_lines.extend(
                [
                    "# linkedin-job-agent: weekly Gmail outcome sync & pipeline summary",
                    f"{payload.weekly_minute} {payload.weekly_hour} * * {payload.weekly_day_of_week} {weekly_script}",
                ]
            )

        cron_content = "\n".join(new_lines).strip() + "\n"
        proc = subprocess.run(["crontab", "-"], input=cron_content, text=True, capture_output=True)
        if proc.returncode != 0:
            raise HTTPException(status_code=500, detail=f"Failed to update crontab: {proc.stderr}")

        return {"updated": True, "schedule": _parse_cron_lines(cron_content, app_root)}

    @app.get("/api/logs")
    def api_get_logs(
        name: Literal["daily-apply", "weekly-gmail-summary", "ui-server"] = "daily-apply",
        lines: int = Query(default=250, ge=20, le=2000),
    ) -> dict[str, Any]:
        log_path = app_root / "logs" / f"{name}.log"
        if not log_path.exists():
            return {"name": name, "exists": False, "content": "", "size_bytes": 0, "mtime": None}
        text = log_path.read_text(encoding="utf-8", errors="replace")
        tail = "\n".join(text.splitlines()[-lines:])
        stat = log_path.stat()
        return {
            "name": name,
            "exists": True,
            "content": tail,
            "size_bytes": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        }

    @app.get("/api/reports")
    def api_list_reports() -> dict[str, Any]:
        reports_dir = app_root / "outputs" / "reports"
        if not reports_dir.exists():
            return {"items": []}
        items = []
        for p in sorted(reports_dir.glob("*.md"), reverse=True):
            stat = p.stat()
            items.append(
                {
                    "name": p.name,
                    "size_bytes": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                }
            )
        return {"items": items}

    @app.get("/api/reports/{filename}")
    def api_get_report(filename: str) -> dict[str, Any]:
        if "/" in filename or "\\" in filename or not filename.endswith(".md"):
            raise HTTPException(status_code=400, detail="Invalid report filename")
        p = (app_root / "outputs" / "reports" / filename).resolve()
        reports_dir = (app_root / "outputs" / "reports").resolve()
        if reports_dir not in p.parents or not p.exists():
            raise HTTPException(status_code=404, detail="Report not found")
        return {"name": filename, "content": p.read_text(encoding="utf-8")}

    @app.get("/api/files/artifact")
    def api_get_artifact(path: str, download: bool = False):
        cfg = get_cfg()
        file_path = _safe_artifact_path(cfg, path)
        headers = {}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{file_path.name}"'
        else:
            headers["Content-Disposition"] = f'inline; filename="{file_path.name}"'
        return FileResponse(path=str(file_path), headers=headers)

    @app.exception_handler(Exception)
    async def unhandled_exc(_, exc: Exception):
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    return app


app = create_app()
