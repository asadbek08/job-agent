import copy

from src.config import load_config
from src.form_filler import FormFiller
from src.models import FormField, JobPosting


def _dummy_job() -> JobPosting:
    return JobPosting(
        job_id="123",
        title="AI Engineer",
        company="TestAI",
        location="Milan, Italy",
        url="https://linkedin.com/jobs/view/123",
        description="Looking for a Python and LLM engineer.",
        is_easy_apply=True,
    )


def test_deterministic_contact_and_skill_years():
    cfg = load_config()
    filler = FormFiller(cfg.profile, llm=None)
    job = _dummy_job()

    assert filler.decide(FormField(field_id="1", label="Email address", field_type="text", required=True), job).value == cfg.profile["identity"]["email"]
    assert filler.decide(FormField(field_id="2", label="Mobile phone number", field_type="text", required=True), job).value == cfg.profile["identity"]["phone_number"]
    assert filler.decide(FormField(field_id="3", label="How many years of work experience do you have with Python?", field_type="number", required=True), job).value == "3"
    assert filler.decide(FormField(field_id="4", label="Years of experience with LangChain", field_type="number", required=True), job).value == "2"
    assert filler.decide(FormField(field_id="5", label="I agree to GDPR privacy policy", field_type="checkbox", required=True), job).value is True


def test_todo_confirm_blocks_auto_answer_until_confirmed():
    cfg = load_config()
    profile = copy.deepcopy(cfg.profile)
    job = _dummy_job()

    # Explicitly force TODO_CONFIRM in the test copy regardless of live profile.yaml state
    profile["logistics"]["requires_visa_sponsorship"] = "TODO_CONFIRM"
    profile["logistics"]["expected_annual_salary_eur"] = "TODO_CONFIRM"
    filler_unconfirmed = FormFiller(profile, llm=None)
    dec_visa = filler_unconfirmed.decide(
        FormField(field_id="v", label="Will you now or in the future require visa sponsorship?", field_type="radio", required=True, options=["Yes", "No"]),
        job,
    )
    assert dec_visa.needs_human is True

    dec_sal = filler_unconfirmed.decide(
        FormField(field_id="s", label="What is your expected annual salary (RAL)?", field_type="number", required=True),
        job,
    )
    assert dec_sal.needs_human is True

    # Once confirmed, answers deterministically
    profile["logistics"]["requires_visa_sponsorship"] = False
    profile["logistics"]["expected_annual_salary_eur"] = 38000
    filler_confirmed = FormFiller(profile, llm=None)

    dec_visa2 = filler_confirmed.decide(
        FormField(field_id="v", label="Will you now or in the future require visa sponsorship?", field_type="radio", required=True, options=["Yes", "No"]),
        job,
    )
    assert dec_visa2.needs_human is False
    assert dec_visa2.value == "No"

    dec_sal2 = filler_confirmed.decide(
        FormField(field_id="s", label="What is your expected annual salary (RAL)?", field_type="number", required=True),
        job,
    )
    assert dec_sal2.needs_human is False
    assert dec_sal2.value == "38000"


def test_country_aware_visa_sponsorship():
    cfg = load_config()
    profile = copy.deepcopy(cfg.profile)
    profile["logistics"]["requires_visa_sponsorship"] = False
    profile["logistics"]["non_italy_eu_requires_visa_sponsorship"] = True
    profile["logistics"]["central_asia_requires_visa_sponsorship"] = False
    filler = FormFiller(profile, llm=None)
    visa_q = FormField(
        field_id="v",
        label="Will you now or in the future require visa sponsorship?",
        field_type="radio",
        required=True,
        options=["Yes", "No"],
    )

    italy_job = JobPosting(job_id="1", title="AI Engineer", company="A", location="Turin, Piedmont, Italy", url="u", description="d", is_easy_apply=True)
    de_job = JobPosting(job_id="2", title="AI Engineer", company="B", location="Berlin, Germany", url="u", description="d", is_easy_apply=True)
    ch_job = JobPosting(job_id="3", title="AI Engineer", company="C", location="Zurich, Switzerland", url="u", description="d", is_easy_apply=True)
    kz_job = JobPosting(job_id="4", title="AI Engineer", company="D", location="Almaty, Kazakhstan", url="u", description="d", is_easy_apply=True)
    uz_job = JobPosting(job_id="5", title="AI Engineer", company="E", location="Tashkent, Uzbekistan", url="u", description="d", is_easy_apply=True)

    assert filler.decide(visa_q, italy_job).value == "No"
    assert filler.decide(visa_q, de_job).value == "Yes"
    assert filler.decide(visa_q, ch_job).value == "Yes"
    assert filler.decide(visa_q, kz_job).value == "No"
    assert filler.decide(visa_q, uz_job).value == "No"
