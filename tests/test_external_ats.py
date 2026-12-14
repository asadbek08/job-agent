from __future__ import annotations

from pathlib import Path

from src.db import JobDatabase
from src.external_ats import detect_ats
from src.form_filler import FormFiller
from src.models import ApplicationRecord, FormField, JobPosting


SAMPLE_PROFILE = {
    "identity": {
        "first_name": "Alex",
        "last_name": "Rivera",
        "full_name": "Alex Rivera",
        "email": "alex.rivera@example.com",
        "phone_number": "3401234567",
        "city": "Turin",
        "location_display": "Turin, Italy",
        "linkedin_url": "https://www.linkedin.com/in/alex-rivera",
        "github_url": "https://github.com/alex-rivera",
        "website_url": "https://alexrivera.dev",
    },
    "logistics": {
        "authorized_to_work_in_italy": True,
        "authorized_to_work_in_eu": False,
        "requires_visa_sponsorship": False,
        "non_italy_eu_requires_visa_sponsorship": True,
        "central_asia_requires_visa_sponsorship": False,
        "expected_annual_salary_eur": 45000,
        "notice_period_days": 30,
        "willing_to_relocate_italy": True,
        "willing_to_relocate_europe": True,
        "citizenship": "Uzbekistan",
    },
    "languages": {"English": "Fluent", "Italian": "B2"},
    "experience_years": {"total_software_ai": 2, "python": 3},
}


def test_detect_ats_supported_and_login_walls():
    cases = [
        ("https://jobs.ashbyhq.com/harmattan-ai/abc/application", "ashby", True),
        ("https://mcengineering.intervieweb.it/jobs/ai-engineer-263131/it/", "inrecruiting", True),
        ("https://maggioli.intervieweb.it/jobs/ml-123/it/", "inrecruiting", True),
        ("https://job-boards.greenhouse.io/dataiku/jobs/6271322004", "greenhouse", True),
        ("https://deloittecm.avature.net/careers/JobDetail/10384?source=LinkedIn", "avature", True),
        ("https://jobs-it.pwc.com/it/it/job/PWAPIUIT714205WDEXTERNALITIT/AI?utm_medium=phenom-feeds", "phenom", True),
        ("https://careers.abb/global/en/job/ABB123/Data-Scientist", "phenom", True),
        ("https://machinelearningreply.recruitee.com/o/ai-engineer", "recruitee", True),
        ("https://jobs.eu.lever.co/example/1234", "lever", True),
        ("https://gflcosmetics.factorial.com/jobs/123", "factorial", True),
        ("https://company.teamtailor.com/jobs/123", "teamtailor", True),
        ("https://www.accenture.com/it-it/careers/jobdetails?id=R00380407_it", "workday", False),
        ("https://www.capgemini.com/jobs/459441/Agentic-AI", "successfactors", False),
        ("https://italgas-reti-spa.contactrh.com/jobs/12/44623695/it_IT", "successfactors", False),
        ("https://www.mckinsey.com/careers/search-jobs/jobs/dataengineer", "mckinsey", False),
    ]
    for url, expected_platform, expected_supported in cases:
        res = detect_ats(url)
        assert res.platform == expected_platform, f"Failed for {url}: got {res}"
        assert res.supported is expected_supported, f"Failed supported for {url}: got {res}"


def test_form_filler_italian_and_external_ats_rules():
    ff = FormFiller(SAMPLE_PROFILE, llm=None)
    it_job = JobPosting(job_id="1", title="AI Engineer", company="PwC Italy", location="Milan, Italy", url="https://x", description="")
    fr_job = JobPosting(job_id="2", title="AI Engineer", company="Dataiku", location="Paris, France", url="https://x", description="")

    def _f(fid, label, ftype="text", req=True, options=None):
        return FormField(field_id=fid, label=label, field_type=ftype, required=req, options=options or [])

    assert ff.decide(_f("n", "Name"), fr_job).value == "Alex Rivera"
    assert ff.decide(_f("c", "Cittadinanza"), it_job).value == "Uzbekistan"
    assert ff.decide(_f("s", "Come hai trovato questo annuncio?*", "select", True, ["Altro", "LinkedIn", "Referral"]), it_job).value == "LinkedIn"
    assert ff.decide(_f("e", "Are you currently an employee at Dataiku?*", "select", True, ["Yes", "No"]), fr_job).value == "No"
    assert ff.decide(_f("p", "Paese*", "select", True, ["France", "Italia", "Germany"]), it_job).value == "Italia"
    assert ff.decide(_f("d", "Tipo di dispositivo telefonico*", "select", True, ["Fisso", "Cellulare"]), it_job).value == "Cellulare"
    assert ff.decide(_f("ln", "Social Network URL", "text", False), it_job).value == "https://www.linkedin.com/in/alex-rivera"
    assert ff.decide(_f("pr", "Dichiaro di aver letto e compreso l'informativa", "checkbox", True), it_job).value is True

    # Date of birth must NOT be fabricated when missing from profile.yaml
    dob_dec = ff.decide(_f("dob", "Data di nascita* (gg-mm-aaaa)"), it_job)
    assert dob_dec.needs_human is True
    assert dob_dec.value is None

    # Visa sponsorship in France -> Yes; in Italy -> No
    assert ff.decide(_f("v1", "Would you require a visa sponsorship?", "select", True, ["Yes", "No"]), fr_job).value == "Yes"
    assert ff.decide(_f("v2", "Would you require a visa sponsorship?", "select", True, ["Yes", "No"]), it_job).value == "No"


def test_db_update_application_audit_fields(tmp_path: Path):
    db = JobDatabase(tmp_path / "test.db")
    db.upsert(ApplicationRecord(
        job_id="ext_1", title="AI Engineer", company="TestCo", location="Milan",
        url="https://linkedin.com/jobs/view/1", external_apply_url="https://jobs.ashbyhq.com/test/1/application",
        is_easy_apply=False, fit_score=85, status="external_ready", pipeline_stage="external_ready",
    ))
    ok = db.update_application(
        "ext_1", status="applied", pipeline_stage="applied",
        reason="[ashby] Submitted", screenshot_path="/tmp/shot.png", answers_json='{"Name":"Alex"}',
    )
    assert ok is True
    row = db.get_application("ext_1")
    assert row is not None
    assert row["status"] == "applied"
    assert row["pipeline_stage"] == "applied"
    assert row["applied_at"] is not None
    assert row["screenshot_path"] == "/tmp/shot.png"
    assert "Alex" in row["answers_json"]
