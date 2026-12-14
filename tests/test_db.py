from pathlib import Path

from src.db import JobDatabase
from src.models import ApplicationRecord


def test_db_dedup_daily_counts_and_report(tmp_path: Path):
    db = JobDatabase(tmp_path / "jobs.db")
    assert db.has_seen_job("job1") is False

    db.upsert(ApplicationRecord(
        job_id="job1", title="AI Engineer", company="AlphaAI", location="Milan",
        url="https://linkedin.com/jobs/view/1", is_easy_apply=True, fit_score=88,
        status="applied", reason="Submitted", pdf_path="/tmp/cv1.pdf",
    ))
    db.upsert(ApplicationRecord(
        job_id="job2", title="ML Engineer", company="BetaML", location="Turin",
        url="https://linkedin.com/jobs/view/2", external_apply_url="https://beta.ai/apply",
        is_easy_apply=False, fit_score=84, status="external_ready",
        reason="Strong fit", pdf_path="/tmp/cv2.pdf", packet_path="/tmp/packet.md",
    ))

    assert db.has_seen_job("job1") is True
    assert db.count_today_by_status(["applied"]) == 1
    assert db.count_today_by_status(["external_ready"]) == 1

    report = db.export_daily_markdown(tmp_path / "report.md")
    text = report.read_text(encoding="utf-8")
    assert "AlphaAI" in text and "BetaML" in text
    assert "https://beta.ai/apply" in text
