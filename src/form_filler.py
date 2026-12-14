from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

from .llm import OpenRouterClient
from .models import FieldDecision, FormField, JobPosting


SKILL_YEAR_PATTERNS: list[tuple[str, str]] = [
    (r"\bpython\b", "python"),
    (r"\bfastapi\b", "fastapi"),
    (r"\blangchain\b", "langchain"),
    (r"\b(llm|large language model|generative ai|genai|rag)\b", "llm_rag"),
    (r"\b(machine learning|artificial intelligence|ai|ml|nlp)\b", "ai_ml"),
    (r"\bdocker\b", "docker"),
    (r"\b(kubernetes|k8s)\b", "kubernetes"),
    (r"\bazure\b", "azure"),
    (r"\breact\b", "react"),
    (r"\btypescript\b", "typescript"),
    (r"\bjavascript\b", "javascript"),
    (r"\b(php|laravel)\b", "php_laravel"),
    (r"\b(sql|mysql|postgres|postgresql)\b", "sql"),
    (r"\btensorflow\b", "tensorflow"),
]


FORM_LLM_SYSTEM_PROMPT = """You answer job application screening questions strictly using the candidate's verified profile.

RULES:
1. NEVER fabricate credentials, visas, citizenships, birth dates, or experience not in the verified profile.
2. If the question asks for sensitive personal/legal information that is missing or marked TODO_CONFIRM, set "needs_human": true and "confidence": 0.0.
3. For select or radio fields, "value" MUST match one of the provided options verbatim.
4. For numeric or "how many / quanti" questions (years, days per week, salary), return ONLY digits (e.g., "2", "5", or "45000") — never a sentence.
5. Keep text answers concise, direct, and professional (1-3 sentences max for open-ended questions, grounded strictly in verified experience/projects).

Return strictly valid JSON:
{
  "value": "exact answer string or boolean for checkbox",
  "confidence": 0.0 to 1.0,
  "needs_human": true or false,
  "reason": "short explanation"
}"""


def _match_option(options: list[str], preferred_patterns: list[str]) -> str | None:
    for pat in preferred_patterns:
        rx = re.compile(pat, re.IGNORECASE)
        for opt in options:
            if rx.search(opt):
                return opt
    return None


def _is_unconfirmed(val: Any) -> bool:
    return val is None or (isinstance(val, str) and "TODO_CONFIRM" in val)


def _infer_job_region(job: JobPosting | None) -> str:
    if job is None:
        return "unknown"
    text = f"{job.location or ''} {job.source_query or ''}".lower()
    if any(k in text for k in (
        "italy", "italia", "turin", "torino", "milan", "milano", "rome", "roma",
        "bologna", "florence", "firenze", "naples", "napoli", "assisi", "frascati",
        "bari", "piedmont", "lombardy", "latium", "lazio", "umbria", "veneto", "emilia",
        "padua", "padova", "dalmine", "bergamo", "genoa", "genova",
    )):
        return "italy"
    if any(k in text for k in (
        "uzbekistan", "tashkent", "samarkand", "kazakhstan", "almaty", "astana", "nur-sultan",
    )):
        return "central_asia"
    if any(k in text for k in (
        "germany", "deutschland", "berlin", "munich", "münchen", "frankfurt", "hamburg",
        "switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "basel", "bern",
        "france", "paris", "lyon", "toulouse", "european union",
    )):
        return "europe_other"
    return "unknown"


class FormFiller:
    def __init__(self, profile: dict[str, Any], llm: OpenRouterClient | None = None):
        self.profile = profile
        self.llm = llm

    def decide(self, field: FormField, job: JobPosting) -> FieldDecision:
        det = self._deterministic_answer(field, job)
        if det is not None:
            return det

        if self.llm is None:
            return FieldDecision(
                value=None,
                confidence=0.0,
                needs_human=field.required,
                reason="No deterministic rule and no LLM client configured",
                source="skip",
            )

        return self._llm_answer(field, job)

    def _deterministic_answer(self, field: FormField, job: JobPosting | None = None) -> FieldDecision | None:
        label = field.label.strip()
        low = label.lower()
        clean_low = re.sub(r"[*:\s]+$", "", low).strip()
        ident = self.profile.get("identity", {})
        logi = self.profile.get("logistics", {})
        years = self.profile.get("experience_years", {})
        langs = self.profile.get("languages", {})

        # Privacy / terms consent checkbox (check first before other keyword overlaps)
        if field.field_type == "checkbox" and re.search(
            r"privacy|gdpr|consent|terms|acknowledge|data processing|trattamento dei dati|informativa|dichiaro di aver letto|autorizzo",
            low,
        ):
            return FieldDecision(value=True, confidence=0.95, reason="Standard application privacy consent")

        # Preferred name dropdown (e.g., PwC Italy "Preferisci selezionare uno dei tuoi nomi/cognomi?")
        if re.search(r"preferisci selezionare|preferred.*name", low):
            if field.options or field.field_type in ("select", "radio"):
                return self._yes_no_decision(field, False, "Use legal name")
            return FieldDecision(value=ident.get("first_name", ""), confidence=0.9, reason="Preferred first name")

        # Basic contact info
        if clean_low in ("name", "full name", "nome e cognome", "your name", "candidate name"):
            return FieldDecision(value=ident.get("full_name", ""), confidence=1.0, reason="Identity full name")
        if re.search(r"\bfirst name\b|\bnome\b", low) and "last" not in low and "cognome" not in low and "company" not in low:
            return FieldDecision(value=ident.get("first_name", ""), confidence=1.0, reason="Identity first name")
        if re.search(r"\blast name\b|\bsurname\b|\bcognome\b", low):
            return FieldDecision(value=ident.get("last_name", ""), confidence=1.0, reason="Identity last name")
        if re.search(r"\bfull name\b", low):
            return FieldDecision(value=ident.get("full_name", ""), confidence=1.0, reason="Identity full name")
        if "email" in low or "e-mail" in low:
            return FieldDecision(value=ident.get("email", ""), confidence=1.0, reason="Identity email")

        # Phone & phone metadata
        if re.search(r"tipo di dispositivo|phone.*device|phone.*type|device type", low):
            if field.options:
                opt = _match_option(field.options, [r"cellulare", r"mobile", r"cell"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Mobile phone device type")
            return FieldDecision(value="Mobile", confidence=0.9, reason="Mobile phone device type")
        if re.search(r"phone|mobile|cellulare|telefono|prefisso", low):
            if "country" in low or "prefisso" in low or "code" in low:
                opt = _match_option(field.options, [r"ital.*\+39", r"\+39", r"^ital"]) if field.options else "+39"
                return FieldDecision(value=opt or "+39", confidence=0.95, reason="Phone country code")
            return FieldDecision(value=ident.get("phone_number", ""), confidence=1.0, reason="Identity phone")

        # Profile links
        if re.search(r"\blinkedin\b|social network url", low):
            return FieldDecision(value=ident.get("linkedin_url", ""), confidence=1.0, reason="LinkedIn URL")
        if re.search(r"\bgithub\b", low):
            return FieldDecision(value=ident.get("github_url", ""), confidence=1.0, reason="GitHub URL")
        if re.search(r"website|portfolio|personal site|sito web", low):
            return FieldDecision(value=ident.get("website_url", ""), confidence=0.95, reason="Portfolio URL")

        # Citizenship / nationality
        if re.search(r"cittadinanza|citizenship|nationality|nazionalit", low):
            cit = str(logi.get("citizenship") or ident.get("country") or "")
            if field.options:
                opt = _match_option(field.options, [re.escape(cit), r"uzbek"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Verified citizenship")
            return FieldDecision(value=cit, confidence=0.95, reason="Verified citizenship")

        # Gender (never fabricate — reads optional identity.gender from profile.yaml)
        if re.search(r"\b(gender|sesso|genere)\b", low):
            gen = ident.get("gender")
            if gen and not _is_unconfirmed(gen):
                if field.options:
                    opt = _match_option(field.options, [re.escape(str(gen)), r"^m\b" if str(gen).lower().startswith("m") else r"^f\b"])
                    if opt:
                        return FieldDecision(value=opt, confidence=0.95, reason="Verified gender")
                return FieldDecision(value=str(gen), confidence=0.95, reason="Verified gender")
            return FieldDecision(
                value=None,
                confidence=0.0,
                needs_human=field.required,
                reason="Gender not set in config/profile.yaml (add identity.gender: Male/Female/Prefer not to say)",
                source="skip",
            )

        # Date of birth (never fabricate!)
        if re.search(r"data di nascita|date of birth|birth\s?date|\bdob\b", low):
            dob = ident.get("date_of_birth")
            if dob and not _is_unconfirmed(dob):
                return FieldDecision(value=str(dob), confidence=1.0, reason="Verified date of birth")
            return FieldDecision(
                value=None,
                confidence=0.0,
                needs_human=field.required,
                reason="Date of birth not set in config/profile.yaml (add identity.date_of_birth: DD-MM-YYYY)",
                source="skip",
            )

        # Country / Province / City / Address
        if re.search(r"\b(country|paese|nazione)\b", low) and "phone" not in low and "prefisso" not in low:
            if field.options:
                opt = _match_option(field.options, [r"^italy$", r"^italia$", r"\bitaly\b", r"\bitalia\b"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Country of residence")
            return FieldDecision(value="Italy", confidence=0.95, reason="Country of residence")
        if re.search(r"\b(provincia|province|region|regione)\b", low):
            if field.options:
                opt = _match_option(field.options, [r"torino", r"turin", r"piemonte", r"piedmont", r"^to$"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.9, reason="Province/region")
            return FieldDecision(value=ident.get("city", "Turin"), confidence=0.85, reason="Province/region")
        if re.search(r"indirizzo di domicilio|domicilio|current location|location \(city\)|\b(city|citt[aà]|location|where are you located)\b", low) and "relocat" not in low:
            if clean_low in ("city", "città", "citta"):
                return FieldDecision(value=ident.get("city", "Turin"), confidence=0.95, reason="City")
            return FieldDecision(value=ident.get("location_display", "Turin, Italy"), confidence=0.95, reason="Location")

        # Application source ("How did you hear about us?")
        if re.search(r"how did you hear|where did you see|where did you hear|come hai trovato|come sei venuto|source of application", low):
            if field.options:
                opt = _match_option(field.options, [r"linkedin", r"job board", r"social media", r"online", r"other"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Found via LinkedIn")
            return FieldDecision(value="LinkedIn", confidence=0.95, reason="Found via LinkedIn")

        # Prior employment at target company
        if re.search(
            r"currently an employee|have you (ever )?worked (for|at)|hai mai lavorato per|previous(ly)? employed|former employee",
            low,
        ):
            return self._yes_no_decision(field, False, "Never previously employed at target company")

        # Work authorization / visa sponsorship (country-aware)
        region = _infer_job_region(job)
        if re.search(r"sponsor|visa|permesso|visto", low):
            req_spons = logi.get("requires_visa_sponsorship")
            if _is_unconfirmed(req_spons):
                return FieldDecision(
                    value=None,
                    confidence=0.0,
                    needs_human=True,
                    reason="logistics.requires_visa_sponsorship is TODO_CONFIRM in profile.yaml",
                    source="skip",
                )
            if region == "europe_other":
                need_spons = bool(logi.get("non_italy_eu_requires_visa_sponsorship", True))
                return self._yes_no_decision(field, need_spons, "Non-Italy EU/Swiss role requires visa sponsorship")
            if region == "central_asia":
                need_spons = bool(logi.get("central_asia_requires_visa_sponsorship", False))
                return self._yes_no_decision(field, need_spons, "Verified Central Asia visa sponsorship setting")
            return self._yes_no_decision(field, bool(req_spons), "Verified visa sponsorship setting")

        if re.search(r"authorized to work|legally authorized|eligible to work|autorizzato a lavorare|right to work", low):
            if "ital" in low or region == "italy":
                auth = logi.get("authorized_to_work_in_italy")
            elif region == "central_asia" and "uzbek" in f"{(job.location if job else '')} {low}".lower():
                auth = True
            else:
                auth = logi.get("authorized_to_work_in_eu")
            if _is_unconfirmed(auth):
                return FieldDecision(
                    value=None,
                    confidence=0.0,
                    needs_human=True,
                    reason="logistics.authorized_to_work_* is TODO_CONFIRM in profile.yaml",
                    source="skip",
                )
            return self._yes_no_decision(field, bool(auth), "Verified work authorization setting")

        # Salary expectations
        if re.search(r"salary|compensation|ral|stipendio|retribuzione", low):
            sal = logi.get("expected_annual_salary_eur")
            if _is_unconfirmed(sal):
                return FieldDecision(
                    value=None,
                    confidence=0.0,
                    needs_human=True,
                    reason="logistics.expected_annual_salary_eur is TODO_CONFIRM in profile.yaml",
                    source="skip",
                )
            val = str(sal)
            return FieldDecision(value=val, confidence=0.95, reason="Verified expected salary")

        # Notice period / start date
        if re.search(r"notice period|preavviso|how soon|when can you start|available to start|disponibile per iniziare", low):
            notice = logi.get("notice_period_days")
            if _is_unconfirmed(notice):
                return FieldDecision(
                    value=None,
                    confidence=0.0,
                    needs_human=True,
                    reason="logistics.notice_period_days is TODO_CONFIRM in profile.yaml",
                    source="skip",
                )
            days_int = int(notice)
            if field.field_type in ("date", "datetime-local"):
                target_dt = date.today() + timedelta(days=days_int)
                val = f"{target_dt.isoformat()}T09:00" if field.field_type == "datetime-local" else target_dt.isoformat()
                return FieldDecision(value=val, confidence=0.9, reason="Verified start date (notice period)")
            if field.options:
                opt = _match_option(field.options, [r"within one month", r"1 month", r"30 days", r"within two months", r"immediately"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Verified 30-day notice period")
            val = str(days_int) if field.field_type == "number" else f"{days_int} days"
            return FieldDecision(value=val, confidence=0.9, reason="Verified notice period")

        # Relocation / remote / hybrid / onsite
        if re.search(r"relocat|trasferir", low):
            willing = bool(
                logi.get("willing_to_relocate_europe", True)
                if region == "europe_other"
                else logi.get("willing_to_relocate_italy", True)
            )
            return self._yes_no_decision(field, willing, "Relocation preference")
        if re.search(r"comfortable working.*(remote|hybrid|on-?site)|in-?office|commut", low):
            return self._yes_no_decision(field, True, "Work mode preference")

        # Languages
        if re.search(r"\benglish\b|\binglese\b", low):
            if field.options:
                opt = _match_option(field.options, [r"professional", r"fluent", r"advanced", r"c1", r"yes"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Verified English fluency")
            return FieldDecision(value=str(langs.get("English", "Professional working")), confidence=0.9, reason="English fluency")

        if re.search(r"\bitalian\b|\bitaliano\b", low):
            it_level = langs.get("Italian")
            if _is_unconfirmed(it_level):
                return FieldDecision(
                    value=None,
                    confidence=0.0,
                    needs_human=True,
                    reason="languages.Italian is TODO_CONFIRM in profile.yaml",
                    source="skip",
                )
            if field.options:
                opt = _match_option(field.options, [re.escape(str(it_level).split()[0]), r"intermediate", r"conversational", r"professional"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.85, reason="Verified Italian proficiency")
            return FieldDecision(value=str(it_level), confidence=0.85, reason="Verified Italian proficiency")

        if re.search(r"\bgerman\b|\btedesco\b|\bfrench\b|\bfrancese\b", low):
            if field.options:
                opt = _match_option(field.options, [r"^no\b", r"none", r"beginner", r"a1"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.95, reason="Language not listed as fluent in verified profile")
            return self._yes_no_decision(field, False, "Language not listed as fluent in verified profile")

        if re.search(r"quanti giorni.*settimana|how many days.*week", low):
            return FieldDecision(value="5", confidence=0.9, reason="Open to full-time on-site/hybrid (5 days/week)")

        # Education / degree
        if re.search(r"bachelor|degree|laurea|education level", low):
            if field.options:
                opt = _match_option(field.options, [r"yes", r"bachelor", r"laurea"])
                if opt:
                    return FieldDecision(value=opt, confidence=0.9, reason="Verified B.Sc. Computer Engineering")
            return self._yes_no_decision(field, True, "B.Sc. Computer Engineering")

        # Years of experience questions
        if re.search(r"how many years|years of (work )?experience|anni di esperienza", low):
            for pat, key in SKILL_YEAR_PATTERNS:
                if re.search(pat, low):
                    yrs = years.get(key, years.get("total_software_ai", 2))
                    return FieldDecision(value=str(yrs), confidence=0.92, reason=f"Verified years for {key}")
            if re.search(r"software|engineer|develop|work experience|overall|total", low):
                return FieldDecision(
                    value=str(years.get("total_software_ai", 2)),
                    confidence=0.85,
                    reason="Total software/AI experience years",
                )

        return None

    def _yes_no_decision(self, field: FormField, flag: bool, reason: str) -> FieldDecision:
        if field.field_type == "checkbox":
            return FieldDecision(value=flag, confidence=0.95, reason=reason)
        if field.options:
            patterns = [r"^yes\b", r"^s[iì]\b", r"true"] if flag else [r"^no\b", r"false"]
            opt = _match_option(field.options, patterns)
            if opt:
                return FieldDecision(value=opt, confidence=0.95, reason=reason)
        return FieldDecision(value="Yes" if flag else "No", confidence=0.9, reason=reason)

    def _llm_answer(self, field: FormField, job: JobPosting) -> FieldDecision:
        assert self.llm is not None
        prompt = (
            "VERIFIED CANDIDATE PROFILE:\n"
            f"{json.dumps(self.profile, ensure_ascii=False, indent=2)}\n\n"
            f"JOB: {job.title} at {job.company} ({job.location}) [region={_infer_job_region(job)}]\n"
            "REGION VISA RULE: Follow logistics.authorized_to_work_* and logistics.*requires_visa_sponsorship fields strictly for the job region.\n\n"
            "FORM FIELD TO ANSWER:\n"
            f"Label: {field.label}\n"
            f"Type: {field.field_type}\n"
            f"Required: {field.required}\n"
            f"Allowed Options: {json.dumps(field.options, ensure_ascii=False)}"
        )
        try:
            raw = self.llm.chat_json(
                FORM_LLM_SYSTEM_PROMPT,
                prompt,
                use_fast=True,
                temperature=0.1,
                max_tokens=300,
            )
            decision = FieldDecision(
                value=raw.get("value"),
                confidence=float(raw.get("confidence", 0.0)),
                needs_human=bool(raw.get("needs_human", False)),
                reason=str(raw.get("reason", "")),
                source="llm",
            )
            if field.options and isinstance(decision.value, str) and decision.value not in field.options:
                matched = _match_option(field.options, [re.escape(decision.value)])
                if matched:
                    decision.value = matched
                else:
                    decision.needs_human = True
                    decision.confidence = 0.0
                    decision.reason = f"LLM option '{decision.value}' not in allowed choices"
            if decision.confidence < 0.75 and field.required:
                decision.needs_human = True
            return decision
        except Exception as exc:
            return FieldDecision(
                value=None,
                confidence=0.0,
                needs_human=field.required,
                reason=f"LLM form answer failed: {exc}",
                source="skip",
            )
