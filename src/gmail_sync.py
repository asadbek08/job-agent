from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import imaplib
import json
import re
from typing import Any

from .config import AppConfig
from .db import JobDatabase
from .google_auth import load_google_credentials
from .llm import OpenRouterClient
from .models import EmailClassification, EmailEvent


@dataclass
class RawEmail:
    message_id: str
    received_at: str
    sender: str
    subject: str
    body_text: str


@dataclass
class GmailSyncReport:
    backend: str  # "gmail_api" | "gmail_imap" | "not_configured"
    emails_fetched: int = 0
    emails_classified: int = 0
    stage_updates: int = 0
    marked_ignored: int = 0
    updates: list[str] | None = None
    error: str = ""


BATCH_CLASSIFIER_SYSTEM_PROMPT = """You are an accurate career-inbox assistant classifying a batch of incoming emails (in English or Italian) related to a software/AI engineer's job applications.

For EACH email in `INCOMING_EMAILS`, classify it into EXACTLY ONE category:
- "interview_invitation": Recruiter/company invites candidate to a call, screening, interview, or asks for availability / booking a slot.
- "assessment": Coding test, HackerRank/Codility/TestGorilla, take-home technical challenge, or online assessment.
- "offer": Job offer, formal proposal, or contract offer.
- "rejected": Application rejected / not selected / role filled / "unfortunately" / "non è in linea" / "deciso di non proseguire" / "chiusura ricerca" / LinkedIn "Your application was not selected" or "Update on your application" indicating rejection.
- "application_received": Automated receipt confirmation ("Thank you for applying", "We received your application", "Your application was sent to ...", "La tua candidatura è stata inviata", "Abbiamo ricevuto la tua candidatura").
- "other_update": Human recruiter follow-up, request for CV/salary/details, or LinkedIn "Your application was viewed" without rejection or invite.
- "unrelated": Job alerts, newsletters, spam, marketing, promotions, security codes, LinkedIn connection/messages unrelated to an application, university/bank/travel/personal emails.

Also match each email to ONE `matched_job_id` from `TRACKED_APPLICATIONS` ONLY if the company/role clearly matches. Otherwise set `matched_job_id` to null (still fill `company_name` and `role_title` accurately for real job-application emails!).

Return strictly valid JSON with a single top-level key `"results"` containing an array with ONE object per input email (matching its `idx`):
{
  "results": [
    {
      "idx": 0,
      "classification": "interview_invitation" | "assessment" | "offer" | "rejected" | "application_received" | "other_update" | "unrelated",
      "matched_job_id": "string job_id or null",
      "company_name": "Detected company name (e.g. 'Sportradar', 'Hays', 'Deloitte') or empty string if unrelated",
      "role_title": "Detected role title if mentioned, else empty string",
      "confidence": 0.0-1.0,
      "summary": "1 crisp plain-English sentence summarizing the outcome and any next step/date"
    }
  ]
}"""


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    decoded: list[str] = []
    for text, charset in parts:
        if isinstance(text, bytes):
            decoded.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(text))
    return "".join(decoded).strip()


def _strip_html(html: str) -> str:
    no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", no_script)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_date(date_hdr: str | None) -> str:
    if not date_hdr:
        return datetime.now().isoformat(timespec="seconds")
    try:
        dt = parsedate_to_datetime(date_hdr)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt.isoformat(timespec="seconds")
    except Exception:
        return datetime.now().isoformat(timespec="seconds")


def _extract_gmail_api_body(payload: dict[str, Any]) -> str:
    mime = payload.get("mimeType", "")
    body_data = (payload.get("body") or {}).get("data")
    if mime == "text/plain" and body_data:
        return base64.urlsafe_b64decode(body_data).decode("utf-8", errors="replace")

    parts = payload.get("parts") or []
    plain_chunks: list[str] = []
    html_chunks: list[str] = []
    for p in parts:
        pmime = p.get("mimeType", "")
        pdata = (p.get("body") or {}).get("data")
        if pmime == "text/plain" and pdata:
            plain_chunks.append(base64.urlsafe_b64decode(pdata).decode("utf-8", errors="replace"))
        elif pmime == "text/html" and pdata:
            html_chunks.append(_strip_html(base64.urlsafe_b64decode(pdata).decode("utf-8", errors="replace")))
        elif p.get("parts"):
            sub = _extract_gmail_api_body(p)
            if sub:
                plain_chunks.append(sub)
    if plain_chunks:
        return "\n".join(plain_chunks)
    if html_chunks:
        return "\n".join(html_chunks)
    if body_data:
        return _strip_html(base64.urlsafe_b64decode(body_data).decode("utf-8", errors="replace"))
    return ""


def _build_gmail_search_query(tracked_apps: list[dict[str, Any]], lookback_days: int) -> str:
    base_terms = [
        "from:jobs-noreply@linkedin.com",
        "from:noreply@greenhouse.io",
        "from:no-reply@lever.co",
        "from:myworkday.com",
        "from:avature.net",
        '"application"',
        '"candidatura"',
        '"interview"',
        '"colloquio"',
        '"assessment"',
        '"unfortunately"',
        '"non proseguire"',
        '"not selected"',
        '"chiusura ricerca"',
    ]
    companies: list[str] = []
    seen_c: set[str] = set()
    for a in tracked_apps:
        comp = (a.get("company") or "").strip()
        if comp and comp.lower() not in seen_c and len(comp) >= 3:
            seen_c.add(comp.lower())
            clean = re.sub(r"[^A-Za-z0-9\s\-&]", "", comp).strip()
            if clean:
                companies.append(f'"{clean}"')
    all_terms = base_terms + companies[:25]
    return f"newer_than:{lookback_days}d -category:promotions -category:social ({' OR '.join(all_terms)})"


def fetch_emails_via_gmail_api(
    cfg: AppConfig,
    tracked_apps: list[dict[str, Any]],
    lookback_days: int = 60,
    max_results: int = 80,
) -> list[RawEmail]:
    creds = load_google_credentials(cfg.google_token_path, cfg.google_credentials_path, interactive=False)
    if creds is None:
        return []

    from googleapiclient.discovery import build

    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    query = _build_gmail_search_query(tracked_apps, lookback_days)
    resp = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    msg_refs = resp.get("messages", [])

    emails: list[RawEmail] = []
    for ref in msg_refs:
        mid = ref["id"]
        full = service.users().messages().get(userId="me", id=mid, format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers", [])}
        body = _extract_gmail_api_body(full.get("payload", {})) or full.get("snippet", "")
        emails.append(
            RawEmail(
                message_id=f"gmail_api:{mid}",
                received_at=_normalize_date(headers.get("date")),
                sender=headers.get("from", ""),
                subject=headers.get("subject", ""),
                body_text=body[:3000],
            )
        )
    return emails


def fetch_emails_via_imap(
    gmail_address: str,
    app_password: str,
    lookback_days: int = 60,
    max_results: int = 80,
) -> list[RawEmail]:
    since_str = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
    emails: list[RawEmail] = []

    with imaplib.IMAP4_SSL("imap.gmail.com", 993) as mail:
        mail.login(gmail_address, app_password)
        mail.select("INBOX", readonly=True)
        status, data = mail.search(None, f'(SINCE "{since_str}")')
        if status != "OK" or not data or not data[0]:
            return []

        ids = data[0].split()[-max_results:]
        for uid in reversed(ids):
            st, msg_data = mail.fetch(uid, "(RFC822)")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            msg_id = (msg.get("Message-ID") or f"imap_{uid.decode()}").strip()
            sender = _decode_mime_header(msg.get("From"))
            subject = _decode_mime_header(msg.get("Subject"))
            received_at = _normalize_date(msg.get("Date"))

            body_parts: list[str] = []
            if msg.is_multipart():
                for part in msg.walk():
                    ctype = part.get_content_type()
                    if ctype == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or ""):
                        payload = part.get_payload(decode=True)
                        if payload:
                            body_parts.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    raw = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                    body_parts.append(_strip_html(raw) if msg.get_content_type() == "text/html" else raw)

            body = "\n".join(body_parts).strip()
            emails.append(
                RawEmail(
                    message_id=f"imap:{msg_id}",
                    received_at=received_at,
                    sender=sender,
                    subject=subject,
                    body_text=body[:3000],
                )
            )
    return emails


def is_likely_job_email(raw: RawEmail, tracked_apps: list[dict[str, Any]]) -> bool:
    """Fast deterministic gate so we don't burn LLM calls on personal/newsletter/job-alert emails."""
    subj_l = raw.subject.lower()
    sender_l = raw.sender.lower()
    haystack = f"{sender_l} {subj_l} {raw.body_text[:1000].lower()}"

    noise_phrases = (
        "new jobs for",
        "nuove offerte di lavoro",
        "job alert",
        "jobalerts-noreply@linkedin.com",
        "editors-digest@linkedin.com",
        "notifications-noreply@linkedin.com",
        "invitations@linkedin.com",
        "security alert",
        "verification code",
        "codice di verifica",
    )
    if any(p in haystack for p in noise_phrases):
        return False

    job_signals = (
        "application",
        "candidatura",
        "interview",
        "colloquio",
        "recruiter",
        "talent acquisition",
        "hiring",
        "assessment",
        "coding challenge",
        "not selected",
        "unfortunately",
        "non proseguire",
        "chiusura ricerca",
        "posizione",
        "offerta di lavoro",
        "jobs-noreply@linkedin.com",
        "greenhouse",
        "workday",
        "avature",
        "lever.co",
        "smartrecruiters",
        "ashbyhq",
        "icims",
    )
    if any(sig in haystack for sig in job_signals):
        return True

    for app in tracked_apps:
        comp = (app.get("company") or "").strip().lower()
        if len(comp) >= 4:
            first_word = comp.split()[0]
            if len(first_word) >= 4 and first_word in haystack:
                return True
    return False


def classify_email_deterministic(
    raw: RawEmail,
    tracked_apps: list[dict[str, Any]],
) -> EmailClassification:
    """Fast zero-token EN+IT fallback classifier used when OpenRouter is unavailable or rate-limited."""
    subj = raw.subject or ""
    sender = raw.sender or ""
    body = raw.body_text or ""
    text = f"{subj}\n{body[:1800]}".lower()
    subj_l = subj.lower()
    sender_l = sender.lower()

    matched_job_id: str | None = None
    company = ""
    for app in tracked_apps:
        comp = (app.get("company") or "").strip()
        if len(comp) >= 3 and comp.lower() in f"{sender_l} {subj_l} {body[:800].lower()}":
            matched_job_id = str(app["job_id"])
            company = comp
            break

    if not company:
        patterns = [
            r"(?:your application (?:was sent )?to|thanks for applying to|thank you for applying to|application at|application to|candidatura (?:inviata a|presso|per))\s+([A-Z0-9][A-Za-z0-9&.\- ]{1,45})",
            r"^\s*([A-Z][A-Za-z0-9&.\- ]{1,35})\s*[-–—:]\s*(?:thank you|regarding|your application|update|interview|colloquio|candidatura)",
        ]
        for pat in patterns:
            m = re.search(pat, subj, re.IGNORECASE)
            if m:
                cand = re.split(r"\s+[-–—|]\s+|\s+for\s+|\s+per\s+", m.group(1).strip())[0].strip(" .,:;")
                if cand and cand.lower() not in ("linkedin", "jobs", "application", "position"):
                    company = cand
                    break

    if not company:
        m_sender = re.match(r'^"?([^"<@]{2,45})"?\s*<', sender.strip())
        if m_sender:
            sname = re.sub(
                r"\b(recruiting|careers|talent|acquisition|hr|team|no-?reply|jobs)\b",
                "",
                m_sender.group(1),
                flags=re.IGNORECASE,
            ).strip(" -|:,")
            if len(sname) >= 3 and "linkedin" not in sname.lower():
                company = sname
    if not company:
        # Fallback: extract company name from bare email domain (e.g. jobs@arsenalia.com -> Arsenalia)
        m_dom = re.search(r"@([a-z0-9-]+)\.[a-z]{2,}", sender_l)
        if m_dom:
            dom = m_dom.group(1)
            generic = {"gmail", "outlook", "hotmail", "yahoo", "linkedin", "greenhouse", "workday", "lever", "avature", "smartrecruiters", "icims", "workablemail", "workable"}
            if dom not in generic and len(dom) >= 3:
                company = dom.capitalize()

    offer_pats = (
        r"\bjob offer\b",
        r"\boffer letter\b",
        r"\bformal offer\b",
        r"\bproposta di assunzione\b",
        r"\bofferta di lavoro\b.*\bcontratto\b",
        r"\bpleased to offer you\b",
    )
    interview_pats = (
        r"\binvite you to (?:an? )?(?:interview|call|chat|screening)\b",
        r"\binterview invitation\b",
        r"\bschedule (?:an? )?(?:interview|call|chat)\b",
        r"\bbook a (?:time|slot|call)\b",
        r"\bcalendly\.com\b",
        r"\bcolloquio (?:conoscitivo|tecnico|hr|online)\b",
        r"\bfissare un colloquio\b",
        r"\bdisponibilit[àa] per un (?:colloquio|call)\b",
        r"\bnext step(?:s)?.*interview\b",
        r"\bvorremmo conoscerti\b",
    )
    assessment_pats = (
        r"\bcoding (?:challenge|test|assessment)\b",
        r"\btechnical (?:assessment|test|challenge)\b",
        r"\b(?:hackerrank|codility|testgorilla|hirevue|karat|codesignal)\b",
        r"\btake-home (?:assignment|challenge|project)\b",
        r"\bprova tecnica\b",
    )
    rejection_pats = (
        r"\bunfortunately\b",
        r"\bnot (?:be )?moving forward\b",
        r"\bdecided not to (?:proceed|move forward|advance)\b",
        r"\bnot selected\b",
        r"\bwill not be proceeding\b",
        r"\bother candidates\b",
        r"\bregret to inform\b",
        r"\bnon [èe] in linea\b",
        r"\bnon proseguire\b",
        r"\bdeciso di non proseguire\b",
        r"\bchiusura ricerca\b",
        r"\bposizione (?:è stata )?chiusa\b",
        r"\bnon rientra\b",
        r"\bpurtroppo\b.*(?:candidatura|selezione|proseguire|profilo)",
    )
    received_pats = (
        r"\byour application was sent\b",
        r"\bwe received your application\b",
        r"\bthank you for applying\b",
        r"\bthanks for applying\b",
        r"\bapplication received\b",
        r"\babbiamo ricevuto la tua candidatura\b",
        r"\bcandidatura (?:è stata )?(?:inviata|ricevuta)\b",
        r"\bgrazie per (?:aver inviato|la tua candidatura|esserti candid)",
    )

    def _matches(pats: tuple[str, ...]) -> bool:
        return any(re.search(p, text, re.IGNORECASE) for p in pats)

    classification = "unrelated"
    conf = 0.50
    summary = subj[:140]

    if _matches(offer_pats):
        classification, conf = "offer", 0.85
        summary = f"Offer update: {subj[:140]}"
    elif _matches(rejection_pats):
        classification, conf = "rejected", 0.88
        summary = f"Application not selected / rejected ({subj[:120]})"
    elif _matches(interview_pats):
        classification, conf = "interview_invitation", 0.86
        summary = f"Interview / call invitation ({subj[:120]})"
    elif _matches(assessment_pats):
        classification, conf = "assessment", 0.86
        summary = f"Technical assessment / coding test ({subj[:120]})"
    elif _matches(received_pats):
        classification, conf = "application_received", 0.90
        summary = f"Application confirmation received ({subj[:120]})"
    elif "application was viewed" in text or "candidatura è stata visualizzata" in text:
        classification, conf = "other_update", 0.80
        summary = f"Application viewed by recruiter ({subj[:120]})"

    return EmailClassification(
        classification=classification,
        matched_job_id=matched_job_id,
        company_name=company,
        role_title="",
        confidence=conf,
        summary=summary,
    )


def classify_emails_batch(
    llm: OpenRouterClient,
    batch: list[RawEmail],
    tracked_apps: list[dict[str, Any]],
) -> dict[int, EmailClassification]:
    """Classify up to ~10-12 emails in a SINGLE fast LLM call to stay fast and avoid RPM throttling."""
    compact_apps = [
        {
            "job_id": a["job_id"],
            "company": a["company"],
            "title": a["title"],
            "applied_date": a.get("created_date", ""),
            "stage": a.get("pipeline_stage", ""),
        }
        for a in tracked_apps[:60]
    ]
    email_items = [
        {
            "idx": idx,
            "from": r.sender[:140],
            "date": r.received_at,
            "subject": r.subject[:200],
            "body_snippet": re.sub(r"\s+", " ", r.body_text)[:650],
        }
        for idx, r in enumerate(batch)
    ]
    user_prompt = (
        "TRACKED_APPLICATIONS:\n"
        f"{json.dumps(compact_apps, ensure_ascii=False, indent=2)}\n\n"
        "INCOMING_EMAILS:\n"
        f"{json.dumps(email_items, ensure_ascii=False, indent=2)}"
    )
    parsed = llm.chat_json(
        BATCH_CLASSIFIER_SYSTEM_PROMPT,
        user_prompt,
        use_fast=True,
        temperature=0.05,
        max_tokens=2800,
    )
    valid_ids = {a["job_id"] for a in tracked_apps}
    out: dict[int, EmailClassification] = {}
    for item in parsed.get("results", []):
        if not isinstance(item, dict) or "idx" not in item:
            continue
        try:
            idx = int(item["idx"])
            cls = EmailClassification.model_validate(item)
            if cls.matched_job_id and cls.matched_job_id not in valid_ids:
                cls.matched_job_id = None
            out[idx] = cls
        except Exception:
            continue
    return out


def sync_gmail_outcomes(
    cfg: AppConfig,
    db: JobDatabase,
    llm: OpenRouterClient,
    *,
    batch_size: int = 10,
) -> GmailSyncReport:
    """Fetch new job emails from Gmail (OAuth API or IMAP App Password), classify outcomes in batches
    (with automatic local EN/IT rule fallback if OpenRouter is rate-limited), auto-link or import real
    applications into SQLite, and auto-flag ignored applications."""
    tracking_cfg = cfg.search.get("tracking", {})
    lookback_days = int(tracking_cfg.get("gmail_lookback_days", 60))
    ignored_after_days = int(tracking_cfg.get("ignored_after_days", 14))

    db.reconcile_unlinked_email_events()

    tracked_apps = db.list_tracked_for_email_matching()
    updates: list[str] = []

    raw_emails: list[RawEmail] = []
    backend = "not_configured"
    try:
        if cfg.google_token_path.exists():
            backend = "gmail_api"
            raw_emails = fetch_emails_via_gmail_api(cfg, tracked_apps, lookback_days=lookback_days)
        elif cfg.gmail_address and cfg.gmail_app_password:
            backend = "gmail_imap"
            raw_emails = fetch_emails_via_imap(
                cfg.gmail_address, cfg.gmail_app_password, lookback_days=lookback_days
            )
    except Exception as exc:
        ignored_count = db.mark_ignored_applications(ignored_after_days=ignored_after_days)
        return GmailSyncReport(
            backend=backend,
            marked_ignored=ignored_count,
            updates=updates,
            error=str(exc),
        )

    report = GmailSyncReport(backend=backend, emails_fetched=len(raw_emails), updates=updates)

    candidates = [
        r for r in raw_emails
        if not db.has_seen_email(r.message_id) and is_likely_job_email(r, tracked_apps)
    ]
    candidates.sort(key=lambda e: e.received_at)

    if candidates:
        print(
            f"  [INFO] Found {len(candidates)} new job-related email(s) to classify in "
            f"{(len(candidates) + batch_size - 1) // batch_size} batch(es)..."
        )

    llm_quota_exhausted = False
    for start in range(0, len(candidates), batch_size):
        chunk = candidates[start : start + batch_size]
        tracked_apps = db.list_tracked_for_email_matching()

        if llm_quota_exhausted:
            classified_map = {
                i: classify_email_deterministic(raw_item, tracked_apps)
                for i, raw_item in enumerate(chunk)
            }
        else:
            try:
                classified_map = classify_emails_batch(llm, chunk, tracked_apps)
            except Exception as exc:
                err_s = str(exc)
                if "free-models-per-day" in err_s or "429" in err_s:
                    llm_quota_exhausted = True
                print(
                    f"  [INFO] OpenRouter unavailable for batch {start // batch_size + 1} "
                    "— using local EN/IT rule classifier"
                )
                classified_map = {
                    i: classify_email_deterministic(raw_item, tracked_apps)
                    for i, raw_item in enumerate(chunk)
                }

        for idx, raw in enumerate(chunk):
            cls = classified_map.get(idx)
            if cls is None:
                continue
            report.emails_classified += 1

            matched_job_id = cls.matched_job_id if cls.confidence >= 0.65 else None
            if (
                matched_job_id is None
                and cls.classification in ("interview_invitation", "assessment", "offer", "rejected", "application_received")
                and cls.confidence >= 0.70
                and cls.company_name.strip()
            ):
                matched_job_id = db.find_or_create_gmail_application(
                    company=cls.company_name.strip(),
                    role_title=cls.role_title.strip() or "Role (from Gmail)",
                    received_at=raw.received_at,
                )

            event = EmailEvent(
                message_id=raw.message_id,
                received_at=raw.received_at,
                sender=raw.sender,
                subject=raw.subject,
                snippet=raw.body_text[:400],
                classification=cls.classification,
                confidence=cls.confidence,
                matched_job_id=matched_job_id,
                matched_company=cls.company_name,
                ai_summary=cls.summary,
            )
            changed = db.record_email_event(event)
            if changed:
                report.stage_updates += 1
                updates.append(
                    f"[{cls.classification.upper()}] {cls.company_name or raw.sender} — {cls.summary}"
                )

    report.marked_ignored = db.mark_ignored_applications(ignored_after_days=ignored_after_days)
    return report
