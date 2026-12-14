from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from src.cv_parser import parse_cv_deterministic, parse_cv_to_profile
from src.web_ui import create_app


SAMPLE_CV_TEXT = """
Elena Rossi
Milan, Italy
elena.rossi@example.com | +39 348 555 0199 | linkedin.com/in/elena-rossi | github.com/elenarossi | https://elenarossi.dev

EXPERIENCE
AI Software Engineer — NovaTech AI (Jan 2024 - Present)
- Built production RAG and LLM pipelines using Python, FastAPI, LangChain, and Docker.
- Deployed microservices on AWS and Kubernetes with PostgreSQL.

EDUCATION
M.Sc. in Computer Science — Politecnico di Milano

LANGUAGES
English: Fluent (C1)
Italian: Native
"""


class _FakeLLM:
    api_key = "fake-key"

    def chat_json(self, *args, **kwargs):
        return {
            "identity": {
                "first_name": "Elena",
                "last_name": "Rossi",
                "full_name": "Elena Rossi",
                "headline": "AI Software Engineer",
                "email": "elena.rossi@example.com",
                "phone_country_code": "+39",
                "phone_number": "3485550199",
                "phone_full": "+39 348 555 0199",
                "city": "Milan",
                "country": "Italy",
                "location_display": "Milan, Italy",
                "linkedin_url": "https://www.linkedin.com/in/elena-rossi",
                "github_url": "https://github.com/elenarossi",
                "website_url": "https://elenarossi.dev",
            },
            "languages": {"English": "Fluent (C1)", "Italian": "Native"},
            "education": {
                "institution": "Politecnico di Milano",
                "degree": "M.Sc. in Computer Science",
                "location": "Milan, Italy",
                "highest_degree_level": "Master's Degree",
            },
            "experience_years": {"total_software_ai": 2, "python": 3, "llm_rag": 2},
            "verified_experience": [
                {
                    "id": "novatech_ai",
                    "role": "AI Software Engineer",
                    "company": "NovaTech AI",
                    "dates": "Jan 2024 -- Present",
                    "location": "Milan, Italy",
                    "facts": ["Built production RAG and LLM pipelines using Python, FastAPI, LangChain, and Docker."],
                }
            ],
            "verified_projects": [],
            "verified_skills": {"Languages": ["Python"], "AI & ML": ["RAG", "LLMs", "LangChain"]},
            "target_roles": ["AI Engineer", "AI Software Engineer"],
        }


def test_parse_cv_deterministic_extracts_contacts_links_and_skills():
    res = parse_cv_deterministic(SAMPLE_CV_TEXT)
    ident = res["identity"]
    assert ident["full_name"] == "Elena Rossi"
    assert ident["email"] == "elena.rossi@example.com"
    assert ident["phone_number"] == "3485550199"
    assert ident["linkedin_url"] == "https://linkedin.com/in/elena-rossi"
    assert ident["github_url"] == "https://github.com/elenarossi"
    assert ident["website_url"] == "https://elenarossi.dev"
    assert ident["location_display"] == "Milan, Italy"
    assert "Python" in res["verified_skills"]["Languages"]
    assert "FastAPI" in res["verified_skills"]["Web & Data"]
    assert res["languages"]["Italian"] == "Native"


def test_parse_cv_to_profile_preserves_unconfirmed_logistics():
    existing = {
        "identity": {"date_of_birth": "10-02-1997"},
        "logistics": {
            "authorized_to_work_in_italy": "TODO_CONFIRM",
            "requires_visa_sponsorship": "TODO_CONFIRM",
            "expected_annual_salary_eur": "TODO_CONFIRM",
        },
        "preferences": {"dealbreakers": ["Unpaid internship"]},
    }
    merged, meta = parse_cv_to_profile(SAMPLE_CV_TEXT, existing, llm=_FakeLLM())
    assert meta["parser_mode"] == "llm+regex"
    assert merged["identity"]["full_name"] == "Elena Rossi"
    assert merged["identity"]["date_of_birth"] == "10-02-1997"
    assert merged["logistics"]["requires_visa_sponsorship"] == "TODO_CONFIRM"
    assert merged["experience_years"]["python"] == 3
    assert len(merged["verified_experience"]) == 1
    assert merged["preferences"]["dealbreakers"] == ["Unpaid internship"]
    assert "AI Engineer" in merged["preferences"]["target_roles"]


def test_web_ui_upload_cv_endpoint_rejects_non_pdf_and_accepts_real_pdf(tmp_path: Path):
    src_root = Path(__file__).resolve().parent.parent
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    for fname, fallback in (
        ("profile.yaml", "profile.example.yaml"),
        ("search.yaml", "search.example.yaml"),
        ("base_cv.tex", "base_cv.example.tex"),
    ):
        src_file = src_root / "config" / fname
        if not src_file.exists():
            src_file = src_root / "config" / fallback
        shutil.copy2(src_file, cfg_dir / fname)
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "data").mkdir(exist_ok=True)

    app = create_app(tmp_path)
    client = TestClient(app)

    bad = client.post("/api/config/upload-cv", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert bad.status_code == 400

    # Minimal valid PDF payload (>100 bytes with %PDF header)
    minimal_pdf = b"%PDF-1.4\n" + b"%" * 140 + b"\n%%EOF\n"
    ok = client.post(
        "/api/config/upload-cv",
        files={"file": ("my_cv.pdf", minimal_pdf, "application/pdf")},
        data={"auto_fill": "false"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["uploaded"] is True
    assert (tmp_path / "config" / "base_cv.pdf").read_bytes() == minimal_pdf
