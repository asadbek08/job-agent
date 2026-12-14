from __future__ import annotations

import json
from typing import Any

from .llm import OpenRouterClient
from .models import FitEvaluation, JobPosting


def quick_filter_reason(job: JobPosting, search_cfg: dict[str, Any]) -> str | None:
    """Fast deterministic pre-filter before spending any LLM tokens."""
    filters = search_cfg.get("filters", {})
    title_lower = job.title.lower()
    company_lower = job.company.lower()

    for bad_title in filters.get("exclude_title_keywords", []):
        if bad_title.lower() in title_lower:
            return f"Excluded title keyword: {bad_title}"

    for bad_company in filters.get("exclude_companies", []):
        if bad_company.lower() in company_lower:
            return f"Excluded company: {bad_company}"

    if len(job.description.strip()) < 80:
        return "Job description too short to evaluate reliably"

    return None


MATCHER_SYSTEM_PROMPT = """You are a strict technical recruiter evaluating whether an AI/ML Engineer candidate is a strong fit for a specific job posting, AND producing a crisp job post summary for an application tracking spreadsheet.

Be realistic, honest, and strict — the candidate ONLY wants to apply to the top 5-10 best-fit roles per day, never spam weak fits.
Never claim B2 Italian is 'fluent' (it is B2 upper-intermediate / working proficiency). Do NOT inflate the candidate's 2 years of experience to meet a strict 4-5+ years requirement.
The candidate is actively open to relocating across the target_regions listed in their profile, so do NOT penalize a role solely for being in one of those target regions if the working language is one the candidate speaks.

Scoring rubric (0-100):
- 85-100: Strong match on core stack (Python, LLMs/RAG/AI systems, FastAPI/backend/cloud), seniority (~1-3 years / junior-to-mid AI Engineer), and location/language.
- 75-84: Good match with minor nice-to-have gaps the candidate can reasonably bridge.
- 55-74: Partial match (e.g., asks for 4-5 years, heavy MLOps/C++/research focus, or mismatched core stack).
- 0-54: Poor match, wrong seniority (senior/staff/principal requiring 5+ years), requires PhD, or unrelated role.

Trigger a dealbreaker if:
- Mandatory 5+ years of experience or completed PhD is strictly required.
- Role is purely non-technical, unpaid, or outside AI/ML/Software Engineering.
- Required working language is one the candidate does not speak.

Return strictly valid JSON with these exact keys:
{
  "fit_score": 0-100 integer,
  "decision": "apply" or "skip",
  "job_summary": "1-2 crisp plain-English sentences summarizing what the team builds, day-to-day responsibilities, and core stack",
  "work_mode": "Remote" or "Hybrid" or "On-site" or "Unspecified",
  "salary_info": "Salary/RAL range if mentioned in the posting (e.g. 'EUR 30K-35K'), else 'Not listed'",
  "summary": "1-2 concise sentences explaining the fit score and any key gap",
  "matched_skills": ["..."],
  "missing_skills": ["..."],
  "dealbreakers_triggered": ["..."],
  "detected_language": "English" or "Italian" or other,
  "tailoring_angle": "Specific 1-2 sentence guidance on what verified experience to emphasize on the CV"
}"""


class JobMatcher:
    def __init__(self, llm: OpenRouterClient, profile: dict[str, Any], search_cfg: dict[str, Any]):
        self.llm = llm
        self.profile = profile
        self.search_cfg = search_cfg

    def evaluate(self, job: JobPosting) -> FitEvaluation:
        candidate_snapshot = {
            "headline": self.profile["identity"]["headline"],
            "location": self.profile["identity"]["location_display"],
            "education": self.profile["education"],
            "languages": self.profile.get("languages", {}),
            "experience_years": self.profile.get("experience_years", {}),
            "verified_experience": self.profile.get("verified_experience", []),
            "verified_projects": self.profile.get("verified_projects", []),
            "verified_skills": self.profile.get("verified_skills", {}),
            "preferences": self.profile.get("preferences", {}),
        }

        user_prompt = (
            "CANDIDATE PROFILE (VERIFIED FACTS):\n"
            f"{json.dumps(candidate_snapshot, ensure_ascii=False, indent=2)}\n\n"
            "JOB POSTING:\n"
            f"Title: {job.title}\n"
            f"Company: {job.company}\n"
            f"Location: {job.location}\n"
            f"Workplace: {job.workplace_type or 'Unknown'}\n"
            f"Easy Apply: {job.is_easy_apply}\n"
            f"Description:\n{job.description[:7000]}"
        )

        raw = self.llm.chat_json(
            MATCHER_SYSTEM_PROMPT,
            user_prompt,
            use_fast=True,
            temperature=0.1,
            max_tokens=1100,
        )
        evaluation = FitEvaluation.model_validate(raw)

        min_score = (
            int(self.search_cfg["scoring"]["min_fit_score_easy_apply"])
            if job.is_easy_apply
            else int(self.search_cfg["scoring"]["min_fit_score_external"])
        )
        if evaluation.dealbreakers_triggered or evaluation.fit_score < min_score:
            evaluation.decision = "skip"
        else:
            evaluation.decision = "apply"
        return evaluation
