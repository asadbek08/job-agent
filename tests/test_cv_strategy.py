from src.config import load_config
from src.models import FitEvaluation, JobPosting
from src.runner import should_use_default_cv


def _job(title: str) -> JobPosting:
    return JobPosting(
        job_id="999",
        title=title,
        company="ExampleAI",
        location="Italy",
        url="https://linkedin.com/jobs/view/999",
        description="Python LLMs RAG FastAPI",
        is_easy_apply=True,
    )


def _ev(score: int) -> FitEvaluation:
    return FitEvaluation(
        fit_score=score,
        decision="apply",
        summary="Strong match",
        matched_skills=["Python", "LLMs"],
        missing_skills=[],
        tailoring_angle="Highlight LLM pipelines",
    )


def test_default_for_related_uses_fast_default_cv():
    cfg = load_config()
    assert should_use_default_cv(_job("AI Engineer"), _ev(78), cfg.search) is True
    assert should_use_default_cv(_job("AI Technical Expert"), _ev(78), cfg.search) is True
    assert should_use_default_cv(_job("Machine Learning Engineer"), _ev(77), cfg.search) is True
    assert should_use_default_cv(_job("Data Scientist"), _ev(85), cfg.search) is True

    # Adjacent/specialized role with score < 82 -> tailor custom CV
    assert should_use_default_cv(_job("Data Scientist"), _ev(78), cfg.search) is False
    assert should_use_default_cv(_job("Junior Security Research Engineer"), _ev(78), cfg.search) is False


def test_cli_overrides():
    cfg = load_config()
    assert should_use_default_cv(_job("Data Scientist"), _ev(78), cfg.search, cv_mode_override="default_only") is True
    assert should_use_default_cv(_job("AI Engineer"), _ev(95), cfg.search, cv_mode_override="always_tailor") is False
