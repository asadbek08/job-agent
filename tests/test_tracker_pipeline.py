from datetime import datetime, timedelta
import json
from pathlib import Path

from openpyxl import load_workbook

from src.db import JobDatabase
from src.gmail_sync import RawEmail, is_likely_job_email
from src.models import ApplicationRecord, EmailEvent
from src.tracker_sheets import export_excel_tracker


def _make_record(job_id: str, company: str, title: str, *, status: str = "applied", applied_at: str | None = None) -> ApplicationRecord:
    return ApplicationRecord(
        job_id=job_id,
        title=title,
        company=company,
        location="Turin, Italy",
        url=f"https://www.linkedin.com/jobs/view/{job_id}/",
        is_easy_apply=True,
        fit_score=84,
        status=status,
        reason="Strong Python/LLM/RAG match",
        job_summary="Build production LLM agents and FastAPI microservices.",
        work_mode="Hybrid",
        salary_info="EUR 35K-42K",
        matched_skills_json=json.dumps(["Python", "LLMs", "FastAPI"]),
        missing_skills_json=json.dumps(["Kubernetes"]),
        cv_mode="default",
        applied_at=applied_at,
    )


def test_email_stage_transitions_and_auto_ignored(tmp_path: Path):
    db = JobDatabase(tmp_path / "tracker.db")
    now = datetime(2026, 12, 20, 12, 0, 0)
    old_ts = (now - timedelta(days=18)).isoformat(timespec="seconds")
    recent_ts = (now - timedelta(days=3)).isoformat(timespec="seconds")

    # 1) Job A: applied 18 days ago -> gets interview invite -> later gets older receipt (must NOT downgrade)
    db.upsert(_make_record("101", "Hays", "AI Engineer", applied_at=old_ts))
    # 2) Job B: applied 18 days ago -> gets interview -> later gets newer rejection (MUST update to rejected)
    db.upsert(_make_record("102", "Altherias", "Data Scientist", applied_at=old_ts))
    # 3) Job C: applied 18 days ago -> only automated receipt -> MUST be marked ignored
    db.upsert(_make_record("103", "Faboci Srl", "Software Engineer", applied_at=old_ts))
    # 4) Job D: applied 3 days ago -> still waiting -> MUST NOT be marked ignored
    db.upsert(_make_record("104", "aizoOn", "ML Engineer", applied_at=recent_ts))

    assert db.record_email_event(EmailEvent(
        message_id="m1",
        received_at=(now - timedelta(days=10)).isoformat(timespec="seconds"),
        sender="recruiter@hays.it",
        subject="Interview invitation - AI Engineer",
        classification="interview_invitation",
        confidence=0.95,
        matched_job_id="101",
        matched_company="Hays",
        ai_summary="Invited to 30-min screening call.",
    )) is True

    # Older automated receipt should NOT downgrade interview -> received
    assert db.record_email_event(EmailEvent(
        message_id="m2",
        received_at=(now - timedelta(days=17)).isoformat(timespec="seconds"),
        sender="jobs-noreply@linkedin.com",
        subject="Your application was sent to Hays",
        classification="application_received",
        confidence=0.99,
        matched_job_id="101",
        matched_company="Hays",
        ai_summary="Application received confirmation.",
    )) is False

    # Job B: interview then newer rejection
    assert db.record_email_event(EmailEvent(
        message_id="m3",
        received_at=(now - timedelta(days=12)).isoformat(timespec="seconds"),
        sender="hr@altherias.com",
        subject="Colloquio conoscitivo",
        classification="interview_invitation",
        confidence=0.92,
        matched_job_id="102",
        matched_company="Altherias",
        ai_summary="Invited to initial interview.",
    )) is True
    assert db.record_email_event(EmailEvent(
        message_id="m4",
        received_at=(now - timedelta(days=5)).isoformat(timespec="seconds"),
        sender="hr@altherias.com",
        subject="Aggiornamento candidatura Data Scientist",
        classification="rejected",
        confidence=0.96,
        matched_job_id="102",
        matched_company="Altherias",
        ai_summary="Decided not to proceed after interview.",
    )) is True

    # Job C: only receipt 17 days ago -> should still become ignored
    assert db.record_email_event(EmailEvent(
        message_id="m5",
        received_at=(now - timedelta(days=17)).isoformat(timespec="seconds"),
        sender="noreply@faboci.it",
        subject="Candidatura ricevuta",
        classification="application_received",
        confidence=0.95,
        matched_job_id="103",
        matched_company="Faboci Srl",
        ai_summary="Automated confirmation.",
    )) is True

    marked = db.mark_ignored_applications(ignored_after_days=14, now_dt=now)
    assert marked == 1

    by_id = {a["job_id"]: a for a in db.list_all_applications()}
    assert by_id["101"]["pipeline_stage"] == "interview"
    assert by_id["102"]["pipeline_stage"] == "rejected"
    assert by_id["103"]["pipeline_stage"] == "ignored"
    assert by_id["104"]["pipeline_stage"] == "applied"

    summary = db.get_pipeline_summary()
    assert summary["total_applied"] == 4
    assert summary["invitations_or_interviews"] == 1
    assert summary["rejected"] == 1
    assert summary["ignored"] == 1
    assert summary["waiting_response"] == 1
    assert summary["response_rate_pct"] == 50.0
    assert summary["interview_rate_pct"] == 25.0

    # Export Excel and verify all 3 sheets & values
    xlsx_path = export_excel_tracker(db, tmp_path / "job_tracker.xlsx")
    assert xlsx_path.exists()
    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == ["Dashboard", "Applications", "Email Log"]
    assert wb["Applications"].max_row == 5  # header + 4 rows
    assert wb["Email Log"].max_row == 6     # header + 5 events


def test_is_likely_job_email_filters_alerts_and_keeps_recruiter_mail():
    tracked = [{"company": "Altherias", "title": "Data Scientist"}]
    alert = RawEmail(
        message_id="a1",
        received_at="2026-12-07T10:00:00",
        sender="jobalerts-noreply@linkedin.com",
        subject="30+ new jobs for AI Engineer in Italy",
        body_text="Check out your daily job alert.",
    )
    invite = RawEmail(
        message_id="a2",
        received_at="2026-12-07T11:00:00",
        sender="talent@altherias.com",
        subject="Quick chat about Data Scientist role",
        body_text="Ciao Alex, vorremmo fissare un colloquio conoscitivo.",
    )
    assert is_likely_job_email(alert, tracked) is False
    assert is_likely_job_email(invite, tracked) is True


def test_deterministic_email_classifier_handles_en_and_it():
    from src.gmail_sync import classify_email_deterministic

    tracked = [{"job_id": "4495711390", "company": "Hays", "title": "AI Technical Expert"}]
    rej = RawEmail(
        message_id="d1",
        received_at="2026-12-07T12:00:00",
        sender="recruiting@acme.io",
        subject="Acme - Update on your application",
        body_text="Unfortunately we have decided not to move forward with your application.",
    )
    inv = RawEmail(
        message_id="d2",
        received_at="2026-12-07T13:00:00",
        sender="alice@hays.it",
        subject="Colloquio conoscitivo AI Technical Expert",
        body_text="Ciao Alex, vorremmo fissare un colloquio conoscitivo questa settimana.",
    )
    rcpt = RawEmail(
        message_id="d3",
        received_at="2026-12-07T14:00:00",
        sender="jobs-noreply@linkedin.com",
        subject="Alex, your application was sent to Altherias",
        body_text="Your application was sent to Altherias for Data Scientist.",
    )

    c_rej = classify_email_deterministic(rej, tracked)
    assert c_rej.classification == "rejected"
    assert c_rej.company_name == "Acme"

    c_inv = classify_email_deterministic(inv, tracked)
    assert c_inv.classification == "interview_invitation"
    assert c_inv.matched_job_id == "4495711390"

    c_rcpt = classify_email_deterministic(rcpt, tracked)
    assert c_rcpt.classification == "application_received"
    assert c_rcpt.company_name == "Altherias"
