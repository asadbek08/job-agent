"""CV PDF text extraction and profile auto-fill parser (OpenRouter LLM + deterministic regex fallback)."""

from __future__ import annotations

import copy
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .llm import OpenRouterClient

CV_PARSE_SYSTEM_PROMPT = """You extract structured candidate profile data from a resume/CV text.

STRICT RULES:
1. Extract ONLY facts explicitly present in the CV text. NEVER invent companies, dates, skills, degrees, URLs, emails, phone numbers, or years of experience.
2. If a field is not present in the CV, omit it or use an empty string / empty list.
3. Do NOT guess visa status, citizenship, salary expectations, date of birth, or gender unless explicitly written on the CV.
4. For `experience_years`, estimate conservative whole-number years (integer >= 1) strictly from the employment date ranges and technologies shown in the CV.
5. For `verified_experience`, give each entry a short lowercase snake_case `id` (e.g. "acme_ai"), `role`, `company`, `dates`, `location`, and `facts` (the bullet points from the CV).
6. For `verified_projects`, give each entry a short `id`, `name`, `subtitle`, `url`, `url_display`, and `facts`.

Return strictly valid JSON with this schema:
{
  "identity": {
    "first_name": "",
    "last_name": "",
    "full_name": "",
    "headline": "",
    "email": "",
    "phone_country_code": "",
    "phone_number": "",
    "phone_full": "",
    "city": "",
    "region": "",
    "country": "",
    "location_display": "",
    "linkedin_url": "",
    "github_url": "",
    "website_url": ""
  },
  "languages": {"English": "Fluent"},
  "education": {
    "institution": "",
    "degree": "",
    "location": "",
    "coursework": "",
    "highest_degree_level": ""
  },
  "experience_years": {"total_software_ai": 2, "python": 2},
  "verified_experience": [
    {"id": "role_1", "role": "", "company": "", "dates": "", "location": "", "facts": ["..."]}
  ],
  "verified_projects": [
    {"id": "proj_1", "name": "", "subtitle": "", "url": "", "url_display": "", "facts": ["..."]}
  ],
  "verified_skills": {
    "Languages": [],
    "AI & ML": [],
    "Web & Data": [],
    "Cloud & Tools": []
  },
  "target_roles": []
}"""


KNOWN_SKILLS: dict[str, list[str]] = {
    "Languages": ["Python", "TypeScript", "JavaScript", "Java", "Go", "Rust", "C++", "C#", "PHP", "SQL", "R", "Scala", "Swift", "Kotlin"],
    "AI & ML": ["LLMs", "LangChain", "RAG", "PyTorch", "TensorFlow", "Scikit-learn", "NLP", "Computer Vision", "Hugging Face", "OpenAI", "Gemini", "MLOps", "Prompt Engineering", "Deep Learning"],
    "Web & Data": ["FastAPI", "Django", "Flask", "React", "Next.js", "Vue", "Node.js", "Laravel", "PostgreSQL", "MySQL", "MongoDB", "Redis", "SQLite", "Supabase", "Spark", "Airflow"],
    "Cloud & Tools": ["AWS", "Azure", "GCP", "Docker", "Kubernetes", "Git", "Linux", "Terraform", "Playwright", "CI/CD", "REST APIs", "GraphQL"],
}


def extract_pdf_text(pdf_path: Path) -> str:
    """Extract readable plain text from a PDF using pypdf, falling back to pdftotext."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    text_chunks: list[str] = []
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        for page in reader.pages[:6]:
            extracted = (page.extract_text() or "").strip()
            if extracted:
                text_chunks.append(extracted)
    except Exception:
        text_chunks = []

    text = "\n\n".join(text_chunks).strip()
    if len(text) >= 40:
        return text

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", str(pdf_path), "-"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except Exception:
            pass

    return text


def _normalize_url(raw: str) -> str:
    u = raw.strip().rstrip(".,;)|]")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


def _display_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def parse_cv_deterministic(cv_text: str) -> dict[str, Any]:
    """Fast, zero-token regex extraction of contact details, links, languages, and skills from CV text."""
    lines = [ln.strip() for ln in cv_text.splitlines() if ln.strip()]
    identity: dict[str, str] = {}

    # Email
    m_email = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", cv_text)
    if m_email:
        identity["email"] = m_email.group(0)

    # Phone number (international or local)
    m_phone = re.search(r"(\+\d{1,3})[\s.\-]*(\(?\d{2,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{3,4})", cv_text)
    if m_phone:
        cc = m_phone.group(1).strip()
        local_raw = m_phone.group(2).strip()
        digits = re.sub(r"\D", "", local_raw)
        if 7 <= len(digits) <= 13:
            identity["phone_country_code"] = cc
            identity["phone_number"] = digits
            identity["phone_full"] = f"{cc} {local_raw}"

    # LinkedIn URL
    m_li = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+", cv_text, re.IGNORECASE)
    if m_li:
        url = _normalize_url(m_li.group(0))
        identity["linkedin_url"] = url
        identity["linkedin_display"] = _display_url(url)

    # GitHub URL
    m_gh = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9\-_]+", cv_text, re.IGNORECASE)
    if m_gh:
        url = _normalize_url(m_gh.group(0))
        identity["github_url"] = url
        identity["github_display"] = _display_url(url)

    # Portfolio / personal website URL (first non-LinkedIn/GitHub/email URL in top 15 lines)
    header_block = "\n".join(lines[:15])
    for m_web in re.finditer(r"https?://[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?:/[^\s|,;)]*)?", header_block, re.IGNORECASE):
        u = _normalize_url(m_web.group(0))
        low = u.lower()
        if not any(skip in low for skip in ("linkedin.com", "github.com", "mailto:", "google.com")):
            identity["website_url"] = u
            identity["website_display"] = _display_url(u)
            break

    # Name heuristic: first clean 2-4 word alpha line near the top without @/http/digits
    for ln in lines[:5]:
        clean = re.sub(r"\s+", " ", ln).strip()
        if any(ch in clean for ch in ("@", "http", "|", "•")) or re.search(r"\d", clean):
            continue
        words = clean.split()
        if 2 <= len(words) <= 4 and all(re.match(r"^[A-Za-zÀ-ÖØ-öø-ÿ'\-\.]+$", w) for w in words):
            identity["full_name"] = clean
            identity["first_name"] = words[0]
            identity["last_name"] = " ".join(words[1:])
            break

    # Location heuristic in top 8 lines (e.g. "Milan, Italy" / "Turin, Italy" / "Berlin, Germany")
    m_loc = re.search(
        r"\b([A-Z][a-zA-ZÀ-ÿ\- ]{2,22}),\s*(Italy|Italia|Germany|Deutschland|France|Switzerland|United Kingdom|UK|USA|United States|Spain|Netherlands|Austria|Poland|Kazakhstan|Uzbekistan|Canada)\b",
        "\n".join(lines[:8]),
    )
    if m_loc:
        city = m_loc.group(1).strip()
        country = "Italy" if m_loc.group(2).lower() == "italia" else m_loc.group(2).strip()
        identity["city"] = city
        identity["country"] = country
        identity["location_display"] = f"{city}, {country}"

    # Languages detection
    languages: dict[str, str] = {}
    for lang in ("English", "Italian", "German", "French", "Spanish", "Russian", "Uzbek", "Arabic", "Chinese", "Portuguese"):
        m_lang = re.search(
            rf"\b{lang}\b[ \t]*[:\-–(][ \t]*([A-Za-z0-9 /+()]{{2,28}})",
            cv_text,
            re.IGNORECASE,
        )
        if m_lang:
            level = m_lang.group(1).strip().rstrip(".,;)")
            if level:
                languages[lang] = level

    # Known skills scan
    verified_skills: dict[str, list[str]] = {}
    for cat, skill_list in KNOWN_SKILLS.items():
        found = [s for s in skill_list if re.search(rf"(?<!\w){re.escape(s)}(?!\w)", cv_text, re.IGNORECASE)]
        if found:
            verified_skills[cat] = found

    return {
        "identity": identity,
        "languages": languages,
        "verified_skills": verified_skills,
    }


def _merge_non_empty(base: dict[str, Any], updates: dict[str, Any], *, protected_keys: set[str] | None = None) -> dict[str, Any]:
    out = copy.deepcopy(base)
    protected = protected_keys or set()
    for k, v in updates.items():
        if k in protected:
            continue
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        if isinstance(v, (list, dict)) and not v:
            continue
        out[k] = v
    return out


def parse_cv_to_profile(
    cv_text: str,
    existing_profile: dict[str, Any],
    llm: OpenRouterClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse CV text into a merged profile.yaml dict while protecting unconfirmed legal/visa/salary fields."""
    regex_data = parse_cv_deterministic(cv_text)
    llm_data: dict[str, Any] = {}
    parser_mode = "regex_only"
    llm_warning = ""

    if llm is not None and getattr(llm, "api_key", ""):
        try:
            llm_data = llm.chat_json(
                CV_PARSE_SYSTEM_PROMPT,
                f"RESUME / CV TEXT:\n{cv_text[:12000]}",
                use_fast=True,
                temperature=0.1,
                max_tokens=2200,
            )
            if isinstance(llm_data, dict):
                parser_mode = "llm+regex"
        except Exception as exc:
            llm_warning = str(exc)[:180]
            llm_data = {}

    merged = copy.deepcopy(existing_profile or {})
    merged.setdefault("identity", {})
    merged.setdefault("logistics", {})
    merged.setdefault("languages", {})
    merged.setdefault("education", {})
    merged.setdefault("experience_years", {})
    merged.setdefault("verified_experience", [])
    merged.setdefault("verified_projects", [])
    merged.setdefault("verified_skills", {})
    merged.setdefault("preferences", {})

    # 1) Identity: start with existing, overlay regex, then overlay LLM (keeping protected personal fields unless explicitly parsed)
    ident_merged = _merge_non_empty(merged["identity"], regex_data.get("identity", {}), protected_keys={"date_of_birth", "gender"})
    if isinstance(llm_data.get("identity"), dict):
        ident_merged = _merge_non_empty(ident_merged, llm_data["identity"], protected_keys={"date_of_birth", "gender"})

    # Keep display fields synchronized with URLs and name parts
    if ident_merged.get("full_name") and not ident_merged.get("first_name"):
        parts = str(ident_merged["full_name"]).split()
        if parts:
            ident_merged["first_name"] = parts[0]
            ident_merged["last_name"] = " ".join(parts[1:]) if len(parts) > 1 else ""
    if ident_merged.get("linkedin_url"):
        ident_merged["linkedin_url"] = _normalize_url(str(ident_merged["linkedin_url"]))
        ident_merged["linkedin_display"] = _display_url(ident_merged["linkedin_url"])
    if ident_merged.get("github_url"):
        ident_merged["github_url"] = _normalize_url(str(ident_merged["github_url"]))
        ident_merged["github_display"] = _display_url(ident_merged["github_url"])
    if ident_merged.get("website_url"):
        ident_merged["website_url"] = _normalize_url(str(ident_merged["website_url"]))
        ident_merged["website_display"] = _display_url(ident_merged["website_url"])
    if ident_merged.get("phone_number"):
        ident_merged["phone_number"] = re.sub(r"\D", "", str(ident_merged["phone_number"]))
    if ident_merged.get("city") and ident_merged.get("country") and not ident_merged.get("location_display"):
        ident_merged["location_display"] = f"{ident_merged['city']}, {ident_merged['country']}"
    merged["identity"] = ident_merged

    # 2) Languages
    langs: dict[str, Any] = {}
    if isinstance(regex_data.get("languages"), dict):
        langs.update(regex_data["languages"])
    if isinstance(llm_data.get("languages"), dict) and llm_data["languages"]:
        langs.update({str(k): str(v) for k, v in llm_data["languages"].items() if str(k).strip() and str(v).strip()})
    if langs:
        merged["languages"] = langs

    # 3) Education
    if isinstance(llm_data.get("education"), dict) and any(str(v).strip() for v in llm_data["education"].values()):
        merged["education"] = _merge_non_empty(merged["education"], llm_data["education"])

    # 4) Experience years
    if isinstance(llm_data.get("experience_years"), dict) and llm_data["experience_years"]:
        clean_yrs: dict[str, int] = {}
        for k, v in llm_data["experience_years"].items():
            try:
                clean_yrs[str(k).strip().lower().replace(" ", "_")] = max(0, int(round(float(v))))
            except Exception:
                continue
        if clean_yrs:
            merged["experience_years"] = clean_yrs

    # 5) Verified experience & projects
    if isinstance(llm_data.get("verified_experience"), list) and llm_data["verified_experience"]:
        valid_exp = [
            e for e in llm_data["verified_experience"]
            if isinstance(e, dict) and (e.get("company") or e.get("role"))
        ]
        if valid_exp:
            merged["verified_experience"] = valid_exp

    if isinstance(llm_data.get("verified_projects"), list) and llm_data["verified_projects"]:
        valid_proj = [p for p in llm_data["verified_projects"] if isinstance(p, dict) and p.get("name")]
        if valid_proj:
            merged["verified_projects"] = valid_proj

    # 6) Verified skills
    skills_out: dict[str, list[str]] = {}
    if isinstance(llm_data.get("verified_skills"), dict) and any(llm_data["verified_skills"].values()):
        for cat, items in llm_data["verified_skills"].items():
            if isinstance(items, list) and items:
                skills_out[str(cat)] = [str(x).strip() for x in items if str(x).strip()]
    if not skills_out and regex_data.get("verified_skills"):
        skills_out = regex_data["verified_skills"]
    if skills_out:
        merged["verified_skills"] = skills_out

    # 7) Target roles
    if isinstance(llm_data.get("target_roles"), list) and llm_data["target_roles"]:
        roles = [str(r).strip() for r in llm_data["target_roles"] if str(r).strip()]
        if roles:
            merged["preferences"]["target_roles"] = roles

    meta = {
        "parser_mode": parser_mode,
        "llm_warning": llm_warning,
        "extracted_chars": len(cv_text),
        "identity_fields": [k for k, v in ident_merged.items() if str(v).strip()],
        "experience_count": len(merged.get("verified_experience") or []),
        "projects_count": len(merged.get("verified_projects") or []),
        "skills_count": sum(len(v) for v in (merged.get("verified_skills") or {}).values() if isinstance(v, list)),
    }
    return merged, meta
