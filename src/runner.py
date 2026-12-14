from __future__ import annotations

import argparse
import json
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import AppConfig, find_unconfirmed_profile_fields, load_config
from .cv_tailor import CVTailor
from .external_ats import ExternalATSBot, detect_ats
from .db import JobDatabase
from .form_filler import FormFiller
from .gmail_sync import sync_gmail_outcomes
from .google_auth import load_google_credentials
from .linkedin_bot import LinkedInBot, SecurityChallengeError
from .llm import OpenRouterClient
from .matcher import JobMatcher, quick_filter_reason
from .models import ApplicationRecord, FitEvaluation, JobPosting
from .notifier import send_telegram_message
from .tracker_sheets import STAGE_LABELS, sync_all_spreadsheets


def cmd_check(cfg: AppConfig) -> int:
    print("=== LinkedIn AI Job Agent Preflight Check ===")
    ok = True

    for tool in ("pdflatex", "pdfinfo"):
        found = shutil.which(tool)
        print(f"  [{'OK' if found else 'MISSING'}] {tool}: {found or 'not in PATH'}")
        if not found:
            ok = False

    has_key = bool(cfg.openrouter_api_key and not cfg.openrouter_api_key.startswith("sk-or-v1-..."))
    print(f"  [{'OK' if has_key else 'MISSING'}] OPENROUTER_API_KEY in .env")
    if not has_key:
        ok = False

    print(f"  [{'OK' if cfg.base_cv_pdf.exists() else 'MISSING'}] Base CV PDF: {cfg.base_cv_pdf}")
    if not cfg.base_cv_pdf.exists():
        ok = False

    unconfirmed = find_unconfirmed_profile_fields(cfg.profile)
    if unconfirmed:
        print("  [ACTION NEEDED] Unconfirmed fields in config/profile.yaml (required before --auto-submit):")
        for path in unconfirmed:
            print(f"      - {path}")
    else:
        print("  [OK] All profile.yaml logistics fields confirmed")

    google_oauth_ok = cfg.google_token_path.exists()
    imap_ok = bool(cfg.gmail_address and cfg.gmail_app_password)
    print(
        f"  [{'OK' if google_oauth_ok else 'OPTIONAL'}] Google OAuth (Sheets + Gmail API): "
        f"{'connected' if google_oauth_ok else 'not connected yet (run ./google-auth.sh)'}"
    )
    if imap_ok:
        print(f"  [OK] Gmail IMAP App Password configured for {cfg.gmail_address}")
    if cfg.google_sheet_id:
        print(f"  [OK] Google Sheet: https://docs.google.com/spreadsheets/d/{cfg.google_sheet_id}/edit")
    print(f"  [INFO] Local Excel Tracker: {cfg.tracker_xlsx_path}")
    print(f"  [INFO] OpenRouter models: smart={cfg.openrouter_model}, fast={cfg.openrouter_fast_model}")
    print(f"  [INFO] Daily Easy Apply cap: {cfg.search['daily_limits']['max_easy_apply_per_day']}")
    print(
        f"  [INFO] Min fit score: Easy Apply >= {cfg.search['scoring']['min_fit_score_easy_apply']}, "
        f"External >= {cfg.search['scoring']['min_fit_score_external']}"
    )
    return 0 if ok else 1


def cmd_setup(cfg: AppConfig) -> int:
    """Interactive terminal wizard to confirm profile.yaml logistics fields."""
    import yaml

    profile_path = cfg.base_cv_tex.parent / "profile.yaml"
    data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    logi = data.setdefault("logistics", {})
    langs = data.setdefault("languages", {})

    def ask_bool(prompt: str, default: bool) -> bool:
        hint = "Y/n" if default else "y/N"
        while True:
            ans = input(f"{prompt} [{hint}]: ").strip().lower()
            if not ans:
                return default
            if ans in ("y", "yes", "true", "s", "si"):
                return True
            if ans in ("n", "no", "false"):
                return False

    def ask_int(prompt: str, default: int) -> int:
        while True:
            ans = input(f"{prompt} [{default}]: ").strip()
            if not ans:
                return default
            try:
                return int(ans.replace(",", "").replace(".", "").replace("€", "").strip())
            except ValueError:
                print("  Please enter a number.")

    def ask_str(prompt: str, default: str) -> str:
        ans = input(f"{prompt} [{default}]: ").strip()
        return ans or default

    print("=== Confirm Your Logistics & Language Answers ===")
    logi["authorized_to_work_in_italy"] = ask_bool("Authorized to work in Italy?", True)
    logi["authorized_to_work_in_eu"] = ask_bool("Authorized to work across the EU without a new permit?", False)
    logi["requires_visa_sponsorship"] = ask_bool("Will you require visa sponsorship?", False)
    logi["expected_annual_salary_eur"] = ask_int("Expected gross annual salary (EUR / RAL)", 35000)
    logi["min_annual_salary_eur"] = ask_int("Minimum acceptable gross annual salary (EUR)", 30000)
    logi["notice_period_days"] = ask_int("Notice period (days)", 30)
    langs["Italian"] = ask_str(
        "Italian language proficiency (e.g. Basic A2 / Intermediate B1 / Professional B2 / Fluent)",
        "Professional working proficiency (B2)",
    )

    profile_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"\nSaved verified answers to {profile_path}")
    return cmd_check(load_config())


def cmd_login(cfg: AppConfig) -> int:
    with LinkedInBot(cfg.user_data_dir, cfg.search["browser"], cfg.search["pacing"]) as bot:
        bot.login_interactive()
    return 0


def cmd_auth_google(cfg: AppConfig) -> int:
    """One-time Google OAuth login for Gmail (read-only) + Google Sheets, then creates/syncs the tracker sheet."""
    try:
        creds = load_google_credentials(
            cfg.google_token_path,
            cfg.google_credentials_path,
            interactive=True,
        )
    except FileNotFoundError as exc:
        print(str(exc))
        return 1

    if creds is None:
        print("Google authorization did not complete.")
        return 1

    print(f"[OK] Google OAuth token saved cleanly to: {cfg.google_token_path}")
    db = JobDatabase(cfg.db_path)
    res = sync_all_spreadsheets(cfg, db)
    print(f"[OK] Local Excel tracker updated: {res['excel_path']}")
    if res.get("google_sheet_url"):
        print(f"[OK] Live Google Spreadsheet ready: {res['google_sheet_url']}")
    elif res.get("google_error"):
        print(f"[WARN] Google Sheet sync failed: {res['google_error']}")
    return 0


def cmd_tailor(cfg: AppConfig, jd_file: str, company: str, title: str, location: str) -> int:
    jd_text = Path(jd_file).read_text(encoding="utf-8")
    llm = OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model)
    matcher = JobMatcher(llm, cfg.profile, cfg.search)
    tailor = CVTailor(llm, cfg.profile, cfg.base_cv_pdf, cfg.outputs_dir)

    job = JobPosting(
        job_id="manual",
        title=title,
        company=company,
        location=location,
        url="manual",
        description=jd_text,
        is_easy_apply=True,
    )
    ev = matcher.evaluate(job)
    print(f"Fit Score: {ev.fit_score}/100 ({ev.decision})")
    if ev.job_summary:
        print(f"Job Summary: {ev.job_summary}")
    print(f"Work Mode: {ev.work_mode} | Salary: {ev.salary_info}")
    print(f"Fit Analysis: {ev.summary}")
    print(f"Matched: {', '.join(ev.matched_skills)}")
    print(f"Missing: {', '.join(ev.missing_skills)}")
    compiled = tailor.tailor_and_compile(job, ev, subdir="manual_tailored")
    print(f"Compiled PDF ({compiled.page_count} page, fallback={compiled.used_fallback}): {compiled.pdf_path}")
    if compiled.cover_note:
        print(f"\nCover Note:\n{compiled.cover_note}")
    return 0


def should_use_default_cv(
    job: JobPosting,
    ev: FitEvaluation,
    search_cfg: dict[str, Any],
    cv_mode_override: str | None = None,
) -> bool:
    """Decide whether to use the default base CV directly (fast path) vs compiling a tailored CV."""
    cv_cfg = search_cfg.get("cv_strategy", {})
    mode = (cv_mode_override or cv_cfg.get("mode", "default_for_related")).strip().lower()
    if mode == "default_only":
        return True
    if mode == "always_tailor":
        return False

    min_score = int(cv_cfg.get("default_cv_min_fit_score", 82))
    if ev.fit_score >= min_score:
        return True
    title_l = job.title.lower()
    keywords = [str(k).lower() for k in cv_cfg.get("related_title_keywords", [])]
    return any(kw in title_l for kw in keywords)


def cmd_run(
    cfg: AppConfig,
    *,
    auto_submit: bool,
    max_override: int | None = None,
    cv_mode_override: str | None = None,
) -> int:
    unconfirmed = find_unconfirmed_profile_fields(cfg.profile)
    if auto_submit and unconfirmed:
        print("REFUSING --auto-submit: Please confirm these fields in config/profile.yaml first so the agent never guesses legal/salary answers:")
        for field_path in unconfirmed:
            print(f"  - {field_path}")
        return 2

    db = JobDatabase(cfg.db_path)
    llm = OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model)
    matcher = JobMatcher(llm, cfg.profile, cfg.search)
    tailor = CVTailor(llm, cfg.profile, cfg.base_cv_pdf, cfg.outputs_dir)
    form_filler = FormFiller(cfg.profile, llm)

    limits = cfg.search["daily_limits"]
    max_easy = max_override if max_override is not None else int(limits["max_easy_apply_per_day"])
    max_ext = int(limits["max_external_packets_per_day"])
    max_inspect = int(limits["max_jobs_to_inspect_per_run"])

    easy_done_today = db.count_today_by_status(["applied"] if auto_submit else ["applied", "dry_run_ready"])
    ext_done_today = db.count_today_by_status(["external_ready"])

    mode_label = "AUTO-SUBMIT" if auto_submit else "DRY-RUN"
    print(f"=== Starting LinkedIn AI Job Agent ({mode_label}) ===")
    print(f"Today so far: Easy Apply={easy_done_today}/{max_easy}, External Packets={ext_done_today}/{max_ext}")

    if easy_done_today >= max_easy and ext_done_today >= max_ext:
        print("Daily quotas already reached. Exiting cleanly.")
        return 0

    inspected = 0
    applied_this_run: list[str] = []
    external_this_run: list[str] = []
    review_this_run: list[str] = []

    try:
        with LinkedInBot(cfg.user_data_dir, cfg.search["browser"], cfg.search["pacing"]) as bot:
            bot.ensure_logged_in()

            for q in cfg.search["queries"]:
                if inspected >= max_inspect or (easy_done_today >= max_easy and ext_done_today >= max_ext):
                    break

                q_label = f"{q['keywords']} @ {q['location']}"
                q_max_inspect = int(q.get("max_inspect") or max_inspect)
                q_inspected = 0
                print(f"\nSearching: {q_label} (budget: {q_max_inspect})")
                job_ids = bot.search_job_ids(q)
                print(f"  Found {len(job_ids)} candidate IDs")

                for job_id in job_ids:
                    if q_inspected >= q_max_inspect or inspected >= max_inspect or (easy_done_today >= max_easy and ext_done_today >= max_ext):
                        break
                    if db.has_seen_job(job_id):
                        continue

                    job = bot.inspect_job(job_id, source_query=q_label)
                    if job is None:
                        continue
                    inspected += 1
                    q_inspected += 1
                    print(f"  [{inspected}] {job.title} @ {job.company} ({'Easy Apply' if job.is_easy_apply else 'External'})")

                    f_reason = quick_filter_reason(job, cfg.search)
                    if f_reason:
                        print(f"      -> Skipped (filter): {f_reason}")
                        db.upsert(ApplicationRecord(
                            job_id=job.job_id, title=job.title, company=job.company,
                            location=job.location, url=job.url, is_easy_apply=job.is_easy_apply,
                            status="skipped_filter", reason=f_reason, pipeline_stage="skipped",
                        ))
                        bot.human_pause(step=True)
                        continue

                    if job.is_easy_apply and easy_done_today >= max_easy:
                        continue
                    if not job.is_easy_apply and ext_done_today >= max_ext:
                        continue

                    ev = matcher.evaluate(job)
                    print(f"      -> Fit Score: {ev.fit_score}/100 ({ev.decision}) — {ev.summary}")
                    if ev.job_summary:
                        print(f"      -> Summary: {ev.job_summary} [{ev.work_mode} | {ev.salary_info}]")

                    matched_json = json.dumps(ev.matched_skills, ensure_ascii=False)
                    missing_json = json.dumps(ev.missing_skills, ensure_ascii=False)

                    if ev.decision != "apply":
                        db.upsert(ApplicationRecord(
                            job_id=job.job_id, title=job.title, company=job.company,
                            location=job.location, url=job.url, external_apply_url=job.external_apply_url,
                            is_easy_apply=job.is_easy_apply, fit_score=ev.fit_score,
                            status="skipped_low_fit", pipeline_stage="skipped",
                            reason=ev.summary, job_summary=ev.job_summary,
                            work_mode=ev.work_mode, salary_info=ev.salary_info,
                            matched_skills_json=matched_json, missing_skills_json=missing_json,
                        ))
                        bot.human_pause()
                        continue

                    subdir = "easy_apply" if job.is_easy_apply else "external_ats"
                    if should_use_default_cv(job, ev, cfg.search, cv_mode_override=cv_mode_override):
                        default_name = cfg.search.get("cv_strategy", {}).get(
                            "default_cv_filename", "base_cv.pdf"
                        )
                        compiled = tailor.use_default_cv(job, ev, subdir=subdir, default_filename=default_name)
                        cv_mode = "default"
                        print(f"      -> Fast CV (default): {compiled.pdf_path}")
                    else:
                        compiled = tailor.tailor_and_compile(job, ev, subdir=subdir)
                        cv_mode = "fallback" if compiled.used_fallback else "tailored"
                        print(f"      -> Tailored 1-page CV: {compiled.pdf_path} (fallback={compiled.used_fallback})")

                    if not job.is_easy_apply:
                        packet = tailor.save_external_packet(job, ev, compiled)
                        db.upsert(ApplicationRecord(
                            job_id=job.job_id, title=job.title, company=job.company,
                            location=job.location, url=job.url, external_apply_url=job.external_apply_url,
                            is_easy_apply=False, fit_score=ev.fit_score,
                            status="external_ready", pipeline_stage="external_ready",
                            reason=ev.summary, job_summary=ev.job_summary,
                            work_mode=ev.work_mode, salary_info=ev.salary_info,
                            matched_skills_json=matched_json, missing_skills_json=missing_json,
                            cv_mode=cv_mode, pdf_path=compiled.pdf_path, packet_path=str(packet),
                        ))
                        ext_done_today += 1
                        external_this_run.append(f"[{ev.fit_score}] {job.title} @ {job.company}")
                        bot.human_pause()
                        continue

                    outcome = bot.apply_easy_apply(
                        job=job,
                        pdf_path=Path(compiled.pdf_path),
                        form_filler=form_filler,
                        auto_submit=auto_submit,
                        audit_dir=cfg.outputs_dir / "audit",
                    )
                    print(f"      -> Easy Apply result: {outcome.status} ({outcome.reason})")
                    db.upsert(ApplicationRecord(
                        job_id=job.job_id, title=job.title, company=job.company,
                        location=job.location, url=job.url, is_easy_apply=True,
                        fit_score=ev.fit_score, status=outcome.status,
                        pipeline_stage=outcome.status if outcome.status in ("applied", "dry_run_ready", "needs_review", "failed") else "failed",
                        reason=ev.summary if outcome.status == "applied" else outcome.reason,
                        job_summary=ev.job_summary, work_mode=ev.work_mode, salary_info=ev.salary_info,
                        matched_skills_json=matched_json, missing_skills_json=missing_json,
                        cv_mode=cv_mode, pdf_path=compiled.pdf_path,
                        screenshot_path=outcome.screenshot_path,
                        answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                    ))
                    if outcome.status in ("applied", "dry_run_ready"):
                        easy_done_today += 1
                        applied_this_run.append(f"[{ev.fit_score}] {job.title} @ {job.company}")
                    elif outcome.status == "needs_review":
                        review_this_run.append(f"[{ev.fit_score}] {job.title} @ {job.company}: {outcome.reason}")

                    bot.human_pause()

    except SecurityChallengeError as exc:
        print(f"\n[PAUSED] {exc}")
        send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, f"LinkedIn Job Agent paused: {exc}")
        return 3

    report_path = cfg.outputs_dir / "reports" / f"{date.today().isoformat()}.md"
    db.export_daily_markdown(report_path)
    print(f"\nDaily report written to: {report_path}")

    if cfg.search.get("tracking", {}).get("auto_sync_after_run", True):
        sync_res = sync_all_spreadsheets(cfg, db)
        print(f"Excel tracker synced: {sync_res['excel_path']}")
        if sync_res.get("google_sheet_url"):
            print(f"Google Sheet synced: {sync_res['google_sheet_url']}")
        elif sync_res.get("google_error"):
            print(f"[WARN] Google Sheet sync error: {sync_res['google_error']}")

    summary_lines = [
        f"LinkedIn Job Agent ({mode_label}) finished — {date.today().isoformat()}",
        f"Applied / Ready: {len(applied_this_run)} | External Packets: {len(external_this_run)} | Needs Review: {len(review_this_run)}",
    ]
    if applied_this_run:
        summary_lines.append("Easy Apply:\n" + "\n".join(f"• {x}" for x in applied_this_run))
    if external_this_run:
        summary_lines.append("External ATS Ready:\n" + "\n".join(f"• {x}" for x in external_this_run))
    if review_this_run:
        summary_lines.append("Needs Review:\n" + "\n".join(f"• {x}" for x in review_this_run))

    summary_text = "\n".join(summary_lines)
    print("\n" + summary_text)
    send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, summary_text)
    return 0


def cmd_sync(cfg: AppConfig, *, skip_gmail: bool = False) -> int:
    """Sync Gmail recruiter outcomes -> SQLite -> auto-mark ignored -> Excel + Google Sheets."""
    db = JobDatabase(cfg.db_path)
    print("=== Syncing Job Pipeline Tracker ===")

    gmail_updates: list[str] = []
    if not skip_gmail:
        llm = OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model)
        g_rep = sync_gmail_outcomes(cfg, db, llm)
        if g_rep.backend == "not_configured":
            print("  [INFO] Gmail not connected yet (run `./google-auth.sh` for OAuth or set GMAIL_ADDRESS + GMAIL_APP_PASSWORD in .env)")
            print(f"  [OK] Stale applications marked ignored: {g_rep.marked_ignored}")
        elif g_rep.error:
            print(f"  [WARN] Gmail sync ({g_rep.backend}) error: {g_rep.error}")
            print(f"  [OK] Stale applications marked ignored: {g_rep.marked_ignored}")
        else:
            print(
                f"  [OK] Gmail ({g_rep.backend}): fetched={g_rep.emails_fetched}, "
                f"classified={g_rep.emails_classified}, stage_updates={g_rep.stage_updates}, "
                f"marked_ignored={g_rep.marked_ignored}"
            )
            gmail_updates = g_rep.updates or []
            for upd in gmail_updates:
                print(f"       -> {upd}")
    else:
        ignored_days = int(cfg.search.get("tracking", {}).get("ignored_after_days", 14))
        marked = db.mark_ignored_applications(ignored_after_days=ignored_days)
        print(f"  [OK] Skipped Gmail; marked {marked} stale applications as ignored (>{ignored_days}d)")

    sheet_res = sync_all_spreadsheets(cfg, db)
    print(f"  [OK] Excel Tracker: {sheet_res['excel_path']}")
    if sheet_res.get("google_sheet_url"):
        print(f"  [OK] Google Sheet:  {sheet_res['google_sheet_url']}")
    elif sheet_res.get("google_error"):
        print(f"  [WARN] Google Sheet error: {sheet_res['google_error']}")
    else:
        print("  [INFO] Google Sheet not connected yet (run `./google-auth.sh` once to auto-create & sync live Google Sheet)")

    _write_and_print_summary(cfg, db, print_full=False)

    if gmail_updates:
        msg = "Job Pipeline Email Updates:\n" + "\n".join(f"• {u}" for u in gmail_updates)
        send_telegram_message(cfg.telegram_bot_token, cfg.telegram_chat_id, msg)
    return 0


def _write_and_print_summary(cfg: AppConfig, db: JobDatabase, *, print_full: bool = True) -> Path:
    summary = db.get_pipeline_summary()
    apps = db.list_all_applications(include_skipped=False)
    md_lines = [
        f"# Job Application Pipeline Summary — {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "## Overview Metrics",
        f"- **Total Evaluated:** {summary['total_evaluated']}",
        f"- **Total Applied:** {summary['total_applied']}",
        f"- **Invitations / Interviews:** {summary['invitations_or_interviews']}",
        f"- **Assessments / Tests:** {summary['assessments']}",
        f"- **Offers:** {summary['offers']}",
        f"- **Rejected:** {summary['rejected']}",
        f"- **Ignored (14d+ No Reply):** {summary['ignored']}",
        f"- **Waiting for Reply:** {summary['waiting_response']}",
        f"- **External ATS Ready:** {summary['external_ready']}",
        f"- **Needs Review:** {summary['needs_review']}",
        f"- **Response Rate:** {summary['response_rate_pct']}% | **Positive / Interview Rate:** {summary['interview_rate_pct']}%",
        "",
    ]

    grouped: dict[str, list[dict[str, Any]]] = {}
    for a in apps:
        st = a.get("pipeline_stage") or a.get("status") or "applied"
        grouped.setdefault(st, []).append(a)

    order = [
        "offer",
        "interview",
        "assessment",
        "rejected",
        "ignored",
        "received",
        "applied",
        "external_ready",
        "needs_review",
    ]
    for stage in order:
        items = grouped.get(stage, [])
        if not items:
            continue
        md_lines.append(f"## {STAGE_LABELS.get(stage, stage)} ({len(items)})")
        for a in items:
            summary_snip = a.get("job_summary") or a.get("reason") or ""
            md_lines.append(
                f"- **[{a['fit_score']}/100] {a['title']} — {a['company']}** ({a['location']} | {a.get('work_mode', 'Unspecified')} | {a.get('salary_info', 'Not listed')})"
            )
            if summary_snip:
                md_lines.append(f"  - Summary: {summary_snip}")
            if a.get("last_email_summary"):
                md_lines.append(f"  - Email ({(a.get('last_email_at') or '')[:10]}): {a['last_email_summary']}")
            md_lines.append(f"  - URL: {a['url']}")
        md_lines.append("")

    out_path = cfg.outputs_dir / "reports" / "summary.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(md_lines)
    out_path.write_text(text, encoding="utf-8")

    if print_full:
        print(text)
    else:
        print(
            f"\nPipeline Snapshot: Applied={summary['total_applied']} | "
            f"Interviews={summary['invitations_or_interviews']} | Assessments={summary['assessments']} | "
            f"Rejected={summary['rejected']} | Ignored={summary['ignored']} | "
            f"Waiting={summary['waiting_response']} | External Ready={summary['external_ready']}"
        )
    return out_path



def cmd_apply_queue(
    cfg: AppConfig,
    *,
    auto_submit: bool = False,
    easy_only: bool = False,
    external_only: bool = False,
    limit: int | None = None,
    headless: bool | None = None,
) -> int:
    """Review and apply to queued needs_review (Easy Apply) and external_ready (supported ATS) jobs."""
    db = JobDatabase(cfg.db_path)
    llm = OpenRouterClient(cfg.openrouter_api_key, cfg.openrouter_model, cfg.openrouter_fast_model, timeout=30.0)
    form_filler = FormFiller(cfg.profile, llm=llm)
    audit_dir = cfg.outputs_dir / "audit"
    mode_label = "AUTO-SUBMIT" if auto_submit else "DRY-RUN"

    all_apps = db.list_all_applications(include_skipped=False)
    easy_queue = [
        a for a in all_apps
        if a.get("is_easy_apply")
        and (a.get("status") == "needs_review" or a.get("pipeline_stage") == "needs_review")
    ]
    ext_queue = [
        a for a in all_apps
        if not a.get("is_easy_apply")
        and a.get("status") in ("external_ready", "needs_review")
        and a.get("pipeline_stage") in ("external_ready", "needs_review")
    ]
    easy_queue.sort(key=lambda a: -int(a.get("fit_score") or 0))
    ext_queue.sort(key=lambda a: -int(a.get("fit_score") or 0))
    if limit is not None:
        easy_queue = easy_queue[:limit]
        ext_queue = ext_queue[:limit]

    print(f"=== Queue Application Pass ({mode_label}) ===")
    print(f"  LinkedIn Easy Apply needs_review: {len(easy_queue)}")
    print(f"  External ATS queued:              {len(ext_queue)}")

    applied_ok: list[str] = []
    still_review: list[str] = []
    unsupported_ext: list[str] = []

    # 1) Retry / review LinkedIn Easy Apply needs_review queue
    if not external_only and easy_queue:
        print("\n--- Phase 1: LinkedIn Easy Apply Queue ---")
        try:
            with LinkedInBot(cfg.user_data_dir, cfg.search["browser"], cfg.search["pacing"]) as bot:
                bot.ensure_logged_in()
                for app in easy_queue:
                    jid = str(app["job_id"])
                    company = app.get("company") or ""
                    title = app.get("title") or ""
                    score = int(app.get("fit_score") or 0)
                    pdf = Path(app.get("pdf_path") or cfg.base_cv_pdf)
                    if not pdf.exists():
                        pdf = cfg.base_cv_pdf
                    print(f"  [Easy {score}] {title} @ {company} ({jid})")
                    job = bot.inspect_job(jid)
                    if job is None:
                        print("    -> Job listing unavailable/closed on LinkedIn")
                        db.update_application(jid, status="needs_review", pipeline_stage="needs_review", reason="Job listing no longer available on LinkedIn")
                        still_review.append(f"[{score}] {title} @ {company}: Job closed/unavailable")
                        continue
                    if not job.is_easy_apply:
                        # Check if already applied!
                        already_applied = bot.page.locator("text=/Applied|Candidatura inviata/i").count() > 0
                        if already_applied:
                            print("    -> Already applied on LinkedIn!")
                            db.update_application(jid, status="applied", pipeline_stage="applied", reason="Confirmed already applied on LinkedIn")
                            applied_ok.append(f"[{score}] {title} @ {company} (already applied)")
                        else:
                            print("    -> No longer Easy Apply (closed or external)")
                            db.update_application(jid, status="needs_review", pipeline_stage="needs_review", reason="Easy Apply button no longer available (closed or changed)")
                            still_review.append(f"[{score}] {title} @ {company}: Easy Apply unavailable")
                        continue

                    outcome = bot.apply_easy_apply(
                        job=job,
                        pdf_path=pdf,
                        form_filler=form_filler,
                        auto_submit=auto_submit,
                        audit_dir=audit_dir,
                    )
                    print(f"    -> Result: {outcome.status} — {outcome.reason}")
                    if outcome.status == "applied":
                        db.update_application(
                            jid, status="applied", pipeline_stage="applied",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        applied_ok.append(f"[{score}] {title} @ {company} (Easy Apply)")
                    elif outcome.status == "dry_run_ready":
                        db.update_application(
                            jid, status="dry_run_ready", pipeline_stage="dry_run_ready",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        applied_ok.append(f"[{score}] {title} @ {company} (Easy Apply dry-run OK)")
                    else:
                        db.update_application(
                            jid, status="needs_review", pipeline_stage="needs_review",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        still_review.append(f"[{score}] {title} @ {company}: {outcome.reason}")
                    bot.human_pause()
        except SecurityChallengeError as exc:
            print(f"\n[PAUSED] LinkedIn security challenge: {exc}")

    # 2) Apply to External ATS queue across supported Italian & EU portals
    if not easy_only and ext_queue:
        print("\n--- Phase 2: External ATS Portals ---")
        supported_jobs: list[tuple[dict[str, Any], str]] = []
        for app in ext_queue:
            ext_url = app.get("external_apply_url") or ""
            cls = detect_ats(ext_url)
            if cls.supported:
                supported_jobs.append((app, cls.platform))
            else:
                unsupported_ext.append(
                    f"[{app.get('fit_score')}] {app.get('title')} @ {app.get('company')} — {cls.platform} ({cls.reason})"
                )

        print(f"  Supported automatable ATS jobs: {len(supported_jobs)} | Login-wall/custom: {len(unsupported_ext)}")
        if supported_jobs:
            with ExternalATSBot(cfg.search["browser"], headless=headless) as ats_bot:
                for app, platform in supported_jobs:
                    jid = str(app["job_id"])
                    company = app.get("company") or ""
                    title = app.get("title") or ""
                    score = int(app.get("fit_score") or 0)
                    ext_url = app.get("external_apply_url") or ""
                    pdf = Path(app.get("pdf_path") or cfg.base_cv_pdf)
                    if not pdf.exists():
                        pdf = cfg.base_cv_pdf
                    job = JobPosting(
                        job_id=jid,
                        title=title,
                        company=company,
                        location=app.get("location") or "",
                        url=app.get("url") or ext_url,
                        description=app.get("job_summary") or app.get("reason") or "",
                        is_easy_apply=False,
                        external_apply_url=ext_url,
                    )
                    print(f"  [{platform} | {score}] {title} @ {company}")
                    print(f"      URL: {ext_url[:100]}")
                    outcome = ats_bot.apply_external(
                        job=job,
                        pdf_path=pdf,
                        form_filler=form_filler,
                        auto_submit=auto_submit,
                        audit_dir=audit_dir,
                    )
                    print(f"      -> Result: {outcome.status} — {outcome.reason}")
                    if outcome.status == "applied":
                        db.update_application(
                            jid, status="applied", pipeline_stage="applied",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        applied_ok.append(f"[{score}] {title} @ {company} ({platform})")
                    elif outcome.status == "dry_run_ready":
                        db.update_application(
                            jid, status="dry_run_ready", pipeline_stage="dry_run_ready",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        applied_ok.append(f"[{score}] {title} @ {company} ({platform} dry-run OK)")
                    elif outcome.status == "external_ready":
                        unsupported_ext.append(f"[{score}] {title} @ {company} — {outcome.reason}")
                    else:
                        db.update_application(
                            jid, status="needs_review", pipeline_stage="needs_review",
                            reason=outcome.reason, screenshot_path=outcome.screenshot_path,
                            answers_json=json.dumps(outcome.answers or {}, ensure_ascii=False),
                        )
                        still_review.append(f"[{score}] {title} @ {company} ({platform}): {outcome.reason}")

    if cfg.search.get("tracking", {}).get("auto_sync_after_run", True):
        sync_res = sync_all_spreadsheets(cfg, db)
        print(f"\nExcel tracker synced: {sync_res['excel_path']}")
        if sync_res.get("google_sheet_url"):
            print(f"Google Sheet synced:  {sync_res['google_sheet_url']}")

    print("\n=== Queue Pass Summary ===")
    print(f"  Applied / Dry-Run OK:  {len(applied_ok)}")
    print(f"  Needs Human Review:    {len(still_review)}")
    print(f"  Login-Wall / Custom:   {len(unsupported_ext)}")
    for line in applied_ok:
        print(f"  [OK]     {line}")
    for line in still_review:
        print(f"  [REVIEW] {line}")
    for line in unsupported_ext:
        print(f"  [MANUAL] {line}")
    return 0

def cmd_summary(cfg: AppConfig) -> int:
    db = JobDatabase(cfg.db_path)
    _write_and_print_summary(cfg, db, print_full=True)
    return 0


def cmd_report(cfg: AppConfig) -> int:
    db = JobDatabase(cfg.db_path)
    report_path = cfg.outputs_dir / "reports" / f"{date.today().isoformat()}.md"
    db.export_daily_markdown(report_path)
    print(report_path.read_text(encoding="utf-8"))
    print("Pipeline summary:", json.dumps(db.get_pipeline_summary(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LinkedIn AI Job Agent (selective daily best-fit + Gmail/Sheets tracker)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="Run preflight check on env, profile, Google/Gmail sync, and LaTeX toolchain")
    sub.add_parser("setup", help="Interactive setup to confirm visa/salary/language fields in profile.yaml")
    sub.add_parser("login", help="Open persistent browser to log into LinkedIn manually once")
    sub.add_parser("auth-google", help="Connect Google Sheets + Gmail (read-only) via OAuth2 browser consent")

    p_run = sub.add_parser("run", help="Run job discovery, summarization, scoring, CV tailoring, and Easy Apply")
    mode = p_run.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Fill forms & tailor CVs without clicking Submit (default)")
    mode.add_argument("--auto-submit", action="store_true", help="Submit Easy Apply applications automatically up to daily cap")
    p_run.add_argument("--max", type=int, default=None, help="Override max Easy Apply applications for today")
    cv_grp = p_run.add_mutually_exclusive_group()
    cv_grp.add_argument("--default-cv", action="store_true", help="Always use default base CV (fastest, skip tailoring)")
    cv_grp.add_argument("--always-tailor", action="store_true", help="Always generate a custom tailored 1-page LaTeX CV")

    p_sync = sub.add_parser("sync", help="Sync Gmail outcomes (invitations/rejections/ignored) & update Excel + Google Sheet")
    p_sync.add_argument("--sheets-only", action="store_true", help="Skip Gmail scan; only update ignored status & spreadsheets")

    sub.add_parser("summary", help="Print and export full job pipeline summary (applied/invited/rejected/ignored)")

    p_tailor = sub.add_parser("tailor", help="Tailor 1-page CV for a single JD text file")
    p_tailor.add_argument("--jd-file", required=True, help="Path to text file containing the job description")
    p_tailor.add_argument("--company", required=True)
    p_tailor.add_argument("--title", required=True)
    p_tailor.add_argument("--location", default="Italy")

    sub.add_parser("report", help="Export and display today's report and pipeline stats")

    p_q = sub.add_parser("apply-queue", help="Review & apply to queued needs_review Easy Apply + supported external ATS jobs")
    q_mode = p_q.add_mutually_exclusive_group()
    q_mode.add_argument("--dry-run", action="store_true", help="Fill forms without clicking Submit (default)")
    q_mode.add_argument("--auto-submit", action="store_true", help="Submit supported applications automatically")
    q_scope = p_q.add_mutually_exclusive_group()
    q_scope.add_argument("--easy-only", action="store_true", help="Only process LinkedIn Easy Apply needs_review queue")
    q_scope.add_argument("--external-only", action="store_true", help="Only process External ATS queue")
    p_q.add_argument("--limit", type=int, default=None, help="Max jobs per phase to process")
    p_q.add_argument("--headless", action="store_true", help="Run external ATS browser headless")

    p_ui = sub.add_parser("ui", help="Launch the local web Control Center UI")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command == "check":
        return cmd_check(cfg)
    if args.command == "setup":
        return cmd_setup(cfg)
    if args.command == "login":
        return cmd_login(cfg)
    if args.command == "auth-google":
        return cmd_auth_google(cfg)
    if args.command == "sync":
        return cmd_sync(cfg, skip_gmail=bool(args.sheets_only))
    if args.command == "summary":
        return cmd_summary(cfg)
    if args.command == "tailor":
        return cmd_tailor(cfg, args.jd_file, args.company, args.title, args.location)
    if args.command == "report":
        return cmd_report(cfg)
    if args.command == "ui":
        import uvicorn
        from .web_ui import create_app

        print(f"Starting LinkedIn AI Job Agent Control Center at http://{args.host}:{args.port}")
        uvicorn.run(create_app(cfg.root_dir), host=args.host, port=args.port, log_level="info")
        return 0
    if args.command == "apply-queue":
        return cmd_apply_queue(
            cfg,
            auto_submit=bool(args.auto_submit),
            easy_only=bool(args.easy_only),
            external_only=bool(args.external_only),
            limit=args.limit,
            headless=True if args.headless else None,
        )
    if args.command == "run":
        cv_override = "default_only" if args.default_cv else ("always_tailor" if args.always_tailor else None)
        return cmd_run(cfg, auto_submit=bool(args.auto_submit), max_override=args.max, cv_mode_override=cv_override)
    return 0
