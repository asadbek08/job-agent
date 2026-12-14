from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
import sqlite3
from typing import Any

from .models import ApplicationRecord, EmailEvent


STATUS_TO_DEFAULT_STAGE: dict[str, str] = {
    "applied": "applied",
    "external_ready": "external_ready",
    "needs_review": "needs_review",
    "dry_run_ready": "dry_run_ready",
    "skipped_low_fit": "skipped",
    "skipped_filter": "skipped",
    "failed": "failed",
    "discovered": "skipped",
}

EMAIL_CLASS_TO_STAGE: dict[str, str] = {
    "offer": "offer",
    "interview_invitation": "interview",
    "assessment": "assessment",
    "rejected": "rejected",
    "application_received": "received",
}

STAGE_PRIORITY: dict[str, int] = {
    "skipped": 0,
    "failed": 0,
    "dry_run_ready": 5,
    "needs_review": 10,
    "external_ready": 15,
    "ignored": 20,
    "applied": 25,
    "received": 30,
    "assessment": 50,
    "interview": 60,
    "rejected": 70,
    "offer": 90,
}


class JobDatabase:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    job_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    location TEXT NOT NULL,
                    url TEXT NOT NULL,
                    external_apply_url TEXT,
                    is_easy_apply INTEGER NOT NULL DEFAULT 0,
                    fit_score INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    pdf_path TEXT NOT NULL DEFAULT '',
                    packet_path TEXT NOT NULL DEFAULT '',
                    screenshot_path TEXT NOT NULL DEFAULT '',
                    answers_json TEXT NOT NULL DEFAULT '{}',
                    created_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_apps_status_date ON applications(status, created_date)"
            )

            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(applications)").fetchall()
            }
            migrations = [
                ("job_summary", "TEXT NOT NULL DEFAULT ''"),
                ("work_mode", "TEXT NOT NULL DEFAULT 'Unspecified'"),
                ("salary_info", "TEXT NOT NULL DEFAULT 'Not listed'"),
                ("matched_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("missing_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("cv_mode", "TEXT NOT NULL DEFAULT ''"),
                ("pipeline_stage", "TEXT NOT NULL DEFAULT ''"),
                ("applied_at", "TEXT"),
                ("last_email_at", "TEXT"),
                ("last_email_subject", "TEXT NOT NULL DEFAULT ''"),
                ("last_email_from", "TEXT NOT NULL DEFAULT ''"),
                ("last_email_summary", "TEXT NOT NULL DEFAULT ''"),
                ("response_type", "TEXT NOT NULL DEFAULT 'none'"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col_name} {col_def}")

            rows = conn.execute(
                "SELECT job_id, status, pipeline_stage, created_at, applied_at, pdf_path, cv_mode FROM applications"
            ).fetchall()
            for r in rows:
                stage = r["pipeline_stage"] or STATUS_TO_DEFAULT_STAGE.get(r["status"], "skipped")
                applied_at = r["applied_at"] or (r["created_at"] if r["status"] == "applied" else None)
                cv_mode = r["cv_mode"]
                if not cv_mode and r["pdf_path"]:
                    cv_mode = "default" if any(k in r["pdf_path"] for k in ("base_cv.pdf", "Dec2026.pdf")) else "tailored"
                if stage != r["pipeline_stage"] or applied_at != r["applied_at"] or cv_mode != r["cv_mode"]:
                    conn.execute(
                        "UPDATE applications SET pipeline_stage = ?, applied_at = ?, cv_mode = ? WHERE job_id = ?",
                        (stage, applied_at, cv_mode, r["job_id"]),
                    )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_events (
                    message_id TEXT PRIMARY KEY,
                    received_at TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    snippet TEXT NOT NULL DEFAULT '',
                    classification TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.0,
                    matched_job_id TEXT,
                    matched_company TEXT NOT NULL DEFAULT '',
                    ai_summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_email_events_job ON email_events(matched_job_id, received_at)"
            )

    def has_seen_job(self, job_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM applications WHERE job_id = ?", (job_id,)
            ).fetchone()
            return row is not None

    def has_seen_email(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM email_events WHERE message_id = ?", (message_id,)
            ).fetchone()
            return row is not None

    def upsert(self, record: ApplicationRecord) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        today = date.today().isoformat()
        stage = record.pipeline_stage or STATUS_TO_DEFAULT_STAGE.get(record.status, "skipped")
        applied_at = record.applied_at or (now if record.status == "applied" else None)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO applications (
                    job_id, title, company, location, url, external_apply_url,
                    is_easy_apply, fit_score, status, reason,
                    job_summary, work_mode, salary_info, matched_skills_json, missing_skills_json,
                    cv_mode, pipeline_stage, applied_at,
                    pdf_path, packet_path, screenshot_path, answers_json,
                    created_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = excluded.status,
                    fit_score = excluded.fit_score,
                    reason = excluded.reason,
                    job_summary = CASE WHEN excluded.job_summary != '' THEN excluded.job_summary ELSE applications.job_summary END,
                    work_mode = CASE WHEN excluded.work_mode != 'Unspecified' THEN excluded.work_mode ELSE applications.work_mode END,
                    salary_info = CASE WHEN excluded.salary_info != 'Not listed' THEN excluded.salary_info ELSE applications.salary_info END,
                    matched_skills_json = CASE WHEN excluded.matched_skills_json != '[]' THEN excluded.matched_skills_json ELSE applications.matched_skills_json END,
                    missing_skills_json = CASE WHEN excluded.missing_skills_json != '[]' THEN excluded.missing_skills_json ELSE applications.missing_skills_json END,
                    cv_mode = CASE WHEN excluded.cv_mode != '' THEN excluded.cv_mode ELSE applications.cv_mode END,
                    pipeline_stage = CASE
                        WHEN applications.pipeline_stage IN ('interview', 'assessment', 'offer', 'rejected')
                        THEN applications.pipeline_stage
                        ELSE excluded.pipeline_stage
                    END,
                    applied_at = COALESCE(applications.applied_at, excluded.applied_at),
                    pdf_path = excluded.pdf_path,
                    packet_path = excluded.packet_path,
                    screenshot_path = excluded.screenshot_path,
                    answers_json = excluded.answers_json,
                    external_apply_url = COALESCE(excluded.external_apply_url, applications.external_apply_url),
                    updated_at = excluded.updated_at
                """,
                (
                    record.job_id,
                    record.title,
                    record.company,
                    record.location,
                    record.url,
                    record.external_apply_url,
                    1 if record.is_easy_apply else 0,
                    record.fit_score,
                    record.status,
                    record.reason,
                    record.job_summary,
                    record.work_mode,
                    record.salary_info,
                    record.matched_skills_json,
                    record.missing_skills_json,
                    record.cv_mode,
                    stage,
                    applied_at,
                    record.pdf_path,
                    record.packet_path,
                    record.screenshot_path,
                    record.answers_json,
                    today,
                    record.created_at or now,
                    now,
                ),
            )

    def find_or_create_gmail_application(
        self,
        *,
        company: str,
        role_title: str,
        received_at: str,
    ) -> str | None:
        """Match an incoming recruiter email to an existing application by normalized company name,
        or auto-create a Gmail-imported application row so historical applications are also tracked."""
        import re as _re

        clean_comp = company.strip()
        if not clean_comp or clean_comp.lower() in ("linkedin", "unknown", "none"):
            return None

        norm_target = _re.sub(r"[^a-z0-9]+", "", clean_comp.lower())
        if len(norm_target) < 3:
            return None

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_id, company, title, pipeline_stage
                FROM applications
                WHERE pipeline_stage NOT IN ('skipped', 'failed', 'dry_run_ready')
                ORDER BY updated_at DESC
                """
            ).fetchall()
            for r in rows:
                norm_existing = _re.sub(r"[^a-z0-9]+", "", (r["company"] or "").lower())
                if not norm_existing:
                    continue
                if norm_target == norm_existing or norm_target in norm_existing or norm_existing in norm_target:
                    # Upgrade generic placeholder title if we now have a real role title
                    if role_title and role_title != "Role (from Gmail)" and r["title"] == "Role (from Gmail)":
                        conn.execute(
                            "UPDATE applications SET title = ? WHERE job_id = ?",
                            (role_title, r["job_id"]),
                        )
                    return str(r["job_id"])

            # Create a new Gmail-imported application row
            job_id = f"gmail_{norm_target[:32]}"
            created_date = received_at[:10] if len(received_at) >= 10 else date.today().isoformat()
            now = datetime.now().isoformat(timespec="seconds")
            conn.execute(
                """
                INSERT OR IGNORE INTO applications (
                    job_id, title, company, location, url, external_apply_url,
                    is_easy_apply, fit_score, status, reason,
                    job_summary, work_mode, salary_info, matched_skills_json, missing_skills_json,
                    cv_mode, pipeline_stage, applied_at,
                    pdf_path, packet_path, screenshot_path, answers_json,
                    created_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    role_title or "Role (from Gmail)",
                    clean_comp,
                    "Imported from Gmail",
                    "",
                    None,
                    0,
                    0,
                    "applied",
                    "Auto-imported from Gmail recruiter/ATS email history",
                    f"Application to {clean_comp} ({role_title or 'role'}) detected from Gmail.",
                    "Unspecified",
                    "Not listed",
                    "[]",
                    "[]",
                    "",
                    "applied",
                    received_at,
                    "",
                    "",
                    "",
                    "{}",
                    created_date,
                    received_at,
                    now,
                ),
            )
            return job_id

    def reconcile_unlinked_email_events(self) -> int:
        """Link previously stored unmatched job-application email_events into applications."""
        linked = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM email_events
                WHERE matched_job_id IS NULL
                  AND classification IN ('interview_invitation', 'assessment', 'offer', 'rejected', 'application_received')
                  AND confidence >= 0.70
                  AND matched_company != ''
                ORDER BY received_at ASC
                """
            ).fetchall()

        for r in rows:
            jid = self.find_or_create_gmail_application(
                company=r["matched_company"],
                role_title="Role (from Gmail)",
                received_at=r["received_at"],
            )
            if not jid:
                continue
            with self._connect() as conn:
                conn.execute(
                    "UPDATE email_events SET matched_job_id = ? WHERE message_id = ?",
                    (jid, r["message_id"]),
                )
            ev = EmailEvent(
                message_id=r["message_id"],
                received_at=r["received_at"],
                sender=r["sender"],
                subject=r["subject"],
                snippet=r["snippet"],
                classification=r["classification"],
                confidence=float(r["confidence"]),
                matched_job_id=jid,
                matched_company=r["matched_company"],
                ai_summary=r["ai_summary"],
            )
            self.record_email_event(ev)
            linked += 1
        return linked

    def record_email_event(self, event: EmailEvent) -> bool:
        """Persist email event and update matched application's pipeline_stage if appropriate."""
        now = datetime.now().isoformat(timespec="seconds")
        stage_updated = False
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO email_events (
                    message_id, received_at, sender, subject, snippet,
                    classification, confidence, matched_job_id, matched_company, ai_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.message_id,
                    event.received_at,
                    event.sender,
                    event.subject,
                    event.snippet[:500],
                    event.classification,
                    event.confidence,
                    event.matched_job_id,
                    event.matched_company,
                    event.ai_summary,
                    now,
                ),
            )

            if not event.matched_job_id or event.classification == "unrelated":
                return False

            row = conn.execute(
                "SELECT pipeline_stage, last_email_at, status FROM applications WHERE job_id = ?",
                (event.matched_job_id,),
            ).fetchone()
            if not row:
                return False

            current_stage = row["pipeline_stage"] or STATUS_TO_DEFAULT_STAGE.get(row["status"], "applied")
            proposed_stage = EMAIL_CLASS_TO_STAGE.get(event.classification)
            cur_last_email = row["last_email_at"] or ""
            is_newer_email = (not cur_last_email) or (event.received_at >= cur_last_email)

            next_stage = current_stage
            if proposed_stage:
                cur_prio = STAGE_PRIORITY.get(current_stage, 0)
                new_prio = STAGE_PRIORITY.get(proposed_stage, 0)
                if new_prio > cur_prio:
                    next_stage = proposed_stage
                    stage_updated = True
                elif proposed_stage == "rejected" and current_stage in ("interview", "assessment") and is_newer_email:
                    next_stage = "rejected"
                    stage_updated = True

            if is_newer_email or stage_updated:
                conn.execute(
                    """
                    UPDATE applications
                    SET pipeline_stage = ?,
                        last_email_at = ?,
                        last_email_subject = ?,
                        last_email_from = ?,
                        last_email_summary = ?,
                        response_type = ?,
                        applied_at = COALESCE(applied_at, ?),
                        updated_at = ?
                    WHERE job_id = ?
                    """,
                    (
                        next_stage,
                        event.received_at,
                        event.subject[:250],
                        event.sender[:200],
                        event.ai_summary[:500],
                        event.classification if stage_updated or event.classification != "application_received" else next_stage,
                        event.received_at,
                        now,
                        event.matched_job_id,
                    ),
                )
        return stage_updated

    def mark_ignored_applications(self, ignored_after_days: int = 14, now_dt: datetime | None = None) -> int:
        """Auto-mark applied/received applications with no human response after N days as 'ignored'."""
        ref_now = now_dt or datetime.now()
        cutoff = (ref_now - timedelta(days=ignored_after_days)).isoformat(timespec="seconds")
        now_iso = ref_now.isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE applications
                SET pipeline_stage = 'ignored',
                    updated_at = ?
                WHERE pipeline_stage IN ('applied', 'received')
                  AND MAX(COALESCE(applied_at, created_at), COALESCE(last_email_at, '')) <= ?
                """,
                (now_iso, cutoff),
            )
            return cur.rowcount

    def update_job_summary(
        self,
        job_id: str,
        *,
        job_summary: str,
        work_mode: str = "Unspecified",
        salary_info: str = "Not listed",
        matched_skills_json: str | None = None,
        missing_skills_json: str | None = None,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE applications
                SET job_summary = ?,
                    work_mode = CASE WHEN ? != 'Unspecified' THEN ? ELSE work_mode END,
                    salary_info = CASE WHEN ? != 'Not listed' THEN ? ELSE salary_info END,
                    matched_skills_json = COALESCE(?, matched_skills_json),
                    missing_skills_json = COALESCE(?, missing_skills_json),
                    updated_at = ?
                WHERE job_id = ?
                """,
                (
                    job_summary,
                    work_mode,
                    work_mode,
                    salary_info,
                    salary_info,
                    matched_skills_json,
                    missing_skills_json,
                    now,
                    job_id,
                ),
            )

    def count_today_by_status(self, statuses: list[str], day: str | None = None) -> int:
        target_day = day or date.today().isoformat()
        placeholders = ",".join("?" for _ in statuses)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM applications WHERE created_date = ? AND status IN ({placeholders})",
                [target_day, *statuses],
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_application(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE job_id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_application(
        self,
        job_id: str,
        *,
        pipeline_stage: str | None = None,
        status: str | None = None,
        reason: str | None = None,
        applied_at: str | None = None,
        screenshot_path: str | None = None,
        answers_json: str | None = None,
        external_apply_url: str | None = None,
    ) -> bool:
        now = datetime.now().isoformat(timespec="seconds")
        updates: list[str] = []
        params: list[Any] = []
        if pipeline_stage is not None:
            updates.append("pipeline_stage = ?")
            params.append(pipeline_stage)
            if pipeline_stage in ("applied", "received", "assessment", "interview", "offer") and applied_at is None:
                updates.append("applied_at = COALESCE(applied_at, ?)")
                params.append(now)
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if reason is not None:
            updates.append("reason = ?")
            params.append(reason)
        if applied_at is not None:
            updates.append("applied_at = ?")
            params.append(applied_at)
        if screenshot_path is not None:
            updates.append("screenshot_path = ?")
            params.append(screenshot_path)
        if answers_json is not None:
            updates.append("answers_json = ?")
            params.append(answers_json)
        if external_apply_url is not None:
            updates.append("external_apply_url = ?")
            params.append(external_apply_url)
        if not updates:
            return False
        updates.append("updated_at = ?")
        params.append(now)
        params.append(job_id)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE applications SET {', '.join(updates)} WHERE job_id = ?",
                params,
            )
            return cur.rowcount > 0

    def delete_application(self, job_id: str) -> bool:
        with self._connect() as conn:
            conn.execute("DELETE FROM email_events WHERE matched_job_id = ?", (job_id,))
            cur = conn.execute("DELETE FROM applications WHERE job_id = ?", (job_id,))
            return cur.rowcount > 0

    def list_by_date(self, day: str | None = None) -> list[dict[str, Any]]:
        target_day = day or date.today().isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM applications WHERE created_date = ? ORDER BY fit_score DESC, created_at DESC",
                (target_day,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_all_applications(self, include_skipped: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM applications"
        if not include_skipped:
            query += " WHERE pipeline_stage NOT IN ('skipped', 'failed')"
        query += " ORDER BY created_date DESC, fit_score DESC, updated_at DESC"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(query).fetchall()]

    def list_tracked_for_email_matching(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_id, title, company, location, url, external_apply_url,
                       pipeline_stage, status, applied_at, created_date
                FROM applications
                WHERE pipeline_stage NOT IN ('skipped', 'failed', 'dry_run_ready')
                ORDER BY updated_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def list_email_events(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, a.title AS job_title, a.company AS job_company
                FROM email_events e
                LEFT JOIN applications a ON e.matched_job_id = a.job_id
                ORDER BY e.received_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_overall_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM applications GROUP BY status"
            ).fetchall()
            return {r["status"]: int(r["cnt"]) for r in rows}

    def get_pipeline_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT pipeline_stage, COUNT(*) AS cnt FROM applications GROUP BY pipeline_stage"
            ).fetchall()
            stage_counts = {r["pipeline_stage"]: int(r["cnt"]) for r in rows}
            total_emails = conn.execute(
                "SELECT COUNT(*) AS cnt FROM email_events WHERE classification != 'unrelated'"
            ).fetchone()["cnt"]

        applied_stages = ("applied", "received", "interview", "assessment", "offer", "rejected", "ignored")
        total_applied = sum(stage_counts.get(s, 0) for s in applied_stages)
        invitations = stage_counts.get("interview", 0) + stage_counts.get("assessment", 0) + stage_counts.get("offer", 0)
        rejected = stage_counts.get("rejected", 0)
        ignored = stage_counts.get("ignored", 0)
        waiting = stage_counts.get("applied", 0) + stage_counts.get("received", 0)
        human_responses = invitations + rejected

        return {
            "total_evaluated": sum(stage_counts.values()),
            "total_applied": total_applied,
            "waiting_response": waiting,
            "invitations_or_interviews": stage_counts.get("interview", 0),
            "assessments": stage_counts.get("assessment", 0),
            "offers": stage_counts.get("offer", 0),
            "rejected": rejected,
            "ignored": ignored,
            "external_ready": stage_counts.get("external_ready", 0),
            "needs_review": stage_counts.get("needs_review", 0),
            "skipped": stage_counts.get("skipped", 0),
            "response_rate_pct": round((human_responses / total_applied) * 100, 1) if total_applied else 0.0,
            "interview_rate_pct": round((invitations / total_applied) * 100, 1) if total_applied else 0.0,
            "matched_emails": int(total_emails),
            "stage_counts": stage_counts,
        }

    def export_daily_markdown(self, output_path: Path, day: str | None = None) -> Path:
        target_day = day or date.today().isoformat()
        rows = self.list_by_date(target_day)
        lines = [f"# LinkedIn Job Agent Report — {target_day}", ""]
        by_status: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_status.setdefault(r["status"], []).append(r)

        lines.append("## Summary")
        for st in ["applied", "dry_run_ready", "external_ready", "needs_review", "skipped_low_fit", "failed"]:
            if st in by_status:
                lines.append(f"- **{st}**: {len(by_status[st])}")
        lines.append("")

        for st, heading in [
            ("applied", "Applied (Easy Apply Submitted)"),
            ("dry_run_ready", "Dry-Run Ready (Form Verified, Not Submitted)"),
            ("external_ready", "External ATS Packets Ready"),
            ("needs_review", "Needs Human Review (Skipped Unanswered Question / Edge Case)"),
        ]:
            items = by_status.get(st, [])
            if not items:
                continue
            lines.append(f"## {heading}")
            for item in items:
                lines.append(
                    f"- **[{item['fit_score']}/100] {item['title']} — {item['company']}** ({item['location']} | Stage: `{item.get('pipeline_stage', st)}`)"
                )
                if item.get("job_summary"):
                    lines.append(f"  - Role Summary: {item['job_summary']}")
                lines.append(f"  - LinkedIn: {item['url']}")
                if item.get("external_apply_url"):
                    lines.append(f"  - External Apply: {item['external_apply_url']}")
                if item.get("pdf_path"):
                    lines.append(f"  - CV: `{item['pdf_path']}`")
                if item.get("packet_path"):
                    lines.append(f"  - Packet: `{item['packet_path']}`")
                if item.get("last_email_summary"):
                    lines.append(f"  - Latest Email ({(item.get('last_email_at') or '')[:10]}): {item['last_email_summary']}")
                if item.get("reason"):
                    lines.append(f"  - Fit Notes: {item['reason']}")
            lines.append("")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(lines), encoding="utf-8")
        return output_path
