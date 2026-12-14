from src.config import load_config
from src.matcher import JobMatcher, quick_filter_reason
from src.models import JobPosting


class _FakeLLM:
    def __init__(self, response):
        self.response = response

    def chat_json(self, *args, **kwargs):
        return self.response


def test_quick_filter_exclusions():
    cfg = load_config()
    long_desc = "We are hiring an AI Engineer to build LLM pipelines in Python and FastAPI for production enterprise apps."

    bad_company = JobPosting(job_id="1", title="AI Engineer", company=cfg.search["filters"]["exclude_companies"][0], location="Italy", url="u", description=long_desc)
    assert quick_filter_reason(bad_company, cfg.search) is not None

    bad_title = JobPosting(job_id="2", title="Principal AI Architect", company="Acme", location="Italy", url="u", description=long_desc)
    assert quick_filter_reason(bad_title, cfg.search) is not None

    good_job = JobPosting(job_id="3", title="AI Engineer", company="Acme AI", location="Milan, Italy", url="u", description=long_desc)
    assert quick_filter_reason(good_job, cfg.search) is None


def test_matcher_threshold_and_dealbreaker_gating():
    cfg = load_config()
    job = JobPosting(
        job_id="10", title="AI Engineer", company="Acme AI", location="Italy",
        url="u", description="Python FastAPI LangChain LLMs", is_easy_apply=True
    )

    low_llm = _FakeLLM({
        "fit_score": 68,
        "decision": "apply",  # Even if LLM says apply, code must enforce min_fit_score
        "summary": "Partial fit",
        "matched_skills": ["Python"],
        "missing_skills": ["Rust"],
        "dealbreakers_triggered": [],
        "detected_language": "English",
        "tailoring_angle": "Focus on Python",
    })
    ev_low = JobMatcher(low_llm, cfg.profile, cfg.search).evaluate(job)
    assert ev_low.decision == "skip"

    high_llm = _FakeLLM({
        "fit_score": 86,
        "decision": "apply",
        "summary": "Great fit for AI Engineer",
        "matched_skills": ["Python", "FastAPI", "LangChain"],
        "missing_skills": [],
        "dealbreakers_triggered": [],
        "detected_language": "English",
        "tailoring_angle": "Emphasize production LLM and RAG pipelines",
    })
    ev_high = JobMatcher(high_llm, cfg.profile, cfg.search).evaluate(job)
    assert ev_high.decision == "apply"
